"""Decisions are checked after competing rows, validity and separate CSV imports are known."""
from dataclasses import replace
import unittest

from tests.test_reconcile import World, X, cfg, rec_fleets
from vcca.models import DecisionCategory as C
from vcca import export_csv as csv

O,D = "ZBAA","ZSSS"


class Allocations(unittest.TestCase):
    def test_plan_without_id_uses_only_its_own_recent_weekdays(self):
        cs = "CAO1008"
        legs = [X.leg(cs,O,D,"08:05","10:05",{0,3}), X.leg(cs,O,D,"14:00","16:00",{2})]
        rows = X.series("CA1008",cs,O,D,"08:05",{0}) + X.series("CA1008",cs,O,D,"14:00",{2})
        w = World(legs=legs,routes=[X.vroute("a",cs,O,D,"14:00","16:00",{2})],rows=rows)
        (d,) = w.key(cs,C.CREATE_PLAN)
        self.assertEqual((d.target.dep,d.target.days,d.csv_file),("08:05",{0},"04_routes_create"))
        self.assertFalse(w.key(cs,C.CREATE_EXTRA_SLOT))

    def test_plan_only_move_transfers_to_actual_time_once(self):
        cs = "CCA1457"
        w = World(legs=[X.leg(cs,O,D,"06:00","08:00",{1})],rows=X.series("CA1457",cs,O,D,"09:00",{1}))
        old, = w.key(cs,C.WATCH_PLAN)
        new, = w.key(cs,C.CREATE_EXTRA_SLOT)
        self.assertEqual((old.target.dep,new.target.dep,new.target.days),("06:00","09:05",{1}))
        self.assertEqual((old.csv_file,new.csv_file),(None,"04_routes_create"))
        self.assertEqual(w.idem(),{})

    def test_uncertain_original_does_not_lose_independent_off_plan_service(self):
        cs = "CCA1458"
        w = World(legs=[X.leg(cs,O,D,"06:00","08:00",{1})],rows=X.series("CA1458",cs,O,D,"06:00",{5}))
        old, = w.key(cs,C.WATCH_PLAN)
        self.assertEqual(len(w.key(cs,C.CREATE_EXTRA_SLOT)),1)
        extra, = w.key(cs,C.CREATE_EXTRA_SLOT)
        self.assertEqual((old.target.days,extra.target.days),({1},{5}))

    def test_changed_carrier_with_a_paired_id_does_not_create_a_second_route(self):
        cs = "CCA106"
        w = World(legs=[X.leg(cs,O,D,"08:00","10:00",{0})],
                  routes=[X.vroute(1,cs,O,D,"08:00","10:00",{0})],
                  rows=X.series("CA106","BJN106",O,D,"08:00",{0},ac="B738"))
        d = w.vid(1)
        self.assertEqual((d.category,d.target,d.changes),(C.HOLD,d.current,[]))
        self.assertFalse([x for x in w.ds if x.csv_file=="04_routes_create" and x.target.number=="CA106"])
        self.assertGreater(d.slot_evidence["target"]["days"]["0"]["acts"],1)

    def test_partial_offset_keeps_original_unless_destination_covers_the_entire_season(self):
        cs = "CCA8590"
        old = X.vroute("old",cs,O,D,"08:00","10:00",{0,3},fleets=rec_fleets())
        dest = X.vroute("dest",cs,O,D,"13:00","15:00",{2},fleets=rec_fleets())
        rows = X.series("CA8590",cs,O,D,"08:00",{0}) + X.series("CA8590",cs,O,D,"13:00",{2,3})
        for short in (True,False):
            leg = X.leg(cs,O,D,"13:00","15:00",{2})
            if short:
                leg = replace(leg,fd24="1130")
            w = World(legs=[leg,X.leg(cs,O,D,"08:00","10:00",{0,3})],routes=[old,dest],rows=rows)
            src,dst = w.vid("old"),w.vid("dest")
            self.assertEqual(src.target.days, {0,3} if short else {0}, short)
            self.assertEqual(dst.target.days, {2} if short else {2,3}, short)
            if short:
                self.assertTrue(src.needs_review)
            else:
                self.assertEqual([csv.file_key(csv.stem_for(d),d) for d in (src,dst)],["03_routes_update"]*2)

    def test_stale_positive_keeps_actual_count_without_causing_review(self):
        cs = "CCA8589"
        fl = rec_fleets(fd2=())
        rows = X.series("CA8589",cs,O,D,"08:00",{0},end=(2026,11,9))
        for r in rows:
            r["first_seen"] = r["last_seen"] = X.ts(2026,11,10)
        w = World(routes=[X.vroute(1,cs,O,D,"08:00","10:00",{0},fleets=fl)],rows=rows)
        d = w.vid(1)
        self.assertEqual((d.category,d.needs_review,d.confidence,d.changes),(C.HOLD,False,"low",[]))
        self.assertEqual(d.slot_evidence["days"]["0"]["acts"],3)
        self.assertEqual(next(t.priority for t in w.res.target_states if t.query=="CA8589"),"P0")

    def test_no_duplicate_from_disjoint_mondays_and_no_floor_from_other_bank(self):
        cs = "CCA8589"
        legs = [X.leg(cs,O,D,"05:00","07:00",{0}),X.leg(cs,O,D,"13:00","15:00",{0})]
        rows = [X.row("CA8589",cs,O,D,X.ts(2026,11,day,hour)) for day,hour in
                ((2,5),(9,13),(16,5),(23,13))]
        w = World(legs=legs,rows=rows)
        self.assertFalse(w.key(cs,C.CREATE_PLAN))
        self.assertEqual(len(w.key(cs,C.WATCH_PLAN)),2)
        rows.extend(X.series("CA8589",cs,O,D,"05:00",{0}))
        rows += [X.row("CA8589",cs,O,D,X.ts(2026,11,23,18))]
        other = World(rows=rows)
        self.assertNotIn("18:05",[d.target.dep for d in other.key(cs,C.CREATE_FR24)])
