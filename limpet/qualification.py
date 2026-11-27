"""wq#5363 — LTIS qualification registry: lifecycle gates for tool promotion.

The qualification registry sits between tool discovery (registry_index.py) and
production use (registry_core.py). An agent may research and test any tool in
the catalog, but production promotion requires passing through the qualification
lifecycle:

  claimed -> observed -> qualified
                |            |
                v            v
             blocked       blocked

States:
  claimed    — an agent has claimed this tool for evaluation; not yet tested.
  observed   — the tool ran in a sandbox and produced observable results.
  qualified  — passed all criteria; approved for production use.
  blocked    — failed qualification, version drift, or explicitly blocked.

A tool that fails its test fixture during qualification is set to blocked and
disabled by default (fail-safe). A version change (pinned SHA mismatch)
triggers automatic requalification: the entry reverts to claimed until re-tested.

Agent research is unrestricted — agents may search, inspect, and sandbox-test
any tool. Production promotion (observed -> qualified) is a separate gate that
requires passing the test fixture and meeting all qualification criteria.

Stdlib-only (house rule).
"""
from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import os
import tempfile
import time
from typing import Optional

QUALIFICATION_STATES = ("claimed", "observed", "qualified", "blocked")

VALID_TRANSITIONS = {
    "claimed": ("observed", "blocked"),
    "observed": ("qualified", "blocked", "claimed"),
    "qualified": ("blocked", "claimed"),
    "blocked": ("claimed",),
}


@dataclasses.dataclass
class QualificationEntry:
    """A single tool's qualification record."""
    name: str
    status: str
    pinned_sha: str
    schema_hash: str
    sbom: list
    license_id: str
    dependency_locks: dict
    test_fixture: Optional[str]
    test_passed: Optional[bool]
    hardware_effects: list
    bounded_resources: dict
    rollback_sha: Optional[str]
    claimed_by: str
    claimed_at: float
    observed_at: Optional[float] = None
    qualified_at: Optional[float] = None
    blocked_at: Optional[float] = None
    blocked_reason: str = ""
    requalification_count: int = 0

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> QualificationEntry:
        known = {f.name for f in dataclasses.fields(cls)}
        filtered = {k: v for k, v in data.items() if k in known}
        return cls(**filtered)


def compute_schema_hash(manifest: dict) -> str:
    """Hash the tool's schema-relevant fields to detect structural changes."""
    keys = sorted(k for k in manifest if k not in ("version", "description"))
    canonical = json.dumps(
        {k: manifest[k] for k in keys}, sort_keys=True, separators=(",", ":")
    ).encode()
    return "sha256:" + hashlib.sha256(canonical).hexdigest()


def compute_sbom_entry(name: str, version: str, license_id: str,
                       dependencies: dict) -> list:
    """Minimal SBOM (software bill of materials) for a tool entry."""
    components = [{"name": name, "version": version or "unknown",
                   "license": license_id}]
    for dep_name, constraint in sorted(dependencies.items()):
        components.append({"name": dep_name, "version_constraint": constraint,
                           "license": ""})
    return components


class QualificationRegistry:
    """Manages the qualification lifecycle for LIMPET tools.

    The registry file is a JSON dict keyed by tool name, stored at
    ``<state_dir>/qualification.json``.
    """

    def __init__(self, state_dir: str):
        self._state_dir = state_dir
        self._path = os.path.join(state_dir, "qualification.json")

    def _load(self) -> dict:
        if not os.path.exists(self._path):
            return {}
        with open(self._path, encoding="utf-8") as fh:
            raw = json.load(fh)
        return {k: QualificationEntry.from_dict(v) for k, v in raw.items()}

    def _save(self, entries: dict) -> None:
        os.makedirs(self._state_dir, exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            dir=self._state_dir, prefix=".qual.", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                serialized = {k: v.to_dict() for k, v in entries.items()}
                json.dump(serialized, fh, indent=2, sort_keys=True)
                fh.write("\n")
            os.replace(tmp, self._path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    def get(self, name: str) -> Optional[QualificationEntry]:
        entries = self._load()
        return entries.get(name)

    def list_all(self) -> dict:
        return self._load()

    def list_by_status(self, status: str) -> list:
        return [e for e in self._load().values() if e.status == status]

    def claim(self, name: str, pinned_sha: str, manifest: dict,
              claimed_by: str, license_id: str = "",
              dependencies: dict | None = None) -> QualificationEntry:
        """Claim a tool for qualification evaluation."""
        entries = self._load()
        if name in entries and entries[name].status != "blocked":
            existing = entries[name]
            if existing.status == "qualified" and existing.pinned_sha == pinned_sha:
                return existing

        deps = dependencies or {}
        entry = QualificationEntry(
            name=name,
            status="claimed",
            pinned_sha=pinned_sha,
            schema_hash=compute_schema_hash(manifest),
            sbom=compute_sbom_entry(name, manifest.get("version", ""), license_id, deps),
            license_id=license_id,
            dependency_locks=dict(deps),
            test_fixture=None,
            test_passed=None,
            hardware_effects=list(manifest.get("hardware_requirements", {}).keys()),
            bounded_resources={},
            rollback_sha=entries[name].pinned_sha if name in entries else None,
            claimed_by=claimed_by,
            claimed_at=time.time(),
        )
        entries[name] = entry
        self._save(entries)
        return entry

    def observe(self, name: str, test_fixture: str | None = None,
                hardware_effects: list | None = None,
                bounded_resources: dict | None = None) -> QualificationEntry:
        """Record that a tool has been observed running in a sandbox."""
        entries = self._load()
        entry = entries.get(name)
        if entry is None:
            raise ValueError(f"no qualification entry for {name!r}")
        _check_transition(entry.status, "observed")
        entry = dataclasses.replace(
            entry,
            status="observed",
            observed_at=time.time(),
            test_fixture=test_fixture if test_fixture is not None else entry.test_fixture,
            hardware_effects=hardware_effects if hardware_effects is not None else entry.hardware_effects,
            bounded_resources=bounded_resources if bounded_resources is not None else entry.bounded_resources,
        )
        entries[name] = entry
        self._save(entries)
        return entry

    def qualify(self, name: str, test_passed: bool) -> QualificationEntry:
        """Attempt to promote to qualified. Blocked if test fails (fail-safe)."""
        entries = self._load()
        entry = entries.get(name)
        if entry is None:
            raise ValueError(f"no qualification entry for {name!r}")
        if not test_passed:
            entry = dataclasses.replace(
                entry,
                status="blocked",
                test_passed=False,
                blocked_at=time.time(),
                blocked_reason="test fixture failed — disabled by default (fail-safe)",
            )
            entries[name] = entry
            self._save(entries)
            return entry
        _check_transition(entry.status, "qualified")
        entry = dataclasses.replace(
            entry,
            status="qualified",
            test_passed=True,
            qualified_at=time.time(),
        )
        entries[name] = entry
        self._save(entries)
        return entry

    def block(self, name: str, reason: str) -> QualificationEntry:
        """Explicitly block a tool."""
        entries = self._load()
        entry = entries.get(name)
        if entry is None:
            raise ValueError(f"no qualification entry for {name!r}")
        _check_transition(entry.status, "blocked")
        entry = dataclasses.replace(
            entry,
            status="blocked",
            blocked_at=time.time(),
            blocked_reason=reason,
        )
        entries[name] = entry
        self._save(entries)
        return entry

    def check_version_drift(self, name: str, current_sha: str) -> bool:
        """True if the tool's current SHA differs from the pinned qualified SHA.

        When drift is detected the entry reverts to claimed, triggering
        requalification. Returns False if no entry or not qualified.
        """
        entries = self._load()
        entry = entries.get(name)
        if entry is None or entry.status != "qualified":
            return False
        if entry.pinned_sha == current_sha:
            return False
        entry = dataclasses.replace(
            entry,
            status="claimed",
            pinned_sha=current_sha,
            rollback_sha=entry.pinned_sha,
            test_passed=None,
            claimed_at=time.time(),
            requalification_count=entry.requalification_count + 1,
        )
        entries[name] = entry
        self._save(entries)
        return True

    def rollback(self, name: str) -> Optional[QualificationEntry]:
        """Roll back to the previous pinned SHA and mark as claimed for re-test."""
        entries = self._load()
        entry = entries.get(name)
        if entry is None:
            raise ValueError(f"no qualification entry for {name!r}")
        if not entry.rollback_sha:
            return None
        entry = dataclasses.replace(
            entry,
            status="claimed",
            pinned_sha=entry.rollback_sha,
            rollback_sha=entry.pinned_sha,
            test_passed=None,
            claimed_at=time.time(),
        )
        entries[name] = entry
        self._save(entries)
        return entry

    def is_production_ready(self, name: str) -> bool:
        """True only if the tool is qualified and its test passed."""
        entry = self.get(name)
        return (entry is not None
                and entry.status == "qualified"
                and entry.test_passed is True)


def _check_transition(current: str, target: str) -> None:
    """Validate a state transition; raise ValueError on illegal moves."""
    if current not in QUALIFICATION_STATES:
        raise ValueError(f"unknown current status {current!r}")
    if target not in VALID_TRANSITIONS.get(current, ()):
        raise ValueError(
            f"cannot transition from {current!r} to {target!r}; "
            f"allowed: {VALID_TRANSITIONS[current]}")
