#!/usr/bin/env python3
"""wq#5362 — CCC durable jobs: persist task state, attempt count, lease, evidence refs,
completion predicates, checkpoints.

Extends the existing _runs/wq<id>/ file-based durable queue with a job.json state file
that tracks the full lifecycle of a CCC-supervised job. Architecture draws from Restate's
durable execution model (invocation journal + idempotent replay) and Pydantic AI's
checkpoint-and-resume pattern, without adding a new DB or workflow authority — the
filesystem under RUNS_ROOT is the single source of truth (BUILD_PLAN.md §T2a).

Design principles:
  1. File-per-job, atomic writes (tmp + rename), same as attempt-N.json / park.json.
  2. Leases are advisory: a lease is a (holder, acquired_at, ttl_s) triple with a
     monotonic expiry; a stale lease is reclaimable by any worker.
  3. Checkpoints are numbered, append-only, and keyed by step_id so a replayed side
     effect can be detected and skipped (the "journal" in Restate's model).
  4. Completion predicates are declarative: a list of {type, spec} objects evaluated
     by evaluate_predicates() against evidence on disk.
  5. Evidence refs are paths (relative to run_dir) or URIs, never inlined content.

No new dependencies — stdlib only, same as park.py / failure_record.py / stop_code.py.
"""
import copy
import fcntl
import json
import os
import time
import uuid

FOREMAN_ROOT = os.environ.get("FOREMAN_ROOT", "/home/lumen/foreman")
RUNS_ROOT = os.environ.get("FOREMAN_RUNS_ROOT", os.path.join(FOREMAN_ROOT, "_runs"))
JOB_FILENAME = "job.json"
CHECKPOINTS_DIR = "checkpoints"
SCHEMA_VERSION = 1

PENDING = "pending"
CLAIMED = "claimed"
RUNNING = "running"
PAUSED = "paused"
DONE = "done"
FAILED = "failed"
CANCELLED = "cancelled"

VALID_STATES = {PENDING, CLAIMED, RUNNING, PAUSED, DONE, FAILED, CANCELLED}
TERMINAL_STATES = {DONE, FAILED, CANCELLED}

TRANSITIONS = {
    PENDING: {CLAIMED, CANCELLED},
    CLAIMED: {RUNNING, CANCELLED, PENDING},
    RUNNING: {PAUSED, DONE, FAILED, CANCELLED},
    PAUSED: {RUNNING, CANCELLED, FAILED},
    DONE: set(),
    FAILED: {PENDING},
    CANCELLED: set(),
}

DEFAULT_LEASE_TTL_S = 3600
MAX_ATTEMPTS = 10


def _run_dir(ticket_id):
    d = os.path.join(RUNS_ROOT, f"wq{ticket_id}")
    os.makedirs(d, mode=0o711, exist_ok=True)
    return d


def _job_path(ticket_id):
    return os.path.join(_run_dir(ticket_id), JOB_FILENAME)


def _checkpoints_dir(ticket_id):
    d = os.path.join(_run_dir(ticket_id), CHECKPOINTS_DIR)
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def _atomic_write(path, data):
    tmp = path + f".tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2, default=str)
            f.write("\n")
    except BaseException:
        os.unlink(tmp)
        raise
    os.rename(tmp, path)


def _now():
    return time.time()


def create_job(ticket_id, predicates=None, metadata=None):
    """Create a new durable job record for a ticket. Idempotent — returns the
    existing job if one already exists and is not terminal."""
    path = _job_path(ticket_id)
    existing = load_job(ticket_id)
    if existing and existing["state"] not in TERMINAL_STATES:
        return existing
    job = {
        "schema_version": SCHEMA_VERSION,
        "ticket_id": str(ticket_id),
        "job_id": str(uuid.uuid4()),
        "state": PENDING,
        "created_at": _now(),
        "updated_at": _now(),
        "attempt_count": 0,
        "lease": None,
        "evidence_refs": [],
        "predicates": predicates or [],
        "checkpoints": [],
        "side_effect_journal": [],
        "metadata": metadata or {},
        "history": [],
    }
    _atomic_write(path, job)
    return job


def load_job(ticket_id):
    """Load the job record. Returns None if no job exists."""
    path = _job_path(ticket_id)
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _save_job(ticket_id, job):
    job["updated_at"] = _now()
    _atomic_write(_job_path(ticket_id), job)


def _record_transition(job, old_state, new_state, reason=None):
    job["history"].append({
        "from": old_state,
        "to": new_state,
        "at": _now(),
        "reason": reason,
    })


def transition(ticket_id, new_state, reason=None):
    """Move a job to a new state. Raises ValueError on illegal transitions."""
    job = load_job(ticket_id)
    if not job:
        raise ValueError(f"no job for wq#{ticket_id}")
    old = job["state"]
    if new_state not in TRANSITIONS.get(old, set()):
        raise ValueError(f"illegal transition {old} -> {new_state} for wq#{ticket_id}")
    _record_transition(job, old, new_state, reason)
    job["state"] = new_state
    if new_state in TERMINAL_STATES:
        release_lease(ticket_id, _save=False, _job=job)
    _save_job(ticket_id, job)
    return job


def acquire_lease(ticket_id, holder, ttl_s=None):
    """Acquire or renew a lease. Returns the job if the lease was granted, raises
    ValueError if the lease is held by a different live holder."""
    ttl_s = ttl_s or DEFAULT_LEASE_TTL_S
    job = load_job(ticket_id)
    if not job:
        raise ValueError(f"no job for wq#{ticket_id}")
    lease = job.get("lease")
    if lease and lease["holder"] != holder:
        if _now() < lease.get("expires_at", 0):
            raise ValueError(
                f"lease held by {lease['holder']} until "
                f"{lease['expires_at']:.0f} (now {_now():.0f})")
    job["lease"] = {
        "holder": holder,
        "acquired_at": _now(),
        "ttl_s": ttl_s,
        "expires_at": _now() + ttl_s,
    }
    _save_job(ticket_id, job)
    return job


def release_lease(ticket_id, _save=True, _job=None):
    """Release the lease on a job."""
    job = _job or load_job(ticket_id)
    if not job:
        return
    job["lease"] = None
    if _save:
        _save_job(ticket_id, job)
    return job


def lease_alive(ticket_id):
    """Check whether a lease is currently held and not expired."""
    job = load_job(ticket_id)
    if not job or not job.get("lease"):
        return False
    return _now() < job["lease"].get("expires_at", 0)


def increment_attempt(ticket_id):
    """Increment the attempt counter. Returns the new count."""
    job = load_job(ticket_id)
    if not job:
        raise ValueError(f"no job for wq#{ticket_id}")
    job["attempt_count"] += 1
    if job["attempt_count"] > MAX_ATTEMPTS:
        _record_transition(job, job["state"], FAILED, "max attempts exceeded")
        job["state"] = FAILED
        release_lease(ticket_id, _save=False, _job=job)
    _save_job(ticket_id, job)
    return job["attempt_count"]


def add_evidence_ref(ticket_id, ref_type, path_or_uri, description=None):
    """Record a reference to evidence (a file path or URI)."""
    job = load_job(ticket_id)
    if not job:
        raise ValueError(f"no job for wq#{ticket_id}")
    ref = {
        "type": ref_type,
        "ref": path_or_uri,
        "added_at": _now(),
    }
    if description:
        ref["description"] = description
    job["evidence_refs"].append(ref)
    _save_job(ticket_id, job)
    return ref


def save_checkpoint(ticket_id, step_id, data, side_effect=False):
    """Save a numbered checkpoint for a step. If side_effect=True, also records the
    step in the side-effect journal so replay can skip it.

    Returns the checkpoint record. Raises ValueError if a checkpoint for step_id
    already exists (idempotency guard — the step already ran)."""
    job = load_job(ticket_id)
    if not job:
        raise ValueError(f"no job for wq#{ticket_id}")
    for cp in job["checkpoints"]:
        if cp["step_id"] == step_id:
            raise ValueError(
                f"checkpoint for step {step_id!r} already exists on wq#{ticket_id} — "
                f"replayed side effect must not be retried blindly")
    seq = len(job["checkpoints"]) + 1
    cp_record = {
        "seq": seq,
        "step_id": step_id,
        "saved_at": _now(),
        "side_effect": side_effect,
    }
    job["checkpoints"].append(cp_record)
    if side_effect:
        job["side_effect_journal"].append({
            "step_id": step_id,
            "recorded_at": _now(),
        })
    cp_dir = _checkpoints_dir(ticket_id)
    cp_path = os.path.join(cp_dir, f"cp-{seq:04d}-{step_id}.json")
    _atomic_write(cp_path, {"step_id": step_id, "seq": seq, "data": data})
    _save_job(ticket_id, job)
    return cp_record


def load_checkpoint(ticket_id, step_id):
    """Load checkpoint data for a step. Returns None if not found."""
    job = load_job(ticket_id)
    if not job:
        return None
    for cp in job["checkpoints"]:
        if cp["step_id"] == step_id:
            cp_dir = _checkpoints_dir(ticket_id)
            cp_path = os.path.join(cp_dir, f"cp-{cp['seq']:04d}-{step_id}.json")
            try:
                with open(cp_path) as f:
                    return json.load(f).get("data")
            except (OSError, ValueError):
                return None
    return None


def step_already_ran(ticket_id, step_id):
    """Check if a side-effect step already executed (journal lookup).
    Use before replaying a physical side effect."""
    job = load_job(ticket_id)
    if not job:
        return False
    return any(e["step_id"] == step_id for e in job.get("side_effect_journal", []))


def set_predicates(ticket_id, predicates):
    """Set or replace the completion predicates for a job."""
    job = load_job(ticket_id)
    if not job:
        raise ValueError(f"no job for wq#{ticket_id}")
    job["predicates"] = predicates
    _save_job(ticket_id, job)
    return job


def evaluate_predicates(ticket_id, run_dir=None):
    """Evaluate all completion predicates against evidence on disk.

    Predicate types:
      file_exists:  {"type": "file_exists", "path": "<relative-to-run_dir>"}
      exit_code:    {"type": "exit_code", "ref": "<evidence_ref>", "expect": 0}
      all_evidence: {"type": "all_evidence"} — at least one evidence ref exists
      custom:       {"type": "custom", "key": "<name>"} — always returns False
                    (the caller resolves it and calls mark_predicate_satisfied)

    Returns (all_met: bool, results: list[dict]).
    """
    job = load_job(ticket_id)
    if not job:
        return False, []
    rd = run_dir or _run_dir(ticket_id)
    results = []
    for pred in job.get("predicates", []):
        result = _eval_one(pred, job, rd)
        results.append(result)
    all_met = all(r["met"] for r in results) if results else False
    return all_met, results


def _eval_one(pred, job, rd):
    ptype = pred.get("type", "")
    if ptype == "file_exists":
        path = os.path.join(rd, pred["path"])
        met = os.path.isfile(path)
        return {"predicate": pred, "met": met}
    if ptype == "exit_code":
        for ref in job.get("evidence_refs", []):
            if ref["ref"] == pred.get("ref"):
                try:
                    with open(os.path.join(rd, ref["ref"])) as f:
                        data = json.load(f)
                    met = data.get("exit_code") == pred.get("expect", 0)
                    return {"predicate": pred, "met": met}
                except (OSError, ValueError, KeyError):
                    pass
        return {"predicate": pred, "met": False}
    if ptype == "all_evidence":
        met = len(job.get("evidence_refs", [])) > 0
        return {"predicate": pred, "met": met}
    if ptype == "custom":
        met = pred.get("satisfied", False)
        return {"predicate": pred, "met": met}
    return {"predicate": pred, "met": False}


def mark_predicate_satisfied(ticket_id, key):
    """Mark a custom predicate as satisfied by key."""
    job = load_job(ticket_id)
    if not job:
        raise ValueError(f"no job for wq#{ticket_id}")
    for pred in job.get("predicates", []):
        if pred.get("type") == "custom" and pred.get("key") == key:
            pred["satisfied"] = True
    _save_job(ticket_id, job)
    return job


def job_summary(ticket_id):
    """One-line summary for dashboards / dispatch logs."""
    job = load_job(ticket_id)
    if not job:
        return f"wq#{ticket_id}: no job record"
    holder = job["lease"]["holder"] if job.get("lease") else "none"
    return (f"wq#{ticket_id}: {job['state']} "
            f"attempts={job['attempt_count']} "
            f"lease={holder} "
            f"checkpoints={len(job['checkpoints'])} "
            f"evidence={len(job['evidence_refs'])}")
