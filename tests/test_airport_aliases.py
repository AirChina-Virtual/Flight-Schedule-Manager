import dataclasses
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests import _support as S

sys.path.insert(0, str(S.WORK_DIR / "tests/fixtures/reconcile"))
import vcca_synth as W
from vcca import caac, config, export_csv, export_html, reconcile, status
from vcca.airport_aliases import resolve
from vcca.fr24_client import FetchResult
from vcca.fr24_store import FR24Store
from vcca.models import PlanData


class AirportAliases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = config.load_config("2026-27-1", home=S.FIXTURE_HOME)

    def test_unique_auto_manual_precedence_and_conflicts(self):
        cfg = self.cfg
        site = config.set_toml_key(cfg.settings_file.read_text(encoding="utf-8"), "airports", "alias", {"ZOLD": "ZMAN"})
        season = cfg.season_file.read_text(encoding="utf-8") + '\n[airports]\nalias = { ZALT = "ZMAN" }'
        with config.text_overrides({cfg.settings_file: site, cfg.season_file: season}):
            cfg = config.load_config(cfg.season_name, home=cfg.home)
        legs = [W.leg("CCA1001", orig, "ZBAA", "02:00", "04:00", {0})
                for orig in ("ZOLD", "ZNEW", "ZAMB", "ZSJA", "ZALT")]
        rows = W.series("CA1001", "CCA1001", "ZNEW", "ZBAA", "02:00", {0})
        vam = W.snapshot([], airports=("ZBAA", "ZMAN", "ZAUT", "ZAMB", "ZONE", "ZTWO"))
        for ap, ia in [("ZAUT", "AAA"), ("ZONE", "BBB"), ("ZTWO", "BBB"), ("ZAMB", "CCC")]:
            vam.airports[ap] = dataclasses.replace(vam.airports[ap], iata=ia)
        rows += W.series("CA1002", "CCA1002", "ZBAD", "ZBAA", "02:00", {1})
        info = {c: ("AAA", "") for c in ("ZNEW", "ZOLD", "ZSJA", "ZAMB")}
        info["ZBAD"] = ("BBB", "")
        with tempfile.TemporaryDirectory() as td:
            cfg = dataclasses.replace(cfg, cache_dir=Path(td))
            with FR24Store.open(cfg) as st:
                for c, (iata, name) in info.items():
                    st.upsert_airport_info(c, iata, name)
                st.upsert_rows(rows, source="reg:B-0001", seen_at=W.NOW)
            with patch.object(caac, "load_plan", return_value=PlanData([{}], legs, {})), \
                 patch("vcca.vamsys.load_vamsys", return_value=vam):
                inp = reconcile.load_inputs(cfg, log=lambda _: None)
        result = reconcile.run_reconcile(cfg, inp, now=W.NOW)
        payload = export_html.build_payload(result.meta, result.decisions, cfg, vamsys=vam)
        aliases = {a["from"]: (a["to"], a["source"], a["routes"]) for a in payload["audit"]["aliases"]}
        self.assertEqual(aliases, {"ZSJA": ("ZAUT", "auto", 1), "ZNEW": ("ZAUT", "auto", 1),
                                   "ZOLD": ("ZMAN", "manual", 1), "ZALT": ("ZMAN", "manual", 1),
                                   "ZPLX": ("ZPMS", "builtin", 0)})
        self.assertEqual(payload["audit"]["alias_conflicts"],
                         [{"code": "ZBAD", "iata": "BBB", "candidates": ["ZONE", "ZTWO"]}])
        self.assertTrue(any("ZBAD" in w for w in result.meta.warnings))
        self.assertIn(("CCA", "CCA1001", "ZAMB", "ZBAA"), inp.groups)  # present ICAO never auto-maps
        self.assertIn(("CCA", "CCA1001", "ZAUT", "ZBAA"), inp.index.by_key)
        for d in result.decisions:
            fields = json.dumps(d.to_dict())
            for old in aliases:
                self.assertNotIn(old, fields)
        self.assertNotIn("ZAUT", [d.target.orig for d in result.decisions if d.category == "AIRPORT_ADD"])

    def test_rotation_gap_compares_canonical_endpoints(self):
        legs = [W.leg("CCA1001", "ZBAA", "ZSJA", "02:00", "04:00", {0}),
                W.leg("CCA1002", "ZSGS", "ZBAA", "06:00", "08:00", {0})]
        self.assertEqual(caac.detect_rotation_gaps(legs, alias={"ZSJA": "ZSGS"}), {})

    def test_target_iata_must_be_identified_by_vamsys(self):
        airports = W.snapshot([], airports=("ZNEW", "ZBAD")).airports
        airports["ZBAD"] = dataclasses.replace(airports["ZBAD"], iata="N/A")
        info = {"ZOLD": ("AAA", ""), "ZNEW": ("AAA", ""), "ZERR": ("N/A", "")}
        resolved = resolve({}, airports, info, ["ZOLD", "ZERR"])
        self.assertNotIn("ZOLD", resolved.mapping)  # the cache alone cannot identify a VAMSYS destination
        self.assertNotIn("ZERR", resolved.mapping)

    def test_unavailable_airport_catalog_does_not_discard_flights(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = dataclasses.replace(self.cfg, cache_dir=Path(td))
            with FR24Store.open(cfg) as st:
                st.upsert_rows([W.row("CA1001", "CCA1001", "ZBAA", "ZSPD", W.ts(2026, 11, 17, 2))],
                               source="flight:CA1001", seen_at=W.NOW)
                st.conn.execute("DROP TABLE airport_info")
            rows, _, source = reconcile._load_fr24_rows(cfg, lambda _: None)
        self.assertEqual((source, len(rows)), ("store", 1))

    def test_cache_and_status_agree_on_fr24_codes_including_iata_only_rows(self):
        base = self.cfg
        with tempfile.TemporaryDirectory() as td:
            cfg = dataclasses.replace(base, cache_dir=Path(td))
            vam = W.snapshot([], airports=("ZBAA", "ZNEW", "ZTWO", "BBB"))
            for code, icao, iata in [("ZNEW", "ZNEW", "AAA"), ("ZTWO", "ZTWO", "BBB"), ("BBB", "ZONE", "BBB")]:
                vam.airports[code] = dataclasses.replace(vam.airports[code], icao=icao, iata=iata)
            with FR24Store.open(cfg) as st:
                # The catalogue supplies ZCAT for IATA-only rows; a normal history page supplies ZOLD/AAA.
                st.upsert_airport_info("ZCAT", "AAA", "")
                for n, code, iata in [("1001", None, "AAA"), ("1002", "ZOLD", "AAA"), ("1003", "ZAMB", "BBB")]:
                    rows = [dict(r, origin_iata=iata) for r in W.series(
                        "CA"+n, "CCA"+n, code, "ZBAA", "02:00", {0}, reg="B-"+n)]
                    page = FetchResult("CA"+n, "flight", 200, rows, fetched_at=W.NOW)
                    st.upsert_rows(rows, source="flight:CA"+n, seen_at=W.NOW, fetch_result=page)
            pd = PlanData([], [], {})
            with patch.object(caac, "load_plan", return_value=pd), patch("vcca.vamsys.load_vamsys", return_value=vam), \
                 patch.object(config, "load_config", return_value=cfg):
                inp = reconcile.load_inputs(cfg, log=lambda _: None)
                sc = status.collect_status()["config"]
            res = reconcile.run_reconcile(cfg, inp, now=W.NOW)
            self.assertFalse(sc["airport_alias_partial"])
            self.assertEqual(sc["airport_aliases"], res.meta.airport_aliases)
            self.assertEqual({a["from"]: a["to"] for a in sc["airport_aliases"] if a["source"] == "auto"},
                             {"ZCAT": "ZNEW", "ZOLD": "ZNEW"})
            self.assertEqual(res.meta.alias_conflicts, [{"code": "ZAMB", "iata": "BBB", "candidates": ["ZONE", "ZTWO"]}])
            self.assertEqual(res.meta.alias_route_counts, {"ZCAT": 1, "ZOLD": 1})
            csv = export_csv.plan_csv(res.meta, res.decisions, cfg)
            self.assertGreater(sum(csv.counts.values()), 0)
            for code in ("ZCAT", "ZOLD"):
                self.assertNotIn(code, repr(csv.files))
            self.assertIn("ZNEW", repr(csv.files))

    def test_alias_use_survives_deduplication(self):
        rows = [W.row("CA1001", "CCA1001", code, "ZBAA", W.ts(2026, 11, 17, 2), source=source, fid=False)
                for code, source in [("ZSGS", "board:ZBAA"), ("ZSJA", "flight:CA1001")]]
        inp = W.inputs(self.cfg, [], W.snapshot([]), rows)
        self.assertEqual(len(inp.index.obs), 1)
        self.assertEqual(inp.index.alias_routes.get("ZSJA"), {("CCA", "CCA1001", "ZSGS", "ZBAA")})

    def test_gap_uses_the_same_endpoint_as_the_attributed_flight(self):
        legs = [W.leg("CAO305", "ZSPD", "ZOLD", "18:00", "06:00", {1}),
                W.leg("CAO306", "ZRET", "ZSPD", "12:00", "22:00", {2})]
        aliases = {"ZOLD": "ZMID", "ZMID": "ZFIN"}
        vam = W.snapshot([], airports=("ZSPD", "ZMID", "ZFIN", "ZRET"))
        with tempfile.TemporaryDirectory() as td:
            cfg = dataclasses.replace(self.cfg, cache_dir=Path(td), manual_airport_alias=aliases, airport_alias=aliases)
            with FR24Store.open(cfg) as st:
                rows = W.series(None, "CAO305", "ZOLD", "ZRET", "07:00", {2}, ac="B77L")
                page = FetchResult("B-0001","reg",200,rows,fetched_at=W.NOW)
                st.upsert_rows(rows,source="reg:B-0001",seen_at=W.NOW,fetch_result=page)
            with patch.object(caac, "load_plan", return_value=PlanData([], legs, {})), \
                 patch("vcca.vamsys.load_vamsys", return_value=vam):
                inp = reconcile.load_inputs(cfg, log=lambda _: None)
            ds = reconcile.run_reconcile(cfg, inp, now=W.NOW).decisions
        d = next(d for d in ds if (d.target.orig, d.target.dest) == ("ZMID", "ZRET"))
        self.assertEqual(d.category, "CREATE_FR24")
        self.assertIn("ROTATION_GAP_LEG", {r.code for r in d.reasons})
