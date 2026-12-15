import os
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sportsodds.history import Sport, summarize
from sportsodds.session_policy import AccessTier, ConnectionType, Profile, Session
from sportsodds.store import Store

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


class QuotaTests(unittest.TestCase):
    def setUp(self):
        self.s = Store()
        self.addCleanup(self.s.close)

    def test_fail_closed_defaults(self):
        self.assertFalse(self.s.reserve("unknown", "acct", "2026-12"))
        for args in ((False, True, 10), (True, False, 10), (True, True, None)):
            self.s.configure_quota("p", "acct", *args)
            self.assertFalse(self.s.reserve("p", "acct", "2026-12"))
        self.assertEqual(self.s.used("p", "acct", "2026-12"), 0)
        with self.assertRaises(ValueError):
            self.s.configure_quota("p", "", True, True, 10)

    def test_limit_periods_and_scopes(self):
        self.s.configure_quota("p", "acct-a", True, True, 3)
        self.s.configure_quota("p", "acct-b", True, True, 1)
        self.assertTrue(self.s.reserve("p", "acct-a", "2026-12", 2))
        self.assertFalse(self.s.reserve("p", "acct-a", "2026-12", 2))
        self.assertTrue(self.s.reserve("p", "acct-a", "2026-12", 1))
        self.assertFalse(self.s.reserve("p", "acct-a", "2026-12", 1))
        self.assertEqual(self.s.used("p", "acct-a", "2026-12"), 3)
        # Separate billing scopes are independent; exhaustion never spills over.
        self.assertTrue(self.s.reserve("p", "acct-b", "2026-12", 1))
        self.assertEqual(self.s.used("p", "acct-a", "2026-12"), 3)
        self.assertTrue(self.s.reserve("p", "acct-a", "2027-01", 3))
        for bad in (0, -1, True, 1.0):
            self.assertFalse(self.s.reserve("p", "acct-a", "2027-02", bad))
        with self.assertRaises(ValueError):
            self.s.configure_quota("p", "acct-a", True, True, -1)
        b = self.s.budget("p", "acct-a", "2026-12")
        self.assertEqual((b.enabled, b.monthly_limit, b.used), (True, 3, 3))
        self.assertFalse(self.s.budget("p", "missing", "2026-12").enabled)

    def test_concurrent_reservations_never_exceed_limit(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "q.sqlite")
            setup = Store(path)
            setup.configure_quota("p", "acct", True, True, 25)
            setup.close()
            granted = []
            lock = threading.Lock()

            def worker():
                s = Store(path)
                n = sum(s.reserve("p", "acct", "2026-12") for _ in range(10))
                s.close()
                with lock:
                    granted.append(n)

            threads = [threading.Thread(target=worker) for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            check = Store(path)
            self.assertEqual(sum(granted), 25)
            self.assertEqual(check.used("p", "acct", "2026-12"), 25)
            check.close()


def profile(pid="prof", tenant="t1", **kw):
    args = dict(provider_id="balldontlie", connection_type=ConnectionType.API, tier=AccessTier.FREE,
                credential_ref="vault://t1/bdl", quota_subject="acct", enabled=True,
                terms_verified=True, operations=frozenset({"player_stats"})) | kw
    return Profile(pid, tenant, **args)


class SessionProfileTests(unittest.TestCase):
    def setUp(self):
        self.s = Store()
        self.addCleanup(self.s.close)

    def test_round_trip_and_revocation(self):
        p = profile(operations=frozenset({"a", "b"}))
        self.s.save_profile(p)
        self.assertEqual(self.s.load_profile("prof"), p)
        self.s.save_session(Session("s1", "t1", frozenset({"prof"}), True))
        self.assertEqual(self.s.load_session("s1"), Session("s1", "t1", frozenset({"prof"}), True))
        self.s.save_session(Session("s1", "t1", frozenset(), True))
        self.assertEqual(self.s.load_session("s1").profile_ids, frozenset())
        self.s.save_profile(profile(enabled=False))
        self.assertFalse(self.s.load_profile("prof").enabled)
        self.assertIsNone(self.s.load_profile("nope"))
        self.assertIsNone(self.s.load_session("nope"))

    def test_tenant_isolation(self):
        self.s.save_profile(profile())
        self.s.save_profile(profile("other", tenant="t2"))
        with self.assertRaises(ValueError):
            self.s.save_session(Session("s1", "t1", frozenset({"other"}), True))
        with self.assertRaises(ValueError):
            self.s.save_session(Session("s1", "t1", frozenset({"missing"}), True))
        self.assertIsNone(self.s.load_session("s1"))  # rejected atomically
        with self.assertRaises(ValueError):
            self.s.save_profile(profile(tenant="t2"))
        self.s.save_session(Session("s1", "t1", frozenset({"prof"}), True))
        with self.assertRaises(ValueError):
            self.s.save_session(Session("s1", "t2", frozenset(), True))

    def test_invalid_values_rejected(self):
        for kw in (dict(operations=frozenset({"a\nb"})), dict(operations=frozenset({""})),
                   dict(connection_type="shell"), dict(tier="free-ish")):
            with self.assertRaises(ValueError):
                self.s.save_profile(profile(**kw))
        with self.assertRaises(sqlite3.IntegrityError):
            self.s.save_profile(profile(pid=""))


class IngestionTests(unittest.TestCase):
    def setUp(self):
        s = self.s = Store()
        self.addCleanup(s.close)
        s.add_team("T1", Sport.NBA, "One")
        s.add_team("T2", Sport.NBA, "Two")
        s.add_team("M1", Sport.MLB, "Nine")
        s.add_player("P1", Sport.NBA, "Player One")
        s.add_player("B1", Sport.MLB, "Batter One")
        for i in range(16):
            s.add_game(f"g{i}", Sport.NBA, "2026-27", NOW - timedelta(days=i + 1), "T1", "T2")

    def test_reference_validation(self):
        with self.assertRaises(ValueError):
            self.s.add_game("x", Sport.NBA, "2026-27", NOW, "T1", "M1")
        with self.assertRaises(ValueError):
            self.s.add_game("x", Sport.NBA, "2026-27", NOW.replace(tzinfo=None), "T1", "T2")
        with self.assertRaises(sqlite3.IntegrityError):
            self.s.add_game("x", Sport.NBA, "2026-27", NOW, "T1", "T1")

    def test_direct_statistic_reads_reject_a_future_instant(self):
        self.assert_corrupt_selected_statistic_refused("2026-11-30T23:59:00.000000-01:00", "10")

    def test_direct_statistic_reads_reject_offset_that_misranks_an_older_value(self):
        # Lexically later than the valid 23:50 UTC row, but actually 22:59 UTC.
        self.assert_corrupt_selected_statistic_refused("2026-11-30T23:59:00.000000+01:00", "10")

    def test_direct_statistic_reads_reject_lossy_timestamp_even_for_missing_value(self):
        self.assert_corrupt_selected_statistic_refused("2026-11-30T23:59:00.0000009+00:00", None)

    def test_direct_statistic_reads_reject_nonfinite_values(self):
        self.assert_corrupt_selected_statistic_refused(
            (NOW - timedelta(minutes=1)).isoformat(timespec="microseconds"), "Infinity")

    def assert_corrupt_selected_statistic_refused(self, retrieved, value):
        self.s.record_fetch("fixture", "baseline", NOW - timedelta(minutes=10),
                            [("P1", "g0", "pts", Decimal("7"))])
        self.assertEqual(self.s.latest_value("P1", "g0", "pts", NOW)[0], Decimal("7"))
        with self.s._tx():
            fetch = self.s.db.execute(
                "INSERT INTO fetches (provider_id, source_ref, retrieved_at) VALUES (?, ?, ?)",
                ("fixture", "selected", retrieved)).lastrowid
            self.s.db.execute("INSERT INTO observations VALUES (?, ?, ?, ?, ?)",
                              ("P1", "g0", "pts", value, fetch))
        with self.assertRaisesRegex(ValueError, "invalid stored statistic"):
            self.s.latest_value("P1", "g0", "pts", NOW)
        with self.assertRaisesRegex(ValueError, "invalid stored statistic"):
            self.s.observations("P1", "pts", "2026-27", NOW)

    def test_line_does_not_use_retrieval_offset_that_misranks_an_older_capture(self):
        self.assert_corrupt_selected_line_refused(
            "2026-11-30T23:59:00.000000+01:00", "2026-11-30T22:58:00.000000+00:00",
        )

    def test_line_does_not_round_market_time_down_to_retrieval(self):
        self.assert_corrupt_selected_line_refused(
            "2026-11-30T23:59:00.000000+00:00", "2026-11-30T23:59:00.0000009+00:00",
        )

    def assert_corrupt_selected_line_refused(self, retrieved, observed):
        self.s.record_lines("fixture", "baseline-line", NOW - timedelta(minutes=10),
                            [("P1", "g0", "pts", Decimal("7.5"))])
        self.assertEqual(self.s.latest_line("P1", "g0", "pts", NOW)[0], Decimal("7.5"))
        with self.s._tx():
            fetch = self.s.db.execute(
                "INSERT INTO fetches (provider_id, source_ref, retrieved_at) VALUES (?, ?, ?)",
                ("fixture", "selected-line", retrieved)).lastrowid
            self.s.db.execute(
                "INSERT INTO line_snapshots (player_id, game_id, metric, line, fetch_id, observed_at) "
                "VALUES (?, ?, ?, ?, ?, ?)", ("P1", "g0", "pts", "15.5", fetch, observed),
            )
        with self.assertRaisesRegex(ValueError, "invalid stored line chronology"):
            self.s.latest_line("P1", "g0", "pts", NOW)

    def test_fetch_rejects_bad_rows_atomically(self):
        for rows in ([("B1", "g0", "pts", Decimal(1))],
                     [("P1", "g0", "pts", Decimal("NaN"))],
                     [("P1", "g0", "pts", 1.5)],
                     [("P1", "g0", "", Decimal(1))],
                     [("P1", "g1", "pts", Decimal(1)), ("P1", "nope", "pts", Decimal(1))]):
            with self.assertRaises(ValueError):
                self.s.record_fetch("prov", "ref", NOW, rows)
        with self.assertRaises(ValueError):
            self.s.record_fetch("prov", "", NOW, [])
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 0)
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM fetches").fetchone()[0], 0)

    def test_latest_value_point_in_time_and_provenance(self):
        f1 = self.s.record_fetch("prov", "box/1", NOW - timedelta(hours=5),
                                 [("P1", f"g{i}", "pts", Decimal("20")) for i in range(15)])
        f2 = self.s.record_fetch("prov", "box/2-correction", NOW - timedelta(hours=1),
                                 [("P1", "g0", "pts", Decimal("8.5")), ("P1", "g1", "pts", None)])
        latest = {o.game_id: (o.value, fid) for o, fid in self.s.observations("P1", "pts", "2026-27", NOW)}
        self.assertEqual(latest["g0"], (Decimal("8.5"), f2))
        self.assertEqual(latest["g1"], (None, f2))
        self.assertEqual(latest["g2"], (Decimal("20"), f1))
        before = {o.game_id: o.value for o, _ in
                  self.s.observations("P1", "pts", "2026-27", NOW - timedelta(hours=2))}
        self.assertEqual(before["g0"], Decimal("20"))
        # Games on/after the cutoff are excluded (no look-ahead).
        early = self.s.observations("P1", "pts", "2026-27", NOW - timedelta(days=10, hours=-1))
        self.assertTrue(all(o.played_at < NOW - timedelta(days=9) for o, _ in early))
        summary = summarize(Sport.NBA, [o for o, _ in self.s.observations("P1", "pts", "2026-27", NOW)],
                            Decimal("10.5"), NOW)[15]
        self.assertEqual((summary.above, summary.below, summary.missing), (13, 1, 1))

    def test_append_only(self):
        self.s.record_fetch("prov", "ref", NOW, [("P1", "g0", "pts", Decimal(1))])
        for sql in ("UPDATE observations SET value = '2'", "DELETE FROM observations",
                    "UPDATE fetches SET source_ref = 'x'", "DELETE FROM fetches"):
            with self.assertRaises(sqlite3.IntegrityError):
                self.s.db.execute(sql)

    def test_mixed_offsets_order_correctly(self):
        est = timezone(timedelta(hours=-5))
        self.s.record_fetch("prov", "a", datetime(2026, 11, 30, 20, tzinfo=est),  # 01:00Z Dec 1
                            [("P1", "g0", "pts", Decimal(1))])
        self.s.record_fetch("prov", "b", datetime(2026, 12, 1, 0, 30, tzinfo=timezone.utc),
                            [("P1", "g0", "pts", Decimal(2))])
        (o, _), = self.s.observations("P1", "pts", "2026-27", NOW + timedelta(hours=2))
        self.assertEqual(o.value, Decimal(1))


if __name__ == "__main__":
    unittest.main()
