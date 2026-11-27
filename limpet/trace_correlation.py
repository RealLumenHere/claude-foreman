"""wq#5382 -- unified trace correlation across CCC, Limpet, probe and capture.

One investigation/run/event ID hierarchy spans every component in a Limpet
RE session: CCC (Claude Command Center, the operator's desktop tile), the
Limpet appliance agent core, hardware probes (JTAG/SWD/UART readers), and
packet/signal captures (logic analyzer, SDR). Each source keeps its own
monotonic clock; this module aligns them through a calibration offset with
bounded uncertainty, so events from different boxes land on a shared
timeline without pretending the clocks agree exactly.

ID hierarchy::

    investigation  one human-initiated RE engagement (may span days)
     └─ run        one automated pass (agent loop, capture session, probe sweep)
         └─ event  one atomic action (tool call, packet, flash read, probe sample)

Every event carries: source identity, monotonic timestamp, optional wall
clock, byte count, content hash (sha256 of the payload or artifact
touched), exit status, and a loss flag for when the transport reports
dropped data. No raw prompt text or credentials appear in a trace record
by default -- ``workspace_report.mask_text`` is applied to any
user-supplied annotation before it enters the trace, matching the fleet's
existing sanitization posture (instinct 4, ``sanitize.py``, ``context.py``).

Perfetto export: ``to_perfetto_trace`` renders the event list into Chrome
Trace Event Format (a JSON array of ``{"ph": "X", "ts": <µs>, ...}``
objects), loadable in ``ui.perfetto.dev`` as a queryable lab timeline.
Perfetto was chosen as the lab timeline candidate because it handles
multi-source, multi-track timelines natively, has SQL-based trace
querying (``trace_processor``), and is already standard in firmware
profiling (Android/ChromeOS/embedded).
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import time
import uuid

try:
    import workspace_report as wr
    _mask = wr.mask_text
except Exception:
    def _mask(text: str) -> str:
        return text

SCHEMA_VERSION = "limpet-trace/1"

SOURCES = ("ccc", "limpet", "probe", "capture")


def _new_id() -> str:
    return uuid.uuid4().hex[:16]


def investigation_id() -> str:
    """Mint a fresh investigation-level ID (top of the hierarchy)."""
    return f"inv-{_new_id()}"


def run_id(inv_id: str) -> str:
    """Mint a run-level ID scoped under an investigation."""
    return f"run-{inv_id[-8:]}-{_new_id()}"


def event_id(r_id: str) -> str:
    """Mint an event-level ID scoped under a run."""
    return f"evt-{r_id[-8:]}-{_new_id()}"


@dataclasses.dataclass
class ClockCalibration:
    """Alignment between a source's monotonic clock and a reference wall clock.

    ``offset_ns``: reference_wall_ns - source_mono_ns at calibration time.
    ``uncertainty_ns``: one-way bound on the offset error, derived from the
    round-trip calibration exchange (half the RTT).  A consumer places an
    event at ``mono_ns + offset_ns`` with error bar ``± uncertainty_ns``.
    """
    source: str
    offset_ns: int = 0
    uncertainty_ns: int = 0
    calibrated_at_mono_ns: int = 0

    def align(self, mono_ns: int) -> tuple[int, int]:
        """Return (aligned_ns, uncertainty_ns) for a source-local timestamp."""
        return mono_ns + self.offset_ns, self.uncertainty_ns


def calibrate(source: str, local_mono_ns: int, remote_wall_ns: int,
              rtt_ns: int) -> ClockCalibration:
    """Build a calibration from a single ping/pong exchange.

    The simplest NTP-style estimate: offset = remote_wall - local_mono,
    uncertainty = rtt / 2 (the one-way delay is unknown, bounded by half RTT).
    """
    offset = remote_wall_ns - local_mono_ns
    return ClockCalibration(
        source=source,
        offset_ns=offset,
        uncertainty_ns=max(rtt_ns // 2, 0),
        calibrated_at_mono_ns=local_mono_ns,
    )


@dataclasses.dataclass(frozen=True)
class TraceEvent:
    """One atomic event in the unified trace.

    All times are in nanoseconds. ``mono_ns`` is the source-local monotonic
    clock reading; ``wall_ns`` is an optional wall-clock snapshot (may be zero
    when only mono is available, e.g. bare-metal probe with no RTC).
    """
    event_id: str
    run_id: str
    investigation_id: str
    source: str
    mono_ns: int
    wall_ns: int = 0
    name: str = ""
    annotation: str = ""
    byte_count: int = 0
    content_hash: str = ""
    exit_status: int | None = None
    loss: bool = False
    duration_ns: int = 0

    def __post_init__(self):
        if self.source not in SOURCES:
            raise ValueError(f"unknown source {self.source!r}, expected one of {SOURCES}")


def hash_content(data: bytes) -> str:
    """SHA-256 hex digest for trace content integrity."""
    return hashlib.sha256(data).hexdigest()


def mono_ns() -> int:
    """Current monotonic clock in nanoseconds."""
    return int(time.monotonic_ns())


def record_event(
    *,
    inv_id: str,
    r_id: str,
    source: str,
    name: str = "",
    annotation: str = "",
    data: bytes = b"",
    exit_status: int | None = None,
    loss: bool = False,
    duration_ns: int = 0,
    mono_ns_override: int | None = None,
    wall_ns_override: int | None = None,
) -> TraceEvent:
    """Convenience constructor: mints an event ID, timestamps, hashes data."""
    ts = mono_ns_override if mono_ns_override is not None else mono_ns()
    wall = wall_ns_override if wall_ns_override is not None else int(time.time_ns())
    ann = _mask(annotation) if annotation else ""
    return TraceEvent(
        event_id=event_id(r_id),
        run_id=r_id,
        investigation_id=inv_id,
        source=source,
        mono_ns=ts,
        wall_ns=wall,
        name=name,
        annotation=ann,
        byte_count=len(data),
        content_hash=hash_content(data) if data else "",
        exit_status=exit_status,
        loss=loss,
        duration_ns=duration_ns,
    )


def event_to_dict(evt: TraceEvent) -> dict:
    """Serialize a TraceEvent to a JSON-safe dict."""
    d = dataclasses.asdict(evt)
    d["schema"] = SCHEMA_VERSION
    return d


def dict_to_event(d: dict) -> TraceEvent:
    """Deserialize a dict back to a TraceEvent."""
    kw = {f.name: d[f.name] for f in dataclasses.fields(TraceEvent) if f.name in d}
    return TraceEvent(**kw)


def write_trace(events: list[TraceEvent], path: str) -> None:
    """Write events as JSONL (one JSON object per line) to *path*."""
    with open(path, "w", encoding="utf-8") as fh:
        for evt in events:
            fh.write(json.dumps(event_to_dict(evt), sort_keys=True) + "\n")


def read_trace(path: str) -> list[TraceEvent]:
    """Read a JSONL trace file back into TraceEvent objects."""
    events = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            events.append(dict_to_event(json.loads(line)))
    return events


# --- Perfetto / Chrome Trace Event Format export ---

def _evt_to_perfetto(evt: TraceEvent, cal: ClockCalibration | None) -> dict:
    """One TraceEvent → one Chrome Trace Event Format 'X' (complete) event.

    Timestamps are in microseconds (Perfetto's native unit). When a
    calibration is provided the aligned wall time is used; otherwise the
    raw ``mono_ns`` is converted directly (still monotonic, just not
    cross-source aligned).
    """
    if cal is not None:
        aligned_ns, _ = cal.align(evt.mono_ns)
        ts_us = aligned_ns // 1000
    else:
        ts_us = evt.mono_ns // 1000

    dur_us = max(evt.duration_ns // 1000, 1)
    args = {}
    if evt.byte_count:
        args["bytes"] = evt.byte_count
    if evt.content_hash:
        args["sha256"] = evt.content_hash
    if evt.exit_status is not None:
        args["exit"] = evt.exit_status
    if evt.loss:
        args["loss"] = True
    if evt.annotation:
        args["note"] = evt.annotation

    return {
        "ph": "X",
        "ts": ts_us,
        "dur": dur_us,
        "pid": evt.investigation_id,
        "tid": evt.source,
        "name": evt.name or evt.event_id,
        "args": args,
    }


def to_perfetto_trace(
    events: list[TraceEvent],
    calibrations: dict[str, ClockCalibration] | None = None,
) -> list[dict]:
    """Render events into Chrome Trace Event Format (Perfetto-compatible).

    Returns a list of trace-event dicts; write them as a JSON array to a
    ``.json`` file and open in ``ui.perfetto.dev``.  Each source becomes a
    separate thread (tid) under the investigation process (pid), giving a
    multi-track timeline view.
    """
    calibrations = calibrations or {}
    out = []
    for evt in sorted(events, key=lambda e: e.mono_ns):
        cal = calibrations.get(evt.source)
        out.append(_evt_to_perfetto(evt, cal))
    return out


def write_perfetto(events: list[TraceEvent], path: str,
                   calibrations: dict[str, ClockCalibration] | None = None) -> None:
    """Write a Perfetto-compatible JSON trace file."""
    trace = to_perfetto_trace(events, calibrations)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(trace, fh)


# --- Summary helpers for workspace integration ---

def trace_summary(events: list[TraceEvent]) -> dict:
    """Aggregate stats for a trace: counts per source, total bytes, loss events."""
    by_source: dict[str, int] = {}
    total_bytes = 0
    loss_count = 0
    for evt in events:
        by_source[evt.source] = by_source.get(evt.source, 0) + 1
        total_bytes += evt.byte_count
        if evt.loss:
            loss_count += 1
    return {
        "schema": SCHEMA_VERSION,
        "event_count": len(events),
        "by_source": by_source,
        "total_bytes": total_bytes,
        "loss_events": loss_count,
        "investigations": list({e.investigation_id for e in events}),
        "runs": list({e.run_id for e in events}),
    }
