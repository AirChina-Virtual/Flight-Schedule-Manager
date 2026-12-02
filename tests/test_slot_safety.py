"""Cases where a plausible slot proposal cannot safely be imported."""
from dataclasses import replace
import unittest

from tests.test_reconcile import World, X, cfg, rec_fleets
from vcca import export_csv
from vcca.models import DecisionCategory as C
from vcca.slot_history import DAY, FleetSnapshot, History

CS, NUM, O, D = "CCA1457","CA1457","ZBAA","ZSSS"
KEY = ("CCA",CS,O,D)
T = X.ts(2026,11,26,6)


def lib(id, dep, days, **kw):
    return X.vroute(id,CS,O,D,dep,f"{(int(dep[:2])+2)%24:02d}:"+dep[3:],days,fleets=rec_fleets(),**kw)


def plan(dep,days,**kw):
    return replace(X.leg(CS,O,D,dep,f"{(int(dep[:2])+2)%24:02d}:"+dep[3:],days),**kw)


def fly(dep,days,**kw):
    return X.series(NUM,CS,O,D,dep,days,**kw)


def result(legs=(),routes=(),fs=(),h=None):
    anchor = X.row("CA9999","CCD9999","ZGGG",O,T-300,reg="B-ANCHOR")
    inp = X.inputs(cfg(),legs,X.snapshot(routes),[*fs,anchor],history=h)
    return X.run(cfg(),inp)


def proof(days,key=KEY):
    src = "flight:"+NUM
    h = History(latest={src:T},intervals={src:[(X.ts(2026,10,23),T)]})
    for day in days:
        h.targets[key,X.ts(2026,11,day)//DAY] = (src,)
    return h


class Safety(unittest.TestCase):
    def test_no_04_after_the_paired_plan_period_ends(self):
        res = result([plan("08:00",{0},fd24="1120")],fs=fly("08:00",{0},end=(2026,11,16)))
        d, = [d for d in res.decisions if d.target.callsign==CS]
        self.assertEqual((d.slot_evidence["status"],d.category),("flown",C.WATCH_PLAN))
        self.assertTrue(any("生效后" in r.params.get("why","") for r in d.reasons))

    def test_same_bank_does_not_erase_a_second_actual_on_each_service_date(self):
        legs = [plan("08:00",{0}),plan("08:35",{0})]
        fs = fly("08:00",{0},reg="B-1")+fly("08:35",{0},reg="B-2")
        for routes,cat in (([],C.CREATE_PLAN),([lib(1,"08:00",{0}),lib(2,"08:35",{0})],C.KEEP)):
            ds = [d for d in result(legs,routes,fs).decisions if d.target.callsign==CS]
            self.assertEqual([(d.category,d.target.dep,d.slot_evidence["days"]["0"]["acts"]) for d in ds],
                             [(cat,"08:00",5),(cat,"08:35",5)])

    def test_positive_within_the_library_clock_is_not_evidence_of_a_retime(self):
        # Tuesday 00:45 is +40 minutes from the library, +50 from Monday's plan.
        ds = result([plan("23:55",{0})],[lib(1,"00:05",{1})],fly("00:45",{1})).decisions
        d, = [d for d in ds if d.target.callsign==CS]
        self.assertEqual((d.slot_evidence["days"]["1"]["s"],d.target.dep,d.target.days),("F","00:05",{1}))
        self.assertFalse(any(c.field in ("dep","arr","days") for c in d.changes))

    def test_unadopted_target_day_can_supply_a_real_fr24_extra(self):
        ds = result([plan("08:00",{0})],[lib(1,"08:00",{0})],fly("08:00",{4})).decisions
        self.assertEqual([(d.category,d.target.days) for d in ds if d.target.callsign==CS],
                         [(C.HOLD,{0}),(C.CREATE_EXTRA_SLOT,{4})])

    def test_missing_registration_cannot_turn_two_actuals_into_three(self):
        fs = fly("08:00",{0},start=(2026,11,9),end=(2026,11,16))
        fs.append(dict(fs[-1],id="board-copy",source="board:ZBAA",registration=None))
        ds = [d for d in result(fs=fs).decisions if d.target.callsign==CS]
        self.assertEqual([d.category for d in ds],[C.CHARTER])

    def test_moved_clock_belongs_to_its_id_not_the_busiest_other_id(self):
        fs = fly("12:00",{0},start=(2026,11,9),end=(2026,11,16),block_min=165)
        fs += fly("13:00",{3})
        d = next(d for d in result(routes=[lib(1,"05:00",{0}),lib(2,"13:00",{3})],fs=fs).decisions
                 if d.vroute_id=="1")
        self.assertEqual((d.category,d.target.dep,d.target.arr),(C.UPDATE,"12:00","14:45"))
        target = d.slot_evidence["target"]
        self.assertEqual((target["dep"],target["arr"],target["days"]["0"]),("12:00","14:45",{"acts":2,"recent":2}))

    def test_unparseable_end_date_does_not_abort_the_remaining_rows(self):
        ds = result(routes=[lib(1,"08:00",{0},end_date="11/20/2026"),lib(2,"12:00",{0})],fs=fly("12:00",{0})).decisions
        d = next(d for d in ds if d.vroute_id=="1")
        self.assertEqual((d.category,d.changes),(C.HOLD,[]))

    def test_matching_next_leg_does_not_retire_a_compatible_connection(self):
        earlier = X.series(NUM,CS,"ZGGG",O,"05:00",{0,2,4})
        d = next(d for d in result(routes=[lib(1,"08:00",{0,2,4})],fs=earlier).decisions if d.vroute_id=="1")
        self.assertEqual((d.category,d.changes),(C.HOLD,[]))

    def test_known_negative_before_carrier_field_change(self):
        h = proof([5,12,19])
        fs = X.series(NUM,"BJN1457",O,D,"08:00",{3},reg="B-ALT")
        d = next(d for d in result([plan("08:00",{3})],[lib(1,"08:00",{3})],fs,h).decisions if d.vroute_id=="1")
        self.assertEqual((d.slot_evidence["status"],d.category,d.target.callsign),("absent",C.RETIRE_DEFERRED,CS))

    def test_stale_p0_uses_the_librarys_published_number(self):
        w = World(routes=[X.vroute(1,"CCA051",O,D,"08:00","10:00",{0},number="CA51")])
        self.assertIn(("CA51","P0"),[(t.query,t.priority) for t in w.res.target_states])

    def test_gap_keeps_fleet_review_even_when_retirement_is_protected(self):
        legs = [X.leg("CAO305","ZSPD","ESSA","18:00","06:00",{1}),
                X.leg("CAO306","EBLG","ZSPD","12:00","22:00",{2})]
        route = X.vroute(1,"CAO305","ESSA","EBLG","08:00","10:00",{3})
        h = History(latest={"reg:B-P":T},intervals={"reg:B-P":[(X.ts(2026,10,23),T)]},
                    snapshots={"CAO":[FleetSnapshot(T-i*DAY,1,frozenset({"B-P"})) for i in (7,21)]})
        d = next(d for d in result(legs,[route],h=h).decisions if d.vroute_id=="1")
        self.assertEqual((d.slot_evidence["status"],d.category),("absent",C.HOLD))
        self.assertIn("FLEET_PROOF_REVIEW",d.review_flags)

    def test_an_ending_id_fourteen_hours_away_does_not_block_04(self):
        h = proof([5,12,19])
        # 14:00 is outside the 12h candidate window of 00:00, but on the same service day.
        fs = fly("05:00",{1},end=(2026,12,3)) + fly("14:00",{3},start=(2026,11,26),end=(2026,12,3))
        fs += [X.row("CA8888","CCD8888","ZGGG",O,X.ts(2026,12,4,8))]
        h.latest["flight:"+NUM] = X.ts(2026,12,4,8)
        res = result([plan("05:00",{1})],[lib(1,"05:00",{1}),lib(2,"00:00",{3},end_date="2026-12-17")],fs,h)
        old = next(d for d in res.decisions if d.vroute_id=="2")
        self.assertEqual((old.category,old.changes),(C.RETIRE,[]))
        new, = [d for d in res.decisions if d.csv_file=="04_routes_create" and d.target.callsign==CS]
        self.assertEqual((new.target.dep,new.target.days),("14:00",{3}))

    def test_one_moved_and_one_historical_on_time_flight_do_not_prove_a_move(self):
        fs = fly("08:00",{1})+fly("08:35",{2,4})
        fs += [X.row(NUM,CS,O,D,X.ts(2026,10,26,8)),X.row(NUM,CS,O,D,X.ts(2026,11,23,9))]
        ds = {d.vroute_id:d for d in result(routes=[lib("a","08:00",{0,1}),lib("b","08:35",{2,4})],
                                             fs=fs).decisions}
        self.assertEqual((ds["a"].target.days,ds["b"].target.days),({0,1},{2,4}))

    def test_reviewed_third_row_cannot_enable_a_two_id_transfer(self):
        h = proof([9,16,23])
        fs = fly("08:00",{1})+fly("10:00",{2})+fly("14:00",{3})
        fs += fly("10:00",{0},start=(2026,11,9)) + [X.row(NUM,CS,O,D,X.ts(2026,10,26,14))]
        routes = [lib("a","08:00",{0,1}),lib("b","10:00",{2}),lib("c","14:00",{0,3})]
        ds = {d.vroute_id:d for d in result(routes=routes,fs=fs,h=h).decisions}
        self.assertEqual((ds["a"].target.days,ds["b"].target.days),({0,1},{2}))

    def test_partial_move_cannot_depend_on_a_later_reviewed_03(self):
        fs = fly("08:00",{2})+fly("10:00",{1})+fly("10:00",{0},start=(2026,11,9))
        ds = {d.vroute_id:d for d in result(routes=[lib("a","08:00",{0,2}),lib("b","10:00",{1,3})],
                                             fs=fs,h=proof([5,12,19])).decisions}
        self.assertEqual((ds["a"].target.days,ds["b"].target.days),({0,2},{1}))
        self.assertIn("SLOT_MOVED",ds["a"].review_flags)

    def test_suppress_only_the_unconfirmed_part_of_a_planned_weekday_change(self):
        # Monday stays, Tuesday has adequate support, Friday was proposed but never confirmed.
        fs = fly("08:00",{0,1})
        d = next(d for d in result([plan("08:00",{0,1,4})],[lib(1,"08:00",{0})],fs).decisions if d.vroute_id)
        self.assertEqual(d.target.days,{0,1})
        self.assertEqual(d.details.get("suppressed_changes"),[{"field":"days","old":[0,1],"new":[0,1,4]}])
        self.assertIn("SLOT_EVIDENCE_INSUFFICIENT",d.review_flags)

    def test_no_flown_bank_keeps_distinct_pure_plan_micro_splits(self):
        legs = [plan("09:00",{0}),plan("09:10",{2}),plan("09:15",{4})]
        ds = [d for d in result(legs).decisions if d.target.callsign==CS]
        self.assertEqual([(d.category,d.target.dep) for d in ds],[(C.WATCH_PLAN,l.utc_dep) for l in legs])

    def test_unchanged_schedule_does_not_display_a_second_target(self):
        for fs in ([],fly("08:00",{0})):
            d = next(d for d in result([plan("08:00",{0})],[lib(1,"08:00",{0})],fs).decisions if d.vroute_id)
            self.assertNotIn("target",d.slot_evidence)

    def test_covered_unresolved_days_count_in_the_retained_weekday_denominator(self):
        h = proof([5,9,12,16,19,23])
        fs = [X.row(NUM,CS,O,D,X.ts(2026,11,9,8))]
        # With no arrival and a departure outside the slot, these covered dates stay unresolved.
        fs.extend(dict(X.row(NUM,CS,O,D,X.ts(2026,11,i,10)),sched_arr=None,real_arr=None) for i in (16,23))
        d = next(d for d in result([plan("08:00",{0,3})],[lib(1,"08:00",{0,3})],fs,h).decisions if d.vroute_id)
        self.assertEqual(d.slot_evidence["days"]["0"]["s"],"F")
        self.assertEqual(d.target.days,{0,3})
