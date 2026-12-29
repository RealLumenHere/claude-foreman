#!/usr/bin/env python3
"""nodesleep: power off an idle node, never one that is locked, claimed or busy.

  nodesleep.py -c CONFIG run [--arm]   one pass over nodes with sleep = true (dry-run unless --arm)
  nodesleep.py -c CONFIG wake NODE     drop the asleep marker and run the node's wake command

Every check fails closed: an error or an unreadable value means "stay awake".
Jobs that use a node must hold `node:<name>` (wq ticket subsystem, or `slock acquire`).
"""
import argparse
import contextlib
import os
import re
import sqlite3
import subprocess
import sys
import time

import powerwatt as pw

HOLDER = "nodesleep"
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5"]
# Runs on the node. A failing probe leaves its value empty, which counts as busy.
FACTS_SH = r"""
echo uptime=$(cut -d. -f1 /proc/uptime)
echo load5=$(cut -d" " -f2 /proc/loadavg)
echo gpu=$(cat /sys/class/drm/card*/device/gpu_busy_percent 2>/dev/null | sort -rn | head -1)
echo logins=$(who | grep -cE "pts/|tty")   # no-tty sessions include this check itself
echo inhibitors=$(systemd-inhibit --list --no-pager --no-legend | grep shutdown | grep -cw block)
echo holds=$(ls /var/lib/nodesleep/STAY_AWAKE /var/lib/nodesleep/THERMAL_HOLD 2>/dev/null | wc -l)
echo models=$(curl -sf -m 3 http://127.0.0.1:11434/api/ps | python3 -c 'import json,sys;print(len(json.load(sys.stdin)["models"]))')
"""


def blockers(facts, limits):
    """Reasons to stay awake. A missing or non-numeric fact is itself a reason."""
    rules = {
        "uptime": lambda v: v < limits.get("min_uptime_s", 900),
        "load5": lambda v: v > limits.get("max_load5", 0.5),
        "gpu": lambda v: v > limits.get("max_gpu_pct", 5),
        "logins": lambda v: v > 0,
        "inhibitors": lambda v: v > 0,
        "holds": lambda v: v > 0,
        "models": lambda v: v > 0,
    }
    why = []
    for key, busy in rules.items():
        try:
            value = float(facts[key])
        except (KeyError, ValueError):
            why.append(f"{key}=unknown")
            continue
        if busy(value):
            why.append(f"{key}={facts[key]}")
    return why


def node_facts(nc):
    done = subprocess.run(SSH + [nc["ssh"], "sh -s"], input=FACTS_SH,
                          capture_output=True, text=True, timeout=60)
    if done.returncode:
        raise RuntimeError(f"ssh exit {done.returncode}")
    return dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line)


def claimed_tasks(queue_db, node):
    """Claimed wq tickets naming the node in title or subsystems (read-only open)."""
    word = re.compile(rf"(?<![\w-]){re.escape(node)}(?![\w-])", re.I)
    with contextlib.closing(sqlite3.connect(f"file:{queue_db}?mode=ro", uri=True,
                                            timeout=10)) as db:
        rows = db.execute("SELECT id, coalesce(title,''), coalesce(subsystems,'') "
                          "FROM tasks WHERE status='claimed'").fetchall()
    return [tid for tid, title, subs in rows if word.search(title) or word.search(subs)]


def recent_requests(cfg, nc):
    minutes = int(nc.get("idle_minutes", 30))
    return int(pw.psql(cfg, f"""SELECT count(*) FROM "LiteLLM_SpendLogs"
 WHERE {pw.node_sql(nc)} AND NOT {pw.probe_sql(cfg)}
 AND "startTime" > (now() AT TIME ZONE 'UTC') - interval '{minutes} minutes';""")[-1][0])


def evaluate(cfg, node, nc):
    try:
        count = recent_requests(cfg, nc)
        if count:
            return [f"litellm: {count} recent requests"]
        tickets = claimed_tasks(cfg["queue_db"], node)
        if tickets:
            return ["wq claimed: " + ",".join(f"#{t}" for t in tickets)]
        return blockers(node_facts(nc), nc)
    except Exception as exc:
        return [f"check failed: {type(exc).__name__}: {exc}"]


def slock(cfg, verb, scope, *extra):
    argv = [cfg.get("slock", "/home/lumen/bin/slock"), verb, scope, "--holder", HOLDER, *extra]
    return subprocess.run(argv, capture_output=True, text=True, timeout=60).returncode


@contextlib.contextmanager
def node_locks(cfg, node):
    """Yields True only if both scopes were taken. slock refuses if anyone else holds one."""
    held = []
    try:
        for scope in (f"node:{node}", node):
            if slock(cfg, "acquire", scope, "--ttl", "10m", "--note", "power-off") != 0:
                break
            held.append(scope)
        yield len(held) == 2
    finally:
        for scope in held:
            slock(cfg, "release", scope)


def reachable(nc):
    return subprocess.run(["ping", "-c1", "-W2", nc["address"]],
                          capture_output=True).returncode == 0


def wait_down(nc, timeout=120):
    misses, deadline = 0, time.monotonic() + timeout
    while time.monotonic() < deadline:
        misses = 0 if reachable(nc) else misses + 1
        if misses >= 3:
            return True
        time.sleep(3)
    return False


def power_off(nc):
    # --check-inhibitors=yes: logind refuses if something on the node is blocking shutdown
    subprocess.run(SSH + [nc["ssh"], "sudo -n /usr/bin/systemctl poweroff --check-inhibitors=yes"],
                   stdin=subprocess.DEVNULL, capture_output=True, timeout=60)


def forget(path):
    with contextlib.suppress(FileNotFoundError):
        os.remove(path)


def bump(path):
    try:
        with open(path) as f:
            count = int(f.read() or 0) + 1
    except (FileNotFoundError, ValueError):
        count = 1
    with open(path, "w") as f:
        f.write(str(count))
    return count


def pass_node(cfg, node, nc, arm):
    state = cfg.get("state_dir", "/var/lib/nodesleep")
    marker, counter = os.path.join(state, node + ".asleep"), os.path.join(state, node + ".idle")
    if os.path.exists(marker):
        if time.time() - os.path.getmtime(marker) > 180 and reachable(nc):
            forget(marker)                   # something else woke it
            forget(counter)
            return "awake: woke externally"
        return "asleep"
    why = evaluate(cfg, node, nc)
    if why:
        forget(counter)
        return "awake: " + "; ".join(why)
    count, need = bump(counter), nc.get("passes", 5)
    if count < need:
        return f"idle {max(count, 0)}/{need}"
    with node_locks(cfg, node) as locked:
        if not locked:
            forget(counter)
            return "awake: slock held by someone else"
        why = evaluate(cfg, node, nc)        # re-check while holding the lock
        if why:
            forget(counter)
            return "awake: " + "; ".join(why)
        if not arm:
            return "DRY-RUN: would power off"
        open(marker, "w").close()            # first, so probes and monitors stand down
        try:
            power_off(nc)
            down = wait_down(nc)
        except BaseException:
            forget(marker)
            raise
        if not down:
            forget(marker)
            with open(counter, "w") as f:
                f.write("-60")               # about an hour of passes before the next try
            return "ERROR: still up after poweroff"
        forget(counter)
        return "powered off"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("-c", "--config", required=True)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run").add_argument("--arm", action="store_true")
    sub.add_parser("wake").add_argument("node")
    args = ap.parse_args(argv)
    cfg = pw.load_config(args.config)
    state = cfg.get("state_dir", "/var/lib/nodesleep")
    if args.cmd == "wake":
        nc = cfg["node"][args.node]
        subprocess.run(nc["wake"], stdin=subprocess.DEVNULL, check=True, timeout=30)
        forget(os.path.join(state, args.node + ".asleep"))
        forget(os.path.join(state, args.node + ".idle"))
        return 0
    status = 0
    for node, nc in cfg["node"].items():
        if not nc.get("sleep"):
            continue
        result = pass_node(cfg, node, nc, args.arm)
        print(f"{node}: {result}")
        status = 1 if result.startswith("ERROR") else status
    return status


if __name__ == "__main__":
    sys.exit(main())
