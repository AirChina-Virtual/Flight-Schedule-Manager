"""R1 revision: operational dates and independent callsign evidence, without changing the action table."""
from pathlib import Path
import tempfile
import unittest

from tests import _support as S
from tests.test_slot_evidence import KEY, START, T, ts
from vcca import caac, models
from vcca.fr24_client import FetchResult
from vcca.fr24_store import FR24Store
from vcca.slot_evidence import Movement, Slot, Window, evaluate_route
from vcca.slot_history import DAY, FleetSnapshot, History, Receipt
from vcca.slot_inputs import attach, collect_facts


def flight(i, *, cs="CCA1001", source="reg:B-1", **changes):
    dep = ts("2026-11-03", "05:00") + i*DAY
    return dict(dict(id=f"f{i}", callsign=cs, number="CA1001", origin_icao="ZGGG", dest_icao="ZSSS",
                     registration="B-1", real_dep=dep, real_arr=dep+7200, source=source), **changes)


def result(rows, h=None, cs="CCA1001", cutoff=T):
    cfg = S.cfg()
    h = h if h is not None else History()
    facts = collect_facts(cfg, rows, {}, h)
    key = (cs[:3],cs,*KEY[2:])
    s = Slot("id", Window(8*60, 10*60, frozenset({3}), START, cutoff+DAY))
    return evaluate_route(key, [s], facts.flights.get(key, []), facts.uncertain(key, "CA1001"),
                          facts.history, cutoff, facts.visits.get(key[0], {}), cfg)[0]


def history():
    h = History()
    h.latest["flight:CA1001"] = T
    h.intervals["flight:CA1001"] = [(START-DAY,T)]
    return h


class Revision(unittest.TestCase):
    def test_numbered_receipt_replaces_only_its_own_unverified_legacy_seed(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td)/"fr.db"
            with FR24Store(db) as old:
                old.conn.execute("DROP TABLE slot_number_sightings")
                for i in range(4):
                    r = flight(i)
                    old.upsert_rows([r],source="reg:B-1",seen_at=T-300)
                    old.upsert_rows([dict(r,real_dep=None)],source="flight:CA1001",seen_at=T-200)
            with FR24Store(db) as st:
                def audit():
                    return st.read_slot_history(st.build_rows(),season=(START,T)).qualified_numbers
                for i in range(4):
                    self.assertNotIn("CCA1001",audit())  # even three receipts cannot clear another ID's unknown
                    r = flight(i)
                    page = FetchResult("B-1","reg",200,[r],fetched_at=T+i)
                    st.upsert_rows([r],source="reg:B-1",seen_at=T+i,fetch_result=page)
                self.assertEqual(audit().get("CCA1001"),"CA1001")

    def test_new_receipt_for_the_same_id_can_correct_a_legacy_takeoff_minute(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td)/"fr.db"
            with FR24Store(db) as old:
                old.conn.execute("DROP TABLE slot_number_sightings")
                r = flight(0)
                for at in (T-200,T-100):
                    old.upsert_rows([r],source="reg:B-1",seen_at=at)
            with FR24Store(db) as st:
                for i in range(3):
                    r = flight(i)
                    if i==0:
                        r["real_dep"] += 60
                    p = FetchResult("B-1","reg",200,[r],fetched_at=T+i)
                    st.upsert_rows([r],source="reg:B-1",seen_at=T+i,fetch_result=p)
                h = st.read_slot_history(st.build_rows(),season=(START,T))
                self.assertEqual(h.qualified_numbers.get("CCA1001"),"CA1001")
                wrong = dict(flight(0),real_dep=flight(0)["real_dep"]+60)
                st.upsert_rows([wrong],source="reg:B-1",seen_at=T+60,
                               fetch_result=FetchResult("B-1","reg",200,[wrong],history_page_ok=False))
                self.assertEqual(st.read_slot_history(st.build_rows(),season=(START,T)).qualified_numbers.get("CCA1001"),
                                 "CA1001")

    def test_incomplete_or_diverted_receipt_cannot_rescue_a_legacy_unknown(self):
        for change in ({"dest_icao":None},{"status_generic":"diverted"},{"dest_icao":"ZGGG"}):
            with self.subTest(change=change),tempfile.TemporaryDirectory() as td:
                db = Path(td)/"fr.db"
                with FR24Store(db) as old:
                    old.conn.execute("DROP TABLE slot_number_sightings")
                    for at in (T-200,T-100):
                        old.upsert_rows([flight(0)],source="reg:B-1",seen_at=at)
                with FR24Store(db) as st:
                    for i in range(4):
                        r = dict(flight(i),**change) if not i else flight(i)
                        st.upsert_rows([r],source="reg:B-1",seen_at=T+i,fetch_result=FetchResult("B-1","reg",200,[r]))
                    self.assertNotIn("CCA1001",st.read_slot_history(st.build_rows(),season=(START,T)).qualified_numbers)

    def test_deployed_ledger_resolves_readonly_and_the_first_writer_keeps_that_receipt(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td)/"fr.db"
            r = flight(0)
            def audit(st):
                return st.read_slot_history(st.build_rows(),season=(START,T)).qualified_numbers.get("CCA1001")
            with FR24Store(db) as st:
                st.upsert_rows([r],source="reg:B-1",seen_at=T-200)
                st.log_fetch("B-1","reg",T-200,200,1)
                st.set_meta("slot_legacy_fetch_id",str(st.conn.execute("SELECT max(id) FROM fetch_log").fetchone()[0]))
                for i in range(3):
                    f = flight(i)
                    st.upsert_rows([f],source="reg:B-1",seen_at=T+i,fetch_result=FetchResult("B-1","reg",200,[f]))
                # Deployed R1 format: a seeded blank stayed blank even after receipt of f0.
                st.conn.execute("ALTER TABLE slot_number_sightings DROP COLUMN seed_unknown")
                st.conn.execute("UPDATE slot_number_sightings SET number='' WHERE fr24_id='f0'")
            with FR24Store(db,readonly=True) as st:
                self.assertEqual(audit(st),"CA1001")
                self.assertEqual(len(st.conn.execute("PRAGMA table_info(slot_number_sightings)").fetchall()),7)
            with FR24Store(db) as st:
                st.upsert_rows([r],source="reg:B-1",seen_at=T+90,
                               fetch_result=FetchResult("B-1","reg",200,[r],history_page_ok=False))
                self.assertEqual(audit(st),"CA1001")

    def test_import_date_is_not_an_operating_date_and_plan_period_gaps_survive(self):
        cfg = S.cfg()
        # Plan Monday 23:55 UTC; library Tuesday 00:05 UTC, both on Tuesday in Beijing.
        raw = dict(FD1=KEY[1],FD3="2",FD4=KEY[2],FD7=KEY[3],FD5="0755",FD6="0955")
        periods = [("1101","1104"), ("1116","1128")]
        legs = [caac.parse_row_legs(dict(raw,FD23=a,FD24=b),target_ops=cfg.target_ops,src_row=i)[0]
                for i,(a,b) in enumerate(periods,2)]
        group, = caac.group_legs(legs, {}).values()
        row = models.RouteTarget(KEY[0],KEY[1],"CA1001",*KEY[2:],dep="00:05",arr="02:05",days=frozenset({1}),
                                 start_date="2026-11-25",end_date="2026-11-23 23:59:00")
        d = models.Decision(models.DecisionCategory.KEEP,row,vroute_id="id",current=row,group_key=KEY)
        rows = [flight(i,id=str(i),origin_icao=KEY[2],dest_icao=KEY[3],real_dep=ts(day,"00:15"),
                       real_arr=ts(day,"02:15")) for i,day in enumerate(("2026-11-03","2026-11-10","2026-11-17","2026-11-24"))]
        facts = collect_facts(cfg, rows, {}, History())
        attach(cfg,[d],{KEY:group},{id(d):group.raw_slots},[],facts)
        ev = d.slot_evidence
        self.assertEqual((ev["days"]["1"]["acts"], set(ev["days"])),(2,{"1"}))
        self.assertEqual(ev["daily"]["1"], ".F.F.")  # gap 11/10; 11/24 already beyond library End Date

    def test_virtual_plan_cannot_credit_a_retimed_library_row_after_its_end(self):
        since, until = ts("2026-11-01"), ts("2026-11-14")
        orig = Window(8*60,10*60,frozenset({3}),since,until)
        plan = Window(9*60,11*60,frozenset({3}),since,T)
        slot = Slot("id",orig,(plan,),target=plan)
        flights = [Movement(day,ts(day,"09:00"),ts(day,"11:00"),"B-1",T)
                   for day in ("2026-11-05","2026-11-19")]
        e, = evaluate_route(KEY,[slot],flights,(),History(),T,{},S.cfg())
        self.assertEqual(e["target"]["days"]["3"]["acts"],1)

    def test_changed_callsign_target_keeps_the_original_library_end(self):
        cfg = S.cfg()
        row = models.RouteTarget(*KEY[:2],"CA1001",*KEY[2:],dep="09:00",arr="11:00",days=frozenset({3}),
                                 end_date="2026-11-14")
        target = models.RouteTarget("CAO","CAO1001","CA1001",*KEY[2:],dep="09:00",arr="11:00",days=row.days)
        d = models.Decision(models.DecisionCategory.UPDATE,target,vroute_id="id",current=row,group_key=KEY)
        rows = [flight(i,cs="CAO1001",origin_icao=KEY[2],dest_icao=KEY[3],
                       real_dep=ts(day,"09:00"),real_arr=ts(day,"11:00")) for i,day in
                enumerate(("2026-11-05","2026-11-19"))]
        attach(cfg,[d],{},{},[],collect_facts(cfg,rows,{},History()))
        self.assertEqual(d.slot_evidence["target"]["days"]["3"]["acts"],1)

    def test_three_independent_actuals_across_legs_not_numbers_from_the_query(self):
        for cs in ("CCA1001","CAO1001","CCD1001","BJN1001"):
            with self.subTest(cs=cs):
                fs = [flight(0,cs=cs),flight(1,cs=cs,source="board:ZGGG"),flight(2,cs=cs)]
                ev = result(fs,history(),cs)
                self.assertEqual((ev["status"],ev["proof"],ev["daily_proof"]["3"]),("absent","target","ttt."))
                for bad in (fs[:2], [dict(r,source="flight:CA1001") for r in fs], [fs[0]]*3,
                            fs+[flight(4,cs=cs,number=None,source="flight:CA1001")],
                            fs+[flight(4,cs=cs,number="CA9999")]):
                    self.assertEqual(result(bad,history(),cs)["status"],"unknown")
                self.assertEqual(result(fs+[flight(7,cs=cs,number=None,real_dep=START-30*DAY)],history(),cs)["proof"],"target")
        h = history()
        h.intervals["flight:CA1001"] = [(START-DAY,ts("2026-11-14"))]
        self.assertEqual(result([flight(i) for i in range(3)],h)["daily"]["3"],"AAU.")
        h.latest["flight:CA1001"] = T-9*DAY
        self.assertEqual(result([flight(i) for i in range(3)],h)["daily"]["3"],"UUU.")
        h.snapshots["CCA"] = [FleetSnapshot(ts(d),1,frozenset({"B-1"})) for d in ("2026-11-08","2026-11-19")]
        h.intervals["reg:B-1"], h.latest["reg:B-1"] = [(START-DAY,T)], T
        self.assertEqual(result([flight(i) for i in range(3)],h)["daily_proof"]["3"],"fff.")
        h.latest["flight:CA1001"] = T
        self.assertEqual(result([flight(i) for i in range(3)],h)["daily_proof"]["3"],"ttf.")
        self.assertEqual(result([flight(i) for i in range(2)],h)["daily_proof"]["3"],"fff.")

    def test_corrected_takeoff_alias_does_not_create_a_third_movement(self):
        a, c = flight(0), flight(1)
        corrected = dict(a,real_dep=a["real_dep"]+60)
        duplicate = dict(corrected,id="another FR24 id")
        for rows in ([a,corrected,duplicate,c], [a,duplicate,c,corrected]):
            self.assertEqual(result(rows,history())["status"],"unknown")
            self.assertEqual(result([*rows,flight(2)],history())["proof"],"target")

    def test_old_merged_number_and_reassigned_endpoints_cannot_erase_a_veto(self):
        rows = [flight(i) for i in range(3)]
        merged = flight(4,source="flight:CA1001",first_seen=T-60,last_seen=T)
        self.assertEqual(result([*rows,merged],history())["status"],"unknown")
        h = history()
        h.receipts[merged["id"]] = Receipt(merged["real_dep"], "CCA1001","ZGGG","ZSSS","board:ZGGG",T-60,
                                           merged["real_arr"],"B-1",None)
        self.assertEqual(result([*rows,dict(merged,dest_icao="ZBAA")],h)["status"],"unknown")

    def test_number_audit_keeps_raw_board_or_reg_independence_and_prior_numberless_actual(self):
        cfg = S.cfg()
        with tempfile.TemporaryDirectory() as td, FR24Store(Path(td)/"fr.db") as st:
            def batch(r,kind,q,at):
                page = FetchResult(q,kind,200,[r],fetched_at=at,oldest_dep_ts=START-DAY)
                st.upsert_rows([r],source=f"{kind}:{q}",seen_at=at,fetch_result=page)
            def check():
                rows = list(st.iter_rows())
                h = st.read_slot_history(rows, season=(cfg.season_start_ts,cfg.season_end_ts))
                return result(rows,h)["status"]
            for i in range(3):
                r = flight(i)
                batch(r,"reg","B-1",T-100+i)
                batch(r,"flight","CA1001",T+i)
            self.assertEqual(check(),"absent")
            r = flight(4,number=None)
            batch(dict(r,dest_icao=None),"board","ZGGG",T+10)
            self.assertEqual(check(),"absent")  # the incomplete sighting is not a verified movement yet
            batch(dict(r,number="CA1001"),"flight","CA1001",T+20)
            self.assertEqual(check(),"unknown")

    def test_legacy_merged_schedule_cannot_supply_independent_samples(self):
        cfg = S.cfg()
        with tempfile.TemporaryDirectory() as td, FR24Store(Path(td)/"fr.db") as st:
            for i in range(3):
                r = flight(i)
                st.upsert_rows([r],source="flight:CA1001",seen_at=T-60)
                st.upsert_rows([dict(r,real_dep=None,real_arr=None)],source="reg:B-1",seen_at=T)
            st.log_fetch("CA1001","flight",T-60,200,3,oldest_dep_ts=START-DAY)
            st.log_fetch("B-1","reg",T,200,3,oldest_dep_ts=START-DAY)
            rows = list(st.iter_rows())
            h = st.read_slot_history(rows,season=(cfg.season_start_ts,cfg.season_end_ts))
            self.assertEqual(result(rows,h)["status"],"unknown")

    def test_first_writer_preserves_old_actuals_before_a_numbered_refresh(self):
        cfg = S.cfg()
        for has_receipts in (True,False):
            for has_veto in (True,False):
                with self.subTest(receipts=has_receipts,veto=has_veto), tempfile.TemporaryDirectory() as td:
                    db = Path(td)/"fr.db"
                    with FR24Store(db) as old:
                        old.conn.execute("DROP TABLE slot_number_sightings")
                        for i in range(3 + int(has_veto)):
                            r = flight(i,number=None if i == 3 else "CA1001")
                            at = T-100+i
                            old.upsert_rows([r],source="reg:B-1",seen_at=at)
                            old.log_fetch("B-1","reg",at,200,1,oldest_dep_ts=START-DAY)
                            if has_receipts:
                                old.record_actual_receipts([r],"reg:B-1",at)
                    with FR24Store(db) as st:
                        rows = [flight(i) for i in range(3 + int(has_veto))]
                        page = FetchResult("CA1001","flight",200,rows,fetched_at=T,oldest_dep_ts=START-DAY)
                        st.upsert_rows(rows,source="flight:CA1001",seen_at=T,fetch_result=page)
                        rows = list(st.iter_rows())
                        h = st.read_slot_history(rows,season=(cfg.season_start_ts,cfg.season_end_ts))
                        self.assertEqual(result(rows,h)["status"],"unknown" if has_veto else "absent")
                        for i in (5,6,7):  # new independent samples cannot repair an old numberless actual
                            r = flight(i)
                            page = FetchResult("B-1","reg",200,[r],fetched_at=T+i,oldest_dep_ts=START-DAY)
                            st.upsert_rows([r],source="reg:B-1",seen_at=T+i,fetch_result=page)
                        rows = list(st.iter_rows())
                        h = st.read_slot_history(rows,season=(cfg.season_start_ts,cfg.season_end_ts))
                        self.assertEqual(result(rows,h)["status"],"unknown" if has_veto else "absent")
