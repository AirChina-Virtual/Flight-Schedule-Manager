"""FR24 airline fleet pages as a registration source: page parsing (offline fixtures cut from real pages), the
client's status mapping, refresh/failure behaviour, the schedule and the merge into the fetch targets."""

import dataclasses
import html
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests import _support as S
from tests.test_fr24_client import _Resp, _client
from tests.test_fr24_fetch import NOW, FakeClient, FakeClock, _row
from vcca import fr24_client as FC
from vcca import fr24_fetch as FF
from vcca import fr24_store as FS
from vcca.jobs import PROGRESS_RE
from vcca.models import Priority, TargetKind, TargetState

PAGES = Path(__file__).resolve().parent / "fixtures" / "fr24_pages"
D = 86400
SLUGS = {"CCA": "ca-cca", "CAO": "cao", "CCD": "ccd", "BJN": "bjn"}
FLEETS = {"CCA": {"B-1": "A321", "B-NEW": "A20N"}, "CAO": {"B-CGO": "B77L"}, "CCD": {"B-DL": "B738"},
          "BJN": {"B-BJ": "B738"}}


def _free_bucket():
    """Never waits for a token (only a 429 backoff moves the fake clock). With ``burst=1`` the fake clock can stall
    after many requests: a rounding-sized sleep no longer advances it."""
    fc = FakeClock()
    return FF.TokenBucket(1000.0, burst=10**6, clock=fc.clock, sleep=fc.sleep)


def _page(props) -> bytes:
    attr = html.escape(json.dumps({"component": "X", "props": props}), quote=True)
    return f'<html><body><div id="app" data-page="{attr}"></div></body></html>'.encode()


def _fleet_props(icao="CCA", regs=("B-1",), total=None):
    return {"airline": {"icao": icao},
            "fleet": {"total": len(regs) if total is None else total,
                      "families": [{"code": "A321", "aircraft": [{"registration": r} for r in regs]}]}}


class PageClient(FakeClient):
    """FakeClient plus the two data pages. ``fail``: operator (or 'listing') -> list of exceptions to raise first."""

    def __init__(self, fleets=None, slugs=None, fail=None, script=None):
        super().__init__(script)
        self.fleets = {k: dict(v) for k, v in (FLEETS if fleets is None else fleets).items()}
        self.slugs = dict(SLUGS if slugs is None else slugs)
        self.fail = {k: list(v) for k, v in (fail or {}).items()}
        self.pages = []

    def _page(self, key, value):
        self.pages.append(key)
        if self.fail.get(key):
            raise self.fail[key].pop(0)
        return value

    def airline_directory(self):
        return self._page("listing", dict(self.slugs))

    def fleet_page(self, slug, icao):
        assert slug == self.slugs[icao], (slug, icao)
        return self._page(icao, dict(self.fleets[icao]))


class ParsePagesTest(unittest.TestCase):
    def test_fleet_page(self):
        got = FC.parse_fleet_page((PAGES / "fleet_ca-cca.html").read_bytes(), "CCA")
        self.assertEqual(len(got), 9)                     # the markup's B-0000 link is not read
        self.assertEqual((got["B-32LD"], got["B-2479"], got["B-658H"]), ("A19N", "B748", "C919"))

    def test_airline_directory(self):
        got = FC.parse_airline_directory((PAGES / "airlines.html").read_bytes())
        self.assertEqual({k: got[k] for k in SLUGS}, SLUGS)           # no IATA code -> the slug is the ICAO alone

    def test_directory_duplicate_icao(self):
        rows = [{"icao": "CCA", "url": "/data/airlines/old-cca", "aircraft": 1},
                {"icao": "CCA", "url": "https://www.flightradar24.com/data/airlines/ca-cca", "aircraft": 500},
                {"icao": "XXX", "url": "/data/airlines/../x"}, {"icao": None, "url": "/data/airlines/n"}]
        self.assertEqual(FC.parse_airline_directory(_page({"airlines": rows})), {"CCA": "ca-cca"})

    def test_registrations_cleaned(self):
        regs = ("b-1234", "B-1234", "", None, "?", "N12345")
        got = FC.parse_fleet_page(_page(_fleet_props(regs=regs, total=2)), "cca")
        self.assertEqual(got, {"B-1234": "A321", "N12345": "A321"})   # type falls back to the family code

    def test_unreadable_pages(self):
        cases = {
            "login wall": b"<html><form action='/login'>Sign in</form></html>",
            "bad json": b'<div data-page="{not json"></div>',
            "no props": _page(None),
            "no fleet": _page({"airline": {"icao": "CCA"}}),
            "wrong airline": _page(_fleet_props(icao="CES")),
            "empty": _page(_fleet_props(regs=())),
            "cut off": _page(_fleet_props(regs=("B-1", "B-2"), total=500)),
        }
        for name, body in cases.items():
            with self.subTest(name), self.assertRaises(FC.FR24ParseError):
                FC.parse_fleet_page(body, "CCA")
        for body in (b"<html></html>", _page({}), _page({"airlines": []})):
            with self.assertRaises(FC.FR24ParseError):
                FC.parse_airline_directory(body)


class _Html(_Resp):
    def get_content(self):
        return self.payload


class ClientPageTest(unittest.TestCase):
    def client(self, *responses):
        logins = []
        c = _client([], logins)
        c._Core.airlines_data_url = "https://www.example/data/airlines"
        c._Core.html_headers = {"accept": "text/html"}
        calls, queue = [], list(responses)

        def request(url, **kw):                       # the shared session (cookies), not request_standalone
            calls.append((url, kw))
            r = queue.pop(0)
            if isinstance(r, Exception):
                raise r
            return r

        c._lib_client = SimpleNamespace(request=request)
        return c, calls, logins

    def test_one_request_per_page_without_token(self):
        c, calls, _ = self.client(_Html(200, (PAGES / "airlines.html").read_bytes()),
                                  _Html(200, (PAGES / "fleet_ca-cca.html").read_bytes()))
        slug = c.airline_directory()["CCA"]
        self.assertIn("B-32LD", c.fleet_page(slug, "CCA"))
        self.assertEqual([u for u, _ in calls], ["https://www.example/data/airlines",
                                                 "https://www.example/data/airlines/ca-cca/fleet"])
        self.assertNotIn("params", calls[1][1])
        self.assertEqual(c.requests_sent, 2)

    def test_errors_never_relogin(self):
        for resp, exc, status in ((_Html(403), FC.FR24Error, 403), (_Html(404), FC.FR24Error, 404),
                                  (_Html(429, headers={"Retry-After": "7"}), FC.FR24RateLimited, 429),
                                  (RuntimeError("HTTP Error 429"), FC.FR24RateLimited, 429),
                                  (RuntimeError("Blocked by Cloudflare"), FC.FR24Error, None),
                                  (_Html(200, {"not": "html"}), FC.FR24ParseError, 200)):
            c, _, logins = self.client(resp)
            with self.assertRaises(exc) as cm:
                c.fleet_page("ca-cca", "CCA")
            self.assertEqual(cm.exception.http_status, status)
            self.assertNotIsInstance(cm.exception, FC.FR24AuthError)
            self.assertEqual(logins, [])


class _TmpStore(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.cfg = dataclasses.replace(S.cfg(), cache_dir=Path(self._d.name))
        self.st = FS.FR24Store.open(self.cfg)
        self.logs = []

    def tearDown(self):
        self.st.close()
        self._d.cleanup()

    def refresh(self, client, now=NOW):
        return FF.refresh_fleet_pages(self.cfg, self.st, client, bucket=_free_bucket(), log=self.logs.append,
                                      now_fn=lambda: now)

    def warnings(self):
        return [m for m in self.logs if m.startswith("警告")]


class RefreshTest(_TmpStore):
    def test_success_caches_slugs(self):
        self.assertEqual(FF.fleet_page_requests(self.cfg, self.st), 5)
        cl = PageClient()
        res = self.refresh(cl)
        self.assertEqual((res.pages, res.requests, res.errors), (5, 5, []))
        self.assertEqual(cl.pages, ["listing", "CCA", "CAO", "CCD", "BJN"])
        self.assertEqual(res.added, ["B-1", "B-BJ", "B-CGO", "B-DL", "B-NEW"])
        self.assertEqual(FF.fleet_page_regs(self.cfg, self.st)["B-CGO"], {"CAO"})
        self.assertEqual(self.st.get_meta(FF.META_LAST_FLEET), str(NOW))
        progress = [PROGRESS_RE.search(m) for m in self.logs]
        self.assertEqual([(m.group(1), m.group(2)) for m in progress if m], [(str(i), "5") for i in range(1, 6)])
        # next time: slugs known, one request per operator
        cl = PageClient()
        cl.fleets["CCA"] = {"B-1": "A321"}
        res = self.refresh(cl, NOW + 8 * D)
        self.assertEqual((res.pages, cl.pages), (4, ["CCA", "CAO", "CCD", "BJN"]))
        self.assertEqual((res.added, res.removed), ([], ["B-NEW"]))
        self.assertEqual(self.warnings(), [])

    def test_failure_keeps_previous_list_one_warning(self):
        self.refresh(PageClient())
        cl = PageClient(fail={"CCA": [FC.FR24Error("fleet page ca-cca: HTTP 403", 403)],
                              "CAO": [FC.FR24ParseError("页面结构变化")], "CCD": [KeyError("boom")]})
        cl.fleets["BJN"] = {"B-BJ2": "B738"}
        res = self.refresh(cl, NOW + 8 * D)
        self.assertEqual(len(res.errors), 3)
        self.assertEqual(len(self.warnings()), 1)
        regs = FF.fleet_page_regs(self.cfg, self.st)
        self.assertEqual(sorted(regs), ["B-1", "B-BJ2", "B-CGO", "B-DL", "B-NEW"])
        self.assertEqual(self.st.get_meta(FF.META_LAST_FLEET), str(NOW))          # not completed: retried next run
        self.assertTrue(FF.fleet_pages_due(self.cfg, self.st, now=NOW + 8 * D))
        self.assertEqual(FF.fleet_page_requests(self.cfg, self.st), 5)            # unreadable page: slug looked up again

    def test_gone_slug_is_looked_up_again(self):
        self.refresh(PageClient())
        self.refresh(PageClient(fail={"CCD": [FC.FR24Error("HTTP 404", 404)]}))
        cl = PageClient(slugs=dict(SLUGS, CCD="ca-ccd"))
        self.assertEqual(self.refresh(cl).errors, [])
        self.assertEqual(cl.pages[0], "listing")
        self.assertEqual(json.loads(self.st.get_meta(FF.META_FLEET_SLUGS))["CCD"], "ca-ccd")

    def test_listing_failure_does_not_raise(self):
        cl = PageClient(fail={"listing": [FC.FR24ParseError("登录墙")]})
        res = self.refresh(cl)
        self.assertEqual((res.pages, cl.pages, len(self.warnings())), (1, ["listing"], 1))
        self.assertEqual(FF.fleet_page_regs(self.cfg, self.st), {})
        self.assertIsNone(self.st.get_meta(FF.META_LAST_FLEET))

    def test_operator_not_listed(self):
        cl = PageClient(slugs={k: v for k, v in SLUGS.items() if k != "BJN"})
        res = self.refresh(cl)
        self.assertEqual((res.unlisted, res.errors, res.pages), (["BJN"], [], 4))
        self.assertEqual(self.st.get_meta(FF.META_LAST_FLEET), str(NOW))          # retrying would not help

    def test_rate_limit(self):
        cl = PageClient(fail={"CCA": [FC.FR24RateLimited("429")]})
        res = self.refresh(cl)
        self.assertEqual((res.pages, res.requests, res.rate_limited, res.errors), (5, 6, 1, []))
        limit = [FC.FR24RateLimited("429")] * (FF.RATE_LIMIT_RETRIES + 1)
        cl = PageClient(fail={"CCA": limit})                       # still limited: the other pages are left alone
        res = self.refresh(cl)
        self.assertEqual((len(res.errors), cl.pages), (1, ["CCA"] * len(limit)))
        self.assertIn("B-NEW", FF.fleet_page_regs(self.cfg, self.st))
        self.st.set_meta(FF.META_FLEET_SLUGS, "{}")
        cl = PageClient(fail={"listing": limit})
        self.assertEqual((len(self.refresh(cl).errors), cl.pages), (1, ["listing"] * len(limit)))


class ScheduleTest(_TmpStore):
    def test_due(self):
        self.assertEqual(self.cfg.fetch.fleet_page_every_days, 7)
        self.assertTrue(FF.fleet_pages_due(self.cfg, self.st, now=NOW))            # never
        self.st.set_meta(FF.META_LAST_FLEET, str(NOW))
        self.assertFalse(FF.fleet_pages_due(self.cfg, self.st, now=NOW + 7 * D - 1))
        self.assertTrue(FF.fleet_pages_due(self.cfg, self.st, now=NOW + 7 * D))
        cfg = dataclasses.replace(self.cfg, fetch=dataclasses.replace(self.cfg.fetch, fleet_page_every_days=1))
        self.assertTrue(FF.fleet_pages_due(cfg, self.st, now=NOW + D))

    def test_setting_validated(self):
        from vcca import config as C

        base = S.cfg()
        original = base.settings_file.read_text(encoding="utf-8")

        def load(days):
            text = original + f"\n[fetch]\nfleet_page_every_days = {days}\n"
            with C.text_overrides({base.settings_file: text}):
                return C.load_config(S.SEASON)

        self.assertEqual(load(3).fetch.fleet_page_every_days, 3)
        with self.assertRaises(C.ConfigError) as cm:
            load(0)
        self.assertIn("fleet_page_every_days", str(cm.exception))

    def run_fetch(self, client, **kw):
        kw.setdefault("now", NOW)
        return FF.fetch(self.cfg, log=self.logs.append, client=client, bucket=_free_bucket(), **kw)

    def test_fetch_runs_pages_on_schedule_and_flags(self):
        cl = PageClient()
        dry = self.run_fetch(cl, dry_run=True)
        self.assertEqual((cl.pages, cl.calls), ([], []))
        rep = self.run_fetch(cl)
        self.assertEqual((len(cl.pages), rep.page_requests, rep.failed, rep.stopped_early), (5, 5, 0, False))
        self.assertEqual(rep.requests, rep.planned + 5)
        self.assertEqual(rep.planned + 5, dry.planned + len(FLEETS["CCA"]) + 3)   # the dry run had no list yet
        for reg in ("B-NEW", "B-CGO", "B-DL", "B-BJ"):
            self.assertIn(reg, cl.calls)
        self.assertEqual(self.st.get_target("B-NEW", TargetKind.REG).reason, "fleet_page")
        self.assertEqual(self.st.get_target("B-CGO", TargetKind.REG).reason, "cao")
        shown = [PROGRESS_RE.search(m) for m in self.logs]
        self.assertEqual([m for m in shown if m][-1].group(1, 2), (str(rep.requests), str(rep.requests)))

        def pages_sent(**kw):
            cl = PageClient()
            self.run_fetch(cl, **kw)
            return len(cl.pages)

        self.assertEqual(pages_sent(now=NOW + D), 0)
        dry = self.run_fetch(PageClient(), dry_run=True, now=NOW + D)
        dry_forced = self.run_fetch(PageClient(), dry_run=True, now=NOW + D, fleet_pages=True)
        self.assertEqual(dry_forced.planned, dry.planned + 4)
        self.assertEqual(pages_sent(now=NOW + D, fleet_pages=True), 4)
        self.assertEqual(pages_sent(now=NOW + 2 * D, deep=True), 4)
        self.assertEqual(pages_sent(now=NOW + 20 * D, flights=["CA1"]), 0)        # explicit targets only
        self.assertEqual(pages_sent(now=NOW + 20 * D, flights=["CA1"], fleet_pages=True), 4)
        self.assertEqual(pages_sent(now=NOW + 40 * D), 4)                         # scheduled

    def test_page_failure_never_aborts_fetch(self):
        boom = FC.FR24Error("blocked", 403)
        cl = PageClient(fail={"listing": [boom]})
        rep = self.run_fetch(cl)
        self.assertEqual((rep.failed, rep.stopped_early, rep.page_requests), (0, False, 1))
        self.assertGreater(rep.ok, 0)
        self.assertEqual(len(self.warnings()), 1)
        self.assertFalse([t for t in self.st.iter_targets(TargetKind.REG) if t.reason == "fleet_page"])

    def test_login_failure(self):
        with mock.patch.object(FF, "_login", return_value=(None, "no account")) as login:
            rep = self.run_fetch(None)
        self.assertEqual((rep.stopped_early, rep.stop_reason, rep.requests), (True, "auth: no account", 0))
        self.assertEqual(login.call_count, 1)

    def test_cli_flag(self):
        import vcca_plan as P

        seen = []
        fake = lambda cfg, **kw: seen.append(kw["fleet_pages"]) or FF.FetchRunReport()  # noqa: E731
        parser = P.build_parser()
        with mock.patch.object(FF, "fetch", fake):
            P.cmd_fetch(parser.parse_args(["fetch", "--fleet-pages"]))
            P.cmd_fetch(parser.parse_args(["fetch"]))
            args = parser.parse_args(["run"])                 # `run` has no --fleet-pages
            args.flights = args.regs = args.boards = None
            args.search = args.dry_run = False
            P.cmd_fetch(args)
        self.assertEqual(seen, [True, False, False])


class MergeTest(_TmpStore):
    def derive(self, now=NOW):
        plan = SimpleNamespace(numbers=frozenset())
        vs = SimpleNamespace(commercial_routes=[])
        return FF.derive_targets(self.cfg, plan, vs, self.st, now=now)

    def regs(self, targets):
        return {t.query: t.reason for t in targets if str(t.kind) == "reg"}

    def test_merge_and_drop(self):
        now = NOW + 20 * D                                  # late enough for 31-day-old rows inside the season
        old = now - 31 * D
        self.st.upsert_rows([
            _row("r1", "CA1109", "CCA1109", "B-1", ts=now - 2 * D),                  # recent, also listed
            _row("r2", "CA1043", "CAO1043", "B-2", ts=now - 3 * D),                  # recent cargo, not listed
            _row("r3", "CA1111", "CCA1111", "B-OLD", ts=old),                        # unseen > 30 d, listed
            _row("r4", "CA1112", "CCA1112", "B-GONE", ts=old),                       # unseen > 30 d, not listed
            _row("r5", "CA1113", "CCA1113", "B-MOVED", ts=now - D),                  # now on the cargo fleet page
        ], source="reg:x", seen_at=NOW)
        self.assertEqual(self.regs(self.derive(now)), {"B-1": "fleet", "B-2": "cao", "B-MOVED": "fleet"})
        self.refresh(PageClient(fleets={"CCA": {"B-1": "", "B-OLD": "", "B-NEW": ""}, "CAO": {"B-MOVED": ""},
                                        "CCD": {}, "BJN": {}}))
        targets = self.derive(now)
        self.assertEqual(self.regs(targets), {"B-1": "fleet", "B-2": "cao", "B-OLD": "fleet_page",
                                              "B-NEW": "fleet_page", "B-MOVED": "cao"})
        self.assertEqual({t.query for t in targets if str(t.kind) == "flight"},
                         {"CA1109", "CA1043", "CA1111", "CA1112", "CA1113"})
        self.st.upsert_targets(targets)
        self.assertEqual(FF.stale_reg_targets(self.st, self.derive(now + 365 * D)),
                         [("B-2", TargetKind.REG)])                                # listed ones never drop
        # no longer listed -> the cache rule alone decides again
        self.refresh(PageClient(fleets={"CCA": {"B-1": ""}, "CAO": {}, "CCD": {}, "BJN": {}}))
        self.assertEqual(sorted(q for q, _ in FF.stale_reg_targets(self.st, self.derive(now))), ["B-NEW", "B-OLD"])

    def test_other_operators_lists_ignored(self):
        self.st.set_meta(FF.META_FLEET_LISTS, json.dumps({"CES": {"aircraft": {"B-MU": ""}}}))
        self.assertEqual(self.derive(), [])
        self.st.set_meta(FF.META_FLEET_LISTS, "not json")
        self.assertEqual(self.derive(), [])

    def test_existing_reg_rules(self):
        self.refresh(PageClient())
        targets = self.derive()
        self.assertTrue(all(t.priority == Priority.P0 for t in targets))
        done = [TargetState(t.query, t.kind, Priority.P1, NOW - 3600, "", t.reason) for t in targets]
        cao = [t.query for t in done if t.reason == "cao"]
        fp = FF.plan_fetch(self.cfg, done, now=NOW, last_deep_scan_at=NOW, cao_regs=cao)
        self.assertEqual([(i.query, i.reason) for i in fp.items], [("B-CGO", "cao")])
        fp = FF.plan_fetch(self.cfg, done, now=NOW, deep=True, cao_regs=cao)
        self.assertEqual(len(fp.items), 5)


if __name__ == "__main__":
    unittest.main()
