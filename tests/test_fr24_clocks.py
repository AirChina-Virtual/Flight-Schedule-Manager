"""One FR24 flight can have three different arrivals: published, inferred and actual."""
import unittest
from dataclasses import replace

from tests.test_slot_safety import CS, NUM, O, D, KEY, X, cfg, fly, lib, plan
from tests.test_timetable_revision import run
from vcca import evidence, util_time as ut
from vcca.fr24_obs import build_observations
from vcca.models import DecisionCategory as C
from vcca.slot_evidence import bank_pair
from vcca.slot_history import DAY, History
from vcca.slot_inputs import collect_facts


class FlightClocks(unittest.TestCase):
    def movement(self, rows, config=None):
        facts = collect_facts(config or cfg(),rows,{},History())
        f, = facts.flights[KEY]
        return f

    def test_shifted_arrival_dates_use_the_same_absolute_overnight_slot(self):
        for shift in (-DAY,DAY):
            with self.subTest(shift=shift):
                fs = fly("23:55",{0})
                for r in fs:
                    r.update(sched_arr=r["sched_arr"]+shift,real_arr=None)
                f = self.movement(fs[:1])
                self.assertEqual((f.sched_arr,f.clock_arr),(f.sched_dep+7200,)*2)
                d, = run([plan("23:55",{0})],[lib(1,"23:55",{0})],fs)
                self.assertEqual((d.category,d.slot_evidence["status"]),(C.KEEP,"flown"))
                self.assertNotIn("SLOT_MOVED",[r.code for r in d.reasons])

    def test_unreliable_arrival_uses_elapsed_flight_time_not_the_arrival_wall_clock(self):
        dep = X.ts(2026,11,22,1,15)
        row = X.row(NUM,CS,O,D,dep)
        # The actual flight departed four hours late and took 14:59:28.
        row.update(real_dep=dep+4*3600,real_arr=dep+4*3600+53968)
        for raw in (X.ts(2026,11,22,17,17)+53,dep+20*3600+300,dep+7200+12,None):
            with self.subTest(raw=raw):
                f = self.movement([dict(row,sched_arr=raw)])
                self.assertEqual((f.sched_arr,f.clock_dep,f.clock_arr),(None,dep,dep+15*3600))
                self.assertEqual(bank_pair(f,cfg().thresholds),(75,975))
        valid = self.movement([dict(row,sched_arr=dep+20*3600)])
        self.assertEqual(valid.sched_arr,dep+20*3600)
        missing = self.movement([dict(row,sched_arr=dep+7200+12,real_arr=None)])
        self.assertIsNone(missing.clock_arr)
        self.assertIsNone(bank_pair(missing,cfg().thresholds))

    def test_off_grid_departure_preserves_assignment_time_and_rounds_the_proposal(self):
        dep = X.ts(2026,11,22,23,58)
        r = X.row(NUM,CS,O,D,dep)
        r.update(sched_arr=dep+122*60,real_arr=r["real_dep"]+98*60)
        c = cfg()
        c = replace(c,thresholds=replace(c.thresholds,real_time_round_min=10))
        f = self.movement([r],c)
        self.assertEqual((f.clock_dep,f.sched_arr,f.clock_arr),(dep,None,ut.round_ts(dep+98*60,10)))
        self.assertEqual(bank_pair(f,c.thresholds),(0,100))
        # Even a finer real-time setting must not publish an odd timetable minute.
        c = replace(c,thresholds=replace(c.thresholds,real_time_round_min=1))
        f = self.movement([r],c)
        self.assertEqual(bank_pair(f,c.thresholds),(0,95))

    def test_both_bank_builders_use_the_same_projection_after_a_delay(self):
        fs = fly("08:00",{0})
        for r in fs:
            r.update(sched_arr=r["sched_dep"]+167*60,real_dep=r["sched_dep"]+4*3600)
            r["real_arr"] = r["real_dep"]+121*60
        index = build_observations(cfg(),fs,cao_numbers=())
        b, = evidence.build_evidence(KEY,index,cfg()).banks
        self.assertEqual((b.mode_dep,b.mode_arr),("08:00","10:00"))
        d, = run(fs=fs)
        self.assertEqual((d.category,d.target.dep,d.target.arr),(C.CREATE_FR24,"08:00","10:00"))

    def test_projected_arrival_cannot_certify_a_change_in_the_published_timetable(self):
        fs = fly("08:00",{0},end=(2026,11,2))
        for r in fly("08:00",{0},start=(2026,11,9)):
            fs.append(dict(r,sched_arr=r["sched_dep"]+161*60,real_arr=r["real_dep"]+160*60))
        p = X.leg(CS,O,D,"08:00","10:40",{0})
        d, = run([p],[lib(1,"08:00",{0})],fs)
        self.assertEqual(d.target.arr,"10:00")
        self.assertNotIn("SCHEDULE_RETIMED",[r.code for r in d.reasons])

    def test_inferred_block_alone_cannot_retime_an_existing_arrival_at_the_same_departure(self):
        fs = fly("08:00",{0})
        for r in fs:
            r.update(sched_arr=r["sched_dep"]+121*60,real_arr=r["real_dep"]+45*60)
        # An actual-only report is still not corroboration of the published arrival.
        fs[0]["sched_dep"] = None
        d, = run(routes=[lib(1,"08:00",{0})],fs=fs)
        self.assertEqual((d.target.arr,d.changes),("10:00",[]))
        # The same departure can have a real arrival change: a published pair corroborates it.
        for r in fs[-2:]:
            r["sched_arr"] = r["sched_dep"]+45*60
        d, = run(routes=[lib(1,"08:00",{0})],fs=fs)
        self.assertEqual((d.category,d.target.dep,d.target.arr),(C.UPDATE,"08:00","08:45"))

    def test_the_old_arrival_inside_assignment_tolerance_does_not_confirm_a_retime(self):
        first = fly("08:00",{0},start=(2026,11,9),end=(2026,11,9))
        later = fly("08:00",{0},start=(2026,11,16),end=(2026,11,23))
        for r in later:
            r.update(sched_arr=r["sched_dep"]+121*60,real_arr=r["real_dep"]+55*60)
        p = X.leg(CS,O,D,"08:00","09:05",{0})
        d, = run([p],[lib(1,"08:00",{0})],first+later)
        self.assertEqual((d.target.arr,d.changes),("10:00",[]))

    def test_projected_friday_does_not_displace_a_flown_actual_only_monday_plan(self):
        mon = [dict(r,sched_dep=None,sched_arr=None)
               for r in fly("08:00",{0},start=(2026,11,9),end=(2026,11,23))]
        fri = [dict(r,sched_arr=None) for r in fly("14:00",{4},start=(2026,11,13),end=(2026,11,20))]
        ds = run([plan("08:40",{0})],fs=mon+fri)
        self.assertEqual([(d.target.dep,d.target.days) for d in ds if d.category==C.CREATE_PLAN],[("08:05",{0})])

    def test_recurring_new_departure_can_move_using_projected_arrivals(self):
        fs = []
        for day,h,m,arrival,seconds in ((8,0,30,981,53533),(15,1,15,962,53968),(22,1,50,1031,50869)):
            r = X.row(NUM,CS,O,D,X.ts(2026,11,day,h,m),block_min=arrival)
            fs.append(dict(r,real_arr=r["real_dep"]+seconds))
        d, = run([plan("12:30",{6})],[lib(1,"12:30",{6})],fs)
        self.assertEqual((d.category,d.slot_evidence["status"],d.target.dep,d.target.arr),
                         (C.UPDATE,"moved","01:15","16:15"))
