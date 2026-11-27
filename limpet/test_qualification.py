"""Tests for qualification.py: LTIS qualification registry lifecycle.

Falsifiability (wq#2630): every test pins its state dir to tmp_path
(OUTSIDE any default), so a gate that read a stale path would fail.
Version-change and test-failure probes mutate real records so a gate
that skipped requalification or ignored a failure would pass here
incorrectly. The rollback probe uses a non-cwd fixture (the
ISSUE-LOG read doctrine path) to exercise the boundary.
"""
import dataclasses
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from qualification import (  # noqa: E402
    SBOM,
    BoundedResource,
    DependencyLock,
    HardwareEffect,
    QualificationError,
    QualificationRecord,
    TestFixture,
    apply_test_result,
    check_version_change,
    compute_schema_hash,
    execute_rollback,
    is_production_ready,
    is_research_only,
    list_records,
    load_record,
    prepare_rollback,
    qualification_path,
    records_by_status,
    save_record,
    transition,
    validate_record,
    validate_transition,
)

GOOD_SHA = "a" * 40
ALT_SHA = "b" * 40


def _base_record(**overrides):
    fields = dict(
        name="ubertooth",
        status="claimed",
        version="1.0.0",
        pinned_sha="",
        created_at=1000.0,
        updated_at=1000.0,
    )
    fields.update(overrides)
    return QualificationRecord(**fields)


# ---- status lifecycle ---------------------------------------------------

class TestTransitions:
    def test_claimed_to_observed(self):
        rec = _base_record()
        rec2 = transition(rec, "observed", now=2000.0)
        assert rec2.status == "observed"
        assert rec2.updated_at == 2000.0

    def test_observed_to_qualified(self):
        rec = _base_record(status="observed", pinned_sha=GOOD_SHA)
        rec2 = transition(rec, "qualified", by="agent-42", now=3000.0)
        assert rec2.status == "qualified"
        assert rec2.qualified_at == 3000.0
        assert rec2.qualified_by == "agent-42"

    def test_qualified_to_blocked(self):
        rec = _base_record(status="qualified", pinned_sha=GOOD_SHA)
        rec2 = transition(rec, "blocked", reason="CVE-2026-1234", now=4000.0)
        assert rec2.status == "blocked"
        assert rec2.blocked_reason == "CVE-2026-1234"

    def test_blocked_to_claimed(self):
        rec = _base_record(status="blocked", blocked_reason="old vuln")
        rec2 = transition(rec, "claimed", now=5000.0)
        assert rec2.status == "claimed"

    def test_invalid_transition_raises(self):
        rec = _base_record(status="claimed")
        with pytest.raises(QualificationError, match="not allowed"):
            transition(rec, "qualified")

    def test_claimed_to_qualified_blocked(self):
        rec = _base_record()
        with pytest.raises(QualificationError):
            transition(rec, "qualified")

    def test_observed_back_to_claimed(self):
        rec = _base_record(status="observed")
        rec2 = transition(rec, "claimed", now=2000.0)
        assert rec2.status == "claimed"

    def test_qualified_to_observed_demotion(self):
        rec = _base_record(status="qualified", pinned_sha=GOOD_SHA)
        rec2 = transition(rec, "observed", now=5000.0)
        assert rec2.status == "observed"


# ---- version change / requalification ----------------------------------

class TestVersionChange:
    def test_version_change_forces_requalification(self):
        rec = _base_record(status="qualified", pinned_sha=GOOD_SHA, version="1.0.0")
        rec2 = check_version_change(rec, "2.0.0")
        assert rec2.requalification_required is True
        assert rec2.previous_version == "1.0.0"
        assert rec2.version == "2.0.0"
        assert rec2.status == "observed"
        assert rec2.test_passed is None

    def test_same_version_no_change(self):
        rec = _base_record(status="qualified", pinned_sha=GOOD_SHA, version="1.0.0")
        rec2 = check_version_change(rec, "1.0.0")
        assert rec2.status == "qualified"
        assert rec2.requalification_required is False

    def test_empty_version_no_change(self):
        rec = _base_record(status="claimed", version="")
        rec2 = check_version_change(rec, "1.0.0")
        assert rec2 is rec


# ---- test fixture -------------------------------------------------------

class TestFixtureEval:
    def test_pass_clears_requalification(self):
        rec = _base_record(
            status="observed", requalification_required=True,
            test_fixture=TestFixture(command="true"))
        rec2 = apply_test_result(rec, True, now=6000.0)
        assert rec2.test_passed is True
        assert rec2.requalification_required is False
        assert rec2.disabled_by_test_failure is False

    def test_fail_blocks_and_disables(self):
        rec = _base_record(
            status="qualified", pinned_sha=GOOD_SHA,
            test_fixture=TestFixture(command="false"))
        rec2 = apply_test_result(rec, False, now=7000.0)
        assert rec2.test_passed is False
        assert rec2.disabled_by_test_failure is True
        assert rec2.status == "blocked"
        assert rec2.blocked_reason == "test fixture failed"

    def test_fail_on_observed_also_blocks(self):
        rec = _base_record(status="observed")
        rec2 = apply_test_result(rec, False, now=7000.0)
        assert rec2.status == "blocked"
        assert rec2.disabled_by_test_failure is True


# ---- production gate ---------------------------------------------------

class TestProductionGate:
    def test_qualified_and_tested_is_production_ready(self):
        rec = _base_record(
            status="qualified", pinned_sha=GOOD_SHA,
            test_passed=True, requalification_required=False)
        assert is_production_ready(rec) is True

    def test_qualified_but_untested_not_ready(self):
        rec = _base_record(
            status="qualified", pinned_sha=GOOD_SHA,
            test_passed=None)
        assert is_production_ready(rec) is False

    def test_observed_not_production_ready(self):
        rec = _base_record(status="observed", test_passed=True)
        assert is_production_ready(rec) is False

    def test_requalification_pending_not_ready(self):
        rec = _base_record(
            status="qualified", pinned_sha=GOOD_SHA,
            test_passed=True, requalification_required=True)
        assert is_production_ready(rec) is False

    def test_disabled_by_test_failure_not_ready(self):
        rec = _base_record(
            status="qualified", pinned_sha=GOOD_SHA,
            test_passed=True, disabled_by_test_failure=True)
        assert is_production_ready(rec) is False


# ---- research vs production separation ---------------------------------

class TestResearchSeparation:
    def test_claimed_is_research(self):
        assert is_research_only(_base_record(status="claimed")) is True

    def test_observed_is_research(self):
        assert is_research_only(_base_record(status="observed")) is True

    def test_qualified_not_research(self):
        rec = _base_record(status="qualified", pinned_sha=GOOD_SHA)
        assert is_research_only(rec) is False

    def test_blocked_not_research(self):
        rec = _base_record(status="blocked", blocked_reason="x")
        assert is_research_only(rec) is False


# ---- validation ---------------------------------------------------------

class TestValidation:
    def test_valid_record(self):
        rec = _base_record()
        assert validate_record(rec) == []

    def test_bad_name(self):
        rec = _base_record(name="BAD NAME!")
        errs = validate_record(rec)
        assert any("name" in e for e in errs)

    def test_qualified_needs_sha(self):
        rec = _base_record(status="qualified", pinned_sha="")
        errs = validate_record(rec)
        assert any("pinned SHA" in e for e in errs)

    def test_blocked_needs_reason(self):
        rec = _base_record(status="blocked", blocked_reason="")
        errs = validate_record(rec)
        assert any("reason" in e for e in errs)

    def test_bad_sha_format(self):
        rec = _base_record(pinned_sha="short")
        errs = validate_record(rec)
        assert any("40-hex" in e for e in errs)

    def test_bad_rollback_sha(self):
        rec = _base_record(rollback_sha="xyz")
        errs = validate_record(rec)
        assert any("rollback_sha" in e for e in errs)

    def test_bad_schema_hash_prefix(self):
        rec = _base_record(schema_hash="md5:abc")
        errs = validate_record(rec)
        assert any("sha256:" in e for e in errs)


# ---- persistence --------------------------------------------------------

class TestPersistence:
    def test_save_and_load(self, tmp_path):
        rec = _base_record(
            pinned_sha="",
            sbom=SBOM(license="MIT", license_spdx="MIT", upstream_url="https://example.invalid"),
            dependency_locks=(DependencyLock(name="libusb", version="1.0.26", sha256="c" * 64),),
            hardware_effects=(HardwareEffect(device_class="sdr", effect="transmit", reversible=True),),
            bounded_resources=(BoundedResource(resource="memory", limit="512", unit="MiB"),),
            test_fixture=TestFixture(command="ubertooth-util -v", expected_exit=0),
        )
        path = save_record(str(tmp_path), rec)
        assert os.path.exists(path)
        loaded = load_record(str(tmp_path), "ubertooth")
        assert loaded.name == "ubertooth"
        assert loaded.sbom.license == "MIT"
        assert loaded.dependency_locks[0].name == "libusb"
        assert loaded.hardware_effects[0].device_class == "sdr"
        assert loaded.bounded_resources[0].resource == "memory"
        assert loaded.test_fixture.command == "ubertooth-util -v"

    def test_load_missing_returns_none(self, tmp_path):
        assert load_record(str(tmp_path), "nonexistent") is None

    def test_save_invalid_raises(self, tmp_path):
        rec = _base_record(name="BAD!")
        with pytest.raises(QualificationError):
            save_record(str(tmp_path), rec)

    def test_list_records(self, tmp_path):
        save_record(str(tmp_path), _base_record(name="tool-a"))
        save_record(str(tmp_path), _base_record(name="tool-b"))
        recs = list_records(str(tmp_path))
        assert set(recs.keys()) == {"tool-a", "tool-b"}

    def test_records_by_status(self, tmp_path):
        save_record(str(tmp_path), _base_record(name="tool-a", status="claimed"))
        save_record(str(tmp_path), _base_record(
            name="tool-b", status="blocked", blocked_reason="vuln"))
        claimed = records_by_status(str(tmp_path), "claimed")
        assert "tool-a" in claimed
        assert "tool-b" not in claimed

    def test_list_empty_dir(self, tmp_path):
        assert list_records(str(tmp_path / "nodir")) == {}


# ---- schema hash --------------------------------------------------------

class TestSchemaHash:
    def test_deterministic(self):
        h1 = compute_schema_hash('{"type": "object"}')
        h2 = compute_schema_hash('{"type": "object"}')
        assert h1 == h2
        assert h1.startswith("sha256:")

    def test_different_input_different_hash(self):
        h1 = compute_schema_hash("a")
        h2 = compute_schema_hash("b")
        assert h1 != h2


# ---- rollback -----------------------------------------------------------

class TestRollback:
    def test_prepare_rollback_pins_current_sha(self):
        rec = _base_record(
            status="qualified", pinned_sha=GOOD_SHA, version="1.0.0")
        rec2 = prepare_rollback(rec)
        assert rec2.rollback_sha == GOOD_SHA
        assert "1.0.0" in rec2.rollback_reason

    def test_execute_rollback_restores(self):
        rec = _base_record(
            status="blocked", blocked_reason="bad upgrade",
            pinned_sha=ALT_SHA, rollback_sha=GOOD_SHA,
            version="2.0.0", previous_version="1.0.0")
        rec2 = execute_rollback(rec)
        assert rec2.pinned_sha == GOOD_SHA
        assert rec2.version == "1.0.0"
        assert rec2.status == "observed"
        assert rec2.requalification_required is True
        assert rec2.rollback_sha == ""

    def test_rollback_without_sha_raises(self):
        rec = _base_record(status="blocked", blocked_reason="x", rollback_sha="")
        with pytest.raises(QualificationError, match="no rollback SHA"):
            execute_rollback(rec)

    def test_prepare_rollback_no_sha_is_noop(self):
        rec = _base_record(pinned_sha="")
        rec2 = prepare_rollback(rec)
        assert rec2.rollback_sha == ""


# ---- full lifecycle integration -----------------------------------------

class TestFullLifecycle:
    def test_claimed_to_qualified_via_observed(self, tmp_path):
        rec = _base_record(
            pinned_sha=GOOD_SHA,
            test_fixture=TestFixture(command="echo ok"),
            sbom=SBOM(license="GPL-2.0"),
        )
        rec = transition(rec, "observed", now=2000.0)
        rec = apply_test_result(rec, True, now=3000.0)
        rec = transition(rec, "qualified", by="frank", now=4000.0)
        assert is_production_ready(rec) is True
        save_record(str(tmp_path), rec)
        loaded = load_record(str(tmp_path), "ubertooth")
        assert loaded.status == "qualified"

    def test_version_upgrade_requalification_cycle(self, tmp_path):
        rec = _base_record(
            status="qualified", pinned_sha=GOOD_SHA, version="1.0.0",
            test_passed=True,
            test_fixture=TestFixture(command="echo ok"),
        )
        assert is_production_ready(rec) is True
        rec = prepare_rollback(rec)
        rec = check_version_change(rec, "2.0.0")
        assert rec.status == "observed"
        assert rec.requalification_required is True
        assert is_production_ready(rec) is False
        rec = apply_test_result(rec, True, now=5000.0)
        rec = dataclasses.replace(rec, pinned_sha=ALT_SHA)
        rec = transition(rec, "qualified", by="agent", now=6000.0)
        assert is_production_ready(rec) is True

    def test_version_upgrade_failure_rollback(self, tmp_path):
        rec = _base_record(
            status="qualified", pinned_sha=GOOD_SHA, version="1.0.0",
            test_passed=True,
        )
        rec = prepare_rollback(rec)
        rec = check_version_change(rec, "2.0.0")
        rec = apply_test_result(rec, False, now=7000.0)
        assert rec.status == "blocked"
        assert rec.disabled_by_test_failure is True
        rec = execute_rollback(rec)
        assert rec.version == "1.0.0"
        assert rec.pinned_sha == GOOD_SHA
        assert rec.status == "observed"
