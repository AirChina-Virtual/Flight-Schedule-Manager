"""Boundary between legacy classification inputs and R1: identities, effective dates and snapshot reporting."""
import unittest

from tests import _support as S
from tests.test_slot_evidence import KEY, T, ts
from vcca import caac, export_html, models
from vcca.slot_history import DAY, History


class Inputs(unittest.TestCase):
    def test_leg_validity_crosses_new_year_with_overnight_second_leg(self):
        from vcca.slot_inputs import plan_windows
        from vcca.caac import group_legs
        cfg = S.cfg()
        raw = dict(FD1="CCA1001", FD3="1234567", FD4="ZBAA", FD5="2300", FD6="0100",
                   FD7="ZSPD", FD8="0210", FD9="0420", FD10="ZGGG", FD23="1231", FD24="0101")
        leg = caac.parse_row_legs(raw,target_ops=cfg.target_ops)[1]
        group, = group_legs([leg], {}).values()
        w, = plan_windows(cfg, group, group.raw_slots)
        self.assertEqual([p[0] for _,p in w.occurrences(ts("2027-01-04"), 480*60)],
                         [ts("2026-12-31","18:10"), ts("2027-01-01","18:10")])

    def test_only_verified_identities_and_actual_departures_advance_cutoff(self):
        from vcca.slot_inputs import collect_facts
        cfg, h = S.cfg(), History()
        dep = ts("2026-11-10","04:00")
        base = dict(id="A", callsign="CCA1001", number="CA1001", origin_icao="ZBAA", dest_icao="ZSPD",
                    real_dep=dep, real_arr=dep+7200, registration="B-1", source="reg:B-1", first_seen=T,last_seen=T)
        h.successful.add(("reg:B-1",T))
        rows = [base,dict(base,id="duplicate"), dict(base,id="sched", real_dep=None,real_arr=None,sched_dep=T+2*DAY),
                dict(base,id="landing", real_dep=None, sched_dep=T, real_arr=T),
                dict(base,id="weak",callsign="",aircraft_code="77F",number="CA1001",real_dep=dep+DAY),
                dict(base,id="wrong-number",number="CA1002",real_dep=dep+2*DAY),
                dict(base,id="void",real_dep=T+3*DAY,status_generic="canceled")]
        f = collect_facts(cfg, rows, {}, h)
        self.assertEqual(f.cutoff,dep)
        self.assertEqual([(a.dep,a.seen) for a in f.flights[KEY]], [(dep,T)])
        self.assertIn(dep+DAY, f.uncertain(("CAO","CAO1001",*KEY[2:]),"CA1001"))
        self.assertIn(dep+2*DAY, f.uncertain(("CCA","CCA1002",*KEY[2:]),"CA1002"))
        self.assertTrue(f.uncertain(KEY,"CA1001"))
        self.assertEqual(f.visits["CCA"][(dep+480*60)//DAY],{"B-1"})

    def test_library_ignores_import_start_respects_end_and_leaves_old_archive_frozen(self):
        from vcca.slot_inputs import library_window
        r = models.RouteTarget("CCA","CCA1001","CA1001","ZBAA","ZSPD",dep="10:00",arr="12:00",
                               days=frozenset(range(7)),start_date="2026-11-02 10:01:00",end_date="2026-11-04 09:59:00")
        w = library_window(S.cfg(), r)
        departures = [p[0] for _,p in w.occurrences(T, 480*60)]
        self.assertEqual(departures[0], ts("2026-10-25","10:00"))
        self.assertEqual(departures[-2:], [ts("2026-11-02","10:00"),ts("2026-11-03","10:00")])
        d = models.Decision.from_dict({"category":"KEEP","target":r.to_dict()})
        self.assertIsNone(d.slot_evidence)
        row,detail = export_html._row(0,d,str,"")
        self.assertNotIn("ss",row)
        self.assertNotIn("sev",detail)
        r.end_date = "0000-00-00"
        self.assertEqual(list(library_window(S.cfg(),r).occurrences(T,480*60)), [])

    def test_two_sheets_same_row_reference_retain_both_valid_periods(self):
        from vcca.slot_inputs import plan_windows
        cfg = S.cfg()
        raw = dict(FD1="CCA1001",FD3="1234567",FD4="ZBAA",FD7="ZSPD",FD5="1200",FD6="1400")
        legs = [caac.parse_row_legs(dict(raw, FD23=d, FD24=d),target_ops=cfg.target_ops,
                                    src_file="both.xls",src_row=2)[0] for d in ("1103","1110")]
        g, = caac.group_legs(legs, {}).values()
        w = plan_windows(cfg,g,g.raw_slots)
        self.assertEqual(sorted(p[0] for a in w for _,p in a.occurrences(T,480*60)),
                         [ts("2026-11-03","04:00"),ts("2026-11-10","04:00")])
