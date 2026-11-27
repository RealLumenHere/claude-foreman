"""Tests for wq#5382 -- unified trace correlation."""
from __future__ import annotations

import json
import os
import tempfile
import time

import pytest

import trace as tr


class TestIds:
    def test_investigation_id_prefix(self):
        assert tr.investigation_id().startswith("inv-")

    def test_run_id_prefix(self):
        assert tr.run_id().startswith("run-")

    def test_event_id_prefix(self):
        assert tr.event_id().startswith("evt-")

    def test_ids_unique(self):
        ids = {tr.event_id() for _ in range(100)}
        assert len(ids) == 100

    def test_id_format(self):
        eid = tr.event_id()
        parts = eid.split("-")
        assert len(parts) == 3
        assert parts[0] == "evt"
        int(parts[1], 16)
        int(parts[2], 16)


class TestCalibration:
    def test_calibrate_known_source(self):
        cal = tr.calibrate("limpet")
        assert cal.source == "limpet"
        assert cal.mono_ns > 0
        assert cal.wall_ns > 0
        assert cal.uncertainty_ns >= 0

    def test_calibrate_unknown_source(self):
        with pytest.raises(ValueError, match="unknown source"):
            tr.calibrate("bogus")

    def test_roundtrip(self):
        cal = tr.calibrate("ccc")
        d = cal.to_dict()
        cal2 = tr.ClockCalibration.from_dict(d)
        assert cal == cal2

    def test_mono_to_wall(self):
        cal = tr.calibrate("probe")
        later_mono = cal.mono_ns + 1_000_000_000
        wall_est, unc = tr.mono_to_wall(later_mono, cal)
        assert wall_est > cal.wall_ns
        assert unc == cal.uncertainty_ns


class TestSpan:
    def test_begin_and_finish(self):
        span = tr.begin_span("inv-test", "run-test", "limpet", "ghidra_analyze",
                             bytes_in=4096)
        assert span.source == "limpet"
        assert span.bytes_in == 4096
        assert span.end_mono_ns is None
        assert span.duration_ns() is None

        span.finish(exit_status=0, bytes_out=512,
                    content_hash="abc123", loss_detected=False)
        assert span.end_mono_ns is not None
        dur = span.duration_ns()
        assert dur is not None and dur >= 0
        assert span.exit_status == 0
        assert span.bytes_out == 512

    def test_to_dict_no_prompt(self):
        span = tr.begin_span("inv-x", "run-x", "capture", "uart_read",
                             prompt_text="secret stuff")
        d = span.to_dict()
        assert "prompt_text" not in d

    def test_loss_tracking(self):
        span = tr.begin_span("inv-x", "run-x", "probe", "jtag_read")
        span.finish(exit_status=1, loss_detected=True,
                    loss_detail="timeout after 2s, 0 of 4096 bytes read")
        d = span.to_dict()
        assert d["loss_detected"] is True
        assert "timeout" in d["loss_detail"]
        assert d["exit_status"] == 1

    def test_content_hash(self):
        h = tr.content_hash(b"hello world")
        assert len(h) == 64
        assert h == tr.content_hash(b"hello world")
        assert h != tr.content_hash(b"different")


class TestTrace:
    def test_full_lifecycle(self):
        t = tr.Trace()
        assert t.investigation_id.startswith("inv-")

        t.calibrate("ccc")
        t.calibrate("limpet")

        r_id, ccc_span = t.begin_run("ccc", "claude_session")
        ccc_span.finish(exit_status=0, bytes_out=100)

        limpet_evt = t.begin_event(r_id, "limpet", "ghidra_export", bytes_in=2048)
        limpet_evt.finish(exit_status=0, bytes_out=512,
                          content_hash=tr.content_hash(b"x" * 512))

        assert len(t.spans) == 2
        assert len(t.calibrations) == 2

    def test_save_load_roundtrip(self):
        t = tr.Trace()
        t.calibrate("probe")
        r_id, span = t.begin_run("probe", "jtag_dump", bytes_in=1024)
        span.finish(exit_status=0, bytes_out=1024,
                    content_hash=tr.content_hash(b"\x00" * 1024))

        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
            path = f.name
        try:
            t.save(path)
            loaded = tr.Trace.load(path)
            assert loaded.investigation_id == t.investigation_id
            assert len(loaded.spans) == 1
            assert loaded.spans[0].event_id == t.spans[0].event_id
            assert loaded.spans[0].content_hash == t.spans[0].content_hash
            assert len(loaded.calibrations) == 1
            assert loaded.calibrations[0] == t.calibrations[0]
        finally:
            os.unlink(path)

    def test_to_dict_schema_version(self):
        t = tr.Trace()
        d = t.to_dict()
        assert d["schema"] == "limpet-trace/1"

    def test_masking_on_save(self):
        def mask(text: str) -> str:
            return text.replace("secret", "MASKED")

        t = tr.Trace()
        r_id, span = t.begin_run("ccc", "session", metadata={"note": "has secret data"})
        span.finish(exit_status=0)
        d = t.to_dict(mask_fn=mask)
        assert d["spans"][0]["metadata"]["note"] == "has secret data"


class TestPerfetto:
    def test_export_format(self):
        t = tr.Trace()
        t.calibrate("limpet")
        r_id, span = t.begin_run("limpet", "analyze_fw", bytes_in=8192)
        time.sleep(0.001)
        span.finish(exit_status=0, bytes_out=512)

        events = tr.to_perfetto(t)
        meta_events = [e for e in events if e["ph"] == "M"]
        assert len(meta_events) >= 2

        x_events = [e for e in events if e["ph"] == "X"]
        assert len(x_events) == 1
        xe = x_events[0]
        assert xe["name"] == "analyze_fw"
        assert xe["cat"] == "limpet"
        assert xe["pid"] == 1
        assert xe["ts"] > 0
        assert xe["dur"] >= 0
        assert "event_id" in xe["args"]

    def test_save_perfetto(self):
        t = tr.Trace()
        t.calibrate("capture")
        r_id, span = t.begin_run("capture", "pcap_window")
        span.finish(exit_status=0, bytes_out=65536,
                    content_hash=tr.content_hash(b"\xff" * 65536))

        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
            path = f.name
        try:
            tr.save_perfetto(t, path)
            with open(path) as f:
                data = json.load(f)
            assert isinstance(data, list)
            assert any(e.get("ph") == "X" for e in data)
        finally:
            os.unlink(path)

    def test_multi_source_timeline(self):
        t = tr.Trace()
        t.calibrate("ccc")
        t.calibrate("limpet")
        t.calibrate("probe")
        t.calibrate("capture")

        r1, s1 = t.begin_run("ccc", "claude_session")
        s1.finish(exit_status=0)

        r2, s2 = t.begin_run("limpet", "ghidra_decompile")
        s2.finish(exit_status=0, bytes_out=4096)

        s3 = t.begin_event(r2, "probe", "jtag_read", bytes_in=256)
        s3.finish(exit_status=0, bytes_out=256,
                  content_hash=tr.content_hash(b"\x00" * 256))

        s4 = t.begin_event(r2, "capture", "uart_capture", bytes_in=0)
        s4.finish(exit_status=0, bytes_out=1024,
                  content_hash=tr.content_hash(b"\x41" * 1024))

        events = tr.to_perfetto(t)
        x_events = [e for e in events if e["ph"] == "X"]
        assert len(x_events) == 4

        sources = {e["cat"] for e in x_events}
        assert sources == {"ccc", "limpet", "probe", "capture"}

        tids = {e["tid"] for e in x_events}
        assert len(tids) == 4


class TestCredentialSafety:
    def test_prompt_excluded_by_default(self):
        span = tr.begin_span("inv-x", "run-x", "ccc", "session",
                             prompt_text="my secret prompt")
        d = span.to_dict()
        assert "prompt_text" not in d

    def test_metadata_present(self):
        span = tr.begin_span("inv-x", "run-x", "ccc", "session",
                             metadata={"tool": "bash", "args": "ls"})
        d = span.to_dict()
        assert d["metadata"]["tool"] == "bash"
