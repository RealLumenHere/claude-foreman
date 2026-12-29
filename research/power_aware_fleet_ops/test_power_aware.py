"""Hermetic tests: no plug, no network, no live queue. Run: python3 -m unittest -v (from this dir)."""
import asyncio
import os
import socket
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import datetime
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nodesleep as ns  # noqa: E402
import powerwatt as pw  # noqa: E402

RATE = {"timezone": "America/Los_Angeles", "summer_months": [6, 7, 8, 9],
        "peak_hours": [16, 17, 18, 19, 20],
        "summer": {"peak": 0.5, "offpeak": 0.4}, "winter": {"peak": 0.3, "offpeak": 0.2}}
IDLE = {"uptime": "4000", "load5": "0.02", "gpu": "0", "logins": "0",
        "inhibitors": "0", "holds": "0", "models": "0"}


def at(month, hour):
    return datetime(2026, month, 15, hour, tzinfo=ZoneInfo("America/Los_Angeles")).timestamp()


class Energy(unittest.TestCase):
    def test_constant_load_one_hour(self):
        samples = [(7200 + i * 15, 100.0) for i in range(241)]
        joules, covered = pw.integrate(samples, 60)[7200]
        self.assertAlmostEqual(joules / 3600, 100.0)
        self.assertEqual(covered, 3600)

    def test_split_on_hour_and_gap_not_bridged(self):
        out = pw.integrate([(3590, 100.0), (3610, 100.0), (9000, 100.0)], 60)
        self.assertEqual(out, {0: [1000.0, 10], 3600: [1000.0, 10]})

    def test_time_of_use(self):
        self.assertEqual(pw.usd_per_kwh(RATE, at(7, 17)), 0.5)
        self.assertEqual(pw.usd_per_kwh(RATE, at(7, 21)), 0.4)
        self.assertEqual(pw.usd_per_kwh(RATE, at(12, 16)), 0.3)

    def test_marginal_is_above_idle_only(self):
        r = pw.cost_summary([(at(12, 3), 131.0, 3600), (at(12, 4), 31.0, 3600)], 31.0, RATE)
        self.assertAlmostEqual(r["usd"], 0.162 * 0.2)
        self.assertAlmostEqual(r["marginal_usd"], 0.1 * 0.2)

    def test_no_tokens_means_no_ratio(self):
        self.assertIsNone(pw.per_million(1.0, 0))

    def test_sql_values_are_checked(self):
        with self.assertRaises(ValueError):
            pw.node_sql({"api_bases": ["x'; drop table t; --"]})


class Sampler(unittest.TestCase):
    def test_backoff_after_failure(self):
        class Dead:
            calls = 0

            async def watts(self):
                self.calls += 1
                raise OSError("no route")

        meter, state, db = Dead(), {}, sqlite3.connect(":memory:")
        for now in (0.0, 1.0, 11.0):
            asyncio.run(pw.poll("n", meter, db, state, now))
        db.close()
        self.assertEqual(meter.calls, 2)

    def test_end_to_end_with_systemd_notify(self):
        with tempfile.TemporaryDirectory() as d:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            sock.bind(os.path.join(d, "notify"))
            sock.settimeout(5)
            cfg = {"db": os.path.join(d, "p.db"), "interval_s": 0.05,
                   "node": {"n": {"meter": "command", "command": ["echo", "42000000"],
                                  "scale": 1e-6}}}

            async def run_briefly():
                with self.assertRaises(asyncio.TimeoutError):
                    await asyncio.wait_for(pw.sample(cfg), 0.5)

            with mock.patch.dict(os.environ, {"NOTIFY_SOCKET": sock.getsockname()}):
                asyncio.run(run_briefly())
            self.assertEqual(sock.recv(64), b"READY=1")
            self.assertEqual(sock.recv(64), b"WATCHDOG=1")
            sock.close()
            db = sqlite3.connect(cfg["db"])
            self.assertEqual(db.execute("SELECT DISTINCT watts FROM sample").fetchall(), [(42.0,)])
            db.close()


class Report(unittest.TestCase):
    def test_low_coverage_prints_no_ratio(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = {"db": os.path.join(d, "p.db"), "state_dir": d, "rate": RATE, "node": {"n": {}}}
            fake = {"requests": 1, "probes": 0, "prompt": 1, "completion": 100}
            with mock.patch.object(pw, "tokens", return_value=fake):
                out, problems = pw.report(cfg, 24, now=at(7, 12))
            self.assertIsNone(out["n"]["usd_per_m_amortized"])
            self.assertEqual(problems, ["n: no sample for 10 min"])


class Gate(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.cfg = {"state_dir": self.dir.name}
        self.nc = {"passes": 2, "address": "192.0.2.1"}
        self.marker = os.path.join(self.dir.name, "n.asleep")

    def passes(self, arm, locked=True, why=(), down=True, n=2):
        with mock.patch.object(ns, "evaluate", return_value=list(why)), \
             mock.patch.object(ns, "slock", return_value=0 if locked else 1) as lock, \
             mock.patch.object(ns, "power_off") as off, \
             mock.patch.object(ns, "wait_down", return_value=down):
            results = [ns.pass_node(self.cfg, "n", self.nc, arm) for _ in range(n)]
        return results, off, lock

    def test_needs_consecutive_passes_and_is_dry_run_by_default(self):
        results, off, _ = self.passes(arm=False)
        self.assertEqual(results, ["idle 1/2", "DRY-RUN: would power off"])
        off.assert_not_called()

    def test_lock_holder_blocks_power_off(self):
        results, off, _ = self.passes(arm=True, locked=False)
        self.assertIn("slock held", results[-1])
        off.assert_not_called()

    def test_busy_never_takes_lock(self):
        results, off, lock = self.passes(arm=True, why=["gpu=90"])
        self.assertEqual(results[-1], "awake: gpu=90")
        lock.assert_not_called()
        off.assert_not_called()

    def test_armed_happy_path_leaves_marker(self):
        results, off, lock = self.passes(arm=True)
        self.assertEqual(results[-1], "powered off")
        off.assert_called_once()
        self.assertTrue(os.path.exists(self.marker))
        self.assertEqual([c.args[1] for c in lock.call_args_list], ["acquire"] * 2 + ["release"] * 2)

    def test_refused_power_off_clears_marker(self):
        results, off, _ = self.passes(arm=True, down=False, n=5)
        self.assertTrue(results[1].startswith("ERROR"))
        off.assert_called_once()             # cooling down, no retry loop
        self.assertFalse(os.path.exists(self.marker))

    def test_unknown_fact_fails_closed(self):
        self.assertEqual(ns.blockers(IDLE, {}), [])
        self.assertEqual(ns.blockers({**IDLE, "models": ""}, {}), ["models=unknown"])

    def test_any_error_keeps_node_awake(self):
        with mock.patch.object(ns, "recent_requests", side_effect=RuntimeError("db down")):
            self.assertIn("check failed", ns.evaluate({}, "n", {})[0])

    def test_claimed_ticket_is_seen(self):
        path = os.path.join(self.dir.name, "q.db")
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE tasks(id, title, subsystems, status)")
        db.executemany("INSERT INTO tasks VALUES(?,?,?,?)",
                       [(1, "bench", "node:nun1", "claimed"), (2, "nun1 rebuild", "", "claimed"),
                        (3, "x", "nun1", "done"), (4, "nun10 thing", "", "claimed")])
        db.commit()
        db.close()
        self.assertEqual(ns.claimed_tasks(path, "nun1"), [1, 2])


class Yaml(unittest.TestCase):
    def test_duplicate_key_is_rejected(self):
        try:
            import yamlstrict
        except ImportError:
            self.skipTest("PyYAML not installed")
        with tempfile.TemporaryDirectory() as d:
            good, bad = os.path.join(d, "g.yaml"), os.path.join(d, "b.yaml")
            with open(good, "w") as f:
                f.write("endpoints:\n  - name: a\n    alerts: [{type: ntfy}]\n")
            with open(bad, "w") as f:
                f.write("endpoints:\n  - name: a\n    alerts: []\n    alerts: []\n")
            self.assertEqual(yamlstrict.main([good]), 0)
            self.assertEqual(yamlstrict.main([bad]), 1)


if __name__ == "__main__":
    unittest.main()
