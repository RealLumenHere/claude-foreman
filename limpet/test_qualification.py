"""Tests for qualification.py: LTIS qualification registry lifecycle.

Falsifiability (wq#2630 probe doctrine): every test pins its state_dir to
tmp_path (OUTSIDE any default), and status-transition probes include at least
one illegal transition to confirm the gate rejects it. The version-drift probe
uses a distinct SHA so a no-op comparison would pass incorrectly.
"""
import json
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from qualification import (  # noqa: E402
    QUALIFICATION_STATES,
    VALID_TRANSITIONS,
    QualificationEntry,
    QualificationRegistry,
    compute_sbom_entry,
    compute_schema_hash,
    _check_transition,
)

SAMPLE_MANIFEST = {
    "name": "flashrom",
    "path": "/usr/bin/flashrom",
    "capabilities": ["flash_read", "flash_write"],
    "health_check": "flashrom --version",
    "version": "1.3.0",
    "hardware_requirements": {"spi": True},
}


# ---- schema hash ----------------------------------------------------------
def test_schema_hash_deterministic():
    h1 = compute_schema_hash(SAMPLE_MANIFEST)
    h2 = compute_schema_hash(SAMPLE_MANIFEST)
    assert h1 == h2
    assert h1.startswith("sha256:")


def test_schema_hash_changes_on_structural_edit():
    modified = dict(SAMPLE_MANIFEST, capabilities=["flash_read"])
    assert compute_schema_hash(SAMPLE_MANIFEST) != compute_schema_hash(modified)


def test_schema_hash_ignores_version_and_description():
    a = compute_schema_hash(SAMPLE_MANIFEST)
    b = compute_schema_hash(dict(SAMPLE_MANIFEST, version="2.0", description="new"))
    assert a == b


# ---- SBOM -----------------------------------------------------------------
def test_sbom_entry_includes_dependencies():
    sbom = compute_sbom_entry("flashrom", "1.3.0", "GPL-2.0", {"libusb": ">=1.0"})
    assert sbom[0]["name"] == "flashrom"
    assert sbom[0]["license"] == "GPL-2.0"
    assert any(c["name"] == "libusb" for c in sbom)


def test_sbom_entry_empty_deps():
    sbom = compute_sbom_entry("tool", "1.0", "MIT", {})
    assert len(sbom) == 1


# ---- state transitions ----------------------------------------------------
def test_valid_transitions_cover_all_states():
    for state in QUALIFICATION_STATES:
        assert state in VALID_TRANSITIONS


def test_check_transition_rejects_illegal():
    with pytest.raises(ValueError, match="cannot transition"):
        _check_transition("qualified", "observed")
    with pytest.raises(ValueError, match="cannot transition"):
        _check_transition("blocked", "qualified")
    with pytest.raises(ValueError, match="cannot transition"):
        _check_transition("blocked", "observed")


def test_check_transition_accepts_legal():
    _check_transition("claimed", "observed")
    _check_transition("observed", "qualified")
    _check_transition("qualified", "blocked")
    _check_transition("blocked", "claimed")


# ---- entry serialization --------------------------------------------------
def test_entry_roundtrip():
    entry = QualificationEntry(
        name="flashrom", status="claimed", pinned_sha="abc123",
        schema_hash="sha256:def", sbom=[{"name": "flashrom"}],
        license_id="GPL-2.0", dependency_locks={"libusb": "1.0.26"},
        test_fixture="test_flashrom.py", test_passed=None,
        hardware_effects=["spi"], bounded_resources={"memory_mb": 128},
        rollback_sha=None, claimed_by="agent-7", claimed_at=1700000000.0,
    )
    d = entry.to_dict()
    restored = QualificationEntry.from_dict(d)
    assert restored == entry


def test_entry_from_dict_ignores_unknown_fields():
    d = {"name": "x", "status": "claimed", "pinned_sha": "a",
         "schema_hash": "h", "sbom": [], "license_id": "MIT",
         "dependency_locks": {}, "test_fixture": None, "test_passed": None,
         "hardware_effects": [], "bounded_resources": {},
         "rollback_sha": None, "claimed_by": "agent", "claimed_at": 0.0,
         "future_field": "ignored"}
    entry = QualificationEntry.from_dict(d)
    assert entry.name == "x"
    assert not hasattr(entry, "future_field")


# ---- registry lifecycle ---------------------------------------------------
def test_claim_creates_entry(tmp_path):
    reg = QualificationRegistry(str(tmp_path))
    entry = reg.claim("flashrom", "abc123", SAMPLE_MANIFEST, "agent-1",
                      license_id="GPL-2.0", dependencies={"libusb": ">=1.0"})
    assert entry.status == "claimed"
    assert entry.pinned_sha == "abc123"
    assert entry.license_id == "GPL-2.0"
    assert entry.dependency_locks == {"libusb": ">=1.0"}
    assert entry.schema_hash.startswith("sha256:")
    assert len(entry.sbom) == 2
    assert entry.hardware_effects == ["spi"]


def test_observe_from_claimed(tmp_path):
    reg = QualificationRegistry(str(tmp_path))
    reg.claim("tool", "sha1", {"name": "tool", "path": "/t", "capabilities": ["x"],
              "health_check": "true"}, "agent-1")
    entry = reg.observe("tool", test_fixture="test_tool.py",
                        hardware_effects=["gpio"],
                        bounded_resources={"memory_mb": 64})
    assert entry.status == "observed"
    assert entry.test_fixture == "test_tool.py"
    assert entry.hardware_effects == ["gpio"]
    assert entry.bounded_resources == {"memory_mb": 64}


def test_qualify_with_passing_test(tmp_path):
    reg = QualificationRegistry(str(tmp_path))
    reg.claim("tool", "sha1", {"name": "tool", "path": "/t",
              "capabilities": ["x"], "health_check": "true"}, "agent-1")
    reg.observe("tool")
    entry = reg.qualify("tool", test_passed=True)
    assert entry.status == "qualified"
    assert entry.test_passed is True
    assert reg.is_production_ready("tool")


def test_qualify_with_failing_test_blocks(tmp_path):
    reg = QualificationRegistry(str(tmp_path))
    reg.claim("tool", "sha1", {"name": "tool", "path": "/t",
              "capabilities": ["x"], "health_check": "true"}, "agent-1")
    reg.observe("tool")
    entry = reg.qualify("tool", test_passed=False)
    assert entry.status == "blocked"
    assert entry.test_passed is False
    assert "fail-safe" in entry.blocked_reason
    assert not reg.is_production_ready("tool")


def test_explicit_block(tmp_path):
    reg = QualificationRegistry(str(tmp_path))
    reg.claim("tool", "sha1", {"name": "tool", "path": "/t",
              "capabilities": ["x"], "health_check": "true"}, "agent-1")
    entry = reg.block("tool", "security vulnerability CVE-2024-XXXX")
    assert entry.status == "blocked"
    assert "CVE" in entry.blocked_reason


def test_blocked_can_reclaim(tmp_path):
    reg = QualificationRegistry(str(tmp_path))
    reg.claim("tool", "sha1", {"name": "tool", "path": "/t",
              "capabilities": ["x"], "health_check": "true"}, "agent-1")
    reg.block("tool", "bad")
    entry = reg.claim("tool", "sha2", {"name": "tool", "path": "/t",
                      "capabilities": ["x"], "health_check": "true"}, "agent-2")
    assert entry.status == "claimed"
    assert entry.pinned_sha == "sha2"
    assert entry.rollback_sha == "sha1"


def test_observe_rejects_illegal_transition(tmp_path):
    reg = QualificationRegistry(str(tmp_path))
    reg.claim("tool", "sha1", {"name": "tool", "path": "/t",
              "capabilities": ["x"], "health_check": "true"}, "agent-1")
    reg.observe("tool")
    reg.qualify("tool", test_passed=True)
    with pytest.raises(ValueError, match="cannot transition"):
        reg.observe("tool")


def test_qualify_rejects_from_claimed(tmp_path):
    reg = QualificationRegistry(str(tmp_path))
    reg.claim("tool", "sha1", {"name": "tool", "path": "/t",
              "capabilities": ["x"], "health_check": "true"}, "agent-1")
    with pytest.raises(ValueError, match="cannot transition"):
        reg.qualify("tool", test_passed=True)


# ---- version drift and requalification -----------------------------------
def test_version_drift_triggers_requalification(tmp_path):
    reg = QualificationRegistry(str(tmp_path))
    reg.claim("tool", "sha1", {"name": "tool", "path": "/t",
              "capabilities": ["x"], "health_check": "true"}, "agent-1")
    reg.observe("tool")
    reg.qualify("tool", test_passed=True)
    assert reg.is_production_ready("tool")

    drifted = reg.check_version_drift("tool", "sha2")
    assert drifted is True
    entry = reg.get("tool")
    assert entry.status == "claimed"
    assert entry.pinned_sha == "sha2"
    assert entry.rollback_sha == "sha1"
    assert entry.requalification_count == 1
    assert not reg.is_production_ready("tool")


def test_no_drift_when_sha_matches(tmp_path):
    reg = QualificationRegistry(str(tmp_path))
    reg.claim("tool", "sha1", {"name": "tool", "path": "/t",
              "capabilities": ["x"], "health_check": "true"}, "agent-1")
    reg.observe("tool")
    reg.qualify("tool", test_passed=True)
    assert reg.check_version_drift("tool", "sha1") is False
    assert reg.is_production_ready("tool")


def test_drift_on_nonqualified_is_noop(tmp_path):
    reg = QualificationRegistry(str(tmp_path))
    reg.claim("tool", "sha1", {"name": "tool", "path": "/t",
              "capabilities": ["x"], "health_check": "true"}, "agent-1")
    assert reg.check_version_drift("tool", "sha2") is False


# ---- rollback -------------------------------------------------------------
def test_rollback_to_previous_sha(tmp_path):
    reg = QualificationRegistry(str(tmp_path))
    reg.claim("tool", "sha1", {"name": "tool", "path": "/t",
              "capabilities": ["x"], "health_check": "true"}, "agent-1")
    reg.observe("tool")
    reg.qualify("tool", test_passed=True)
    reg.check_version_drift("tool", "sha2")
    entry = reg.rollback("tool")
    assert entry is not None
    assert entry.pinned_sha == "sha1"
    assert entry.rollback_sha == "sha2"
    assert entry.status == "claimed"


def test_rollback_no_previous_returns_none(tmp_path):
    reg = QualificationRegistry(str(tmp_path))
    reg.claim("tool", "sha1", {"name": "tool", "path": "/t",
              "capabilities": ["x"], "health_check": "true"}, "agent-1")
    assert reg.rollback("tool") is None


# ---- persistence ----------------------------------------------------------
def test_registry_persists_across_instances(tmp_path):
    reg1 = QualificationRegistry(str(tmp_path))
    reg1.claim("tool", "sha1", {"name": "tool", "path": "/t",
               "capabilities": ["x"], "health_check": "true"}, "agent-1")
    reg2 = QualificationRegistry(str(tmp_path))
    entry = reg2.get("tool")
    assert entry is not None
    assert entry.status == "claimed"


def test_list_by_status(tmp_path):
    reg = QualificationRegistry(str(tmp_path))
    m = {"name": "a", "path": "/a", "capabilities": ["x"], "health_check": "true"}
    reg.claim("a", "s1", m, "agent-1")
    reg.claim("b", "s2", dict(m, name="b"), "agent-1")
    reg.observe("b")
    claimed = reg.list_by_status("claimed")
    observed = reg.list_by_status("observed")
    assert len(claimed) == 1
    assert claimed[0].name == "a"
    assert len(observed) == 1
    assert observed[0].name == "b"


# ---- production readiness -------------------------------------------------
def test_not_production_ready_when_blocked(tmp_path):
    reg = QualificationRegistry(str(tmp_path))
    reg.claim("tool", "sha1", {"name": "tool", "path": "/t",
              "capabilities": ["x"], "health_check": "true"}, "agent-1")
    reg.block("tool", "reason")
    assert not reg.is_production_ready("tool")


def test_not_production_ready_when_nonexistent(tmp_path):
    reg = QualificationRegistry(str(tmp_path))
    assert not reg.is_production_ready("ghost")
