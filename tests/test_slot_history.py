"""Evidence capture on the existing FR24 requests, including read-only pre-R1 caches."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from tests import _support as S
from tests.test_fleet_pages import _page, _fleet_props, PageClient, _free_bucket
from tests.test_fr24_client import _client, _Resp
from vcca import fr24_client as client, fr24_fetch as fetch, fr24_store as store


class HistoryCapture(unittest.TestCase):
    def test_dated_first_cargo_page_survives_missing_schedules_and_hours_of_delay(self):
        day = 1733011200
        def cargo(sched, real):
            return {"aircraft":{"registration":"B-1"}, "identification":{"number":{"default":"CA1007"}},
                    "time":{"scheduled":{"departure":day+sched*3600 if sched is not None else None},
                            "real":{"departure":day+real*3600}}}
        # Actual departures 22:00, 18:00, 07:00; a mixed-clock sort would see 16:00, 18:00, 04:00.
        items = [cargo(16,22),cargo(None,18),cargo(4,7)]
        for kind,q in (("reg","B-1"),("flight","CA1007")):
            for page in (1,2):
                response = {"result":{"response":{"data":items,"page":{"current":page,"more":True}}}}
                r = _client([_Resp(200,response)],[]).flight_list(q,kind,page=page)
                self.assertEqual(r.oldest_dep_ts,day+7*3600 if page==1 else None)

    def test_page_bounds_and_real_pagination_flag(self):
        def response(times, page):
            return {"result": {"response": {"data": [{"time": {"scheduled": {"departure": d}}} for d in times],
                                             "page": page}}}
        for times, pg, expected in [([4000000000, 180, 100], {"more": True}, (100, True)),
                                    ([200, 100], {"more": False}, (100, False)),
                                    ([200], {}, (200, None)), ([4000000000], {"more": True}, (None, True)),
                                    ([], {}, (None, None)), ([200, None], {}, (None, None))]:
            c = _client([_Resp(200, response(times, pg))], [])
            r = c.flight_list("B-1", "reg")
            self.assertEqual((getattr(r, "oldest_dep_ts", None), getattr(r, "has_more", None)), expected)
            self.assertEqual(len(c._lib_client.calls), 1)

    def test_snapshot_keeps_advertised_count_without_changing_the_working_list(self):
        with tempfile.TemporaryDirectory() as td, store.FR24Store(Path(td) / "s.db") as st:
            fake = PageClient(slugs={"CCA": "cca"})
            for i, total in enumerate((25, 24, None)):
                props = _fleet_props(regs=[f"B-{n}" for n in range(24)], total=total)
                props["fleet"]["total"] = total
                page = client.parse_fleet_page(_page(props), "CCA")
                fake.fleet_page = lambda slug, op: page
                fetch.refresh_fleet_pages(S.cfg(), st, fake, bucket=_free_bucket(), now_fn=lambda: 1000 + i, log=lambda _: None)
            snaps = st.read_slot_history([]).snapshots["CCA"]
            self.assertEqual([(s.at, s.total, len(s.regs), s.complete) for s in snaps],
                             [(1000, 25, 24, False), (1001, 24, 24, True), (1002, None, 24, False)])
            self.assertEqual(len(fetch.fleet_page_regs(S.cfg(), st)), 24)

    def test_wrong_target_or_missing_data_never_refreshes_negative_proof(self):
        wrong = {"aircraft":{"registration":"B-2"}, "time":{"real":{"departure":100}}}
        with tempfile.TemporaryDirectory() as td, store.FR24Store(Path(td)/"s.db") as st:
            for i, payload in enumerate(({}, {"data":[wrong],"page":{"more":False}}), 1):
                c = _client([_Resp(200, {"result":{"response":payload}})], [])
                r = c.flight_list("B-1", "reg")
                self.assertTrue(r.ok)  # same scheduler success/failure as before R1
                self.assertFalse(r.history_page_ok)
                st.log_fetch("B-1","reg",i*300,200,len(r.rows),oldest_dep_ts=r.oldest_dep_ts,
                             has_more=r.has_more,history_page_ok=r.history_page_ok)
            self.assertNotIn("reg:B-1",st.read_slot_history([]).latest)
            self.assertEqual(st.last_fetch("B-1","reg")["http_status"],200)

    def test_batch_merging_cannot_invent_identity_or_destroy_a_valid_receipt(self):
        from vcca.slot_inputs import collect_facts
        from tests.test_slot_evidence import ts, KEY, T
        old = dict(id="a",callsign=KEY[1],number="CA1001",real_dep=ts("2026-11-10","04:00"),
                   real_arr=ts("2026-11-10","06:00"),origin_icao=KEY[2],dest_icao=KEY[3],registration="B-1")
        with tempfile.TemporaryDirectory() as td, store.FR24Store(Path(td)/"r.db") as st:
            def batch(row, at):
                st.upsert_rows([row],source="reg:B-1",seen_at=at)
                st.log_fetch("B-1","reg",at,200,1)
                st.record_actual_receipts([row],"reg:B-1",at)
            def read():
                rows = list(st.iter_rows())
                return collect_facts(S.cfg(),rows,{},st.read_slot_history(rows))
            batch(old,T-20)
            batch(dict(old,dest_icao=None),T-10)
            self.assertEqual(read().flights[KEY][0].seen,T-20)
            batch(dict(old,real_arr=None,registration=None),T-9)
            known, = read().flights[KEY]
            self.assertEqual((known.arr,known.reg),(old["real_arr"],"B-1"))
            batch(dict(old,callsign="CCA1002",number="CA1002",real_dep=None,real_arr=None),T)
            f = read()
            changed = ("CCA","CCA1002",*KEY[2:])
            self.assertFalse(f.flights.get(changed))
            self.assertTrue(f.uncertain(changed,"CA1002"))
            self.assertTrue(f.flights.get(KEY) or f.uncertain(KEY,"CA1001"))
            # A schedule cannot lend its identity to a later otherwise anonymous departure.
            batch(dict(old,id="anonymous",real_dep=None,real_arr=None),T-3)
            batch(dict(old,id="anonymous",callsign=None,number=None),T-2)
            self.assertFalse(read().flights.get(KEY))

    def test_fetch_writes_page_and_receipt_and_build_reads_one_snapshot(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from vcca.reconcile import _load_fr24_rows
        from tests.test_fr24_fetch import _row, NOW
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)/"cache.db"
            returned = client.FetchResult("B-1","reg",200,rows=[_row("A")],fetched_at=NOW,
                                          oldest_dep_ts=NOW-300,has_more=True)
            calls = []
            def query(*args, **kwargs):
                calls.append(args)
                return returned
            with store.FR24Store(path) as st:
                one = fetch.FetchPlan(items=[fetch.FetchItem("B-1","reg",0,"test")])
                fetch.run_fetch(S.cfg(),st,SimpleNamespace(flight_list=query),one,log=lambda _:None,
                                bucket=_free_bucket(), now_fn=lambda:NOW)
                self.assertEqual((len(calls),st.last_fetch("B-1","reg")["has_more"]), (1,1))
                h = st.read_slot_history(list(st.iter_rows()))
                self.assertEqual((h.receipts["A"].at,h.intervals["reg:B-1"]),(NOW,[(NOW-300,NOW)]))
            snapshots = []
            def broken(st,rows,*,season):
                snapshots.append(st.conn.in_transaction)
                raise ValueError("bad optional snapshot")
            with patch.object(store.FR24Store,"read_slot_history",broken):
                rows, extra, source = _load_fr24_rows(SimpleNamespace(cache_db=path,season_start_ts=0,season_end_ts=NOW),lambda _:None)
            self.assertEqual((snapshots,[r["id"] for r in rows],source),([True],["A"],"store"))
            self.assertNotIn("slot_history",extra)

    def test_old_batches_match_source_timestamp_and_count_without_writing(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "v1.db"
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript(store._SCHEMA)
                db.executemany("INSERT INTO fetch_log(query, kind, fetched_at, http_status, rows) VALUES (?,?,?,?,?)",
                               [("B-1","reg",300,200,2), ("B-1","reg",600,200,2), ("B-2","reg",300,200,1),
                                ("B-2","reg",300,200,1), ("B-3","reg",300,503,1)])
                db.executemany("INSERT INTO flight_rows(fr24_id,source,last_seen,first_seen,sched_dep) VALUES (?,?,?,?,?)",
                               [("a","reg:B-1",300,300,100), ("b","reg:B-1",300,300,200), ("c","reg:B-1",600,600,400),
                                ("d","reg:B-2",300,300,100), ("e","reg:B-3",300,300,100),
                                ("merged","reg:B-5",800,200,100)])
                db.execute("INSERT INTO fetch_log(query,kind,fetched_at,http_status,rows) VALUES ('B-5','reg',800,200,1)")
            def read():
                with store.FR24Store(path, readonly=True) as st:
                    h = st.read_slot_history(list(st.iter_rows()))
                    self.assertEqual(h.intervals.get("reg:B-1"), [(100, 300)])
                    self.assertEqual(h.latest["reg:B-1"], 600)
                    self.assertNotIn("reg:B-2", h.intervals)
                    self.assertNotIn("reg:B-3", h.latest)
                    self.assertNotIn("reg:B-5", h.intervals)  # merged timestamp might not come from the 800 batch
                    self.assertFalse(h.snapshots)
            read()
            with closing(sqlite3.connect(path)) as db:
                self.assertNotIn("has_more", {r[1] for r in db.execute("PRAGMA table_info(fetch_log)")})
            with store.FR24Store(path) as st:
                st.log_fetch("B-1", "reg", 900, 200, 1, oldest_dep_ts=800, has_more=True)
                st.log_fetch("B-4", "reg", 1000, 200, 1)
                st.upsert_rows([{"id":"forwards","sched_dep":100}], source="reg:B-4", seen_at=1000)
                h = st.read_slot_history(list(st.iter_rows()))
                self.assertEqual(h.intervals["reg:B-1"], [(100, 300), (800, 900)])
                self.assertNotIn("reg:B-4", h.intervals)  # new page with an unknown boundary stays unknown
                self.assertEqual(st.last_fetch("B-1", "reg")["has_more"], 1)
