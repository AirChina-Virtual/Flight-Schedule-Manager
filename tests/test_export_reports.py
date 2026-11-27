"""export_xlsx sheets / row counts, export_html generation + diff_runs, report_summary."""

import copy
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook

from tests import _support as S

sys.path.insert(0, str(S.WORK_DIR / "tests" / "fixtures" / "export"))
import export_world as W  # noqa: E402

from vcca import export_html as H, export_xlsx as X, report_summary as RS  # noqa: E402
from vcca.models import dump_decisions, read_json_any  # noqa: E402


class TestXlsx(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        meta, ds, vs = W.world()
        cls.path = X.export_xlsx(Path(cls.tmp.name), meta, ds, S.cfg(), vs)
        cls.wb = load_workbook(cls.path)

    @classmethod
    def tearDownClass(cls):
        cls.wb.close()
        cls.tmp.cleanup()

    def data_rows(self, name):
        return [r for r in self.wb[name].iter_rows(min_row=2, values_only=True) if any(v is not None for v in r)]

    def test_sheets(self):
        self.assertEqual(tuple(self.wb.sheetnames), X.SHEETS)

    def test_row_counts(self):
        expect = {"1 新增": 5, "2 调整": 5, "3 停用": 4, "4 计划外临时航班": 2, "5 待观察": 2, "6 一致": 2,
                  "7 去回程缺失段": 2, "9 人工复核": 2}
        for name, n in expect.items():
            self.assertEqual(len(self.data_rows(name)), n, name)
            ws = self.wb[name]
            self.assertEqual(ws.freeze_panes, "A2", name)
            self.assertTrue(ws.auto_filter.ref, name)

    def test_update_sheet_fields(self):
        ws = self.wb["2 调整"]
        head = [c.value for c in ws[1]]
        row = next(r for r in self.data_rows("2 调整") if r[0] == "100")
        get = dict(zip(head, row))
        self.assertEqual((get["现行起飞"], get["推荐起飞"]), ("01:00", "01:20"))
        self.assertIn("按FR24实飞校准时刻", get["原因"])
        self.assertEqual(get["CSV"], "03_routes_update")
        row = dict(zip(head, next(r for r in self.data_rows("2 调整") if r[0] == "109")))
        self.assertIn("一三五→一三", row["原因"])        # JSON day lists rendered as weekdays

    def test_review_and_overview(self):
        head = [c.value for c in self.wb["9 人工复核"][1]]
        flags = {dict(zip(head, r))["复核标记"] for r in self.data_rows("9 人工复核")}
        self.assertEqual(flags, {"WEEKDAY_DROPPED", "UNRATED_AIRPORT"})
        text = "\n".join(str(v) for r in self.wb["0 总览"].iter_rows(values_only=True) for v in r if v is not None)
        for frag in ("revision 7", "通过", "time_override_min_acts", "extra_only_hit", "04_routes_create_4.csv",
                     "AIRPORT_ADD"):
            self.assertIn(frag, text)
        audit = "\n".join(str(v) for r in self.wb["8 机队与机场审计"].iter_rows(values_only=True) for v in r if v)
        self.assertIn("ZBAL", audit)
        self.assertIn("BAYANHOT", audit)


class TestDiff(unittest.TestCase):
    def test_diff_runs(self):
        _, cur, _ = W.world()
        _, prev = W.previous_world()
        dr = H.diff_runs(prev, cur)
        self.assertEqual([e["callsign"] for e in dr["added"]], ["CCA2002"])
        self.assertEqual([e["callsign"] for e in dr["removed"]], ["CCA2999"])
        self.assertEqual(len(dr["changed"]), 1)
        ch = dr["changed"][0]
        self.assertEqual((ch["vroute_id"], ch["prev_category"], ch["category"]), ("100", "KEEP", "UPDATE"))
        self.assertEqual({x["field"] for x in ch["diffs"]}, {"category", "dep", "arr", "changes"})
        self.assertEqual(H.diff_runs(cur, cur), {"added": [], "removed": [], "changed": []})

    def test_duplicate_keys_kept(self):
        _, cur, _ = W.world()
        dup = cur + [cur[-2]]
        self.assertEqual(len(H.diff_runs(cur, dup)["added"]), 1)


class TestHtml(unittest.TestCase):
    def test_generate(self):
        meta, ds, vs = W.world()
        pmeta, prev = W.previous_world()
        with tempfile.TemporaryDirectory() as tmp:
            prev_dir = Path(tmp) / "2026-11-26_0100"
            dump_decisions(prev_dir / "decisions.json", pmeta, prev)
            ds[0].details["name"] = "</script><b>x</b>"   # must stay inert inside the JSON blob
            p = H.export_html(Path(tmp) / "run", meta, ds, S.cfg(), previous_run_dir=prev_dir, vamsys=vs)
            html = p.read_text(encoding="utf-8")
        self.assertEqual(html.count("</script>"), 3)
        self.assertNotRegex(html, r"""(?:src|href)\s*=\s*["']?(?:https?:)?//""")   # no external resources
        self.assertIn("color-scheme:light dark", html)             # light / dark follow the system setting
        blob = re.search(r'<script type="application/json" id="data">(.*?)</script>', html, re.S).group(1)
        data = json.loads(blob)
        det = json.loads(re.search(r'<script type="application/json" id="detail">(.*?)</script>', html, re.S).group(1))
        self.assertEqual(len(data["rows"]), len(ds))
        self.assertEqual(len(det), len(ds))
        self.assertNotIn("detail", data)
        self.assertEqual(data["diff"]["prev_run"], "2026-11-26_0100")
        self.assertEqual(len(data["diff"]["added"]), 1)
        self.assertEqual(det[0]["det"]["name"], "</script><b>x</b>")
        self.assertTrue(any(c["code"] == "UPDATE" and c["n"] == 5 for c in data["cats"]))
        self.assertEqual(data["cal_range"]["start"], meta.season_start)
        self.assertEqual(data["cal_range"]["tol"], S.cfg().thresholds.plan_attach[0])
        self.assertIn("cal", det[0]["ev"])
        self.assertFalse({"ev", "tgt", "cur", "plan", "det"} & set(data["rows"][0]))   # table rows stay small
        self.assertIn("function calendar(r,m)", html)
        self.assertIn("function slotTable(r)", html)

    def test_report_files_and_streamed_html(self):
        meta, ds, vs = W.world()
        payload = H.build_payload(meta, ds, S.cfg(), vamsys=vs)
        rows, det = payload["rows"], payload["detail"]
        # table rows carry the VAMSYS weekdays ("cd") exactly when the days change (the table's old -> new view)
        days_changed = [r["i"] for r in rows if any(c["f"] == "days" for c in r["ch"])]
        self.assertTrue(days_changed)
        self.assertEqual([r["i"] for r in rows if "cd" in r], days_changed)
        self.assertTrue(all(rows[i]["cd"] == det[i]["cur"]["days"] for i in days_changed))
        with tempfile.TemporaryDirectory() as tmp:
            rd = Path(tmp)
            self.assertFalse(H.report_files_fresh(rd))                  # no decisions
            dump_decisions(rd / "decisions.json.gz", meta, ds)
            self.assertFalse(H.report_files_fresh(rd))
            H.write_report_files(rd, payload)
            self.assertTrue(H.report_files_fresh(rd))
            main = read_json_any(rd / H.REPORT_FILE)
            self.assertEqual(main, json.loads(json.dumps({k: v for k, v in payload.items() if k != "detail"},
                                                         default=str)))
            self.assertEqual(len(read_json_any(rd / H.DETAIL_FILE)), len(ds))
            html = b"".join(H.iter_report_html(rd, "t<1>")).decode("utf-8")
            self.assertIn("<title>t&lt;1&gt;</title>", html)
            self.assertEqual(html.count("</script>"), 3)
            os.utime(rd / H.REPORT_FILE, ns=(0, 0))                     # older than the decisions -> stale
            self.assertFalse(H.report_files_fresh(rd))

    def test_review_notes_and_airport_names(self):
        meta, ds, vs = W.world()
        payload = H.build_payload(meta, ds, S.cfg(), vamsys=vs)
        self.assertEqual(next(iter(payload)), "v")
        self.assertEqual(payload["v"], H.REPORT_VERSION)
        rows = {r["i"]: r for r in payload["rows"]}
        for i, d in enumerate(ds):
            self.assertEqual("rn" in rows[i], d.needs_review)
        dropped = next(rows[i] for i, d in enumerate(ds) if "WEEKDAY_DROPPED" in d.review_flags)
        self.assertEqual(dropped["dd"], "5")                        # Friday (一三五→一三)
        self.assertEqual(dropped["rn"], "周五未执行")
        names = payload["airports"]
        self.assertEqual(names["ZBAA"], "北京首都")                  # the comment in rules/airport_grades.toml
        self.assertTrue(set(names) <= {a for d in ds for a in (d.target.orig, d.target.dest)})
        self.assertEqual(H.airport_names({"ZBAA", "QQQQ"}), {})     # no config, no VAMSYS: unnamed airports left out

    def test_rotation_gap_flag(self):
        meta, ds, vs = W.world()
        rows = H.build_payload(meta, ds, S.cfg(), vamsys=vs)["rows"]
        gaps = [r for r in rows if r.get("gap")]
        self.assertEqual({str(x.code) for r in gaps for x in ds[r["i"]].reasons if "ROTATION_GAP" in str(x.code)},
                         {"ROTATION_GAP_LEG", "HOLD_ROTATION_GAP_BLIND"})
        self.assertEqual(len(gaps), 2)
        self.assertTrue(all(r.get("gap") is None for r in rows if r not in gaps))

    def test_fleet_and_airport_audit(self):
        meta, ds, vs = W.world()
        audit = H.build_payload(meta, ds, S.cfg(), vamsys=vs)["audit"]
        self.assertEqual(sorted(f["fleet_id"] for f in audit["fleets"]), sorted(vs.fleets))
        self.assertEqual(set(audit["fleets"][0]), {"fleet_id", "type_code", "kind", "aircraft", "routes_now",
                                                   "routes_after", "in_rules", "note"})
        missing = {e["icao"]: e for e in audit["missing"]}
        self.assertEqual(missing["ZBAL"]["name"], "BAYANHOT")              # the AIRPORT_ADD decision
        self.assertEqual(missing["ZBAL"]["csv"], "01_airports_add_待复核"
                         if next(d for d in ds if d.category == "AIRPORT_ADD").needs_review else "01_airports_add")
        self.assertEqual((missing["ZBAL"]["n"], len(missing["ZBAL"]["routes"])), (1, 1))
        for e in audit["unrated"]:
            self.assertFalse(S.cfg().airport_rules.is_rated(e["icao"]))
        # without VAMSYS (fleet labels unavailable) or without a config the parts that need it are left out
        self.assertIsNone(H.build_payload(meta, ds, S.cfg())["audit"]["fleets"])
        bare = H.build_payload(meta, ds)["audit"]
        self.assertEqual((bare["fleets"], bare["unrated"]), (None, None))
        self.assertEqual([e["icao"] for e in bare["missing"]], ["ZBAL"])

    def test_audit_route_list_is_cut(self):
        meta, ds, _ = W.world()
        new = next(d for d in ds if d.depends_on_airports)
        extra = []
        for i in range(H.AUDIT_ROUTES_SHOWN + 3):
            d = copy.deepcopy(new)
            d.target.callsign = f"CCA{3000 + i}"
            extra.append(d)
        e = H.build_payload(meta, ds + extra)["audit"]["missing"][0]
        self.assertEqual(len(e["routes"]), H.AUDIT_ROUTES_SHOWN)
        self.assertEqual((e["n"], e["more"]), (H.AUDIT_ROUTES_SHOWN + 4, 4))

    def test_old_report_files_are_stale(self):
        meta, ds, _ = W.world()
        with tempfile.TemporaryDirectory() as tmp:
            rd = Path(tmp)
            dump_decisions(rd / "decisions.json", meta, ds)
            payload = H.build_payload(meta, ds, S.cfg())
            H.write_report_files(rd, payload)
            self.assertTrue(H.report_files_fresh(rd))
            del payload["v"]                                        # written before the payload had a version
            H.write_report_files(rd, payload)
            self.assertFalse(H.report_files_fresh(rd))

    def test_without_previous(self):
        meta, ds, _ = W.world()
        with tempfile.TemporaryDirectory() as tmp:
            html = H.export_html(Path(tmp), meta, ds, S.cfg()).read_text(encoding="utf-8")
        self.assertIn('"diff":null', html)


class TestSummary(unittest.TestCase):
    def test_summary(self):
        meta, ds, vs = W.world()
        s = RS.summarize(meta, ds, csv_counts={"02_routes_retire": 2}, vamsys=vs, warnings=["w1"])
        self.assertTrue(s["closure_ok"])
        self.assertEqual(s["needs_review"], 2)
        self.assertEqual(s["counts"]["UPDATE"], 5)
        self.assertEqual(s["csv"], {"02_routes_retire": 2})
        self.assertIn("w1", s["warnings"])
        with tempfile.TemporaryDirectory() as tmp:
            p = RS.write_summary(Path(tmp), meta, ds, csv_counts={"x": 1})
            self.assertEqual(json.loads(p.read_text(encoding="utf-8"))["csv"], {"x": 1})

    def test_closure_detects_problems(self):
        meta, ds, vs = W.world()
        ds = [d for d in ds if d.vroute_id != "102"] + [d for d in ds if d.vroute_id == "100"]
        c = RS.closure_check(meta, ds, vs)
        self.assertFalse(c["ok"])
        self.assertEqual(c["duplicates"], ["100"])
        self.assertEqual(c["undecided_now"], ["102"])

    def test_fmt_ts(self):
        self.assertEqual(RS.fmt_ts(1795662300), "2026-11-26 11:05 BJT (11-26 03:05Z)")
        self.assertEqual(RS.fmt_ts(None), "")


if __name__ == "__main__":
    import unittest as _u

    _u.main()
