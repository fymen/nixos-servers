import datetime
import importlib.util
import os
import sqlite3
import unittest
from pathlib import Path

source = Path(os.environ.get("RELAY_MONITOR", Path(__file__).resolve().parents[1] / "system/relay-monitor/monitor.py"))
spec = importlib.util.spec_from_file_location("relay_monitor", source)
monitor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(monitor)


class RelayTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        monitor.init(self.db)
        self.now = int(datetime.datetime(2026, 12, 1, tzinfo=monitor.ZONE).timestamp())

    def record(self, offset, up, down, epoch="one"):
        sample = {"websocket": [up, down], "client-1": [up, down], "reality": [0, 0]}
        return monitor.record(self.db, self.now + offset, epoch, sample, {"client-1"})

    def test_reset_and_restart(self):
        self.assertEqual(self.record(0, 1000, 2000), [0, 0])
        self.assertEqual(self.record(10, 1010, 2020), [1, 2])
        self.record(20, 5, 6)
        self.record(30, 9, 10, "two")
        report = monitor.report(self.db, self.now + 30)
        self.assertEqual(report["today"]["websocket"], [24, 36])
        self.assertEqual(report["hours"][-1][1:], [24, 36])
        self.assertEqual(report["days"][-1][1:], [24, 36])
        self.assertEqual(report["seen"], {"client-1": self.now + 30})

    def test_midnight(self):
        self.record(-20, 10, 10)
        self.record(-10, 20, 20)
        self.record(0, 25, 22)
        r = monitor.report(self.db, self.now)
        self.assertEqual(r["month"]["websocket"], [5, 2])
        self.assertEqual(r["today"], r["month"])
        self.assertEqual(r["days"][-2][1:], [10, 10])
        self.assertEqual(r["days"][-3][1:], [None, None])

    def test_only_public_labels(self):
        data = {"stat": [
            {"name": "user>>>client-1>>>traffic>>>downlink", "value": "19"},
            {"name": "inbound>>>websocket>>>traffic>>>uplink"},
            {"name": "user>>>private>>>traffic>>>uplink", "value": 200},
        ]}
        totals, active = monitor.counters(data, {"users": ["user>>>client-1>>>online", "private"]})
        self.assertEqual(active, {"client-1"})
        self.assertEqual(totals, {"client-1": [None, 19], "websocket": [0, None]})
        self.assertEqual(monitor.counters({}, {})[1], set())

    def test_traffic_without_xray_online(self):
        def sample(offset, traffic):
            monitor.record(self.db, self.now + offset, "one",
                           {"client-1": traffic, "client-2": [1, 2]}, set())

        sample(0, [30, 40])
        self.assertEqual(monitor.presence(self.db, self.now, set())["online"], [])
        sample(10, [30, 41])
        sample(60, [30, 41])
        for age, online, idle in [(0, True, False), (60, True, False),
                                  (61, False, True), (300, False, True),
                                  (301, False, False)]:
            with self.subTest(age=age):
                result = monitor.presence(self.db, self.now + 10 + age, set())
                self.assertEqual(result, {"online": ["client-1"] if online else [],
                                          "idle": ["client-1"] if idle else []})
        sample(320, [31, 41])
        monitor.init(self.db)
        self.assertEqual(monitor.presence(self.db, self.now + 320, set())["online"], ["client-1"])

    def test_api_precedence_and_no_false_traffic(self):
        self.record(0, 10, 20)
        self.record(10, 10, 21)
        self.record(100, 10, 21)
        now = self.now + 100
        self.assertEqual(monitor.presence(self.db, now, {"client-1", "client-2"}),
                         {"online": ["client-1", "client-2"], "idle": []})
        self.assertEqual(monitor.presence(self.db, now, set()),
                         {"online": [], "idle": ["client-1"]})

    def test_lazy_account_counters(self):
        self.record(0, 100, 20)
        totals = {"client-2": [3, 17], "websocket": [103, 37]}
        monitor.record(self.db, self.now + 10, "one", totals, set())
        monitor.record(self.db, self.now + 20, "one", totals, set())
        report = monitor.report(self.db, self.now + 20)
        self.assertEqual(report["today"]["client-1"], [0, 0])
        self.assertEqual(report["today"]["client-2"], [3, 17])
        self.assertEqual(report["seen"]["client-2"], self.now + 10)

    def test_reality_only_host(self):
        from unittest.mock import patch

        stats = {"stat": [
            {"name": "inbound>>>reality>>>traffic>>>uplink", "value": "42"},
            {"name": "inbound>>>reality>>>traffic>>>downlink"},
            {"name": "inbound>>>websocket>>>traffic>>>uplink", "value": "9"},
        ]}
        with patch.object(monitor, "TAGS", ("reality",)):
            totals, _ = monitor.counters(stats, {})
            self.assertEqual(totals, {"reality": [42, 0]})
            monitor.record(self.db, self.now, "one", totals, set())
            self.assertEqual(monitor.record(self.db, self.now + 10, "one",
                                            {"reality": [62, 30]}, set()), [2, 3])
            self.assertEqual(monitor.report(self.db, self.now + 10)["today"],
                             {"reality": [20, 30]})

    def test_first_partial_sample_after_restart_keeps_zero_baseline(self):
        self.record(0, 1000, 2000)
        self.record(10, None, 10, "two")
        self.assertEqual(self.record(20, 5, 20, "two"), [0, 0])
        today = monitor.report(self.db, self.now + 20)["today"]
        self.assertEqual(today["websocket"], [5, 20])
        self.assertEqual(today["client-1"], [5, 20])

    def test_partial_samples_do_not_reset_either_direction(self):
        def sample(offset, up, down, epoch="one"):
            stats = {"stat": [{"name": "inbound>>>reality>>>traffic>>>" + key, "value": val}
                              for key, val in (("uplink", up), ("downlink", down)) if val is not None]}
            totals, active = monitor.counters(stats, {})
            return monitor.record(self.db, self.now + offset, epoch, totals, active)
        sample(0, 1000, 2000)
        sample(10, None, None)
        sample(20, None, 2020)
        sample(30, 1010, 2030)
        self.assertEqual(monitor.report(self.db, self.now + 30)["today"]["reality"], [10, 30])
        sample(40, 0, 0)
        sample(50, 5, 6)
        sample(60, 7, 8, "two")
        self.assertEqual(monitor.report(self.db, self.now + 60)["today"]["reality"], [22, 44])

    def test_partial_sample_crossing_midnight(self):
        for offset, up in [(-10, 100), (0, None), (10, 105)]:
            monitor.record(self.db, self.now + offset, "epoch", {"reality": [up, 42]}, set())
        self.assertEqual(monitor.report(self.db, self.now + 10)["today"]["reality"], [5, 0])
