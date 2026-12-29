#!/usr/bin/env python3
"""powerwatt: sample node power into SQLite, then join it with LiteLLM token counts.

  powerwatt.py -c CONFIG sample     long-running sampler (systemd Type=notify)
  powerwatt.py -c CONFIG report     roll up hours, print Wh and $/1M tokens, push heartbeat
"""
import argparse
import asyncio
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import time
import tomllib
import urllib.parse
import urllib.request
from contextlib import closing
from datetime import datetime
from zoneinfo import ZoneInfo

SCHEMA = """
CREATE TABLE IF NOT EXISTS sample(node TEXT NOT NULL, ts REAL NOT NULL, watts REAL NOT NULL,
  PRIMARY KEY(node, ts)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS hour(node TEXT NOT NULL, hour INTEGER NOT NULL, wh REAL NOT NULL,
  covered_s REAL NOT NULL, PRIMARY KEY(node, hour)) WITHOUT ROWID;
"""
SAFE_WORD = re.compile(r"^[A-Za-z0-9_.:/\[\]-]+$")


def load_config(path):
    with open(path, "rb") as f:
        return tomllib.load(f)


def open_db(path):
    db = sqlite3.connect(path, timeout=30)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    return db


def credential(name):
    """Read a systemd LoadCredential= file. Secrets never come from argv or the environment."""
    with open(os.path.join(os.environ["CREDENTIALS_DIRECTORY"], name)) as f:
        return [line.strip() for line in f if line.strip()]


def sd_notify(message):
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
        s.sendto(message.encode(), addr)


# --- meters: each returns watts, or raises ---------------------------------------------
class CommandMeter:
    """Any command printing one number first: sysfs over SSH, ipmitool, a vendor CLI."""

    def __init__(self, cfg):
        self.argv, self.scale = cfg["command"], float(cfg.get("scale", 1.0))

    async def watts(self):
        proc = await asyncio.create_subprocess_exec(
            *self.argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            out, _ = await proc.communicate()
        finally:
            if proc.returncode is None:      # cancelled by the poll timeout
                proc.kill()
                await proc.wait()
        if proc.returncode:
            raise RuntimeError(f"meter command exit {proc.returncode}")
        return float(out.split()[0]) * self.scale


class KasaMeter:
    """Tapo P115 speaking KLAP (app: Third-Party Compatibility ON). Unicast, by IP."""

    def __init__(self, cfg):
        self.host, self.dev = cfg["plug_host"], None

    async def watts(self):
        from kasa import Credentials, Discover, Module
        try:
            if self.dev is None:
                user, password = credential("tapo")
                self.dev = await Discover.discover_single(
                    self.host, credentials=Credentials(user, password))
            await self.dev.update()
            return float(self.dev.modules[Module.Energy].current_consumption)
        except BaseException:
            await self.close()               # next poll does a fresh handshake
            raise

    async def close(self):
        dev, self.dev = self.dev, None
        if dev is not None:
            await dev.disconnect()


class TpapMeter:
    """Same plug with Third-Party Compatibility OFF (TPAP), via the `tapo` library."""

    def __init__(self, cfg):
        self.host, self.dev = cfg["plug_host"], None

    async def watts(self):
        from tapo import ApiClient
        try:
            if self.dev is None:
                user, password = credential("tapo")
                self.dev = await ApiClient(user, password, timeout_s=8).p115(self.host)
            milliwatts = (await self.dev.get_energy_usage()).current_power
            return milliwatts / 1000.0       # None raises, which counts as a failed poll
        except BaseException:
            self.dev = None
            raise


METERS = {"command": CommandMeter, "kasa": KasaMeter, "tpap": TpapMeter}


async def poll(name, meter, db, state, now):
    """One reading, with exponential backoff so a dead plug is not hammered."""
    fails, retry_at = state.get(name, (0, 0.0))
    if now < retry_at:
        return False
    try:
        watts = await asyncio.wait_for(meter.watts(), timeout=10)
        if not 0 <= watts < 4000:
            raise ValueError(f"implausible reading {watts}")
    except Exception as exc:
        fails += 1
        state[name] = (fails, now + min(300, 5 * 2 ** min(fails, 6)))
        if fails in (1, 5) or fails % 50 == 0:
            print(f"{name}: poll failed x{fails}: {type(exc).__name__}", file=sys.stderr)
        return False
    state[name] = (0, 0.0)
    db.execute("INSERT OR REPLACE INTO sample VALUES(?,?,?)", (name, time.time(), watts))
    return True


async def sample(cfg):
    meters = {n: METERS[c["meter"]](c) for n, c in cfg["node"].items()}
    interval, state = cfg.get("interval_s", 15), {}
    with closing(open_db(cfg["db"])) as db:
        sd_notify("READY=1")
        while True:
            start = time.monotonic()
            await asyncio.gather(*(poll(n, m, db, state, start) for n, m in meters.items()))
            db.commit()
            sd_notify("WATCHDOG=1")          # proves the loop is alive, not that meters work
            await asyncio.sleep(max(0, interval - (time.monotonic() - start)))


# --- energy math ------------------------------------------------------------------------
def integrate(samples, max_gap):
    """[(ts, watts)] ascending -> {hour_start: [joules, covered_seconds]}.

    Trapezoidal, split at hour boundaries. Gaps longer than max_gap are NOT bridged."""
    out = {}
    for (t0, w0), (t1, w1) in zip(samples, samples[1:]):
        if not 0 < t1 - t0 <= max_gap:
            continue
        a, wa = t0, w0
        while a < t1:
            hour = int(a // 3600) * 3600
            b = min(t1, hour + 3600)
            wb = w0 + (w1 - w0) * (b - t0) / (t1 - t0)
            acc = out.setdefault(hour, [0.0, 0.0])
            acc[0] += (wa + wb) / 2 * (b - a)
            acc[1] += b - a
            a, wa = b, wb
    return out


def rollup(db, cfg, now):
    this_hour = int(now // 3600) * 3600
    for node in cfg["node"]:
        rows = db.execute("SELECT ts,watts FROM sample WHERE node=? AND ts>=? ORDER BY ts",
                          (node, this_hour - 48 * 3600)).fetchall()
        for hour, (joules, covered) in integrate(rows, cfg.get("max_gap_s", 60)).items():
            if hour < this_hour:
                db.execute("INSERT OR REPLACE INTO hour VALUES(?,?,?,?)",
                           (node, hour, joules / 3600.0, covered))
    cutoff = this_hour - max(3, cfg.get("keep_raw_days", 14)) * 86400
    db.execute("DELETE FROM sample WHERE ts < ?", (cutoff,))
    db.commit()


def usd_per_kwh(rate, ts):
    local = datetime.fromtimestamp(ts, ZoneInfo(rate["timezone"]))
    season = rate["summer"] if local.month in rate["summer_months"] else rate["winter"]
    return season["peak"] if local.hour in rate["peak_hours"] else season["offpeak"]


# --- LiteLLM SpendLogs (read-only) ------------------------------------------------------
def quote(value):
    if not SAFE_WORD.match(value):
        raise ValueError(f"unsafe value in config: {value!r}")
    return "'" + value + "'"


def probe_sql(cfg):
    """SQL that is true for health-probe traffic (energy overhead, not useful output)."""
    parts = [f"coalesce(completion_tokens,0) <= {int(cfg.get('probe_max_tokens', 16))}"]
    if cfg.get("probe_aliases"):
        names = ",".join(quote(a) for a in cfg["probe_aliases"])
        parts.append(f"coalesce(metadata->>'user_api_key_alias','') IN ({names})")
    return "(" + " OR ".join(parts) + ")"


def node_sql(node_cfg):
    parts = [f"starts_with(api_base, {quote(b)})" for b in node_cfg.get("api_bases", [])]
    return "(" + " OR ".join(parts) + ")" if parts else "false"


def psql(cfg, sql):
    done = subprocess.run(cfg["litellm_psql"], input="SET default_transaction_read_only = on;\n" + sql,
                          capture_output=True, text=True, timeout=120)
    if done.returncode or "ERROR" in done.stderr:
        raise RuntimeError("LiteLLM query failed: " + done.stderr.strip()[:200])
    return [line.split("|") for line in done.stdout.splitlines() if line and line != "SET"]


def tokens(cfg, node_cfg, start, end):
    probe = probe_sql(cfg)
    row = psql(cfg, f"""SELECT count(*), count(*) FILTER (WHERE {probe}),
 coalesce(sum(prompt_tokens) FILTER (WHERE NOT {probe}),0),
 coalesce(sum(completion_tokens) FILTER (WHERE NOT {probe}),0)
 FROM "LiteLLM_SpendLogs"
 WHERE {node_sql(node_cfg)} AND coalesce(status,'success') <> 'failure'
 AND "startTime" >= to_timestamp({int(start)}) AT TIME ZONE 'UTC'
 AND "startTime" <  to_timestamp({int(end)}) AT TIME ZONE 'UTC';""")[-1]
    return dict(zip(("requests", "probes", "prompt", "completion"), map(int, row)))


def cost_summary(hours, idle_w, rate):
    """hours: [(hour_start, wh, covered_s)] -> energy, total cost, cost above idle."""
    wh = sum(h[1] for h in hours)
    usd = sum(h[1] / 1000 * usd_per_kwh(rate, h[0]) for h in hours)
    marginal = sum(max(0.0, h[1] - idle_w * h[2] / 3600) / 1000 * usd_per_kwh(rate, h[0])
                   for h in hours)
    return {"wh": wh, "usd": usd, "marginal_usd": marginal,
            "covered_s": sum(h[2] for h in hours)}


def per_million(amount, count):
    return round(amount / count * 1e6, 4) if count else None


def push_gatus(cfg, ok, error=""):
    if not cfg.get("gatus_key"):
        return
    query = urllib.parse.urlencode({"success": str(ok).lower(), "error": error[:200]})
    req = urllib.request.Request(
        f"{cfg['gatus_url']}/api/v1/endpoints/{cfg['gatus_key']}/external?{query}",
        method="POST", headers={"Authorization": "Bearer " + credential("gatus")[0]})
    urllib.request.urlopen(req, timeout=10).close()


def report(cfg, hours_back, now=None):
    now = now or time.time()
    end = int(now // 3600) * 3600
    start = end - hours_back * 3600
    out, problems = {}, []
    with closing(open_db(cfg["db"])) as db:
        rollup(db, cfg, now)
        for node, node_cfg in cfg["node"].items():
            hours = db.execute("SELECT hour,wh,covered_s FROM hour WHERE node=? AND hour>=? AND hour<?",
                               (node, start, end)).fetchall()
            r = cost_summary(hours, node_cfg.get("idle_w", 0.0), cfg["rate"])
            t = tokens(cfg, node_cfg, start, end)
            coverage = r.pop("covered_s") / (hours_back * 3600)
            # ratios over partly measured energy would understate cost, so print none
            n = t["completion"] if coverage >= cfg.get("min_coverage", 0.9) else 0
            r.update(t, scope=node_cfg.get("scope", "wall"), coverage=round(coverage, 3),
                     usd_per_m_amortized=per_million(r["usd"], n),
                     usd_per_m_marginal=per_million(r["marginal_usd"], n),
                     kwh_per_m=per_million(r["wh"] / 1000, n))
            out[node] = r
            last = db.execute("SELECT max(ts) FROM sample WHERE node=?", (node,)).fetchone()[0]
            asleep = os.path.exists(os.path.join(cfg.get("state_dir", "/var/lib/nodesleep"),
                                                 node + ".asleep"))
            if not asleep and (last is None or now - last > 600):
                problems.append(f"{node}: no sample for 10 min")
    review_by = cfg["rate"].get("review_by")
    if review_by and datetime.fromtimestamp(now).strftime("%Y-%m-%d") >= review_by:
        print(f"WARNING: electricity rates were due for review on {review_by}", file=sys.stderr)
    return out, problems


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("-c", "--config", required=True)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("sample")
    rep = sub.add_parser("report")
    rep.add_argument("--hours", type=int, default=24)
    rep.add_argument("--no-push", action="store_true")
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    if args.cmd == "sample":
        asyncio.run(sample(cfg))
        return 0
    try:
        out, problems = report(cfg, args.hours)
    except Exception as exc:
        if not args.no_push:
            push_gatus(cfg, False, f"report failed: {type(exc).__name__}")
        raise
    print(json.dumps(out, indent=2))
    for problem in problems:
        print(problem, file=sys.stderr)
    if not args.no_push:
        push_gatus(cfg, not problems, "; ".join(problems))
    return 1 if problems and args.no_push else 0


if __name__ == "__main__":
    sys.exit(main())
