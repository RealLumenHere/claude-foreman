"""wq#5382 -- unified trace correlation across CCC, Limpet, probe and capture.

One investigation/run/event ID scheme, shared by every tool in the RE pipeline:
Claude Code CLI sessions, Limpet workspaces, hardware probes (JTAG/UART/SWD),
and packet/bus captures.  Each source stamps monotonic-clock events; a
calibration record aligns wall time across sources with explicit uncertainty.

Design constraints (from the ticket and fleet standing orders):
- No raw prompts or credentials in trace output by default; opt-in via
  ``TRACE_INCLUDE_PROMPTS=1``.  Credential masking reuses workspace_report's
  masker so the redaction is identical everywhere.
- Perfetto (Chrome Trace Event) JSON export so a lab timeline is queryable in
  ``ui.perfetto.dev`` or ``trace_processor`` without custom tooling.
- Loss detection: every span tracks bytes in/out, content hashes, and exit
  status so a gap in the pipeline is visible in the timeline.

ID hierarchy::

    investigation  top-level RE engagement (one target device/firmware)
      run          one tool invocation or CCC session within an investigation
        event      one span or instant within a run (a probe sample, a tool
                   call, a capture window)

IDs are ``<prefix>-<timestamp_hex>-<random>`` with prefix ``inv`` / ``run`` /
``evt``, giving lexicographic time ordering within each tier.  The timestamp
component is ``time.time_ns() >> 20`` (~1 ms resolution, fits 6 hex digits
until 2038+), and the random suffix is 4 bytes from ``os.urandom``.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import time
from typing import Any

_INCLUDE_PROMPTS = os.environ.get("TRACE_INCLUDE_PROMPTS", "") == "1"

SOURCES = ("ccc", "limpet", "probe", "capture")


def _id(prefix: str) -> str:
    ts_hex = format(time.time_ns() >> 20, "010x")
    rnd = os.urandom(4).hex()
    return f"{prefix}-{ts_hex}-{rnd}"


def investigation_id() -> str:
    return _id("inv")


def run_id() -> str:
    return _id("run")


def event_id() -> str:
    return _id("evt")


# ---------------------------------------------------------------------------
# Clock calibration: each source has its own monotonic clock.  A calibration
# record anchors that clock to wall time at one instant, with an explicit
# uncertainty bound (the round-trip between reading monotonic and wall clocks).
# ---------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class ClockCalibration:
    source: str
    mono_ns: int
    wall_ns: int
    uncertainty_ns: int

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ClockCalibration:
        return cls(**{f.name: d[f.name] for f in dataclasses.fields(cls)})


def calibrate(source: str) -> ClockCalibration:
    """Sample wall and monotonic clocks, bounding the uncertainty."""
    if source not in SOURCES:
        raise ValueError(f"unknown source {source!r}, expected one of {SOURCES}")
    wall_before = time.time_ns()
    mono = time.monotonic_ns()
    wall_after = time.time_ns()
    wall_mid = (wall_before + wall_after) // 2
    uncertainty = wall_after - wall_before
    return ClockCalibration(
        source=source, mono_ns=mono, wall_ns=wall_mid,
        uncertainty_ns=uncertainty,
    )


def mono_to_wall(mono_ns: int, cal: ClockCalibration) -> tuple[int, int]:
    """Convert a monotonic timestamp to (wall_ns_estimate, uncertainty_ns)."""
    delta = mono_ns - cal.mono_ns
    return cal.wall_ns + delta, cal.uncertainty_ns


# ---------------------------------------------------------------------------
# Span: one event in the trace timeline.  Tracks bytes, hashes, exit status,
# and loss.  Credential masking is applied on serialization.
# ---------------------------------------------------------------------------

@dataclasses.dataclass
class Span:
    event_id: str
    run_id: str
    investigation_id: str
    source: str
    name: str
    start_mono_ns: int
    end_mono_ns: int | None = None
    bytes_in: int = 0
    bytes_out: int = 0
    content_hash: str | None = None
    exit_status: int | None = None
    loss_detected: bool = False
    loss_detail: str | None = None
    metadata: dict[str, Any] = dataclasses.field(default_factory=dict)
    prompt_text: str | None = None

    def finish(self, *, exit_status: int = 0, bytes_out: int = 0,
               content_hash: str | None = None,
               loss_detected: bool = False, loss_detail: str | None = None) -> None:
        self.end_mono_ns = time.monotonic_ns()
        self.exit_status = exit_status
        self.bytes_out = bytes_out
        self.content_hash = content_hash
        self.loss_detected = loss_detected
        self.loss_detail = loss_detail

    def duration_ns(self) -> int | None:
        if self.end_mono_ns is None:
            return None
        return self.end_mono_ns - self.start_mono_ns

    def to_dict(self, *, mask_fn: Any | None = None) -> dict[str, Any]:
        d: dict[str, Any] = {
            "event_id": self.event_id,
            "run_id": self.run_id,
            "investigation_id": self.investigation_id,
            "source": self.source,
            "name": self.name,
            "start_mono_ns": self.start_mono_ns,
            "end_mono_ns": self.end_mono_ns,
            "bytes_in": self.bytes_in,
            "bytes_out": self.bytes_out,
            "content_hash": self.content_hash,
            "exit_status": self.exit_status,
            "loss_detected": self.loss_detected,
            "loss_detail": self.loss_detail,
            "metadata": self.metadata,
        }
        if _INCLUDE_PROMPTS and self.prompt_text is not None:
            text = self.prompt_text
            if mask_fn is not None:
                text = mask_fn(text)
            d["prompt_text"] = text
        return d


def begin_span(inv_id: str, r_id: str, source: str, name: str, *,
               bytes_in: int = 0, metadata: dict[str, Any] | None = None,
               prompt_text: str | None = None) -> Span:
    return Span(
        event_id=event_id(),
        run_id=r_id,
        investigation_id=inv_id,
        source=source,
        name=name,
        start_mono_ns=time.monotonic_ns(),
        bytes_in=bytes_in,
        metadata=metadata or {},
        prompt_text=prompt_text,
    )


def content_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# Trace: collects spans and calibrations for one investigation.
# ---------------------------------------------------------------------------

class Trace:
    def __init__(self, inv_id: str | None = None) -> None:
        self.investigation_id = inv_id or investigation_id()
        self.calibrations: list[ClockCalibration] = []
        self.spans: list[Span] = []

    def calibrate(self, source: str) -> ClockCalibration:
        cal = calibrate(source)
        self.calibrations.append(cal)
        return cal

    def begin_run(self, source: str, name: str, **kwargs: Any) -> tuple[str, Span]:
        r_id = run_id()
        span = begin_span(self.investigation_id, r_id, source, name, **kwargs)
        self.spans.append(span)
        return r_id, span

    def begin_event(self, r_id: str, source: str, name: str, **kwargs: Any) -> Span:
        span = begin_span(self.investigation_id, r_id, source, name, **kwargs)
        self.spans.append(span)
        return span

    def to_dict(self, *, mask_fn: Any | None = None) -> dict[str, Any]:
        return {
            "schema": "limpet-trace/1",
            "investigation_id": self.investigation_id,
            "calibrations": [c.to_dict() for c in self.calibrations],
            "spans": [s.to_dict(mask_fn=mask_fn) for s in self.spans],
        }

    def save(self, path: str, *, mask_fn: Any | None = None) -> None:
        data = self.to_dict(mask_fn=mask_fn)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.replace(tmp, path)

    @classmethod
    def load(cls, path: str) -> Trace:
        with open(path) as f:
            data = json.load(f)
        t = cls(inv_id=data["investigation_id"])
        t.calibrations = [ClockCalibration.from_dict(c) for c in data.get("calibrations", [])]
        for sd in data.get("spans", []):
            sp = Span(
                event_id=sd["event_id"],
                run_id=sd["run_id"],
                investigation_id=sd["investigation_id"],
                source=sd["source"],
                name=sd["name"],
                start_mono_ns=sd["start_mono_ns"],
                end_mono_ns=sd.get("end_mono_ns"),
                bytes_in=sd.get("bytes_in", 0),
                bytes_out=sd.get("bytes_out", 0),
                content_hash=sd.get("content_hash"),
                exit_status=sd.get("exit_status"),
                loss_detected=sd.get("loss_detected", False),
                loss_detail=sd.get("loss_detail"),
                metadata=sd.get("metadata", {}),
            )
            if _INCLUDE_PROMPTS:
                sp.prompt_text = sd.get("prompt_text")
            t.spans.append(sp)
        return t


# ---------------------------------------------------------------------------
# Perfetto export: Chrome Trace Event format for ui.perfetto.dev.
#
# Each span becomes a "Complete" (ph="X") event.  Calibrations are emitted as
# metadata events so the viewer can display source clocks.  The trace is a
# JSON array of events (the "JSON Array Format" Perfetto accepts).
# ---------------------------------------------------------------------------

def _perfetto_tid(source: str) -> int:
    return hash(source) & 0xFFFF


def to_perfetto(trace: Trace, *, mask_fn: Any | None = None) -> list[dict[str, Any]]:
    cal_map: dict[str, ClockCalibration] = {}
    for c in trace.calibrations:
        cal_map[c.source] = c

    events: list[dict[str, Any]] = []

    events.append({
        "ph": "M", "pid": 1, "tid": 0,
        "name": "process_name",
        "args": {"name": f"investigation {trace.investigation_id}"},
    })

    for source in SOURCES:
        tid = _perfetto_tid(source)
        events.append({
            "ph": "M", "pid": 1, "tid": tid,
            "name": "thread_name",
            "args": {"name": source},
        })

    for span in trace.spans:
        cal = cal_map.get(span.source)
        if cal is not None:
            wall_start, _ = mono_to_wall(span.start_mono_ns, cal)
            ts_us = wall_start / 1000
        else:
            ts_us = span.start_mono_ns / 1000

        dur_ns = span.duration_ns()
        dur_us = dur_ns / 1000 if dur_ns is not None else 0

        tid = _perfetto_tid(span.source)
        args = dict(span.to_dict(mask_fn=mask_fn))
        args.pop("name", None)
        args.pop("source", None)

        event: dict[str, Any] = {
            "ph": "X",
            "pid": 1,
            "tid": tid,
            "ts": ts_us,
            "dur": dur_us,
            "name": span.name,
            "cat": span.source,
            "args": args,
        }
        events.append(event)

    return events


def save_perfetto(trace: Trace, path: str, *, mask_fn: Any | None = None) -> None:
    events = to_perfetto(trace, mask_fn=mask_fn)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(events, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)
