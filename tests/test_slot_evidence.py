"""R1 contracts, independent of the action table: dates, exclusive claims, proof and frozen report fields."""
from dataclasses import replace
import datetime as dt
import tempfile
import unittest
from pathlib import Path

from tests import _support as S
from vcca import export_html, models, util_time as ut
from vcca.slot_history import DAY, FleetSnapshot, History

UTC = dt.timezone.utc
def ts(day, hm="00:00"):
    return int(dt.datetime.fromisoformat(day + "T" + hm).replace(tzinfo=UTC).timestamp())

KEY = ("CCA", "CCA1001", "ZBAA", "ZSPD")
START = ts("2026-11-02", "00:00")
T = ts("2026-11-26", "06:00")


class SlotEvidence(unittest.TestCase):
    def setUp(self):
        from vcca import slot_evidence as se
        self.se = se
        self.cfg = S.cfg()
        self.h = History()
        self.k = KEY

    def window(self, dep, arr, days, start=START, end=T + 3*DAY):
        return self.se.Window(ut.parse_hhmm(dep), ut.parse_hhmm(arr), frozenset(days), start, end)

    def row(self, dep, days, *, rid="v1", plans=(), arr=None, start=START):
        arr = arr or ut.fmt_hm(ut.parse_hhmm(dep)+120)
        w = self.window(dep, arr, days, start)
        return self.se.Slot(rid, w, tuple(plans))

    def movement(self, d, t, fid, *, seen=T):
        dep = ts(d,t)
        return self.se.Movement(fid, dep, dep+7200, "B-1", seen)

    def calc(self, slots, flights=(), cutoff=T, unsure=(), visits=None):
        return self.se.evaluate_route(self.k, slots, list(flights), unsure, self.h, cutoff,
                                      visits or {}, self.cfg)

    def target(self, dates, start=START-DAY, end=T, fetched=T, source="flight:CA1001"):
        for d in dates:
            service = (ts(d) // DAY)
            self.h.targets[(self.k, service)] = (source,)
        self.h.latest[source] = fetched
        self.h.intervals[source] = [(start,end)]

    def fleet(self, total=1, regs=("B-1",)):
        self.h.snapshots[self.k[0]] = [FleetSnapshot(ts(d), total, frozenset(regs))
                                        for d in ("2026-11-08", "2026-11-19")]
        for r in regs:
            self.h.latest["reg:"+r] = T
            self.h.intervals["reg:"+r] = [(START-DAY,T)]

    def test_negative_proof_is_per_day_and_equal_for_passenger_and_cargo(self):
        for op in ("CCA","CAO"):
            for target_days, proof, code in [([], "fleet", "fff."), (["2026-11-05","2026-11-12"],"mixed","ttf."),
                    (["2026-11-05","2026-11-12","2026-11-19"],"target","ttt.")]:
                self.k = (op, op+"1001", "ZBAA", "ZSPD")
                self.h = History()
                self.fleet()
                self.target(target_days)
                e, = self.calc([self.row("08:05",{3})])
                self.assertEqual((e["status"], e["proof"], e["daily"]["3"], e["daily_proof"]["3"]),
                                 ("absent", proof, "AAA.", code))
                self.assertEqual(e["days"]["3"]["proof"], proof)

    def test_coverage_gaps_partial_snapshot_and_wet_lease(self):
        days = ["2026-11-05","2026-11-12","2026-11-19"]
        self.fleet(total=25, regs=tuple(f"B-{i}" for i in range(24)))
        self.assertEqual(self.calc([self.row("08:05",{3})])[0]["daily"]["3"],"UUU.")
        self.fleet()
        self.h.intervals["reg:B-1"] = [(START-DAY,ts("2026-11-15")), (ts("2026-11-23"),T)]
        e, = self.calc([self.row("08:05",{3})])
        self.assertEqual((e["fresh"],e["status"],e["daily"]["3"]),(True,"unknown","AAU."))
        self.target([days[-1]])
        self.assertEqual(self.calc([self.row("08:05",{3})])[0]["days"]["3"]["proof"],"mixed")
        self.h.targets.clear()
        e, = self.calc([self.row("08:05",{3})], visits={ts("2026-11-11")//DAY: {"B-LEASE"}})
        self.assertEqual(e["daily"]["3"],"UUU.")

    def test_both_failed_proofs_explain_the_same_day(self):
        for failure in ("target_identity_unproven","coverage_insufficient","source_stale"):
            if failure != "target_identity_unproven":
                self.target(["2026-11-05"],start=ts("2026-11-06"),fetched=T if failure=="coverage_insufficient" else START)
            e, = self.calc([self.row("08:05",{3})])
            x = next(x for x in e["exceptions"] if x["week"]==0)
            self.assertEqual((x.get("reason"),x.get("target_reason")),("no_complete_fleet_snapshot",failure))

    def test_unresolved_flight_still_explains_why_neither_proof_applied(self):
        e, = self.calc([self.row("08:05",{3})],unsure=[ts("2026-11-05","08:05")])
        x = next(x for x in e["exceptions"] if x["week"]==0)
        self.assertEqual((x["reason"],x.get("target_reason"),x.get("fleet_reason")),
                         ("unresolved_flight","target_identity_unproven","no_complete_fleet_snapshot"))

    def test_uncertain_flight_near_original_clock_blocks_a_negative_despite_distant_plan(self):
        self.target(["2026-11-15"])
        s = self.row("19:45",{5},plans=[self.window("15:35","17:35",{6})])
        e, = self.calc([s],unsure=[ts("2026-11-14","10:45")])
        self.assertTrue(any(x.get("reason")=="unresolved_flight" for x in e["exceptions"]))

    def test_saved_mixed_and_all_flown_columns_decode_by_week(self):
        self.fleet()
        self.target(["2026-11-05","2026-11-12"])
        f = [self.movement(d,"23:45",d) for d in ("2026-11-04","2026-11-11","2026-11-18","2026-11-25",
                                                 "2026-11-09","2026-11-16","2026-11-23")]
        # At 23:45 UTC a Thursday's service date in Beijing is Friday.
        self.target(["2026-11-06","2026-11-13"])
        e, = self.calc([self.row("23:45",{0,2,3},start=ts("2026-11-03"))], f)
        self.assertEqual((e["status"],e["proof"],e["weeks"],e["week0"]),("flown",None,4,"2026-11-02"))
        self.assertEqual(e["daily"]["0"],".FFF")
        self.assertNotIn("2", e["daily"])
        self.assertEqual((e["days"]["2"]["acts"],e["days"]["2"]["last"]), (4,"2026-11-25"))
        self.assertEqual(e["daily_proof"]["3"],"ttf.")
        dec = models.Decision(models.DecisionCategory.KEEP, models.RouteTarget(*("CCA","CCA1001","CA1001","ZBAA","ZSPD")),
                              slot_evidence=e)
        meta = models.RunMeta("test","test","2026-11-27","2026-11-28","2026-10-25","2027-03-27",
                              slot_cutoff_ts=T,plan_tz_offset_min=480)
        with tempfile.TemporaryDirectory() as td:
            archive = models.dump_decisions(Path(td)/"decisions.json.gz", meta, [dec])
            saved, (loaded,) = models.load_decisions(archive)
        self.assertEqual((saved.slot_cutoff_ts, saved.plan_tz_offset_min),(T,480))
        r, detail = export_html._row(0,loaded,lambda _: "", "")
        self.assertEqual((r["se"], r["ss"]),("F.FA...","f"))
        self.assertEqual(detail["sev"],e)
        self.assertNotIn("daily",r)
        frozen = detail["sev"]
        wed = [dt.date.fromisoformat(frozen["week0"])+dt.timedelta(days=2+7*i) for i in range(frozen["weeks"])]
        self.assertEqual([d.day for d in wed],[4,11,18,25])
        self.assertEqual(list(zip([d.day+1 for d in wed],frozen["daily"]["3"],frozen["daily_proof"]["3"])),
                         [(5,"A","t"),(12,"A","t"),(19,"A","f"),(26,".",".")])

    def test_pairing_global_optimum_ambiguity_and_original_utc_weekday(self):
        d = "2026-11-10"
        flights = [self.movement(d,hm,hm) for hm in ("11:00","18:00")]
        slots = [self.row(hm,{1},rid=hm) for hm in ("05:00","13:00")]
        a,b = self.calc(slots,flights)
        self.assertEqual([x["days"]["1"]["acts"] for x in (a,b)],[1,1])
        self.assertEqual([next(y["flight"] for y in x["exceptions"] if "flight" in y) for x in (a,b)],["11:00","18:00"])
        slots[1] = self.row("07:00",{1},rid="v2")
        a,b = self.calc(slots,[self.movement(d,hm,hm) for hm in ("09:00","11:00")])
        self.assertTrue(all(x["days"]["1"]["acts"] == 0 and any(y["reason"]=="ambiguous_assignment" for y in x["exceptions"]) for x in (a,b)))
        slot = self.row("00:05",{1},arr="02:05",plans=[self.window("23:55","01:55",{0})])
        e, = self.calc([slot],[self.movement(d,"00:45","cross")])
        self.assertEqual(set(e["days"]), {"1"})
        self.assertEqual(e["days"]["1"]["s"],"F")

    def test_two_planned_flights_shortfall_is_absence_not_duplicate(self):
        paa = self.window("04:00","06:00",{1})
        pbb = self.window("08:00","10:00",{1})
        self.fleet()
        a,b = self.calc([self.row("04:00",{1},plans=[paa]), self.row("08:00",{1},rid="v2",plans=[pbb])],
                        [self.movement("2026-11-10","04:00","flown")])
        self.assertEqual(b["daily"]["1"][1],"A")
        a,b = self.calc([self.row("04:00",{1},plans=[paa]), self.row("08:00",{1},rid="v2")],
                        [self.movement("2026-11-10","04:00","unique")])
        self.assertEqual(b["daily"]["1"][1],"D")
        self.assertEqual(b["daily_proof"]["1"][1],"f")
        self.assertEqual(next(z["covered_by"] for z in b["exceptions"] if "covered_by" in z),
                         [{"vroute_id":"v1","flight":"unique"}])

    def test_stale_positive_retained_and_recent_consistent_move_precedes_stop(self):
        s = self.row("04:00",{0},start=ts("2026-10-25"))
        flights = [self.movement("2026-10-26","04:00","old",seen=ts("2026-10-28"))]
        e, = self.calc([s],flights)
        self.assertEqual((e["fresh"],e["days"]["0"]["acts"],e["status"]),(False,1,"unknown"))
        self.assertIn("F",e["daily"]["0"])
        flights += [self.movement(d,"08:00",d) for d in ("2026-11-09","2026-11-16","2026-11-23")]
        e, = self.calc([s],flights)
        self.assertEqual((e["status"],e["bank"],e["bank_acts"]),("moved","08:00-10:00",3))

    def test_new_target_weekday_gets_only_unclaimed_flights(self):
        orig = self.row("04:00",{0})
        s = replace(orig, target=self.window("04:00","06:00",{0,1}))
        fs = [self.movement(d,"04:00",d) for d in ("2026-11-09","2026-11-10","2026-11-17")]
        e, = self.calc([s],fs)
        self.assertEqual(set(e["days"]), {"0"})
        self.assertEqual(e["target"]["days"]["1"], {"acts":2,"recent":2})
        other = self.row("04:00",{1},rid="existing")
        e, kept = self.calc([s,other],fs)
        self.assertEqual((e["target"]["days"]["1"]["acts"], kept["days"]["1"]["acts"]),(0,2))

    def test_missing_arrival_cannot_displace_two_certain_matches(self):
        slots = [self.row(t,{1},rid=t) for t in ("05:00","13:00")]
        flights = [self.movement("2026-11-10",t,t) for t in ("05:00","13:00","09:00")]
        flights[-1] = replace(flights[-1],arr=None)
        self.assertEqual([e["days"]["1"]["s"] for e in self.calc(slots,flights)], ["F","F"])

    def test_no_global_cutoff_keeps_historical_facts_not_current_status(self):
        e, = self.calc([self.row("05:00",{1})],[self.movement("2026-11-10","05:00","id")],cutoff=None)
        self.assertEqual((e["fresh"],e["days"]["1"]["s"],e["days"]["1"]["acts"]),(False,"U",1))
        self.assertIn("F",e["daily"]["1"])

    def test_unrelated_fresh_negative_does_not_refresh_old_positive(self):
        s = self.row("04:00",{0})
        self.target(["2026-11-23"],start=ts("2026-11-21"))
        e, = self.calc([s],[self.movement("2026-11-16","04:00","old",seen=ts("2026-11-17"))])
        self.assertEqual((e["fresh"], e["status"], e["daily"]["0"][-2:]), (True,"unknown","FA"))

    def test_two_positive_flights_in_one_merged_display_cell_are_still_counted(self):
        p = [self.window(t,a,{1}) for t,a in (("04:00","06:00"),("04:30","06:30"))]
        s = self.se.Slot(None,p[0],tuple(p))
        e, = self.calc([s],[self.movement("2026-11-10",t,t) for t in ("04:00","04:30")])
        self.assertEqual((e["days"]["1"]["acts"],e["days"]["1"]["recent"],e["days"]["1"]["last"]),
                         (2,2,"2026-11-10"))

    def test_confirmed_stop_duplicate_and_one_use_for_extras(self):
        dates = ("2026-11-09","2026-11-16","2026-11-23")
        self.target(dates,start=ts("2026-10-20"))
        slot = self.row("04:00",{0},start=ts("2026-10-25"))
        self.target(["2026-11-02"],start=ts("2026-10-20"))
        old = self.movement("2026-10-26","04:00","old")
        e, = self.calc([slot],[old])
        self.assertEqual((e["days"]["0"]["s"],e["status"],e["proof"]),("S","stopped","target"))
        other = self.row("08:00",{0},rid="also")
        fs = [self.movement(d,"04:00",d) for d in dates]
        # Do not turn an uncovered week into an effective negative observation.
        self.h.targets.pop((self.k,ts("2026-11-02")//DAY))
        a,b = self.calc([slot,other],fs)
        self.assertEqual((b["status"], b["proof"]),("duplicate","target"))
        extra = replace(other,rid=None,candidate=True)
        a,b = self.calc([slot,extra],[self.movement(d,"08:00",d) for d in dates])
        self.assertEqual((a["status"], b["days"]["0"]["acts"]),("moved",0))
