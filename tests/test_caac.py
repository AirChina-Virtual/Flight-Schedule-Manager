"""CAAC plan parsing: counts (equal to the former rebuild_vamsys_plan.py results) and grouping."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests import _support as S
from vcca import caac

# Numbers for the 2026-27-1 season files (verified against the former rebuild_vamsys_plan.py, 2026-11-25).
LEGACY_RAW_ROWS = 3475
LEGACY_LEGS = 3571
LEGACY_NUMBERS = 2087
LEGACY_ROTATION_GAPS = 29
FX = S.FIXTURE["plan"]          # the fixture season (HK/Macau/Taiwan file only), see tools/make_fixtures.py


@S.full_data
@unittest.skipUnless(S.SEASON == "2026-27-1", "legacy counts are for season 2026-27-1")
class CaacCountsTest(unittest.TestCase):
    def test_counts(self):
        p = S.plan()
        self.assertEqual(len(p.rows), LEGACY_RAW_ROWS)
        self.assertEqual(len(p.legs), LEGACY_LEGS)
        self.assertEqual(len(p.numbers), LEGACY_NUMBERS)
        self.assertEqual(len(caac.detect_rotation_gaps(p.legs, S.cfg().number_prefix)), LEGACY_ROTATION_GAPS)
        self.assertEqual((p.fd23_mode, p.fd24_mode), ("1025", "0327"))

    def test_rotation_gap_examples(self):
        gaps = caac.detect_rotation_gaps(S.plan().legs)
        self.assertIn(("CAO", "CAO3155", "ESSA", "EBLG"), gaps)

    def test_real_season_groups(self):
        groups = caac.group_legs(S.plan().legs, dict(S.cfg().airport_alias))
        self.assertEqual(sum(len(g.legs) for g in groups.values()), LEGACY_LEGS)
        g = groups[("CCA", "CCA1109", "ZBAA", "ZBXH")]
        # micro-split in the plan: Sun 02:40Z and Mon-Sat 02:55Z stay separate raw slots
        self.assertEqual([(s.dep, s.fd3) for s in g.raw_slots], [("02:40", "......7"), ("02:55", "123456.")])
        self.assertTrue(any(k[1] == "CCA754" for k in groups if groups[k].single_day_legs))


@S.fixture_only
class CaacFixtureCountsTest(unittest.TestCase):
    """Same checks on the fixture season (values recorded by the generator from the real file)."""

    def test_counts(self):
        p = S.plan()
        self.assertEqual((len(p.rows), len(p.legs), len(p.numbers)), (FX["rows"], FX["legs"], FX["numbers"]))
        self.assertEqual(len(caac.detect_rotation_gaps(p.legs, S.cfg().number_prefix)), FX["rotation_gaps"])
        self.assertEqual([p.fd23_mode, p.fd24_mode], FX["fd23_fd24"])
        self.assertEqual((p.fd23_mode, p.fd24_mode), ("1025", "0327"))   # same season as the real data

    def test_micro_split_example(self):
        groups = caac.group_legs(S.plan().legs, dict(S.cfg().airport_alias))
        self.assertEqual(len(groups), FX["groups"])
        g = groups[tuple(FX["micro_split_example"])]
        self.assertEqual([[s.dep, s.fd3] for s in g.raw_slots], FX["micro_split_slots"])
        self.assertGreater(len(g.raw_slots), 1)


class CaacGroupsTest(unittest.TestCase):
    """Grouping invariants: hold for any season data."""

    def test_groups(self):
        legs = S.plan().legs
        groups = caac.group_legs(legs, dict(S.cfg().airport_alias))
        self.assertEqual(sum(len(g.legs) for g in groups.values()), len(legs))
        self.assertTrue(any(len(g.raw_slots) > 1 for g in groups.values()))
        single = [g for g in groups.values() if g.is_single_day_only]
        self.assertTrue(all(l.single_day for g in single for l in g.legs))
        self.assertTrue(all(k == g.key for k, g in groups.items()))


if __name__ == "__main__":
    unittest.main()


class PlanCacheTest(unittest.TestCase):
    """read_plan_tables caches the parsed .xls in $VCCA_HOME/cache/plan, keyed by the file content."""

    def test_cache_hit_equals_parse_and_follows_content(self):
        src = S.cfg().plan_files[0]
        with tempfile.TemporaryDirectory() as t, mock.patch.dict(os.environ, {"VCCA_HOME": t, "VCCA_PLAN_CACHE": "1"}):
            cdir = Path(t) / "cache" / caac.PLAN_CACHE_SUBDIR
            up = Path(t) / ".upload-1.tmp"                     # the upload check parses the temporary file ...
            shutil.copy2(src, up)
            parsed = list(caac.iter_plan_rows(up))
            files = list(cdir.glob("*.json.gz"))
            self.assertEqual(len(files), 1)
            xls = Path(t) / src.name                           # ... and the file under its final name reuses it
            os.replace(up, xls)
            with mock.patch.object(caac, "read_biff8_sheets", side_effect=AssertionError("re-parsed")):
                self.assertEqual(list(caac.iter_plan_rows(xls)), parsed)
            with open(xls, "ab") as f:                         # other content -> parsed again, its own entry
                f.write(bytes(512))
            with mock.patch.object(caac, "read_biff8_sheets", wraps=caac.read_biff8_sheets) as rb:
                self.assertEqual(list(caac.iter_plan_rows(xls)), parsed)
            self.assertEqual((rb.call_count, len(list(cdir.glob("*.json.gz")))), (1, 2))
            files[0].write_bytes(b"garbage")                   # broken cache -> parsed again
            shutil.copy2(src, xls)
            self.assertEqual(list(caac.iter_plan_rows(xls)), parsed)
            with mock.patch.object(caac, "PLAN_CACHE_KEPT", 1):  # only the newest-used entries are kept
                caac._prune_plan_cache(cdir)
            self.assertEqual([f.name for f in cdir.glob("*.json.gz")], [files[0].name])

    def test_disabled(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.dict(os.environ, {"VCCA_HOME": t, "VCCA_PLAN_CACHE": "0"}):
            list(caac.iter_plan_rows(S.cfg().plan_files[0]))
            self.assertFalse((Path(t) / "cache").exists())
