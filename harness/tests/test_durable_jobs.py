"""Tests for harness/durable_jobs.py — wq#5362."""
import os
import sys
import tempfile
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from durable_jobs import (
    DurableJobStore,
    JobState,
    EventKind,
    EvidenceRef,
    CompletionPredicate,
    JobRecord,
)


@pytest.fixture
def store(tmp_path):
    db = str(tmp_path / "test_durable.db")
    s = DurableJobStore(db)
    yield s
    s.close()


# -- create / read --------------------------------------------------------

class TestCreateAndRead:
    def test_create_minimal(self, store):
        job = store.create_job()
        assert job.state == JobState.PENDING
        assert job.attempt_count == 0
        assert job.lease_holder is None
        assert job.evidence == []
        assert job.predicates == []
        assert job.checkpoint_data is None

    def test_create_with_id(self, store):
        job = store.create_job(job_id="test-123")
        assert job.job_id == "test-123"
        fetched = store.get_job("test-123")
        assert fetched is not None
        assert fetched.job_id == "test-123"

    def test_create_with_predicates(self, store):
        preds = [
            CompletionPredicate(type="evidence_count", params={"min": 2}),
            CompletionPredicate(type="evidence_exists", params={"kind": "file"}),
        ]
        job = store.create_job(predicates=preds)
        assert len(job.predicates) == 2
        assert job.predicates[0].type == "evidence_count"
        assert job.predicates[1].params == {"kind": "file"}

    def test_create_with_meta(self, store):
        job = store.create_job(meta={"ticket": "wq#5362", "repo": "foreman"})
        assert job.meta["ticket"] == "wq#5362"

    def test_get_nonexistent(self, store):
        assert store.get_job("nope") is None

    def test_list_empty(self, store):
        assert store.list_jobs() == []

    def test_list_by_state(self, store):
        store.create_job(job_id="a")
        store.create_job(job_id="b")
        store.set_state("a", JobState.FAILED)
        assert len(store.list_jobs(state=JobState.PENDING)) == 1
        assert store.list_jobs(state=JobState.PENDING)[0].job_id == "b"
        assert len(store.list_jobs(state=JobState.FAILED)) == 1

    def test_journal_has_created_event(self, store):
        job = store.create_job(job_id="j1")
        journal = store.get_journal("j1")
        assert len(journal) == 1
        assert journal[0]["event_kind"] == EventKind.CREATED.value


# -- lease ----------------------------------------------------------------

class TestLease:
    def test_acquire_and_release(self, store):
        store.create_job(job_id="j1")
        ok, fence = store.acquire_lease("j1", "worker-a", ttl_s=60)
        assert ok is True
        assert fence == 1

        job = store.get_job("j1")
        assert job.state == JobState.RUNNING
        assert job.lease_holder == "worker-a"
        assert job.lease_fence == 1

        released = store.release_lease("j1", "worker-a", fence=1)
        assert released is True
        job = store.get_job("j1")
        assert job.lease_holder is None

    def test_cannot_double_acquire(self, store):
        store.create_job(job_id="j1")
        ok1, f1 = store.acquire_lease("j1", "worker-a", ttl_s=60)
        assert ok1 is True

        ok2, f2 = store.acquire_lease("j1", "worker-b", ttl_s=60)
        assert ok2 is False

    def test_expired_lease_reclaimable(self, store):
        store.create_job(job_id="j1")
        ok, f = store.acquire_lease("j1", "worker-a", ttl_s=0.01)
        assert ok is True

        time.sleep(0.02)

        ok2, f2 = store.acquire_lease("j1", "worker-b", ttl_s=60)
        assert ok2 is True
        assert f2 == f + 1

    def test_fence_prevents_stale_release(self, store):
        store.create_job(job_id="j1")
        store.acquire_lease("j1", "worker-a", ttl_s=0.01)
        time.sleep(0.02)
        store.acquire_lease("j1", "worker-b", ttl_s=60)

        stale_release = store.release_lease("j1", "worker-a", fence=1)
        assert stale_release is False

    def test_renew(self, store):
        store.create_job(job_id="j1")
        ok, f = store.acquire_lease("j1", "w", ttl_s=1)
        assert ok
        renewed = store.renew_lease("j1", "w", f, ttl_s=300)
        assert renewed is True

    def test_renew_wrong_holder(self, store):
        store.create_job(job_id="j1")
        store.acquire_lease("j1", "w", ttl_s=60)
        assert store.renew_lease("j1", "other", 1, ttl_s=300) is False

    def test_acquire_nonexistent_job(self, store):
        ok, f = store.acquire_lease("nope", "w", ttl_s=60)
        assert ok is False

    def test_reclaim_expired(self, store):
        store.create_job(job_id="j1")
        store.create_job(job_id="j2")
        store.acquire_lease("j1", "w", ttl_s=0.01)
        store.acquire_lease("j2", "w", ttl_s=600)
        time.sleep(0.02)

        reclaimed = store.reclaim_expired()
        assert reclaimed == ["j1"]
        job = store.get_job("j1")
        assert job.state == JobState.PENDING
        assert job.lease_holder is None


# -- attempts -------------------------------------------------------------

class TestAttempts:
    def test_start_and_end_attempt(self, store):
        store.create_job(job_id="j1")
        ok, f = store.acquire_lease("j1", "w", ttl_s=60)
        num = store.start_attempt("j1", "w", f, meta={"model": "sonnet"})
        assert num == 1
        assert store.get_job("j1").attempt_count == 1

        ended = store.end_attempt("j1", "w", f, success=True,
                                  outcome={"classification": "SUCCESS"})
        assert ended is True

    def test_multiple_attempts(self, store):
        store.create_job(job_id="j1")
        ok, f = store.acquire_lease("j1", "w", ttl_s=60)
        store.start_attempt("j1", "w", f)
        store.end_attempt("j1", "w", f, success=False)
        store.start_attempt("j1", "w", f)
        assert store.get_job("j1").attempt_count == 2

    def test_attempt_wrong_holder(self, store):
        store.create_job(job_id="j1")
        store.acquire_lease("j1", "w", ttl_s=60)
        result = store.start_attempt("j1", "other", 1)
        assert result is None


# -- evidence -------------------------------------------------------------

class TestEvidence:
    def test_add_evidence(self, store):
        store.create_job(job_id="j1")
        ev = EvidenceRef(kind="file", ref="harness/durable_jobs.py:42",
                         meta={"desc": "implementation"})
        ok = store.add_evidence("j1", ev)
        assert ok is True
        job = store.get_job("j1")
        assert len(job.evidence) == 1
        assert job.evidence[0].kind == "file"
        assert job.evidence[0].ref == "harness/durable_jobs.py:42"

    def test_multiple_evidence(self, store):
        store.create_job(job_id="j1")
        store.add_evidence("j1", EvidenceRef("file", "a.py:1"))
        store.add_evidence("j1", EvidenceRef("test", "passed"))
        store.add_evidence("j1", EvidenceRef("file", "b.py:10"))
        job = store.get_job("j1")
        assert len(job.evidence) == 3

    def test_evidence_nonexistent_job(self, store):
        assert store.add_evidence("nope", EvidenceRef("x", "y")) is False


# -- completion predicates ------------------------------------------------

class TestPredicates:
    def test_evidence_count_predicate(self, store):
        store.create_job(
            job_id="j1",
            predicates=[CompletionPredicate("evidence_count", {"min": 2})]
        )
        store.add_evidence("j1", EvidenceRef("file", "a.py:1"))
        result = store.evaluate_predicates("j1")
        assert result["complete"] is False

        store.add_evidence("j1", EvidenceRef("file", "b.py:2"))
        result = store.evaluate_predicates("j1")
        assert result["complete"] is True

    def test_evidence_exists_predicate(self, store):
        store.create_job(
            job_id="j1",
            predicates=[CompletionPredicate("evidence_exists",
                                            {"kind": "test", "ref": "passed"})]
        )
        result = store.evaluate_predicates("j1")
        assert result["complete"] is False

        store.add_evidence("j1", EvidenceRef("test", "passed"))
        result = store.evaluate_predicates("j1")
        assert result["complete"] is True

    def test_all_steps_done_predicate(self, store):
        store.create_job(
            job_id="j1",
            predicates=[CompletionPredicate("all_steps_done",
                                            {"steps": ["extract", "analyze"]})]
        )
        store.add_evidence("j1", EvidenceRef("step_done", "extract"))
        result = store.evaluate_predicates("j1")
        assert result["complete"] is False
        assert "analyze" in result["results"][0]["detail"]

        store.add_evidence("j1", EvidenceRef("step_done", "analyze"))
        result = store.evaluate_predicates("j1")
        assert result["complete"] is True

    def test_filtered_evidence_count(self, store):
        store.create_job(
            job_id="j1",
            predicates=[CompletionPredicate("evidence_count",
                                            {"min": 2, "kind": "file"})]
        )
        store.add_evidence("j1", EvidenceRef("test", "passed"))
        store.add_evidence("j1", EvidenceRef("file", "a.py:1"))
        result = store.evaluate_predicates("j1")
        assert result["complete"] is False

        store.add_evidence("j1", EvidenceRef("file", "b.py:2"))
        result = store.evaluate_predicates("j1")
        assert result["complete"] is True

    def test_no_predicates_means_incomplete(self, store):
        store.create_job(job_id="j1")
        result = store.evaluate_predicates("j1")
        assert result["complete"] is False

    def test_set_predicates_after_creation(self, store):
        store.create_job(job_id="j1")
        store.set_predicates("j1", [
            CompletionPredicate("evidence_count", {"min": 1}),
        ])
        job = store.get_job("j1")
        assert len(job.predicates) == 1
        assert job.predicates[0].type == "evidence_count"


# -- checkpoints ----------------------------------------------------------

class TestCheckpoints:
    def test_checkpoint_roundtrip(self, store):
        store.create_job(job_id="j1")
        ok = store.checkpoint("j1", {"step": 3, "progress": {"files": 12}})
        assert ok is True
        cp = store.last_checkpoint("j1")
        assert cp == {"step": 3, "progress": {"files": 12}}

    def test_checkpoint_overwrites(self, store):
        store.create_job(job_id="j1")
        store.checkpoint("j1", {"step": 1})
        store.checkpoint("j1", {"step": 2})
        assert store.last_checkpoint("j1") == {"step": 2}

    def test_checkpoint_journal_history(self, store):
        store.create_job(job_id="j1")
        store.checkpoint("j1", {"step": 1})
        store.checkpoint("j1", {"step": 2})
        journal = store.get_journal("j1")
        cp_events = [e for e in journal if e["event_kind"] == EventKind.CHECKPOINT.value]
        assert len(cp_events) == 2
        assert cp_events[0]["payload"] == {"step": 1}
        assert cp_events[1]["payload"] == {"step": 2}

    def test_no_checkpoint(self, store):
        store.create_job(job_id="j1")
        assert store.last_checkpoint("j1") is None


# -- side-effect deduplication --------------------------------------------

class TestSideEffects:
    def test_run_once(self, store):
        store.create_job(job_id="j1")
        call_count = {"n": 0}

        def effect():
            call_count["n"] += 1
            return {"flashed": True, "bytes": 1024}

        r1 = store.run_or_replay("j1", "flash-fw-v2.1", effect)
        assert r1 == {"flashed": True, "bytes": 1024}
        assert call_count["n"] == 1

        r2 = store.run_or_replay("j1", "flash-fw-v2.1", effect)
        assert r2 == {"flashed": True, "bytes": 1024}
        assert call_count["n"] == 1

    def test_different_keys_both_run(self, store):
        store.create_job(job_id="j1")
        store.run_or_replay("j1", "step-1", lambda: {"step": 1})
        store.run_or_replay("j1", "step-2", lambda: {"step": 2})
        assert store.get_side_effect("step-1") == {"step": 1}
        assert store.get_side_effect("step-2") == {"step": 2}

    def test_get_nonexistent_side_effect(self, store):
        assert store.get_side_effect("nope") is None


# -- state transitions ----------------------------------------------------

class TestStateTransitions:
    def test_set_state(self, store):
        store.create_job(job_id="j1")
        store.set_state("j1", JobState.BLOCKED, reason="needs Frank")
        job = store.get_job("j1")
        assert job.state == JobState.BLOCKED

    def test_state_journal(self, store):
        store.create_job(job_id="j1")
        store.set_state("j1", JobState.RUNNING)
        store.set_state("j1", JobState.DONE, reason="all predicates met")
        journal = store.get_journal("j1")
        sc_events = [e for e in journal
                     if e["event_kind"] == EventKind.STATE_CHANGE.value]
        assert len(sc_events) == 2
        assert sc_events[0]["payload"]["old"] == "pending"
        assert sc_events[0]["payload"]["new"] == "running"
        assert sc_events[1]["payload"]["new"] == "done"


# -- full lifecycle -------------------------------------------------------

class TestFullLifecycle:
    def test_job_lifecycle(self, store):
        """Create -> acquire lease -> start attempt -> checkpoint -> add evidence
        -> evaluate predicates -> end attempt -> mark done."""
        job = store.create_job(
            job_id="limpet-fw-analysis-001",
            predicates=[
                CompletionPredicate("evidence_count", {"min": 1, "kind": "file"}),
                CompletionPredicate("all_steps_done",
                                    {"steps": ["extract", "analyze"]}),
            ],
            meta={"target": "router-fw-v3.2.bin"},
        )
        assert job.state == JobState.PENDING

        ok, fence = store.acquire_lease(job.job_id, "limpet-node-1", ttl_s=300)
        assert ok
        attempt = store.start_attempt(job.job_id, "limpet-node-1", fence)
        assert attempt == 1

        store.checkpoint(job.job_id, {"phase": "extracting"})

        store.run_or_replay(job.job_id, "extract-fw", lambda: {"extracted": True})

        store.add_evidence(job.job_id, EvidenceRef("step_done", "extract"))
        store.checkpoint(job.job_id, {"phase": "analyzing"})

        result = store.evaluate_predicates(job.job_id)
        assert result["complete"] is False

        store.add_evidence(job.job_id, EvidenceRef("step_done", "analyze"))
        store.add_evidence(job.job_id,
                          EvidenceRef("file", "workspace/report.md:1-50",
                                      {"desc": "analysis report"}))

        result = store.evaluate_predicates(job.job_id)
        assert result["complete"] is True

        store.end_attempt(job.job_id, "limpet-node-1", fence, success=True)
        store.set_state(job.job_id, JobState.DONE, reason="predicates satisfied")

        final = store.get_job(job.job_id)
        assert final.state == JobState.DONE
        assert final.attempt_count == 1
        assert len(final.evidence) == 3
        assert final.checkpoint_data == {"phase": "analyzing"}

        journal = store.get_journal(job.job_id)
        assert len(journal) >= 8
