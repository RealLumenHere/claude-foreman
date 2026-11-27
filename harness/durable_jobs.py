"""wq#5362 — CCC durable jobs: persist task state, attempt count, lease, evidence
refs, completion predicates, checkpoints.

CCC supervises existing agents via CLI/ACP adapters; Limpet executes typed steps.
This module is the persistence layer that makes those jobs survive crashes, retries,
and worker hand-offs.

Design (architecture refs: Restate event-sourced journal, Pydantic AI typed state):

  Journal
    Every state transition is an append-only event in a SQLite journal table. The
    current state is a fold over events — but we also materialise it in a `jobs` row
    for fast reads, updated inside the same transaction as the journal append.

  Side-effect deduplication (Restate "deterministic replay")
    A physical side-effect (flash, network call, file write) is recorded in the
    journal with an idempotency key. On replay, `run_or_replay()` returns the
    journaled result instead of re-executing. A replayed physical side-effect is
    never retried blindly (ticket requirement).

  Leases
    A worker acquires a lease (with TTL) before executing a step. The lease is a
    row in the `jobs` table with `lease_holder` + `lease_expires`. A lease that
    outlives its TTL is reclaimable by any worker. Lease fencing: a monotonic
    fence integer increments on every acquire, so a stale holder's writes are
    rejected.

  Completion predicates
    A job carries a list of predicates (each a JSON object with `type` +
    `params`). The job is complete only when every predicate evaluates to true
    against the evidence refs collected so far.

  Checkpoints
    `checkpoint()` snapshots the job's progress (a JSON blob chosen by the
    caller). On resume, `last_checkpoint()` returns it so the caller can skip
    already-completed work. Checkpoints are journal events, so the full history
    is available.

SQLite schema uses WAL + IMMEDIATE transactions, same pattern as
`despag/backing/control_sqlite.py` (wq#1807). Single-file, no new DB authority.
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Any, Optional


# ---------------------------------------------------------------------------
# Domain types
# ---------------------------------------------------------------------------

class JobState(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    PARKED = "parked"
    BLOCKED = "blocked"


class EventKind(str, Enum):
    CREATED = "created"
    LEASE_ACQUIRED = "lease_acquired"
    LEASE_RELEASED = "lease_released"
    STATE_CHANGE = "state_change"
    ATTEMPT_START = "attempt_start"
    ATTEMPT_END = "attempt_end"
    EVIDENCE_ADDED = "evidence_added"
    CHECKPOINT = "checkpoint"
    SIDE_EFFECT = "side_effect"
    PREDICATE_SET = "predicate_set"


@dataclass
class EvidenceRef:
    kind: str
    ref: str
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"kind": self.kind, "ref": self.ref, "meta": self.meta}

    @classmethod
    def from_dict(cls, d: dict) -> "EvidenceRef":
        return cls(kind=d["kind"], ref=d["ref"], meta=d.get("meta", {}))


@dataclass
class CompletionPredicate:
    type: str
    params: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"type": self.type, "params": self.params}

    @classmethod
    def from_dict(cls, d: dict) -> "CompletionPredicate":
        return cls(type=d["type"], params=d.get("params", {}))


@dataclass
class JobRecord:
    job_id: str
    state: JobState
    attempt_count: int
    lease_holder: Optional[str]
    lease_expires: Optional[float]
    lease_fence: int
    evidence: list[EvidenceRef]
    predicates: list[CompletionPredicate]
    checkpoint_data: Optional[dict]
    created_at: float
    updated_at: float
    meta: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# SQLite store
# ---------------------------------------------------------------------------

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS jobs (
    job_id          TEXT PRIMARY KEY,
    state           TEXT NOT NULL DEFAULT 'pending',
    attempt_count   INTEGER NOT NULL DEFAULT 0,
    lease_holder    TEXT,
    lease_expires   REAL,
    lease_fence     INTEGER NOT NULL DEFAULT 0,
    evidence_json   TEXT NOT NULL DEFAULT '[]',
    predicates_json TEXT NOT NULL DEFAULT '[]',
    checkpoint_json TEXT,
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL,
    meta_json       TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS journal (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      TEXT NOT NULL,
    event_kind  TEXT NOT NULL,
    payload     TEXT NOT NULL DEFAULT '{}',
    ts          REAL NOT NULL,
    FOREIGN KEY (job_id) REFERENCES jobs(job_id)
);

CREATE INDEX IF NOT EXISTS idx_journal_job ON journal(job_id);

CREATE TABLE IF NOT EXISTS side_effects (
    idem_key    TEXT PRIMARY KEY,
    job_id      TEXT NOT NULL,
    result_json TEXT NOT NULL,
    ts          REAL NOT NULL,
    FOREIGN KEY (job_id) REFERENCES jobs(job_id)
);
"""


def _connect(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(path, timeout=30, isolation_level=None)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=30000")
    con.execute("PRAGMA synchronous=NORMAL")
    con.executescript(_SCHEMA_SQL)
    return con


def _now() -> float:
    return time.time()


class DurableJobStore:
    """Persistent store for durable job state, journal, and side-effects.

    Every mutation appends a journal event *and* updates the materialised `jobs`
    row in the same IMMEDIATE transaction — readers always see a consistent view.
    """

    def __init__(self, db_path: str):
        self._path = db_path
        self._con = _connect(db_path)

    def close(self):
        self._con.close()

    # -- journal helpers --------------------------------------------------

    def _append(self, con, job_id: str, kind: EventKind, payload: dict) -> int:
        ts = _now()
        cur = con.execute(
            "INSERT INTO journal(job_id, event_kind, payload, ts) VALUES (?,?,?,?)",
            (job_id, kind.value, json.dumps(payload), ts),
        )
        con.execute(
            "UPDATE jobs SET updated_at=? WHERE job_id=?",
            (ts, job_id),
        )
        return cur.lastrowid  # type: ignore[return-value]

    # -- create -----------------------------------------------------------

    def create_job(
        self,
        job_id: str | None = None,
        predicates: list[CompletionPredicate] | None = None,
        meta: dict | None = None,
    ) -> JobRecord:
        job_id = job_id or uuid.uuid4().hex
        now = _now()
        preds = [p.to_dict() for p in (predicates or [])]
        meta = meta or {}

        self._con.execute("BEGIN IMMEDIATE")
        try:
            self._con.execute(
                "INSERT INTO jobs(job_id, state, attempt_count, lease_fence, "
                "evidence_json, predicates_json, checkpoint_json, "
                "created_at, updated_at, meta_json) "
                "VALUES (?,?,0,0,?,?,NULL,?,?,?)",
                (job_id, JobState.PENDING.value,
                 json.dumps([]), json.dumps(preds), now, now, json.dumps(meta)),
            )
            self._append(self._con, job_id, EventKind.CREATED,
                         {"predicates": preds, "meta": meta})
            self._con.execute("COMMIT")
        except Exception:
            self._con.execute("ROLLBACK")
            raise

        return self.get_job(job_id)  # type: ignore[return-value]

    # -- read -------------------------------------------------------------

    def get_job(self, job_id: str) -> JobRecord | None:
        row = self._con.execute(
            "SELECT job_id, state, attempt_count, lease_holder, lease_expires, "
            "lease_fence, evidence_json, predicates_json, checkpoint_json, "
            "created_at, updated_at, meta_json "
            "FROM jobs WHERE job_id=?",
            (job_id,),
        ).fetchone()
        if row is None:
            return None
        return JobRecord(
            job_id=row[0],
            state=JobState(row[1]),
            attempt_count=row[2],
            lease_holder=row[3],
            lease_expires=row[4],
            lease_fence=row[5],
            evidence=[EvidenceRef.from_dict(e) for e in json.loads(row[6])],
            predicates=[CompletionPredicate.from_dict(p) for p in json.loads(row[7])],
            checkpoint_data=json.loads(row[8]) if row[8] else None,
            created_at=row[9],
            updated_at=row[10],
            meta=json.loads(row[11]),
        )

    def list_jobs(self, state: JobState | None = None) -> list[JobRecord]:
        if state is not None:
            rows = self._con.execute(
                "SELECT job_id FROM jobs WHERE state=? ORDER BY created_at",
                (state.value,),
            ).fetchall()
        else:
            rows = self._con.execute(
                "SELECT job_id FROM jobs ORDER BY created_at"
            ).fetchall()
        return [self.get_job(r[0]) for r in rows]  # type: ignore[misc]

    def get_journal(self, job_id: str) -> list[dict]:
        rows = self._con.execute(
            "SELECT seq, event_kind, payload, ts FROM journal "
            "WHERE job_id=? ORDER BY seq",
            (job_id,),
        ).fetchall()
        return [
            {"seq": r[0], "event_kind": r[1],
             "payload": json.loads(r[2]), "ts": r[3]}
            for r in rows
        ]

    # -- lease ------------------------------------------------------------

    def acquire_lease(
        self, job_id: str, holder: str, ttl_s: float = 300.0
    ) -> tuple[bool, int]:
        """Try to acquire the lease. Returns (success, fence).

        Succeeds if the job has no current lease or the existing lease has
        expired. The fence is monotonically increasing so a stale holder can
        be detected.
        """
        now = _now()
        self._con.execute("BEGIN IMMEDIATE")
        try:
            row = self._con.execute(
                "SELECT lease_holder, lease_expires, lease_fence FROM jobs WHERE job_id=?",
                (job_id,),
            ).fetchone()
            if row is None:
                self._con.execute("ROLLBACK")
                return (False, 0)

            current_holder, expires, fence = row
            if current_holder is not None and expires is not None and expires > now:
                self._con.execute("ROLLBACK")
                return (False, fence)

            new_fence = fence + 1
            new_expires = now + ttl_s
            self._con.execute(
                "UPDATE jobs SET lease_holder=?, lease_expires=?, lease_fence=?, "
                "state=?, updated_at=? WHERE job_id=?",
                (holder, new_expires, new_fence, JobState.RUNNING.value, now, job_id),
            )
            self._append(self._con, job_id, EventKind.LEASE_ACQUIRED,
                         {"holder": holder, "fence": new_fence,
                          "ttl_s": ttl_s, "expires": new_expires})
            self._con.execute("COMMIT")
            return (True, new_fence)
        except Exception:
            self._con.execute("ROLLBACK")
            raise

    def release_lease(self, job_id: str, holder: str, fence: int) -> bool:
        """Release the lease. Only succeeds if holder and fence match."""
        now = _now()
        self._con.execute("BEGIN IMMEDIATE")
        try:
            row = self._con.execute(
                "SELECT lease_holder, lease_fence FROM jobs WHERE job_id=?",
                (job_id,),
            ).fetchone()
            if row is None or row[0] != holder or row[1] != fence:
                self._con.execute("ROLLBACK")
                return False

            self._con.execute(
                "UPDATE jobs SET lease_holder=NULL, lease_expires=NULL, updated_at=? "
                "WHERE job_id=?",
                (now, job_id),
            )
            self._append(self._con, job_id, EventKind.LEASE_RELEASED,
                         {"holder": holder, "fence": fence})
            self._con.execute("COMMIT")
            return True
        except Exception:
            self._con.execute("ROLLBACK")
            raise

    def renew_lease(self, job_id: str, holder: str, fence: int,
                    ttl_s: float = 300.0) -> bool:
        """Extend the lease TTL. Only succeeds if holder and fence match."""
        now = _now()
        self._con.execute("BEGIN IMMEDIATE")
        try:
            row = self._con.execute(
                "SELECT lease_holder, lease_fence FROM jobs WHERE job_id=?",
                (job_id,),
            ).fetchone()
            if row is None or row[0] != holder or row[1] != fence:
                self._con.execute("ROLLBACK")
                return False
            new_expires = now + ttl_s
            self._con.execute(
                "UPDATE jobs SET lease_expires=?, updated_at=? WHERE job_id=?",
                (new_expires, now, job_id),
            )
            self._con.execute("COMMIT")
            return True
        except Exception:
            self._con.execute("ROLLBACK")
            raise

    # -- attempts ---------------------------------------------------------

    def start_attempt(self, job_id: str, holder: str, fence: int,
                      meta: dict | None = None) -> int | None:
        """Record a new attempt. Returns the new attempt number, or None if
        the lease check fails."""
        now = _now()
        self._con.execute("BEGIN IMMEDIATE")
        try:
            row = self._con.execute(
                "SELECT lease_holder, lease_fence, attempt_count FROM jobs WHERE job_id=?",
                (job_id,),
            ).fetchone()
            if row is None or row[0] != holder or row[1] != fence:
                self._con.execute("ROLLBACK")
                return None

            new_count = row[2] + 1
            self._con.execute(
                "UPDATE jobs SET attempt_count=?, state=?, updated_at=? WHERE job_id=?",
                (new_count, JobState.RUNNING.value, now, job_id),
            )
            self._append(self._con, job_id, EventKind.ATTEMPT_START,
                         {"attempt": new_count, "holder": holder,
                          "meta": meta or {}})
            self._con.execute("COMMIT")
            return new_count
        except Exception:
            self._con.execute("ROLLBACK")
            raise

    def end_attempt(self, job_id: str, holder: str, fence: int,
                    success: bool, outcome: dict | None = None) -> bool:
        """Record an attempt's outcome."""
        now = _now()
        self._con.execute("BEGIN IMMEDIATE")
        try:
            row = self._con.execute(
                "SELECT lease_holder, lease_fence, attempt_count FROM jobs WHERE job_id=?",
                (job_id,),
            ).fetchone()
            if row is None or row[0] != holder or row[1] != fence:
                self._con.execute("ROLLBACK")
                return False

            self._append(self._con, job_id, EventKind.ATTEMPT_END,
                         {"attempt": row[2], "success": success,
                          "outcome": outcome or {}})
            self._con.execute("COMMIT")
            return True
        except Exception:
            self._con.execute("ROLLBACK")
            raise

    # -- state transitions ------------------------------------------------

    def set_state(self, job_id: str, new_state: JobState,
                  reason: str = "") -> bool:
        now = _now()
        self._con.execute("BEGIN IMMEDIATE")
        try:
            row = self._con.execute(
                "SELECT state FROM jobs WHERE job_id=?", (job_id,),
            ).fetchone()
            if row is None:
                self._con.execute("ROLLBACK")
                return False
            old_state = row[0]
            self._con.execute(
                "UPDATE jobs SET state=?, updated_at=? WHERE job_id=?",
                (new_state.value, now, job_id),
            )
            self._append(self._con, job_id, EventKind.STATE_CHANGE,
                         {"old": old_state, "new": new_state.value,
                          "reason": reason})
            self._con.execute("COMMIT")
            return True
        except Exception:
            self._con.execute("ROLLBACK")
            raise

    # -- evidence ---------------------------------------------------------

    def add_evidence(self, job_id: str, evidence: EvidenceRef) -> bool:
        now = _now()
        self._con.execute("BEGIN IMMEDIATE")
        try:
            row = self._con.execute(
                "SELECT evidence_json FROM jobs WHERE job_id=?", (job_id,),
            ).fetchone()
            if row is None:
                self._con.execute("ROLLBACK")
                return False

            current = json.loads(row[0])
            current.append(evidence.to_dict())
            self._con.execute(
                "UPDATE jobs SET evidence_json=?, updated_at=? WHERE job_id=?",
                (json.dumps(current), now, job_id),
            )
            self._append(self._con, job_id, EventKind.EVIDENCE_ADDED,
                         evidence.to_dict())
            self._con.execute("COMMIT")
            return True
        except Exception:
            self._con.execute("ROLLBACK")
            raise

    # -- completion predicates -------------------------------------------

    def set_predicates(self, job_id: str,
                       predicates: list[CompletionPredicate]) -> bool:
        now = _now()
        preds = [p.to_dict() for p in predicates]
        self._con.execute("BEGIN IMMEDIATE")
        try:
            row = self._con.execute(
                "SELECT job_id FROM jobs WHERE job_id=?", (job_id,),
            ).fetchone()
            if row is None:
                self._con.execute("ROLLBACK")
                return False

            self._con.execute(
                "UPDATE jobs SET predicates_json=?, updated_at=? WHERE job_id=?",
                (json.dumps(preds), now, job_id),
            )
            self._append(self._con, job_id, EventKind.PREDICATE_SET,
                         {"predicates": preds})
            self._con.execute("COMMIT")
            return True
        except Exception:
            self._con.execute("ROLLBACK")
            raise

    def evaluate_predicates(self, job_id: str) -> dict:
        """Evaluate all completion predicates against current evidence.

        Returns {"complete": bool, "results": [{"predicate": ..., "met": bool, "detail": ...}]}
        """
        job = self.get_job(job_id)
        if job is None:
            return {"complete": False, "results": [], "error": "job not found"}

        results = []
        all_met = True
        for pred in job.predicates:
            met, detail = _evaluate_one(pred, job.evidence)
            results.append({
                "predicate": pred.to_dict(),
                "met": met,
                "detail": detail,
            })
            if not met:
                all_met = False

        return {"complete": all_met and len(job.predicates) > 0, "results": results}

    # -- checkpoints ------------------------------------------------------

    def checkpoint(self, job_id: str, data: dict) -> bool:
        """Save a checkpoint blob. Overwrites previous checkpoint in the
        materialised row; all checkpoints remain in the journal."""
        now = _now()
        self._con.execute("BEGIN IMMEDIATE")
        try:
            row = self._con.execute(
                "SELECT job_id FROM jobs WHERE job_id=?", (job_id,),
            ).fetchone()
            if row is None:
                self._con.execute("ROLLBACK")
                return False

            self._con.execute(
                "UPDATE jobs SET checkpoint_json=?, updated_at=? WHERE job_id=?",
                (json.dumps(data), now, job_id),
            )
            self._append(self._con, job_id, EventKind.CHECKPOINT, data)
            self._con.execute("COMMIT")
            return True
        except Exception:
            self._con.execute("ROLLBACK")
            raise

    def last_checkpoint(self, job_id: str) -> dict | None:
        job = self.get_job(job_id)
        if job is None:
            return None
        return job.checkpoint_data

    # -- side-effect deduplication (Restate "deterministic replay") --------

    def run_or_replay(
        self,
        job_id: str,
        idem_key: str,
        effect_fn: Any,
    ) -> dict:
        """Execute `effect_fn` exactly once per `idem_key`.

        If a result for this key already exists, return it without calling
        `effect_fn` — a replayed physical side-effect is never retried blindly.

        `effect_fn` must be a callable returning a JSON-serialisable dict.
        """
        existing = self._con.execute(
            "SELECT result_json FROM side_effects WHERE idem_key=?",
            (idem_key,),
        ).fetchone()
        if existing is not None:
            return json.loads(existing[0])

        result = effect_fn()
        now = _now()
        self._con.execute("BEGIN IMMEDIATE")
        try:
            self._con.execute(
                "INSERT OR IGNORE INTO side_effects(idem_key, job_id, result_json, ts) "
                "VALUES (?,?,?,?)",
                (idem_key, job_id, json.dumps(result), now),
            )
            self._append(self._con, job_id, EventKind.SIDE_EFFECT,
                         {"idem_key": idem_key, "result": result})
            self._con.execute("COMMIT")
        except Exception:
            self._con.execute("ROLLBACK")
            raise
        return result

    def get_side_effect(self, idem_key: str) -> dict | None:
        row = self._con.execute(
            "SELECT result_json FROM side_effects WHERE idem_key=?",
            (idem_key,),
        ).fetchone()
        if row is None:
            return None
        return json.loads(row[0])

    # -- expired-lease reclaim --------------------------------------------

    def reclaim_expired(self) -> list[str]:
        """Find jobs with expired leases and release them back to PENDING.
        Returns the list of job_ids reclaimed."""
        now = _now()
        reclaimed = []
        self._con.execute("BEGIN IMMEDIATE")
        try:
            rows = self._con.execute(
                "SELECT job_id, lease_holder, lease_fence FROM jobs "
                "WHERE lease_holder IS NOT NULL AND lease_expires IS NOT NULL "
                "AND lease_expires <= ? AND state = ?",
                (now, JobState.RUNNING.value),
            ).fetchall()
            for job_id, holder, fence in rows:
                self._con.execute(
                    "UPDATE jobs SET lease_holder=NULL, lease_expires=NULL, "
                    "state=?, updated_at=? WHERE job_id=?",
                    (JobState.PENDING.value, now, job_id),
                )
                self._append(self._con, job_id, EventKind.LEASE_RELEASED,
                             {"holder": holder, "fence": fence,
                              "reason": "expired_reclaim"})
                reclaimed.append(job_id)
            self._con.execute("COMMIT")
        except Exception:
            self._con.execute("ROLLBACK")
            raise
        return reclaimed


# ---------------------------------------------------------------------------
# Predicate evaluation
# ---------------------------------------------------------------------------

def _evaluate_one(
    pred: CompletionPredicate, evidence: list[EvidenceRef]
) -> tuple[bool, str]:
    """Evaluate a single predicate against evidence. Returns (met, detail)."""
    ptype = pred.type

    if ptype == "evidence_count":
        required = pred.params.get("min", 1)
        kind_filter = pred.params.get("kind")
        matching = [e for e in evidence
                    if kind_filter is None or e.kind == kind_filter]
        met = len(matching) >= required
        return met, f"{len(matching)}/{required} evidence refs"

    if ptype == "evidence_exists":
        required_kind = pred.params.get("kind")
        required_ref = pred.params.get("ref")
        for e in evidence:
            if required_kind and e.kind != required_kind:
                continue
            if required_ref and e.ref != required_ref:
                continue
            return True, f"found {e.kind}:{e.ref}"
        return False, f"no matching evidence for kind={required_kind} ref={required_ref}"

    if ptype == "all_steps_done":
        step_names = set(pred.params.get("steps", []))
        done_steps = {e.ref for e in evidence if e.kind == "step_done"}
        missing = step_names - done_steps
        if missing:
            return False, f"missing steps: {sorted(missing)}"
        return True, "all steps done"

    if ptype == "custom":
        return False, f"custom predicates require external evaluation"

    return False, f"unknown predicate type: {ptype}"
