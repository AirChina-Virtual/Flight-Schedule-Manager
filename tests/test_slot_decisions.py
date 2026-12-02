"""R3 acceptance examples: the same evidence must make the same import decision for all operators."""
import unittest

from tests.test_reconcile import X, cfg, rec_fleets
from vcca import export_csv
from vcca.models import DecisionCategory as C
from vcca.slot_history import DAY, FleetSnapshot, History


T = X.ts(2026, 11, 26, 6)
START = X.ts(2026, 10, 25)
ORIG, DEST = "ZBAA", "ZSSS"


class SlotActions(unittest.TestCase):
    def world(self, cs, days=(3,), *, planned=True, sources="", rows=(), plan_time="08:00",
              library_time="08:00", more=(), other_plans=(), fleets=None, end="", history=None):
        c = cfg()
        def arr(dep):
            hh, mm = map(int, dep.split(":"))
            return f"{(hh+2)%24:02d}:{mm:02d}"
        fleets = fleets if fleets is not None else (rec_fleets() if cs[:3]=="CCA"
                                                    else tuple(c.fleet_rules.fixed_fleets[cs[:3]]))
        lib = X.vroute(1, cs, ORIG, DEST, library_time, arr(library_time), days, fleets=fleets, end_date=end)
        plans = ([X.leg(cs, ORIG, DEST, plan_time, arr(plan_time), days)] if planned else []) + list(other_plans)
        h = history or History()
        # Three complete Thursdays: Nov 5, 12, 19. A separate source maintains freshness.
        for i, source in enumerate(sources):
            day = X.ts(2026, 11, 5+7*i) // DAY
            lo, hi = (day-1)*DAY+12*3600, (day+1)*DAY+12*3600
            s = "flight:CA"+cs[3:] if source=="t" else "reg:B-PROOF"
            if source=="t":
                h.targets[lib.key,day] = (s,)
            else:
                h.snapshots.setdefault(cs[:3], []).append(FleetSnapshot(day*DAY,1,frozenset({"B-PROOF"})))
            h.latest[s] = T
            h.intervals.setdefault(s, []).append((lo,hi))
        anchor = X.row("CA9999","CCD9999","ZGGG","ZBAA",T-300,reg="B-ANCHOR")
        inputs = X.inputs(c,plans,X.snapshot([lib,*more]),[*rows,anchor],history=h)
        self.result = X.run(c,inputs)
        return next(d for d in self.result.decisions if d.vroute_id=="1")

    def test_whole_row_absence_by_plan_and_proof(self):
        for cs in ("CAO1008","CCA1457"):
            for planned in (True,False):
                for sources,proof in (("ttt","target"),("fff","fleet"),("ttf","mixed")):
                    with self.subTest(cs=cs, planned=planned, proof=proof):
                        d = self.world(cs, planned=planned,sources=sources)
                        self.assertEqual((d.slot_evidence["status"],d.slot_evidence["proof"]),("absent",proof))
                        deferred = planned or proof != "target"
                        self.assertEqual(d.category,C.RETIRE_DEFERRED if deferred else C.RETIRE)
                        self.assertEqual(d.csv_file,"02b_routes_retire_deferred" if deferred else "02_routes_retire")
                        self.assertEqual(d.changes[0].field,"end_date")
                        self.assertEqual(d.needs_review,deferred)
                        self.assertEqual("FLEET_PROOF_REVIEW" in d.review_flags,proof!="target")
                        self.assertEqual(d.confidence,"medium")
                        csv = export_csv.plan_csv(self.result.meta,[d],cfg())
                        self.assertEqual([k for k,v in csv.files.items() if v],
                                         [d.csv_file + ("_待复核" if deferred else "")])

    def test_unknown_holds_candidate_differences_outside_actual_changes(self):
        for dep, review in (("08:00",False),("10:00",True)):
            d = self.world("CCA1457",plan_time=dep,sources="tt")
            self.assertEqual((d.category,d.current,d.changes,d.csv_file),(C.HOLD,d.target,[],None))
            self.assertEqual((d.needs_review,d.confidence),(review,"low"))
            diffs = d.details.get("suppressed_changes",[])
            self.assertEqual([(c["field"],c["old"],c["new"]) for c in diffs],
                             [("dep","08:00","10:00"),("arr","10:00","12:00")] if review else [])

    def test_fleet_weekday_never_leaves_an_update_or_hold(self):
        for flew in (False,True):
            rows = X.series("CA1006","CAO1006",ORIG,DEST,"08:00",{0},reg="B-PROOF") if flew else []
            d = self.world("CAO1006",days={0,3},sources="ttf",rows=rows,
                           fleets=("wrong",) if flew else None)
            self.assertEqual(d.slot_evidence["days"]["3"]["proof"],"mixed")
            self.assertEqual(d.category,C.UPDATE if flew else C.HOLD)
            self.assertIn("FLEET_PROOF_REVIEW",d.review_flags)
            self.assertEqual(d.target.days,{0,3})
            self.assertNotIn("days",[c.field for c in d.changes])
            csv = export_csv.plan_csv(self.result.meta,[d],cfg())
            self.assertEqual([r["Service Days"] for rs in csv.files.values() for r in rs],
                             ["monday,thursday"] if flew else [])

    def test_target_absent_weekday_drops_only_on_covered_denominator(self):
        rows = X.series("CA8589","CCA8589",ORIG,DEST,"08:00",{0})
        d = self.world("CCA8589",days={0,3},sources="ttt",rows=rows)
        self.assertEqual((d.category,d.target.days),(C.UPDATE,{0}))
        self.assertIn("days",[c.field for c in d.changes])

    def test_duplicate_identifies_retained_id_and_routes_by_proof(self):
        for proof,cat in (("ttt",C.RETIRE_REDUNDANT),("fff",C.RETIRE_DEFERRED),("ttf",C.RETIRE_DEFERRED)):
            other = X.vroute(2,"CCA8589",ORIG,DEST,"08:00","10:00",{3},fleets=rec_fleets())
            rows = X.series("CA8589","CCA8589",ORIG,DEST,"08:00",{3},reg="B-PROOF")
            d = self.world("CCA8589",library_time="13:00",planned=False,more=[other],rows=rows,sources=proof)
            self.assertEqual((d.category,d.slot_evidence["status"],d.needs_review),(cat,"duplicate",True))
            refs = [ref["vroute_id"] for x in d.slot_evidence["exceptions"] for ref in x.get("covered_by",[])]
            self.assertEqual(set(refs),{"2"})

    def test_season_stop_and_stale_are_distinct(self):
        early = X.series("CA1006","CAO1006",ORIG,DEST,"08:00",{3},end=(2026,10,29),reg="B-PROOF")
        stopped = self.world("CAO1006",planned=False,sources="ttt",rows=early)
        self.assertEqual((stopped.category,stopped.slot_evidence["status"],stopped.needs_review),
                         (C.RETIRE,"stopped",True))
        stale = self.world("CAO1006",planned=False,rows=[dict(r,first_seen=START+6*DAY,last_seen=START+6*DAY)
                                                       for r in early])
        self.assertEqual((stale.category,stale.needs_review,stale.target),(C.HOLD,False,stale.current))
        self.assertEqual(next(t.priority for t in self.result.target_states if t.query=="CA1006"),"P0")

    def test_moved_updates_original_id_and_converts_utc_days(self):
        rows = X.series("CA1457","CCA1457",ORIG,DEST,"01:00",{1})
        d = self.world("CCA1457",days={0},plan_time="23:00",library_time="23:00",rows=rows)
        self.assertEqual((d.slot_evidence["status"],d.category,d.target.dep,d.target.days),
                         ("moved",C.UPDATE,"01:00",{1}))
        self.assertEqual(d.confidence,"medium")

    def test_line_retire_requires_coverage_for_the_entire_claim(self):
        cs = "CCA106"
        key = (cs[:3],cs,ORIG,DEST)
        # A dated identity attestation covering an explicit number history, not a seen/fetched flag.
        h = History(latest={"flight:CA106":T})
        start = T-365*DAY
        for day in range((start+8*3600)//DAY,(T+8*3600)//DAY+1):
            h.targets[key,day] = ("flight:CA106",)
        cases = (([],start,"RETIRE_NEVER_FLOWN"),
                 (X.series("CA106",cs,ORIG,DEST,"08:00",{3},start=(2026,10,1),end=(2026,10,22)),
                  START-DAY,"RETIRE_STOPPED_PRE_SEASON"),
                 (X.series("CA106",cs,ORIG,DEST,"08:00",{3},end=(2026,10,29),actual=False,status="unknown"),
                  START-DAY,"RETIRE_STALE_SCHED"))
        # End the library window before the season: the slot itself has no due dates (unknown).
        for rows,lo,code in cases:
            h.intervals["flight:CA106"] = [(lo,T)]
            d = self.world(cs,planned=False,rows=rows,history=h,end="2026-10-20")
            self.assertEqual((d.slot_evidence["status"],d.category,d.changes),("unknown",C.RETIRE,[]))
            self.assertTrue({code,"ALREADY_RETIRING"} <= {r.code for r in d.reasons})
            h.intervals["flight:CA106"] = [(lo,T-DAY),(T-100,T)]
            d = self.world(cs,planned=False,rows=rows,history=h,end="2026-10-20")
            self.assertEqual(d.category,C.HOLD)
