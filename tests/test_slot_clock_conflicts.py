"""Output conflicts use the same absolute departure radius as flight assignment."""
import unittest

from tests.test_slot_safety import CS, NUM, O, D, X, fly, lib, plan
from tests.test_timetable_revision import run
from vcca.models import DecisionCategory as C


class SlotClockConflicts(unittest.TestCase):
    def fridays(self):
        return [X.row(NUM,CS,O,D,X.ts(2026,11,day,h,m)) for day,h,m in
                ((6,16,40),(13,16,40),(20,12,5),(27,12,5))]

    def test_alternating_fridays_across_beijing_midnight_are_not_two_services(self):
        ds = run(fs=self.fridays())
        self.assertCountEqual([d.target.dep for d in ds],["12:05","16:40"])
        self.assertTrue(all(d.category==C.CHARTER and "SLOT_CONFLICT" in d.review_flags for d in ds))

    def test_two_distinct_flights_can_support_both_clocks_across_beijing_midnight(self):
        ds = run(fs=self.fridays()+[X.row(NUM,CS,O,D,X.ts(2026,11,20,16,40))])
        self.assertCountEqual([(d.category,d.target.dep) for d in ds],
                              [(C.CREATE_FR24,"12:05"),(C.CREATE_FR24,"16:40")])

    def test_matching_radius_includes_twelve_hours_even_across_utc_midnight(self):
        for minute,cat in ((5,C.CHARTER),(10,C.CREATE_FR24)):
            fs = [X.row(NUM,CS,O,D,X.ts(2026,11,day,12,5)) for day in (6,13)]
            fs += [X.row(NUM,CS,O,D,X.ts(2026,11,day,0,minute)) for day in (21,28)]
            self.assertCountEqual([d.category for d in run(fs=fs)],[cat,cat])

    def test_same_calendar_date_is_not_a_witness_if_flights_are_over_twelve_hours_apart(self):
        fs = [X.row(NUM,CS,O,D,X.ts(2026,11,day,h,m)) for day,h,m in
              ((2,1,0),(9,1,0),(16,12,50),(23,12,50),(30,0,35),(30,13,10))]
        ds = run(fs=fs)
        self.assertCountEqual([(d.category,d.target.dep) for d in ds],[(C.CHARTER,"01:00"),(C.CHARTER,"12:50")])
        self.assertTrue(all("SLOT_CONFLICT" in d.review_flags for d in ds))

    def test_conflicting_new_weekday_and_extra_slot_leave_the_original_monday(self):
        legs = [plan("11:20",{0})]
        ds = run(legs,[lib(1,"11:20",{0})],fly("11:20",{0})+self.fridays())
        old, = [d for d in ds if d.vroute_id]
        self.assertEqual((old.category,old.target.days),(C.KEEP,{0}))
        self.assertIn("SLOT_CONFLICT",old.review_flags)
        self.assertNotIn("WEEKDAY_ADDED",[r.code for r in old.reasons])
        extra, = [d for d in ds if not d.vroute_id]
        self.assertEqual((extra.category,extra.target.dep),(C.CHARTER,"16:40"))
        self.assertIn("SLOT_CONFLICT",extra.review_flags)
