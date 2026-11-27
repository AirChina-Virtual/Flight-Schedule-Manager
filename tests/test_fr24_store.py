"""fr24_store: upsert/accumulation, filters, targets, search index, read-only mode."""

import tempfile
import unittest
from pathlib import Path

from tests import _support as S  # noqa: F401  (sys.path)
from vcca import fr24_store as FS
from vcca.models import Priority, TargetKind, TargetState

def _row(i="a1", **kw):
    r = {k: None for k in ("id", "number", "callsign", "airline_icao", "origin_icao", "origin_iata", "dest_icao",
                           "dest_iata", "aircraft_code", "registration", "sched_dep", "sched_arr", "real_dep",
                           "real_arr", "status_live", "status_text", "status_generic")}
    r.update(id=i, number="CA1109", callsign="CCA1109", origin_icao="ZBAA", dest_icao="ZBXH",
             sched_dep=1793000000, sched_arr=1793005000)
    r.update(kw)
    return r


class _TmpStore(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.st = FS.FR24Store(Path(self._d.name) / "c.db")

    def tearDown(self):
        self.st.close()
        self._d.cleanup()


class UpsertTest(_TmpStore):
    def test_insert_update_unchanged_and_accumulate(self):
        s = self.st.upsert_rows([_row("a1"), _row("a2", sched_dep=1793086400)], source="flight:CA1109", seen_at=100)
        self.assertEqual((s.inserted, s.updated, s.unchanged), (2, 0, 0))
        # newer fetch: real times arrive, a2 not returned any more -> stays (history accumulates)
        s = self.st.upsert_rows([_row("a1", real_dep=1793000300, status_generic="Landed")], source="reg:B-1", seen_at=200)
        self.assertEqual((s.inserted, s.updated), (0, 1))
        s = self.st.upsert_rows([_row("a1", real_dep=1793000300, status_generic="landed")], source="reg:B-1", seen_at=300)
        self.assertEqual(s.unchanged, 1)
        self.assertEqual(self.st.count_rows(), 2)
        r = next(self.st.iter_rows(number="CA1109", since_ts=1793000000 - 1))
        self.assertEqual((r["id"], r["real_dep"], r["status_generic"]), ("a1", 1793000300, "landed"))
        self.assertEqual((r["first_seen"], r["last_seen"], r["source"]), (100, 300, "reg:B-1"))

    def test_older_observation_only_fills_nulls(self):
        self.st.upsert_rows([_row("a1", aircraft_code="A321", status_live=False)], source="new", seen_at=500)
        self.st.upsert_rows([_row("a1", aircraft_code="A320", registration="B-1", status_live=True)], source="old", seen_at=100)
        r = next(self.st.iter_rows())
        self.assertEqual((r["aircraft_code"], r["registration"], r["status_live"]), ("A321", "B-1", False))
        self.assertEqual((r["first_seen"], r["last_seen"], r["source"]), (100, 500, "new"))

    def test_newer_null_does_not_erase(self):
        self.st.upsert_rows([_row("a1", registration="B-1")], source="s", seen_at=1)
        self.st.upsert_rows([_row("a1", registration="")], source="s", seen_at=2)
        self.assertEqual(next(self.st.iter_rows())["registration"], "B-1")

    def test_synthetic_id(self):
        r = _row(None)
        sid = FS.synthetic_id(r)
        self.assertTrue(sid.startswith("nid:") and len(sid) == 20)
        self.assertEqual(sid, FS.synthetic_id(dict(r, callsign="cca1109")))      # case-insensitive
        self.assertNotEqual(sid, FS.synthetic_id(dict(r, sched_dep=1)))
        self.st.upsert_rows([r, dict(r)], source="s", seen_at=1)
        self.assertEqual([x["id"] for x in self.st.iter_rows()], [sid])

    def test_iter_rows_matches_row_conversion_and_shares_values(self):
        self.st.upsert_rows([_row("a1", registration="B-1", status_live=True, aircraft_code="A321"),
                             _row("a2", registration="B-1", sched_dep=1793086400)], source="flight:CA1109", seen_at=7)
        rows = list(self.st.iter_rows())
        ref = [FS._db_row_to_dict(r) for r in self.st.conn.execute("SELECT * FROM flight_rows ORDER BY fr24_id")]
        self.assertEqual(rows, ref)
        self.assertEqual([list(r) for r in rows], [list(r) for r in ref])                  # same key order
        self.assertIs(rows[0]["status_live"], True)
        self.assertIsNone(rows[1]["status_live"])
        for k in ("registration", "callsign", "origin_icao", "source", "first_seen"):     # one object per value
            self.assertIs(rows[0][k], rows[1][k], k)

    def test_filters(self):
        self.st.upsert_rows([_row("a1", registration="B-1"), _row("a2", callsign="CAO1109", registration="B-2",
                                                                 sched_dep=10, real_dep=None)], source="s", seen_at=1)
        self.assertEqual([r["id"] for r in self.st.iter_rows(reg="b-2")], ["a2"])
        self.assertEqual([r["id"] for r in self.st.iter_rows(callsign="CCA1109")], ["a1"])
        self.assertEqual([r["id"] for r in self.st.iter_rows(since_ts=1000)], ["a1"])
        self.assertEqual(len(list(self.st.iter_rows(number="CA1109", reg="B-1"))), 1)

    def test_iata_to_icao(self):
        self.st.upsert_rows([_row("a1", origin_iata="PEK", dest_iata="XIL")], source="s", seen_at=1)
        self.st.upsert_airport_info("ZSJA", "JGS", "Jinggangshan")
        m = self.st.iata_to_icao()
        self.assertEqual((m["PEK"], m["XIL"], m["JGS"]), ("ZBAA", "ZBXH", "ZSJA"))
        self.assertEqual(self.st.airport_info()["ZSJA"], ("JGS", "Jinggangshan"))


class TargetsLogMetaTest(_TmpStore):
    def test_targets_roundtrip(self):
        n = self.st.upsert_targets([TargetState("CA1", TargetKind.FLIGHT, Priority.P1, 5, "active", "x"),
                                    TargetState("B-1", TargetKind.REG)])
        self.assertEqual(n, 2)
        t = self.st.get_target("CA1", TargetKind.FLIGHT)
        self.assertEqual((t.priority, t.last_ok_at, t.last_state, t.kind), (Priority.P1, 5, "active", TargetKind.FLIGHT))
        self.assertEqual([t.query for t in self.st.iter_targets(TargetKind.REG)], ["B-1"])
        self.st.upsert_targets([TargetState("CA1", TargetKind.FLIGHT, Priority.P2, 9)])
        self.assertEqual(self.st.get_target("CA1", TargetKind.FLIGHT).priority, Priority.P2)
        # build writes tiers without fetch times: last_ok_at must survive, other columns update
        self.st.upsert_targets([TargetState("CA1", TargetKind.FLIGHT, Priority.P1, None, "sched_only", "WATCH_PLAN")])
        t = self.st.get_target("CA1", TargetKind.FLIGHT)
        self.assertEqual((t.priority, t.last_ok_at, t.last_state, t.reason), (Priority.P1, 9, "sched_only", "WATCH_PLAN"))
        self.assertEqual(self.st.delete_targets([("B-1", TargetKind.REG)]), 1)
        self.assertIsNone(self.st.get_target("B-1", TargetKind.REG))

    def test_fetch_log_and_stats(self):
        self.st.log_fetch("CA1", "flight", 100, 200, 3)
        self.st.log_fetch("CA1", "flight", 200, 500, 0, "HTTP 500")
        self.assertEqual(self.st.last_fetch("CA1", "flight")["error"], "HTTP 500")
        lf = self.st.last_fetches()[("CA1", "flight")]
        self.assertEqual((lf["last_ok_at"], lf["error"]), (100, "HTTP 500"))
        self.st.upsert_targets([TargetState("CA1", TargetKind.FLIGHT, Priority.P2, 100)])
        s = self.st.stats()
        self.assertEqual((s.last_fetch_at, s.fetches_by_kind, s.targets_by_priority, s.stale_targets),
                         (100, {"flight": 2}, {"P2": 1}, 1))
        self.st.set_meta("k", "v")
        self.assertEqual(self.st.get_meta("k"), "v")

    def test_readonly(self):
        self.st.upsert_rows([_row()], source="s", seen_at=1)
        self.st.close()
        ro = FS.FR24Store(Path(self._d.name) / "c.db", readonly=True)
        try:
            self.assertEqual(ro.count_rows(), 1)
            with self.assertRaises(Exception):
                ro.set_meta("x", "y")
        finally:
            ro.close()
        self.st = FS.FR24Store(Path(self._d.name) / "c.db")


if __name__ == "__main__":
    unittest.main()
