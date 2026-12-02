"""R4: audit the final import decisions, including intentionally broken producer outputs."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests.test_slot_safety import CS, KEY, X, cfg, fly, lib, plan, proof, result
from vcca import export_html, reconcile, slot_decisions
from vcca.models import DecisionCategory as C, read_json_any


class FinalGuards(unittest.TestCase):
    def test_report_and_counts_from_the_same_run(self):
        res = result([plan("08:00",{0})], fs=fly("08:00",{0}))
        expect = {f"I{i}":{"n":0,"keys":[]} for i in range(1,7)}
        self.assertEqual(getattr(res.meta, "guard", None), expect)
        payload = export_html.build_payload(res.meta, res.decisions, cfg())
        self.assertEqual(payload["guard"], expect)
        self.assertEqual(payload["summary"]["guard"], {k:0 for k in expect})

    def test_i1_checks_every_final_weekday_not_the_original_bank_total(self):
        original = slot_decisions.initial
        def extra_weekday(row, *args):
            original(row,*args)
            if row.d.category in reconcile.CREATE_CATS:
                row.d.target = replace(row.d.target,days=row.d.target.days|{4})
        for legs, previous in (([plan("08:00",{0})],C.CREATE_PLAN),([],C.CREATE_FR24)):
            with self.subTest(previous=previous), patch.object(slot_decisions,"initial",extra_weekday):
                res = result(legs,fs=fly("08:00",{0}))
                d, = [d for d in res.decisions if d.target.callsign==CS]
                self.assertEqual((d.category,d.csv_file,d.target.start_date),(C.WATCH_PLAN,None,""))
                self.assertEqual(res.meta.guard["I1"],{"n":1,"keys":[list(KEY)]})
                why, = [r for r in d.reasons if r.code=="GUARD_DOWNGRADED"]
                self.assertEqual(why.params,{"rule":"I1","from":str(previous)})
                report = export_html.build_payload(res.meta,res.decisions,cfg())
                row, = [r for r in report["rows"] if r["cs"]==CS]
                self.assertIn(why.code,row["rf"])
                self.assertTrue(row["rv"])

    def test_i3_uses_the_real_proof_and_i5_checks_the_final_weekdays(self):
        original = slot_decisions.finish
        def corrupt(row, *args):
            original(row,*args)
            if row.d.vroute_id=="1":
                if row.d.category==C.RETIRE_DEFERRED:
                    row.d.category = C.RETIRE
                elif row.d.category==C.KEEP:
                    row.d.category = C.UPDATE
                    row.d.target = replace(row.d.target,days=frozenset({0}))
                    row.d.changes = reconcile._changes(row.d.current,row.d.target)
        for legs,days,fs,h,rule in (
            ([plan("08:00",{3})],{3},[],proof([5,12,19]),"I3"),
            ([plan("08:00",{0,3})],{0,3},fly("08:00",{0}),None,"I5"),
        ):
            with self.subTest(rule=rule), patch.object(slot_decisions,"finish",corrupt):
                res = result(legs,[lib(1,"08:00",days)],fs,h)
                self.assertEqual((getattr(res.meta,"guard",{}) or {}).get(rule),{"n":1,"keys":[list(KEY)]})
                self.assertTrue(any(rule in w and CS in w for w in res.meta.warnings))

    def test_i1_restores_source_at_its_original_clock_when_the_receiver_is_lost(self):
        original = slot_decisions.initial
        def broken_transfer(row,*args):
            original(row,*args)
            if row.d.vroute_id=="1":  # pretend that Monday has already been handed off
                row.d.target = replace(row.d.target,dep="09:00",arr="11:00",days=frozenset({2}))
                row.d.category = C.UPDATE
            elif row.d.category==C.CREATE_PLAN:
                row.d.target = replace(row.d.target,days=row.d.target.days|{5})
        fs = fly("08:00",{2})+fly("12:00",{0})+fly("20:00",{4})
        with patch.object(slot_decisions,"initial",broken_transfer):
            res = result([plan("08:00",{0,2}),plan("20:00",{4})],[lib(1,"08:00",{0,2})],fs)
        src, = [d for d in res.decisions if d.vroute_id]
        self.assertEqual(src.slot_evidence["days"]["0"]["s"],"M")
        self.assertEqual(res.meta.guard["I1"]["n"],1)
        self.assertEqual((src.target.days,src.target.dep,src.target.arr,src.changes),({0,2},"08:00","10:00",[]))

    def test_i1_checks_the_fr24_line_even_when_the_weekday_has_two_weeks(self):
        original = slot_decisions.candidates
        def mistaken_create(*args):
            rows = original(*args)
            for r in rows:
                if r.d.target.callsign==CS:
                    r.minimum,r.exception = 2,None
                    r.d.category = C.CREATE_FR24
            return rows
        with patch.object(slot_decisions,"candidates",mistaken_create):
            res = result(fs=fly("08:00",{0},start=(2026,11,9),end=(2026,11,16)))
        self.assertEqual(res.meta.guard["I1"],{"n":1,"keys":[list(KEY)]})

    def test_i2_checks_actual_csv_airports_and_report_only_alias_leaks(self):
        original = reconcile._R.add
        def leak(state, d):
            if d.target.callsign==CS:
                d.depends_on_airports.append("ZSJA")
            return original(state,d)
        with patch.object(reconcile._R,"add",leak):
            res = result([plan("08:00",{0})])
        self.assertEqual((getattr(res.meta,"guard",{}) or {}).get("I2"),{"n":1,"keys":[list(KEY)]})
        self.assertTrue(any("I2" in w and "ZSJA" in w for w in res.meta.warnings))

    def test_i2_counts_every_bad_csv_row_but_samples_only_fifty_keys(self):
        # A bug changes the airport of a retiring row. Unlike a create, 02 cannot add its missing airport.
        original = reconcile._R.add
        def bad_airport(state,d):
            if d.vroute_id:
                d.category = C.RETIRE
                d.target = replace(d.current,dest="ZUNK",end_date=state.eff)
                d.changes = reconcile._changes(d.current,d.target)
            return original(state,d)
        routes = [replace(lib(i,"08:00",{0}),callsign=f"CCA{1000+i}") for i in range(51)]
        with patch.object(reconcile._R,"add",bad_airport):
            res = result(routes=routes)
        rule = res.meta.guard["I2"]
        self.assertEqual((rule["n"],len(rule["keys"]),len(set(map(tuple,rule["keys"])))),(51,50,50))
        self.assertEqual(sum("I2" in w and "ZUNK" in w for w in res.meta.warnings),51)

    def test_i5_reports_unmarked_suppression_on_a_partially_accepted_plan(self):
        original = slot_decisions.finish
        def hide_rejected_change(row,*args):
            original(row,*args)
            if row.d.vroute_id=="1":
                row.d.details.pop("suppressed_changes",None)
                row.d.needs_review = False
                row.d.review_flags.clear()
        with patch.object(slot_decisions,"finish",hide_rejected_change):
            res = result([plan("08:00",{0,1,4})],[lib(1,"08:00",{0})],fly("08:00",{0,1}))
        self.assertEqual(res.meta.guard["I5"],{"n":1,"keys":[list(KEY)]})

    def test_i5_distinguishes_collision_from_missing_weekday_evidence(self):
        fs = [dict(r,sched_arr=None) for r in fly("08:40",{1,3,4},start=(2026,11,7))]
        second = replace(lib(2,"08:40",{2,4}),arr="10:07",arr_min=607)
        res = result([plan("08:00",{1,3})],[lib(1,"23:45",{0}),second],fs)
        row, = [d for d in res.decisions if d.vroute_id=="2"]
        self.assertEqual((row.target.days,row.target.arr),({2,3,4},"10:05"))
        self.assertIn("SLOT_CONFLICT",row.review_flags)
        self.assertEqual(res.meta.guard["I5"]["n"],0,res.meta.warnings)

    def test_i5_keeps_an_unresolved_move_in_the_review_csv(self):
        original = slot_decisions.finish
        def lose_review(row,*args):
            original(row,*args)
            if row.d.vroute_id=="a":
                row.d.review_flags.clear()
                row.d.needs_review = False
        fs = fly("08:00",{2})+fly("10:00",{1})+fly("10:00",{0},start=(2026,11,9))
        with patch.object(slot_decisions,"finish",lose_review):
            res = result(routes=[replace(lib("a","08:00",{0,2}),number="CA7777"),lib("b","10:00",{1,3})],
                         fs=fs,h=proof([5,12,19]))
        self.assertEqual(res.meta.guard["I5"]["n"],1)

    def test_i4_rebuilds_on_the_applied_snapshot(self):
        # A lost import leaves a second CREATE although each original ID has one disposition.
        with patch.object(reconcile,"apply_decisions",lambda routes,ds:list(routes)):
            res = result([plan("08:00",{0})],fs=fly("08:00",{0}))
        self.assertEqual((getattr(res.meta,"guard",{}) or {}).get("I4"),{"n":1,"keys":[list(KEY)]})
        self.assertTrue(any("I4" in w and "CREATE_PLAN" in w for w in res.meta.warnings))

    def test_i4_exposes_the_existing_two_round_review_dependency(self):
        fs = fly("08:00",{2})+fly("10:00",{1})+fly("10:00",{0},start=(2026,11,9))
        res = result(routes=[lib("a","08:00",{0,2}),lib("b","10:00",{1,3})],fs=fs,h=proof([5,12,19]))
        self.assertEqual([(d.vroute_id,d.target.days,d.needs_review) for d in res.decisions if d.category==C.UPDATE],
                         [("b",{1},True)])
        self.assertEqual(res.meta.guard["I4"],{"n":2,"keys":[list(KEY)]})
        self.assertTrue(any("UPDATE" in w and "a" in w and "星期" in w for w in res.meta.warnings))

    def test_bad_closure_leaves_a_diagnostic_report_but_no_importable_run(self):
        original = reconcile._R.add
        def lose_id(state,d):
            if d.vroute_id=="missing":
                return d
            return original(state,d)
        inp = X.inputs(cfg(),[],X.snapshot([lib("missing","08:00",{0})]),[])
        with tempfile.TemporaryDirectory() as tmp, patch.object(reconcile,"load_inputs",return_value=inp), \
             patch.object(reconcile._R,"add",lose_id):
            rd = Path(tmp)/"run"
            with self.assertRaisesRegex(RuntimeError,"去向核账"):
                reconcile.build(cfg(),run_dir=rd,log=lambda _:None)
            self.assertTrue((rd/"report.json.gz").is_file())
            report = read_json_any(rd/"report.json.gz")
            self.assertEqual(report["guard"]["I4"],{"n":1,"keys":[list(KEY)]})
            summary = json.loads((rd/"summary.json").read_text("utf8"))
            self.assertEqual(summary["guard"]["I4"],1)
            self.assertTrue(any("missing" in w for w in report["summary"]["warnings"]))
            self.assertFalse(list(rd.glob("*.csv")) or list(rd.glob("decisions.json*")))

    def test_i6_existing_pair_crosses_midnight_at_exactly_twelve_hours(self):
        a = lib("first","12:05",{0})
        for minute, gap in (("05",1),("10",0)):
            b = lib("second","00:"+minute,{1})
            res = result(routes=[a,b])
            self.assertEqual((getattr(res.meta,"guard",{}) or {}).get("I6"),
                             {"n":gap,"keys":[list(KEY)] if gap else []})
            self.assertTrue(all(d.category==C.HOLD and not d.changes for d in res.decisions if d.vroute_id))
            if gap:
                warning, = [w for w in res.meta.warnings if "I6" in w]
                for what in ("first","second","12:05","00:05","UTC","库内","独立实飞"):
                    self.assertIn(what,warning)
        # Disjoint validity, or independent flights on the two clocks, are not a duplicate.
        b = lib("second","00:05",{1})
        for routes,fs in (([replace(a,end_date="2026-12-06"),replace(b,start_date="2026-12-08")],[]),
                          ([replace(a,start_date="2026-12-08",end_date="12/31/2026"),
                            replace(b,end_date="2026-12-01")],[]),
                          ([a,b],fly("12:05",{0})+fly("00:05",{1}))):
            self.assertEqual(result(routes=routes,fs=fs).meta.guard["I6"]["n"],0)

    def test_i6_reviewed_updates_can_be_accepted_individually(self):
        # Both before (00:00 / 12:35) and after (00:50 / 13:40) are clear. Only importing A overlaps B.
        import vcca.slot_transfers as transfers
        from vcca.guards import Guards
        from vcca.slot_actions import Row
        from vcca.slot_evidence import Slot
        from vcca.slot_inputs import library_window
        res = result(routes=[lib("a","00:00",{0}),lib("b","12:35",{0})])
        rows = []
        for d,dep,arr in zip((d for d in res.decisions if d.vroute_id),("00:50","13:40"),("02:50","15:40")):
            d.target = replace(d.current,dep=dep,arr=arr)
            d.category,d.needs_review,d.changes = C.UPDATE,True,reconcile._changes(d.current,d.target)
            rows.append(Row(d,Slot(d.vroute_id,library_window(cfg(),d.current)),d.target))
        guards = Guards()
        transfers.check_duplicates(rows,cfg(),res.meta.effective_time,guards)
        self.assertEqual(guards.rules["I6"],{"n":1,"keys":[list(KEY)]})
        self.assertIn("未采纳",guards.warnings[0])
