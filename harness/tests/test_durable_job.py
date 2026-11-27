"""wq#5362 — durable job persistence: state machine, lease, checkpoints, predicates."""
import json
import os
import sys
import time

import pytest

HARNESS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HARNESS_DIR)
import durable_job  # noqa: E402


@pytest.fixture(autouse=True)
def scratch_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(durable_job, "RUNS_ROOT", str(tmp_path))
    return tmp_path


# ---------------------------------------------------------------------------
# Job lifecycle
# ---------------------------------------------------------------------------


def test_create_and_load():
    job = durable_job.create_job("9999")
    assert job["state"] == durable_job.PENDING
    assert job["attempt_count"] == 0
    assert job["ticket_id"] == "9999"
    loaded = durable_job.load_job("9999")
    assert loaded["job_id"] == job["job_id"]


def test_create_idempotent_on_active_job():
    job1 = durable_job.create_job("9999")
    job2 = durable_job.create_job("9999")
    assert job1["job_id"] == job2["job_id"]


def test_create_replaces_terminal_job():
    durable_job.create_job("9999")
    durable_job.transition("9999", durable_job.CLAIMED)
    durable_job.transition("9999", durable_job.RUNNING)
    durable_job.transition("9999", durable_job.CANCELLED)
    job2 = durable_job.create_job("9999")
    assert job2["state"] == durable_job.PENDING


def test_load_missing_returns_none():
    assert durable_job.load_job("nonexistent") is None


# ---------------------------------------------------------------------------
# State machine
# ---------------------------------------------------------------------------


def test_valid_transitions():
    durable_job.create_job("100")
    durable_job.transition("100", durable_job.CLAIMED)
    durable_job.transition("100", durable_job.RUNNING)
    durable_job.transition("100", durable_job.PAUSED)
    durable_job.transition("100", durable_job.RUNNING)
    job = durable_job.transition("100", durable_job.DONE)
    assert job["state"] == durable_job.DONE
    assert len(job["history"]) == 5


def test_illegal_transition_raises():
    durable_job.create_job("101")
    with pytest.raises(ValueError, match="illegal transition"):
        durable_job.transition("101", durable_job.DONE)


def test_terminal_states_have_no_exits():
    durable_job.create_job("102")
    durable_job.transition("102", durable_job.CLAIMED)
    durable_job.transition("102", durable_job.RUNNING)
    durable_job.transition("102", durable_job.DONE)
    with pytest.raises(ValueError, match="illegal transition"):
        durable_job.transition("102", durable_job.RUNNING)


def test_failed_can_retry():
    durable_job.create_job("103")
    durable_job.transition("103", durable_job.CLAIMED)
    durable_job.transition("103", durable_job.RUNNING)
    durable_job.transition("103", durable_job.FAILED)
    job = durable_job.transition("103", durable_job.PENDING, reason="retry after fix")
    assert job["state"] == durable_job.PENDING


# ---------------------------------------------------------------------------
# Lease
# ---------------------------------------------------------------------------


def test_acquire_and_release_lease():
    durable_job.create_job("200")
    job = durable_job.acquire_lease("200", "worker-a", ttl_s=60)
    assert job["lease"]["holder"] == "worker-a"
    assert durable_job.lease_alive("200")
    durable_job.release_lease("200")
    assert not durable_job.lease_alive("200")


def test_lease_contention_raises():
    durable_job.create_job("201")
    durable_job.acquire_lease("201", "worker-a", ttl_s=3600)
    with pytest.raises(ValueError, match="lease held by worker-a"):
        durable_job.acquire_lease("201", "worker-b")


def test_expired_lease_reclaimable(monkeypatch):
    durable_job.create_job("202")
    durable_job.acquire_lease("202", "worker-a", ttl_s=1)
    frozen = time.time() + 2
    monkeypatch.setattr(durable_job, "_now", lambda: frozen)
    assert not durable_job.lease_alive("202")
    job = durable_job.acquire_lease("202", "worker-b", ttl_s=60)
    assert job["lease"]["holder"] == "worker-b"


def test_same_holder_renews():
    durable_job.create_job("203")
    durable_job.acquire_lease("203", "worker-a", ttl_s=60)
    job = durable_job.acquire_lease("203", "worker-a", ttl_s=120)
    assert job["lease"]["ttl_s"] == 120


def test_terminal_state_releases_lease():
    durable_job.create_job("204")
    durable_job.transition("204", durable_job.CLAIMED)
    durable_job.acquire_lease("204", "worker-x")
    durable_job.transition("204", durable_job.RUNNING)
    durable_job.transition("204", durable_job.DONE)
    job = durable_job.load_job("204")
    assert job["lease"] is None


# ---------------------------------------------------------------------------
# Attempt count
# ---------------------------------------------------------------------------


def test_increment_attempt():
    durable_job.create_job("300")
    assert durable_job.increment_attempt("300") == 1
    assert durable_job.increment_attempt("300") == 2
    job = durable_job.load_job("300")
    assert job["attempt_count"] == 2


def test_max_attempts_fails_job(monkeypatch):
    monkeypatch.setattr(durable_job, "MAX_ATTEMPTS", 2)
    durable_job.create_job("301")
    durable_job.increment_attempt("301")
    durable_job.increment_attempt("301")
    durable_job.increment_attempt("301")
    job = durable_job.load_job("301")
    assert job["state"] == durable_job.FAILED
    assert job["attempt_count"] == 3


# ---------------------------------------------------------------------------
# Evidence refs
# ---------------------------------------------------------------------------


def test_add_evidence_ref():
    durable_job.create_job("400")
    ref = durable_job.add_evidence_ref("400", "acceptance", "evidence.json",
                                        description="worker claim")
    assert ref["type"] == "acceptance"
    job = durable_job.load_job("400")
    assert len(job["evidence_refs"]) == 1


# ---------------------------------------------------------------------------
# Checkpoints + side-effect journal
# ---------------------------------------------------------------------------


def test_save_and_load_checkpoint():
    durable_job.create_job("500")
    cp = durable_job.save_checkpoint("500", "flash-dump", {"offset": 0, "size": 4096})
    assert cp["seq"] == 1
    data = durable_job.load_checkpoint("500", "flash-dump")
    assert data == {"offset": 0, "size": 4096}


def test_duplicate_checkpoint_raises():
    durable_job.create_job("501")
    durable_job.save_checkpoint("501", "flash-dump", {"offset": 0})
    with pytest.raises(ValueError, match="replayed side effect"):
        durable_job.save_checkpoint("501", "flash-dump", {"offset": 0})


def test_side_effect_journal():
    durable_job.create_job("502")
    durable_job.save_checkpoint("502", "write-eeprom", {"addr": 0x100}, side_effect=True)
    assert durable_job.step_already_ran("502", "write-eeprom")
    assert not durable_job.step_already_ran("502", "read-eeprom")


def test_load_missing_checkpoint():
    durable_job.create_job("503")
    assert durable_job.load_checkpoint("503", "nonexistent") is None


# ---------------------------------------------------------------------------
# Completion predicates
# ---------------------------------------------------------------------------


def test_file_exists_predicate(scratch_runs):
    durable_job.create_job("600", predicates=[
        {"type": "file_exists", "path": "evidence.json"},
    ])
    met, results = durable_job.evaluate_predicates("600")
    assert not met
    rd = os.path.join(scratch_runs, "wq600")
    with open(os.path.join(rd, "evidence.json"), "w") as f:
        json.dump({"ok": True}, f)
    met, results = durable_job.evaluate_predicates("600")
    assert met
    assert results[0]["met"]


def test_all_evidence_predicate():
    durable_job.create_job("601", predicates=[
        {"type": "all_evidence"},
    ])
    met, _ = durable_job.evaluate_predicates("601")
    assert not met
    durable_job.add_evidence_ref("601", "test", "result.json")
    met, _ = durable_job.evaluate_predicates("601")
    assert met


def test_custom_predicate():
    durable_job.create_job("602", predicates=[
        {"type": "custom", "key": "frank-approval"},
    ])
    met, _ = durable_job.evaluate_predicates("602")
    assert not met
    durable_job.mark_predicate_satisfied("602", "frank-approval")
    met, _ = durable_job.evaluate_predicates("602")
    assert met


def test_set_predicates_replaces():
    durable_job.create_job("603", predicates=[{"type": "all_evidence"}])
    durable_job.set_predicates("603", [{"type": "custom", "key": "x"}])
    job = durable_job.load_job("603")
    assert len(job["predicates"]) == 1
    assert job["predicates"][0]["key"] == "x"


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------


def test_job_summary():
    durable_job.create_job("700")
    s = durable_job.job_summary("700")
    assert "pending" in s
    assert "attempts=0" in s


def test_summary_missing_job():
    s = durable_job.job_summary("nonexistent")
    assert "no job record" in s
