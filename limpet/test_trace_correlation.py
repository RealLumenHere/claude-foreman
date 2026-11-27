"""Tests for wq#5382 -- trace correlation across CCC, Limpet, probe and capture."""
from __future__ import annotations

import json
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(__file__))

import trace_correlation as tc


class TestIDHierarchy:
    def test_investigation_id_format(self):
        inv = tc.investigation_id()
        assert inv.startswith("inv-")
        assert len(inv) == 20  # "inv-" + 16 hex chars

    def test_run_id_scoped(self):
        inv = tc.investigation_id()
        r = tc.run_id(inv)
        assert r.startswith("run-")
        assert inv[-8:] in r

    def test_event_id_scoped(self):
        inv = tc.investigation_id()
        r = tc.run_id(inv)
        e = tc.event_id(r)
        assert e.startswith("evt-")
        assert r[-8:] in e

    def test_ids_are_unique(self):
        ids = {tc.investigation_id() for _ in range(100)}
        assert len(ids) == 100


class TestClockCalibration:
    def test_zero_offset(self):
        cal = tc.ClockCalibration(source="limpet")
        aligned, unc = cal.align(1_000_000)
        assert aligned == 1_000_000
        assert unc == 0

    def test_positive_offset(self):
        cal = tc.ClockCalibration(source="probe", offset_ns=500, uncertainty_ns=10)
        aligned, unc = cal.align(1000)
        assert aligned == 1500
        assert unc == 10

    def test_calibrate_from_rtt(self):
        cal = tc.calibrate("capture", local_mono_ns=100, remote_wall_ns=600, rtt_ns=200)
        assert cal.source == "capture"
        assert cal.offset_ns == 500
        assert cal.uncertainty_ns == 100
        assert cal.calibrated_at_mono_ns == 100

    def test_negative_rtt_clamped(self):
        cal = tc.calibrate("probe", local_mono_ns=100, remote_wall_ns=200, rtt_ns=-10)
        assert cal.uncertainty_ns == 0


class TestTraceEvent:
    def test_valid_sources(self):
        for src in tc.SOURCES:
            evt = tc.TraceEvent(
                event_id="evt-test", run_id="run-test",
                investigation_id="inv-test", source=src, mono_ns=0,
            )
            assert evt.source == src

    def test_invalid_source_raises(self):
        with pytest.raises(ValueError, match="unknown source"):
            tc.TraceEvent(
                event_id="evt-test", run_id="run-test",
                investigation_id="inv-test", source="bogus", mono_ns=0,
            )

    def test_record_event_basic(self):
        inv = tc.investigation_id()
        r = tc.run_id(inv)
        evt = tc.record_event(
            inv_id=inv, r_id=r, source="limpet", name="flash_read",
            data=b"firmware_bytes", exit_status=0,
        )
        assert evt.investigation_id == inv
        assert evt.run_id == r
        assert evt.source == "limpet"
        assert evt.name == "flash_read"
        assert evt.byte_count == len(b"firmware_bytes")
        assert evt.content_hash == tc.hash_content(b"firmware_bytes")
        assert evt.exit_status == 0
        assert not evt.loss
        assert evt.mono_ns > 0
        assert evt.wall_ns > 0

    def test_record_event_loss_flag(self):
        inv = tc.investigation_id()
        r = tc.run_id(inv)
        evt = tc.record_event(inv_id=inv, r_id=r, source="capture", loss=True)
        assert evt.loss is True

    def test_record_event_no_data(self):
        inv = tc.investigation_id()
        r = tc.run_id(inv)
        evt = tc.record_event(inv_id=inv, r_id=r, source="probe")
        assert evt.byte_count == 0
        assert evt.content_hash == ""

    def test_annotation_masked(self):
        inv = tc.investigation_id()
        r = tc.run_id(inv)
        evt = tc.record_event(
            inv_id=inv, r_id=r, source="ccc", annotation="some note",
        )
        assert isinstance(evt.annotation, str)


class TestSerialization:
    def test_roundtrip_dict(self):
        inv = tc.investigation_id()
        r = tc.run_id(inv)
        evt = tc.record_event(
            inv_id=inv, r_id=r, source="limpet", name="test_op",
            data=b"hello", exit_status=0, duration_ns=5000,
        )
        d = tc.event_to_dict(evt)
        assert d["schema"] == tc.SCHEMA_VERSION
        restored = tc.dict_to_event(d)
        assert restored.event_id == evt.event_id
        assert restored.content_hash == evt.content_hash
        assert restored.duration_ns == 5000

    def test_write_read_jsonl(self):
        inv = tc.investigation_id()
        r = tc.run_id(inv)
        events = [
            tc.record_event(inv_id=inv, r_id=r, source="limpet", name=f"op_{i}",
                            mono_ns_override=i * 1000)
            for i in range(5)
        ]
        with tempfile.NamedTemporaryFile(mode="w", suffix=".jsonl", delete=False) as f:
            path = f.name
        try:
            tc.write_trace(events, path)
            loaded = tc.read_trace(path)
            assert len(loaded) == 5
            assert loaded[0].name == "op_0"
            assert loaded[4].name == "op_4"
        finally:
            os.unlink(path)


class TestPerfettoExport:
    def _make_events(self):
        inv = tc.investigation_id()
        r = tc.run_id(inv)
        return [
            tc.record_event(
                inv_id=inv, r_id=r, source="limpet", name="flash_read",
                data=b"fw", exit_status=0, duration_ns=10_000_000,
                mono_ns_override=1_000_000_000,
            ),
            tc.record_event(
                inv_id=inv, r_id=r, source="probe", name="jtag_sample",
                duration_ns=500_000,
                mono_ns_override=1_001_000_000,
            ),
            tc.record_event(
                inv_id=inv, r_id=r, source="capture", name="uart_frame",
                data=b"\x55\xaa", loss=True, duration_ns=100_000,
                mono_ns_override=1_002_000_000,
            ),
        ]

    def test_perfetto_structure(self):
        events = self._make_events()
        trace = tc.to_perfetto_trace(events)
        assert len(trace) == 3
        for entry in trace:
            assert entry["ph"] == "X"
            assert "ts" in entry
            assert "dur" in entry
            assert "pid" in entry
            assert "tid" in entry

    def test_perfetto_sources_as_threads(self):
        events = self._make_events()
        trace = tc.to_perfetto_trace(events)
        tids = {e["tid"] for e in trace}
        assert tids == {"limpet", "probe", "capture"}

    def test_perfetto_sorted_by_time(self):
        events = self._make_events()
        trace = tc.to_perfetto_trace(events)
        timestamps = [e["ts"] for e in trace]
        assert timestamps == sorted(timestamps)

    def test_perfetto_with_calibration(self):
        events = self._make_events()
        cal = tc.calibrate("probe", local_mono_ns=0, remote_wall_ns=5000, rtt_ns=100)
        trace = tc.to_perfetto_trace(events, calibrations={"probe": cal})
        probe_evt = [e for e in trace if e["tid"] == "probe"][0]
        assert probe_evt["ts"] == (1_001_000_000 + 5000) // 1000

    def test_perfetto_loss_in_args(self):
        events = self._make_events()
        trace = tc.to_perfetto_trace(events)
        capture_evt = [e for e in trace if e["tid"] == "capture"][0]
        assert capture_evt["args"]["loss"] is True

    def test_perfetto_hash_in_args(self):
        events = self._make_events()
        trace = tc.to_perfetto_trace(events)
        limpet_evt = [e for e in trace if e["tid"] == "limpet"][0]
        assert "sha256" in limpet_evt["args"]

    def test_write_perfetto_file(self):
        events = self._make_events()
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            path = f.name
        try:
            tc.write_perfetto(events, path)
            with open(path) as fh:
                data = json.load(fh)
            assert isinstance(data, list)
            assert len(data) == 3
        finally:
            os.unlink(path)


class TestTraceSummary:
    def test_summary_counts(self):
        inv = tc.investigation_id()
        r = tc.run_id(inv)
        events = [
            tc.record_event(inv_id=inv, r_id=r, source="limpet", data=b"aaa"),
            tc.record_event(inv_id=inv, r_id=r, source="limpet", data=b"bb"),
            tc.record_event(inv_id=inv, r_id=r, source="probe", loss=True),
            tc.record_event(inv_id=inv, r_id=r, source="capture", data=b"cccc"),
        ]
        s = tc.trace_summary(events)
        assert s["schema"] == tc.SCHEMA_VERSION
        assert s["event_count"] == 4
        assert s["by_source"]["limpet"] == 2
        assert s["by_source"]["probe"] == 1
        assert s["by_source"]["capture"] == 1
        assert s["total_bytes"] == 9
        assert s["loss_events"] == 1
        assert inv in s["investigations"]
        assert r in s["runs"]


class TestHashContent:
    def test_deterministic(self):
        h1 = tc.hash_content(b"test data")
        h2 = tc.hash_content(b"test data")
        assert h1 == h2

    def test_different_data_different_hash(self):
        h1 = tc.hash_content(b"aaa")
        h2 = tc.hash_content(b"bbb")
        assert h1 != h2

    def test_empty(self):
        h = tc.hash_content(b"")
        assert len(h) == 64


class TestMonoNs:
    def test_monotonic(self):
        t1 = tc.mono_ns()
        t2 = tc.mono_ns()
        assert t2 >= t1
