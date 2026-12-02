"""Real departures establish that a flight flew; the timetable identifies its slot."""
import unittest
from dataclasses import replace

from tests.test_reconcile import cfg
from tests.test_slot_safety import CS, NUM, O, D, X, fly, lib, plan, result
from vcca.models import DecisionCategory as C
from vcca.reconcile import apply_decisions, run_reconcile
from vcca.slot_history import DAY, History


def run(legs=(),routes=(),fs=()):
    return [d for d in result(legs,routes,fs).decisions if d.target.callsign==CS]


class TimetableRevision(unittest.TestCase):
    def test_four_late_wednesdays_do_not_retime_the_1610_schedule(self):
        fs = fly("16:10",{2},end=(2026,11,18))
        for i,f in enumerate(fs):
            delay = (350+(i%4)*12)*60
            f.update(real_dep=f["sched_dep"]+delay,real_arr=f["sched_arr"]+delay)
        d, = run([plan("16:10",{2})],[lib(1,"16:10",{2})],fs)
        self.assertEqual((d.slot_evidence["days"]["2"]["s"],d.category,d.target.dep),("F",C.KEEP,"16:10"))

    def test_two_weeks_of_new_0030_schedule_retime_original_id(self):
        old = fly("16:10",{2},start=(2026,10,28),end=(2026,11,18))
        fs = fly("00:30",{3},start=(2026,11,26),end=(2026,12,3))
        for f in fs:
            f["real_dep"] += 3600
            f["real_arr"] += 3600
        for f in old+fs:
            f["first_seen"] = f["last_seen"] = X.ts(2026,12,4)
        d, = run([plan("16:10",{2})],[lib(1,"16:10",{2})],old+fs)
        self.assertEqual((d.slot_evidence["status"],d.category,d.target.dep,d.target.days),("moved",C.UPDATE,"00:30",{3}))

    def test_matching_unplanned_bank_proposes_no_clock_change(self):
        d, = run(routes=[lib(1,"05:40",{0})],fs=fly("06:10",{0}))
        self.assertEqual((d.category,d.target.dep,d.needs_review),(C.KEEP_UNPLANNED,"05:40",False))
        self.assertIn("VAMSYS_MATCHES_BANK",[r.code for r in d.reasons])

    def test_one_offset_is_not_a_concrete_retime_of_a_matching_unplanned_row(self):
        fs = fly("05:40",{0})+fly("09:00",{1},start=(2026,11,24),end=(2026,11,24))
        d, = run(routes=[lib(1,"05:40",{0,1})],fs=fs)
        self.assertEqual((d.slot_evidence["days"]["1"]["s"],d.needs_review,d.target.days),("M",False,{0,1}))

    def test_matching_bank_is_not_lost_to_an_earlier_cluster_representative(self):
        fs = [X.row(NUM,CS,O,D,X.ts(2026,11,day,20,5),block_min=block)
              for day,block in ((4,564),(11,571),(18,576))]
        fs += [X.row(NUM,CS,O,D,X.ts(2026,10,28,19,20),block_min=579)]
        route = X.vroute(1,CS,O,D,"20:05","05:29",{2},fleets=lib(1,"20:05",{2}).fleet_ids)
        d, = run(routes=[route],fs=fs)
        self.assertEqual((d.category,d.needs_review),(C.KEEP_UNPLANNED,False))
        self.assertIn("VAMSYS_MATCHES_BANK",[r.code for r in d.reasons])

    def test_recent_publication_changes_across_midnight_inside_the_f_tolerance(self):
        fs = fly("23:25",{0,1},end=(2026,11,10))
        fs += fly("00:00",{1,2},start=(2026,11,16))
        # The plan also proposes the new clock. A real timetable change is not a 35-minute delay.
        d, = run([plan("00:00",{1,2})],[lib(1,"23:25",{0,1})],fs)
        self.assertEqual((d.category,d.target.dep,d.target.days),(C.UPDATE,"00:00",{1,2}))

    def test_reassigned_plan_does_not_retime_an_intermittently_early_monday(self):
        conf, now = cfg(), X.ts(2026,12,2,4,6)
        key = ("CAO","CAO1056","KORD","ZSPD")
        _, cs, orig, dest = key
        fleets = conf.fleet_rules.fixed_fleets["CAO"]
        routes = [X.vroute(11510257,cs,orig,dest,"04:15","18:00",{1},fleets=fleets),
                  X.vroute(14456844,cs,orig,dest,"06:05","22:37",{0},fleets=fleets)]
        leg = X.leg(cs,orig,dest,"03:15","18:00",{1},fd2="77F")
        # No published arrivals. The two early Mondays bracket two flights at the library slot.
        rows = [dict(X.row("CA1056",cs,orig,dest,X.ts(2026,11,d,h,m),block_min=block,ac="B77L"),
                     sched_arr=None,first_seen=now,last_seen=now)
                for d,h,m,block in ((9,4,5,815),(16,5,30,990),(23,6,5,992),(30,4,5,855))]
        rows.append(X.row("CA9999","CCD9999","ZGGG","ZBAA",now-300))  # snapshot cutoff
        src = "flight:CA1056"
        history = History(latest={src:now},intervals={src:[(X.ts(2026,10,23),now)]},
                          targets={(key,X.ts(2026,11,d)//DAY):(src,) for d in (3,10,17,24)})
        inp = X.inputs(conf,[leg],X.snapshot(routes),rows,history=history)
        first = run_reconcile(conf,inp,now=now)
        actions = {d.vroute_id:d.category for d in first.decisions if d.vroute_id}
        self.assertEqual(actions,{"11510257":C.RETIRE_DEFERRED,"14456844":C.KEEP_UNPLANNED})

        applied = replace(inp.vamsys,routes=apply_decisions(routes,first.decisions))
        second = run_reconcile(conf,inp,vamsys=applied,now=now)
        monday = next(d for d in second.decisions if d.vroute_id=="14456844")
        self.assertTrue(monday.plan_refs)  # The still-active ID now has the plan.
        self.assertEqual((monday.slot_evidence["status"],monday.target.days),("flown",{0}))
        self.assertEqual((monday.category,monday.target.dep,monday.target.arr,monday.changes),
                         (C.KEEP,"06:05","22:37",[]))
        self.assertEqual(first.meta.guard["I4"]["n"],0,first.meta.warnings)

    def test_consecutive_new_published_departures_can_use_an_inferred_arrival(self):
        fs = fly("06:05",{0},end=(2026,11,9)) + fly("04:05",{0},start=(2026,11,16))
        for plan_time in ("04:05","04:15"):
            with self.subTest(plan_time=plan_time):
                d, = run([plan(plan_time,{0})],[lib(1,"06:05",{0})],[dict(f,sched_arr=None) for f in fs])
                self.assertEqual((d.category,d.target.dep,d.target.arr,d.target.days),(C.UPDATE,"04:05","06:05",{0}))

    def test_consecutive_actual_only_offsets_still_prove_a_new_arrival(self):
        fs = fly("08:00",{0},end=(2026,11,9)) + fly("08:00",{0},start=(2026,11,16),block_min=210)
        fs = [dict(f,real_dep=f["sched_dep"],real_arr=f["sched_arr"],sched_dep=None,sched_arr=None) for f in fs]
        p = X.leg(CS,O,D,"08:00","11:30",{0})
        d, = run([p],[lib(1,"08:00",{0})],fs)
        self.assertEqual((d.category,d.target.dep,d.target.arr),(C.UPDATE,"08:00","11:30"))

    def test_one_recurring_scheduled_departure_with_a_variable_arrival(self):
        fs = [X.row(NUM,CS,O,D,X.ts(2026,11,day,h,m),block_min=block)
              for day,h,m,block in ((8,0,30,980),(15,1,15,960),(22,1,50,1030))]
        d, = run([plan("12:30",{6})],[lib(1,"12:30",{6})],fs)
        self.assertEqual((d.slot_evidence["status"],d.category,d.target.dep),("moved",C.UPDATE,"01:15"))

    def test_saturday_library_claims_before_paired_sunday_plan(self):
        fs = fly("19:45",{5},start=(2026,10,31),end=(2026,12,5))
        for i,f in enumerate(fs):
            f["real_dep"] = f["sched_dep"]+(i%6)*180
            f["last_seen"] = f["first_seen"] = X.ts(2026,12,7)
        ds = run([plan("15:35",{6})],[lib(1,"19:45",{5})],fs)
        self.assertEqual(len(ds),1)
        d, = ds
        self.assertEqual((d.slot_evidence["days"]["5"]["s"],d.slot_evidence["days"]["5"]["acts"]),("F",6))
        self.assertNotIn("SLOT_CONFLICT",d.review_flags)

    def test_promoted_single_day_does_not_lose_the_operating_library_id(self):
        p = replace(plan("08:00",{6}),single_day=True,fd23="1025",fd24="1025")
        ds = run([p],[lib(1,"08:00",{0})],fly("08:00",{0}))
        self.assertEqual(len(ds),1)
        d, = ds
        self.assertEqual((d.category,d.slot_evidence["days"]["0"]["s"]),(C.KEEP,"F"))
        self.assertNotIn("A",d.slot_evidence["daily"].get("0",""))

    def test_unique_departure_with_no_arrival_flies_without_fabricating_an_arrival(self):
        fs = [dict(f,sched_arr=None,real_arr=None) for f in fly("23:25",{0})]
        d, = run(routes=[lib(1,"23:25",{0})],fs=fs)
        self.assertEqual((d.category,d.slot_evidence["days"]["0"]["s"]),(C.KEEP_UNPLANNED,"F"))
        self.assertIsNone(d.slot_evidence["bank"])

    def test_unique_on_time_departure_wins_over_a_distant_complete_flight(self):
        fs = [dict(f,sched_arr=None,real_arr=None) for f in fly("08:00",{0})]+fly("12:00",{0},reg="B-2")
        ds = run([plan("08:00",{0})],[lib(1,"08:00",{0})],fs)
        old = next(d for d in ds if d.vroute_id)
        self.assertEqual((old.slot_evidence["days"]["0"]["s"],old.target.dep),("F","08:00"))
        added, = [d for d in ds if not d.vroute_id]
        self.assertEqual((added.category,added.target.dep),(C.CREATE_EXTRA_SLOT,"12:00"))

    def test_plan_anchor_cannot_block_a_unique_departure_at_the_library_clock(self):
        fs = [dict(f,sched_arr=None,real_arr=None) for f in fly("08:00",{0})]+fly("10:00",{0},reg="B-2")
        ds = run([plan("10:00",{0})],[lib(1,"08:00",{0})],fs)
        old = next(d for d in ds if d.vroute_id)
        self.assertEqual((old.slot_evidence["days"]["0"]["s"],old.target.dep),("F","08:00"))
        self.assertEqual([d.target.dep for d in ds if d.category==C.CREATE_EXTRA_SLOT],["10:00"])

    def test_old_owned_m_is_not_an_independent_extra_on_later_mondays(self):
        fs = [X.row(NUM,CS,O,D,X.ts(2026,11,2,8,20),block_min=230)]
        fs += [dict(f,sched_arr=None,real_arr=None) for f in fly("08:00",{0},start=(2026,11,9))]
        d, = run(routes=[lib(1,"08:00",{0})],fs=fs)
        self.assertEqual((d.slot_evidence["days"]["0"]["s"],d.category),("F",C.KEEP_UNPLANNED))

    def test_two_repeated_arrivals_do_not_prove_one_retime(self):
        fs = [X.row(NUM,CS,O,D,X.ts(2026,11,day,8),block_min=block)
              for day,block in ((5,120),(12,195),(19,120),(26,195))]
        d, = run([plan("03:00",{3})],[lib(1,"03:00",{3})],fs)
        self.assertEqual((d.category,d.target.dep,d.changes),(C.HOLD,"03:00",[]))

    def test_unplanned_bank_match_from_october_does_not_hide_a_published_change(self):
        fs = fly("08:00",{0},end=(2026,11,2))+fly("08:40",{0},start=(2026,11,9))
        d, = run(routes=[lib(1,"08:00",{0})],fs=fs)
        self.assertEqual((d.category,d.target.dep),(C.UPDATE,"08:40"))

    def test_unknown_arrival_cannot_choose_between_existing_and_extra_bank(self):
        fs = fly("08:00",{0},end=(2026,11,16))+fly("08:35",{0},end=(2026,11,16),block_min=240,reg="B-2")
        f, = fly("08:20",{0},start=(2026,11,23),end=(2026,11,23))
        fs.append(dict(f,sched_arr=None,real_arr=None))  # no published arrival and no observed duration
        ds = run([plan("08:00",{0})],[lib(1,"08:00",{0})],fs)
        self.assertEqual(next(d for d in ds if d.vroute_id).slot_evidence["daily"]["0"][-1],"U")
        extra, = [d for d in ds if not d.vroute_id]
        self.assertEqual(extra.slot_evidence["daily"]["0"][-1],"U")

    def test_no_scheduled_departure_uses_both_actual_clocks_for_fr24_creates(self):
        fs = [dict(f,sched_dep=None) for f in fly("08:00",{0})]
        d, = run(fs=fs)
        self.assertEqual((d.category,d.target.dep,d.target.arr),(C.CREATE_FR24,"08:05","10:05"))

    def test_conflict_cannot_leave_two_singletons_in_the_create_csv(self):
        fs = [X.row(NUM,CS,O,D,X.ts(2026,11,day,hour)) for day,hour in
              ((2,8),(16,8),(9,15),(23,15),(17,8),(18,8))]
        ds = run(fs=fs)
        self.assertEqual([d.category for d in ds],[C.CHARTER,C.CHARTER])
        self.assertTrue(all("SLOT_CONFLICT" in d.review_flags for d in ds))

    def test_weekday_minimum_is_specific_to_fr24_creates(self):
        fs = [X.row(NUM,CS,O,D,X.ts(2026,11,day,8)) for day in (9,17,25)]
        d, = run(fs=fs)
        self.assertEqual(d.category,C.CHARTER)
        d, = run([plan("08:00",{0,1,2})],fs=fs)
        self.assertEqual((d.category,d.target.days),(C.CREATE_PLAN,{0,1,2}))
        fs += [X.row(NUM,CS,O,D,X.ts(2026,11,16,8))]
        for legs,cat in (([],C.CREATE_FR24),([plan("20:30",{6})],C.CREATE_EXTRA_SLOT)):
            new, = [d for d in run(legs,fs=fs) if d.csv_file=="04_routes_create"]
            self.assertEqual((new.category,new.target.dep,new.target.days),(cat,"08:00",{0}))
