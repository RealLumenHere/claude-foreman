"""LTIS qualification registry: tool lifecycle status with pinned provenance.

Implements the qualification layer above registry_core.py's plugin resolution.
A tool progresses through: claimed → observed → qualified → blocked.
Each qualification record pins an exact SHA, schema hash, SBOM/license,
dependency locks, hardware effects, bounded resources, and rollback info.
Agent research (claimed/observed) is separated from production promotion
(qualified). A version change forces requalification. A failing test fixture
disables the tool by default.

Source: RE tech refresh section 6 (design/wq3999_rex_skill_dissection.md §6).
Stdlib-only (house rule). No I/O in the core dataclasses/logic; the store
owns the filesystem side.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import tempfile
import time

STATUSES = ("claimed", "observed", "qualified", "blocked")

PRODUCTION_STATUSES = frozenset({"qualified"})

RESEARCH_STATUSES = frozenset({"claimed", "observed"})

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


class QualificationError(ValueError):
    """A qualification-model failure (bad record, invalid transition)."""

    def __init__(self, errors):
        self.errors = list(errors) if isinstance(errors, (list, tuple)) else [errors]
        super().__init__("; ".join(self.errors))


@dataclasses.dataclass(frozen=True)
class SBOM:
    """Software bill of materials entry for a qualified tool."""
    license: str = ""
    license_spdx: str = ""
    upstream_url: str = ""
    dependencies: tuple = ()


@dataclasses.dataclass(frozen=True)
class DependencyLock:
    """A single pinned dependency."""
    name: str
    version: str
    sha256: str = ""


@dataclasses.dataclass(frozen=True)
class HardwareEffect:
    """A declared hardware side-effect of enabling/running this tool."""
    device_class: str
    effect: str
    reversible: bool = True


@dataclasses.dataclass(frozen=True)
class BoundedResource:
    """A resource ceiling this tool must not exceed."""
    resource: str
    limit: str
    unit: str = ""


@dataclasses.dataclass(frozen=True)
class TestFixture:
    """A test that must pass for the tool to remain qualified."""
    __test__ = False
    command: str
    expected_exit: int = 0
    timeout_seconds: int = 30
    description: str = ""


@dataclasses.dataclass(frozen=True)
class QualificationRecord:
    """The full qualification state for one tool.

    Fields:
      name:            plugin name (must match registry_trust name grammar)
      status:          one of STATUSES
      pinned_sha:      exact commit SHA the qualification covers
      schema_hash:     sha256 of the tool's config/manifest schema
      sbom:            SBOM/license metadata
      dependency_locks: pinned dependency versions
      hardware_effects: declared hardware side-effects
      bounded_resources: resource ceilings
      test_fixture:    test that must pass for qualification
      rollback_sha:    SHA to roll back to if qualification is revoked
      rollback_reason: why the rollback target was chosen
      qualified_at:    epoch when status became qualified (0 if not yet)
      qualified_by:    who/what promoted to qualified
      blocked_reason:  reason for blocked status
      version:         tool version this record covers
      previous_version: version before the current one (for requalification)
      requalification_required: True when version changed and re-testing needed
      test_passed:     None if untested, True/False after test
      disabled_by_test_failure: True when test failed and tool auto-disabled
      created_at:      epoch when record was first created
      updated_at:      epoch of last status change
    """
    name: str
    status: str = "claimed"
    pinned_sha: str = ""
    schema_hash: str = ""
    sbom: SBOM = dataclasses.field(default_factory=SBOM)
    dependency_locks: tuple = ()
    hardware_effects: tuple = ()
    bounded_resources: tuple = ()
    test_fixture: TestFixture | None = None
    rollback_sha: str = ""
    rollback_reason: str = ""
    qualified_at: float = 0.0
    qualified_by: str = ""
    blocked_reason: str = ""
    version: str = ""
    previous_version: str = ""
    requalification_required: bool = False
    test_passed: bool | None = None
    disabled_by_test_failure: bool = False
    created_at: float = 0.0
    updated_at: float = 0.0


# ---- transitions --------------------------------------------------------

VALID_TRANSITIONS = {
    "claimed": ("observed", "blocked"),
    "observed": ("qualified", "blocked", "claimed"),
    "qualified": ("blocked", "observed"),
    "blocked": ("claimed", "observed"),
}


def validate_transition(from_status: str, to_status: str) -> list:
    """Return errors if the transition is invalid; empty list = ok."""
    errors = []
    if from_status not in STATUSES:
        errors.append(f"unknown source status {from_status!r}")
    if to_status not in STATUSES:
        errors.append(f"unknown target status {to_status!r}")
    if errors:
        return errors
    if to_status not in VALID_TRANSITIONS[from_status]:
        errors.append(
            f"transition {from_status!r} → {to_status!r} is not allowed; "
            f"valid targets: {VALID_TRANSITIONS[from_status]}")
    return errors


def transition(record: QualificationRecord, to_status: str, *,
               reason: str = "", by: str = "", now: float = 0.0
               ) -> QualificationRecord:
    """Move a record to a new status, enforcing the transition table."""
    errors = validate_transition(record.status, to_status)
    if errors:
        raise QualificationError(errors)
    now = now or time.time()
    updates = {"status": to_status, "updated_at": now}
    if to_status == "qualified":
        updates["qualified_at"] = now
        updates["qualified_by"] = by
        updates["requalification_required"] = False
    if to_status == "blocked":
        updates["blocked_reason"] = reason
    return dataclasses.replace(record, **updates)


# ---- schema hash --------------------------------------------------------

def compute_schema_hash(data: str | bytes) -> str:
    """sha256 of the canonical schema representation."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    return "sha256:" + hashlib.sha256(data).hexdigest()


# ---- version change / requalification ----------------------------------

def check_version_change(record: QualificationRecord, new_version: str
                         ) -> QualificationRecord:
    """If the version changed, mark requalification required and shift to
    observed (the tool was qualified at the old version; the new version
    is only observed until re-tested)."""
    if not record.version or record.version == new_version:
        return record
    now = time.time()
    updates = {
        "previous_version": record.version,
        "version": new_version,
        "requalification_required": True,
        "test_passed": None,
        "updated_at": now,
    }
    if record.status == "qualified":
        updates["status"] = "observed"
    return dataclasses.replace(record, **updates)


# ---- test fixture evaluation -------------------------------------------

def apply_test_result(record: QualificationRecord, passed: bool, *,
                      now: float = 0.0) -> QualificationRecord:
    """Record a test fixture result. If the test fails, the tool is
    disabled by default (blocked with reason)."""
    now = now or time.time()
    updates = {"test_passed": passed, "updated_at": now}
    if not passed:
        updates["disabled_by_test_failure"] = True
        if record.status in ("qualified", "observed"):
            updates["status"] = "blocked"
            updates["blocked_reason"] = "test fixture failed"
    else:
        updates["disabled_by_test_failure"] = False
        if record.requalification_required:
            updates["requalification_required"] = False
    return dataclasses.replace(record, **updates)


# ---- production gate ---------------------------------------------------

def is_production_ready(record: QualificationRecord) -> bool:
    """True only if the record is qualified, test passed, and no
    requalification is pending."""
    return (
        record.status == "qualified"
        and record.test_passed is True
        and not record.requalification_required
        and not record.disabled_by_test_failure
    )


def is_research_only(record: QualificationRecord) -> bool:
    """True if the tool is in a research status (claimed/observed) and
    can be used for agent investigation but not production promotion."""
    return record.status in RESEARCH_STATUSES


# ---- validation --------------------------------------------------------

def validate_record(record: QualificationRecord) -> list:
    """Return errors for an invalid record; empty = valid."""
    errors = []
    if not isinstance(record.name, str) or not _NAME_RE.match(record.name or ""):
        errors.append(f"name {record.name!r} must match {_NAME_RE.pattern}")
    if record.status not in STATUSES:
        errors.append(f"status {record.status!r} must be one of {STATUSES}")
    if record.status == "qualified" and not record.pinned_sha:
        errors.append("qualified status requires a pinned SHA")
    if record.status == "blocked" and not record.blocked_reason:
        errors.append("blocked status requires a reason")
    if record.pinned_sha and not re.fullmatch(r"[0-9a-f]{40}", record.pinned_sha):
        errors.append(f"pinned_sha {record.pinned_sha!r} must be a 40-hex SHA")
    if record.rollback_sha and not re.fullmatch(r"[0-9a-f]{40}", record.rollback_sha):
        errors.append(f"rollback_sha {record.rollback_sha!r} must be a 40-hex SHA")
    if record.schema_hash and not record.schema_hash.startswith("sha256:"):
        errors.append(f"schema_hash must start with 'sha256:' prefix")
    return errors


# ---- persistence -------------------------------------------------------

def _qualifications_dir(state_dir: str) -> str:
    return os.path.join(state_dir, "qualifications")


def qualification_path(state_dir: str, name: str) -> str:
    if not _NAME_RE.match(name or ""):
        raise QualificationError(f"unsafe name {name!r}")
    return os.path.join(_qualifications_dir(state_dir), f"{name}.json")


def _serialize_record(record: QualificationRecord) -> dict:
    """Convert a record to a JSON-safe dict."""
    d = dataclasses.asdict(record)
    d["sbom"] = dataclasses.asdict(record.sbom)
    d["dependency_locks"] = [dataclasses.asdict(dl) for dl in record.dependency_locks]
    d["hardware_effects"] = [dataclasses.asdict(he) for he in record.hardware_effects]
    d["bounded_resources"] = [dataclasses.asdict(br) for br in record.bounded_resources]
    if record.test_fixture is not None:
        d["test_fixture"] = dataclasses.asdict(record.test_fixture)
    return d


def _deserialize_record(data: dict) -> QualificationRecord:
    """Reconstruct a record from a JSON dict."""
    data = dict(data)
    data["sbom"] = SBOM(**data.get("sbom", {}))
    data["dependency_locks"] = tuple(
        DependencyLock(**dl) for dl in data.get("dependency_locks", ()))
    data["hardware_effects"] = tuple(
        HardwareEffect(**he) for he in data.get("hardware_effects", ()))
    data["bounded_resources"] = tuple(
        BoundedResource(**br) for br in data.get("bounded_resources", ()))
    tf = data.get("test_fixture")
    data["test_fixture"] = TestFixture(**tf) if tf else None
    return QualificationRecord(**data)


def save_record(state_dir: str, record: QualificationRecord) -> str:
    """Write a qualification record to the store. Returns the path written."""
    errors = validate_record(record)
    if errors:
        raise QualificationError(errors)
    path = qualification_path(state_dir, record.name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(_serialize_record(record), fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return path


def load_record(state_dir: str, name: str) -> QualificationRecord | None:
    """Load a qualification record, or None if not found."""
    path = qualification_path(state_dir, name)
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    return _deserialize_record(data)


def list_records(state_dir: str) -> dict:
    """Return name -> QualificationRecord for all stored records."""
    qdir = _qualifications_dir(state_dir)
    if not os.path.isdir(qdir):
        return {}
    records = {}
    for entry in sorted(os.listdir(qdir)):
        if entry.endswith(".json"):
            name = entry[:-5]
            rec = load_record(state_dir, name)
            if rec is not None:
                records[name] = rec
    return records


def records_by_status(state_dir: str, status: str) -> dict:
    """Return only records matching the given status."""
    return {n: r for n, r in list_records(state_dir).items() if r.status == status}


# ---- rollback -----------------------------------------------------------

def prepare_rollback(record: QualificationRecord) -> QualificationRecord:
    """Mark the record's current pinned SHA as the rollback target before
    a version upgrade, so a failed requalification can revert."""
    if not record.pinned_sha:
        return record
    return dataclasses.replace(
        record,
        rollback_sha=record.pinned_sha,
        rollback_reason=f"pre-upgrade from version {record.version}",
        updated_at=time.time(),
    )


def execute_rollback(record: QualificationRecord) -> QualificationRecord:
    """Roll the record back to its rollback SHA. Resets to observed status
    (the rolled-back version needs re-verification)."""
    if not record.rollback_sha:
        raise QualificationError("no rollback SHA available")
    now = time.time()
    return dataclasses.replace(
        record,
        pinned_sha=record.rollback_sha,
        version=record.previous_version or record.version,
        status="observed",
        rollback_sha="",
        rollback_reason="",
        requalification_required=True,
        test_passed=None,
        blocked_reason="",
        disabled_by_test_failure=False,
        updated_at=now,
    )
