"""FlightRadarAPI wrapper (plan 6; step 3).

Only this module touches the third-party library ``FlightRadarAPI/`` (vendored in the code checkout) (read-only, never modified).
``vcca.config.ensure_flightradarapi_on_path()`` is called before importing ``FlightRadarAPI``.

Ported from the former standalone scripts (removed; see git history): fr24_auth.py (login + session cache),
fetch_flight_histories.py (flight/list.json by flight or reg, ``parse_item`` row shape), fetch_airports.py (airport
boards, ``extract_row``), fetch_search_index.py (search index).

Data pages (HTML, public; requested through the shared session, so a login's cookies go along): the airline listing
``/data/airlines`` (ICAO -> page slug: 'ca-cca', or just 'cao' for airlines without IATA code) and the fleet page
``/data/airlines/<slug>/fleet`` (registrations + type codes). Both keep their data as JSON in the ``data-page``
attribute of the root element; that JSON is read, not the rendered markup.

Credentials: ``config.fr24_credentials`` (account saved on the web config page, else FR24_USER / FR24_PASSWORD). Session cache:
``$VCCA_HOME/state/fr24_session.json`` (``default_session_cache_path()``), 6 hours.

Normalised row shape (``FlightRow``; identical keys to legacy flight_histories.json rows, consumed by fr24_store):
  {"id", "number", "callsign", "airline_icao", "origin_icao", "origin_iata", "dest_icao", "dest_iata",
   "aircraft_code", "registration", "sched_dep", "sched_arr", "real_dep", "real_arr",
   "status_live", "status_text", "status_generic"}
  Timestamps int epoch seconds or None; codes upper-case strings ('' when absent); ``status_generic`` lower-case;
  ``status_live`` bool or None.

Error policy: HTTP 429 -> ``FR24RateLimited`` (caller halves its rate and backs off); 401/403 -> the client
re-logs in ONCE then raises ``FR24AuthError``; anything else -> ``FR24Error``. Data pages never re-log in (a
blocked page must not cost the API session) and raise ``FR24ParseError`` when they cannot be read. Never log
credential values, tokens or cookies (error messages carry the query and HTTP status only).
"""

from __future__ import annotations

import html
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from .config import fr24_credentials, state_dir

if TYPE_CHECKING:
    from .config import Config

FlightRow = dict[str, Any]
QueryKind = Literal["flight", "reg"]

ROW_KEYS: tuple[str, ...] = (
    "id", "number", "callsign", "airline_icao", "origin_icao", "origin_iata", "dest_icao", "dest_iata",
    "aircraft_code", "registration", "sched_dep", "sched_arr", "real_dep", "real_arr",
    "status_live", "status_text", "status_generic",
)

#: string row fields that are codes (upper-cased); status_text keeps its case.
_CODE_KEYS = ("number", "callsign", "airline_icao", "origin_icao", "origin_iata", "dest_icao", "dest_iata",
              "aircraft_code", "registration")
_TS_KEYS = ("sched_dep", "sched_arr", "real_dep", "real_arr")

SESSION_CACHE_FILE = "fr24_session.json"
SESSION_MAX_AGE_S = 6 * 3600
_ALLOWED_CODES = [400, 401, 403, 404, 429, 500, 502, 503, 504]
#: a fleet list with fewer registrations than this share of the page's own total is a cut-off list, not the fleet
FLEET_MIN_COMPLETE = 0.9
_DATA_PAGE_RE = re.compile(rb'\bdata-page="([^"]*)"')
_AIRLINE_PATH_RE = re.compile(r"/data/airlines/([a-z0-9]+(?:-[a-z0-9]+)*)/?$")
_REG_RE = re.compile(r"[A-Z0-9][A-Z0-9-]{2,9}")


class FR24Error(Exception):
    """Generic FR24 failure (network, unexpected payload, 5xx)."""

    def __init__(self, message: str, http_status: int | None = None):
        super().__init__(message)
        self.http_status = http_status


class FR24AuthError(FR24Error):
    """Login failed / session rejected after one re-login attempt (401/403), or credentials missing."""


class FR24RateLimited(FR24Error):
    """HTTP 429. ``retry_after`` seconds if the server sent one."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message, 429)
        self.retry_after = retry_after


class FR24ParseError(FR24Error):
    """A data page that cannot be read: layout change, login wall, block page, wrong airline or a cut-off list."""


@dataclass(slots=True)
class FetchResult:
    query: str                       # 'CA1234' | 'B-2447' | 'ZBAA'
    kind: str                        # 'flight' | 'reg' | 'board'
    http_status: int | None
    rows: list[FlightRow] = field(default_factory=list)
    more: bool = False               # FR24 reports more pages
    fetched_at: int = 0              # epoch seconds
    error: str | None = None
    oldest_dep_ts: int | None = None     # reliable first-page boundary, never a claim of actual flight
    has_more: bool | None = None         # literal response flag; legacy .more stays boolean
    history_page_ok: bool = True         # C4-only provenance; does not alter scheduler success

    @property
    def ok(self) -> bool:
        return self.error is None


@dataclass(slots=True)
class AirportInfo:
    icao: str
    iata: str
    name: str


# ------------------------------------------------------------------ credentials / session cache ------------------------
def default_session_cache_path() -> Path:
    """$VCCA_HOME/state/fr24_session.json (created on first login; holds a session token, mode 0600)."""
    return state_dir() / SESSION_CACHE_FILE


def _load_session_cache(path: Path, max_age_s: int = SESSION_MAX_AGE_S, now: float | None = None) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("subscriptionKey"):
        return None
    if (now if now is not None else time.time()) - int(data.get("saved_ts") or 0) > max_age_s:
        return None
    return data


# ------------------------------------------------------------------ normalisation ------------------------------------
def _code(v: Any) -> str:
    return str(v).strip().upper() if v not in (None, "") else ""


def _ts(v: Any) -> int | None:
    if v in (None, "", 0):
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _finish_row(row: dict[str, Any]) -> FlightRow:
    out: FlightRow = {}
    for k in ROW_KEYS:
        v = row.get(k)
        if k in _CODE_KEYS:
            v = _code(v)
        elif k in _TS_KEYS:
            v = _ts(v)
        elif k == "status_generic":
            v = str(v).strip().lower() if v not in (None, "") else ""
        elif k == "status_text":
            v = str(v) if v not in (None, "") else ""
        elif k == "status_live":
            v = None if v is None else bool(v)
        elif k == "id":
            v = str(v).strip() if v not in (None, "") else None
        out[k] = v
    return out


def normalize_flight_list_item(item: dict[str, Any]) -> FlightRow:
    """One raw flight/list.json item -> FlightRow (port of legacy fetch_flight_histories.parse_item)."""
    item = item or {}
    ident = item.get("identification") or {}
    al = (item.get("airline") or {}).get("code") or {}
    ac = item.get("aircraft") or {}
    ap = item.get("airport") or {}
    orig = (ap.get("origin") or {}).get("code") or {}
    dest = (ap.get("destination") or {}).get("code") or {}
    tm = item.get("time") or {}
    st = item.get("status") or {}
    return _finish_row({
        "id": ident.get("id"),
        "number": (ident.get("number") or {}).get("default"),
        "callsign": ident.get("callsign"),
        "airline_icao": al.get("icao"),
        "origin_icao": orig.get("icao"),
        "origin_iata": orig.get("iata"),
        "dest_icao": dest.get("icao"),
        "dest_iata": dest.get("iata"),
        "aircraft_code": (ac.get("model") or {}).get("code"),
        "registration": ac.get("registration"),
        "sched_dep": (tm.get("scheduled") or {}).get("departure"),
        "sched_arr": (tm.get("scheduled") or {}).get("arrival"),
        "real_dep": (tm.get("real") or {}).get("departure"),
        "real_arr": (tm.get("real") or {}).get("arrival"),
        "status_live": st.get("live"),
        "status_text": st.get("text"),
        "status_generic": ((st.get("generic") or {}).get("status") or {}).get("text"),
    })


def is_target_board_flight(fl: dict[str, Any], target_ops: tuple[str, ...], number_prefix: str = "CA") -> bool:
    """Legacy fetch_airports.is_target_flight: airline ICAO, callsign/number prefix, or IATA prefix."""
    al_code = (fl.get("airline") or {}).get("code") or {}
    ident = fl.get("identification") or {}
    al_icao = _code(al_code.get("icao"))
    al_iata = _code(al_code.get("iata"))
    cs = _code(ident.get("callsign"))
    num = _code((ident.get("number") or {}).get("default"))
    alt = _code((ident.get("number") or {}).get("alternative"))
    if al_icao in target_ops:
        return True
    if any(x.startswith(target_ops) for x in (cs, num, alt) if x):
        return True
    return al_iata == number_prefix or num.startswith(number_prefix)


def normalize_board_item(airport_icao: str, direction: str, item: dict[str, Any]) -> FlightRow:
    """One airport-board item (``{'flight': {...}}``) -> FlightRow (legacy fetch_airports.extract_row, row keys only)."""
    fl = (item or {}).get("flight") or {}
    row = normalize_flight_list_item(fl)
    if not row["origin_icao"] and direction == "departure":
        row["origin_icao"] = _code(airport_icao)
    if not row["dest_icao"] and direction == "arrival":
        row["dest_icao"] = _code(airport_icao)
    return row


# ------------------------------------------------------------------ data pages ---------------------------------------
def page_props(body: bytes) -> dict[str, Any]:
    """``props`` of a FR24 data page (the JSON in the ``data-page`` attribute). Only that attribute is decoded;
    the markup around it (megabytes) is never parsed."""
    m = _DATA_PAGE_RE.search(body)
    if not m:
        raise FR24ParseError("页面里没有 data-page 数据（页面结构变化、登录墙或拦截页）")
    try:
        page = json.loads(html.unescape(m.group(1).decode("utf-8", "replace")))
    except ValueError:
        raise FR24ParseError("data-page 不是合法 JSON") from None
    props = page.get("props") if isinstance(page, dict) else None
    if not isinstance(props, dict):
        raise FR24ParseError("data-page 里没有 props")
    return props


def parse_airline_directory(body: bytes) -> dict[str, str]:
    """Airline listing page -> {ICAO: page slug}. Of two entries with one ICAO, the one with more aircraft wins."""
    rows = page_props(body).get("airlines")
    if not isinstance(rows, list):
        raise FR24ParseError("航司列表页里没有 airlines 列表")
    best: dict[str, tuple[int, str]] = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        icao = _code(r.get("icao"))
        m = _AIRLINE_PATH_RE.search(str(r.get("url") or ""))
        if not icao or not m:
            continue
        n = r.get("aircraft") if isinstance(r.get("aircraft"), int) else 0
        if icao not in best or n > best[icao][0]:
            best[icao] = (n, m.group(1))
    if not best:
        raise FR24ParseError("航司列表页里没有可识别的航司")
    return {icao: slug for icao, (_, slug) in best.items()}


class FleetPage(dict[str, str]):
    """The existing registration mapping, with the count advertised by this response."""
    def __init__(self, aircraft, total):
        super().__init__(aircraft)
        self.total = total


def parse_fleet_page(body: bytes, icao: str) -> dict[str, str]:
    """Fleet page of operator ``icao`` -> {registration: aircraft type code ('' when absent)}."""
    props = page_props(body)
    airline, fleet = props.get("airline"), props.get("fleet")
    families = fleet.get("families") if isinstance(fleet, dict) else None
    if not isinstance(families, list):
        raise FR24ParseError("页面里没有机队列表")
    got = _code(airline.get("icao")) if isinstance(airline, dict) else ""
    if got != _code(icao):
        raise FR24ParseError(f"页面属于 {got or '未知航司'}，不是 {_code(icao)}")
    out: dict[str, str] = {}
    for fam in families:
        if not isinstance(fam, dict) or not isinstance(fam.get("aircraft"), list):
            continue
        for ac in fam["aircraft"]:
            if not isinstance(ac, dict):
                continue
            reg = _code(ac.get("registration"))
            if _REG_RE.fullmatch(reg):
                out.setdefault(reg, _code(ac.get("typeCode") or fam.get("code")))
    if not out:
        raise FR24ParseError("机队列表里没有注册号")
    total = fleet.get("total")
    if isinstance(total, int) and len(out) < total * FLEET_MIN_COMPLETE:
        raise FR24ParseError(f"机队列表不完整（{len(out)}/{total}）")
    return FleetPage(out, total if type(total) is int else None)


def _retry_after(resp: Any) -> float | None:
    try:
        v = resp.get_headers().get("Retry-After")
        return float(v) if v else None
    except Exception:  # noqa: BLE001 - header parsing is best-effort
        return None


def _status_of_exc(e: BaseException) -> int | None:
    resp = getattr(e, "response", None)
    sc = getattr(resp, "status_code", None)
    if isinstance(sc, int):
        return sc
    s = str(e)
    for code in (401, 403, 429):
        if str(code) in s:
            return code
    return None


def _safe_err(e: BaseException) -> str:
    """Exception text without query strings (which carry the token)."""
    s = f"{type(e).__name__}: {e}"
    if "token=" in s:
        s = s.split("?", 1)[0] + " [url params removed]"
    return s[:300]


# ------------------------------------------------------------------ client -------------------------------------------
class FR24Client:
    """Logged-in FR24 session. Not thread-safe; rate limiting is the caller's job (fr24_fetch.TokenBucket)."""

    def __init__(self, cfg: "Config", *, timeout: int = 25, use_session_cache: bool = True,
                 session_cache_path: Path | None = None):
        from .config import ensure_flightradarapi_on_path

        ensure_flightradarapi_on_path()
        from FlightRadarAPI import FlightRadar24API  # noqa: PLC0415
        from FlightRadarAPI.core import Core  # noqa: PLC0415
        from FlightRadarAPI.request import RetryPolicy  # noqa: PLC0415

        self.cfg = cfg
        self.timeout = timeout
        self.use_session_cache = use_session_cache
        self.session_cache_path = Path(session_cache_path) if session_cache_path else default_session_cache_path()
        self._Core = Core
        self._api = FlightRadar24API(timeout=timeout, max_workers=1,
                                     retry=RetryPolicy(max_attempts=3, base_delay=2.0, max_delay=15.0))
        self._lib_client = self._api._FlightRadar24API__client  # noqa: SLF001 - documented legacy access
        self._subkey: str = ""
        self.session_source: str = ""          # 'cache' | 'login' (for status lines; never the values)
        self.requests_sent: int = 0

    # ---- auth
    def login(self, *, force: bool = False) -> None:
        """Log in (or restore the cached session). Raises FR24AuthError when credentials are missing/invalid."""
        if not force and self.use_session_cache:
            cached = _load_session_cache(self.session_cache_path)
            if cached:
                self._restore_session(cached)
                self.session_source = "cache"
                return
        user, password = fr24_credentials()
        if not user or not password:
            raise FR24AuthError("没有 FR24 账号：在网页「配置 → 设置」里填写，或设置环境变量 FR24_USER / FR24_PASSWORD"
                                "（服务器上写在 /etc/vcca/vcca.env）")
        try:
            self._api.login(user, password)
        except Exception as e:  # noqa: BLE001 - LoginError / HTTP errors
            raise FR24AuthError(f"FR24 登录失败: {type(e).__name__}", _status_of_exc(e)) from None
        finally:
            del user, password
        ud = self._api.get_login_data()
        self._subkey = str(ud.get("subscriptionKey") or "")
        if not self._subkey:
            raise FR24AuthError("FR24 登录成功但没有 subscriptionKey（账号非 Gold?）")
        self.session_source = "login"
        if self.use_session_cache:
            self._save_session(ud)

    def _restore_session(self, cached: dict) -> None:
        jar = self._lib_client._APIClient__session.cookies  # noqa: SLF001
        for c in cached.get("cookies") or []:
            try:
                jar.set(c["name"], c["value"], domain=c.get("domain") or ".flightradar24.com", path=c.get("path") or "/")
            except Exception:  # noqa: BLE001
                pass
        self._api._FlightRadar24API__login_data = {"userData": {  # noqa: SLF001
            "subscriptionKey": cached["subscriptionKey"],
            "accessToken": cached.get("accessToken", ""),
            "subscriptions": cached.get("subscriptions", {}),
            "features": cached.get("features", {}),
            "accountType": cached.get("accountType"),
        }}
        self._subkey = str(cached["subscriptionKey"])

    def _save_session(self, ud: dict) -> None:
        """Session cache file (same format as the former fr24_auth.py); owner-only permissions."""
        try:
            jar = self._lib_client._APIClient__session.cookies.jar  # noqa: SLF001
            cookies = [{"name": c.name, "value": c.value, "domain": c.domain, "path": c.path} for c in jar]
        except Exception:  # noqa: BLE001
            cookies = []
        payload = {
            "saved_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "saved_ts": int(time.time()),
            "subscriptionKey": ud.get("subscriptionKey", ""),
            "accessToken": ud.get("accessToken", ""),
            "subscriptions": ud.get("subscriptions", {}),
            "features": ud.get("features", {}),
            "accountType": ud.get("accountType"),
            "cookies": cookies,
        }
        try:
            self.session_cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.session_cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.session_cache_path)
        except OSError:
            pass

    def _invalidate_session_cache(self) -> None:
        try:
            if self.session_cache_path.is_file():
                self.session_cache_path.unlink()
        except OSError:
            pass

    @property
    def is_logged_in(self) -> bool:
        return bool(self._subkey)

    # ---- raw request with status mapping + one re-login on 401/403
    def _get_json(self, url: str, params: dict[str, Any], what: str) -> tuple[int, dict]:
        if not self.is_logged_in:
            self.login()
        relogged = False
        while True:
            p = dict(params, token=self._subkey)
            self.requests_sent += 1
            try:
                resp = self._lib_client.request_standalone(url, params=p, headers=self._Core.json_headers,
                                                           allowed_error_codes=_ALLOWED_CODES, timeout=self.timeout)
            except Exception as e:  # noqa: BLE001 - CloudflareError / network / HTTPError
                sc = _status_of_exc(e)
                if sc == 429:
                    raise FR24RateLimited(f"{what}: HTTP 429") from None
                raise FR24Error(f"{what}: {_safe_err(e)}", sc) from None
            sc = resp.get_status_code()
            if sc in (401, 403):
                if relogged:
                    raise FR24AuthError(f"{what}: HTTP {sc}（已重新登录一次）", sc)
                relogged = True
                self._invalidate_session_cache()
                self.login(force=True)
                continue
            if sc == 429:
                raise FR24RateLimited(f"{what}: HTTP 429", _retry_after(resp))
            if sc != 200:
                raise FR24Error(f"{what}: HTTP {sc}", sc)
            try:
                data = resp.get_json_content() or {}
            except Exception as e:  # noqa: BLE001
                raise FR24Error(f"{what}: 响应不是 JSON ({type(e).__name__})", sc) from None
            return sc, data

    # ---- data pages (HTML)
    def _get_page(self, url: str, what: str) -> bytes:
        """One data page through the shared session (cookies of the login, if any; no API token)."""
        self.requests_sent += 1
        try:
            resp = self._lib_client.request(url, headers=self._Core.html_headers,
                                            allowed_error_codes=_ALLOWED_CODES, timeout=self.timeout)
            sc = resp.get_status_code()
            body = resp.get_content() if sc == 200 else None
        except Exception as e:  # noqa: BLE001 - CloudflareError / network / HTTPError / bad body
            sc = _status_of_exc(e)
            if sc == 429:
                raise FR24RateLimited(f"{what}: HTTP 429") from None
            raise FR24Error(f"{what}: {_safe_err(e)}", sc) from None
        if sc == 429:
            raise FR24RateLimited(f"{what}: HTTP 429", _retry_after(resp))
        if sc != 200:
            raise FR24Error(f"{what}: HTTP {sc}", sc)
        if not isinstance(body, bytes):
            raise FR24ParseError(f"{what}: 返回的不是网页", sc)
        return body

    def airline_directory(self) -> dict[str, str]:
        """{ICAO: slug} of every airline FR24 lists (one request; the caller caches the slugs it needs)."""
        return parse_airline_directory(self._get_page(self._Core.airlines_data_url, "airline listing"))

    def fleet_page(self, slug: str, icao: str) -> dict[str, str]:
        """{registration: type code} from the fleet page of airline ``slug``, which must belong to ``icao``."""
        url = f"{self._Core.airlines_data_url}/{slug}/fleet"
        return parse_fleet_page(self._get_page(url, f"fleet page {slug}"), icao)

    # ---- endpoints
    def flight_list(self, query: str, kind: QueryKind = "flight", *, page: int = 1, limit: int = 100) -> FetchResult:
        """flight/list.json for a flight number ('CA1234') or registration ('B-2447'). Page 1 only by default
        (plan 6.3: page 1 already reaches back before season start). Rows normalised to ``FlightRow``.
        Raises FR24RateLimited / FR24AuthError / FR24Error."""
        if kind not in ("flight", "reg"):
            raise ValueError(f"kind must be 'flight' or 'reg', not {kind!r}")
        q = str(query).strip().upper()
        url = f"{self._Core.api_flightradar_base_url}/flight/list.json"
        sc, data = self._get_json(url, {"query": q, "fetchBy": kind, "page": page, "limit": limit},
                                  f"flight/list {kind}={q}")
        res = (data.get("result") or {}).get("response") or {}
        items = res.get("data") or []
        if not isinstance(items, list):
            raise FR24Error(f"flight/list {kind}={q}: 意外的响应结构", sc)
        rows = [normalize_flight_list_item(it) for it in items if isinstance(it, dict)]
        from .slot_history import departure_bound, wrong_target
        paging = res.get("page") or {}
        flag = paging.get("more")
        at = int(time.time())
        first = (page == 1 and paging.get("current", 1) in (1, "1") and isinstance(res.get("data"), list)
                 and len(rows) == len(items) and not any(wrong_target(r, kind, q) for r in rows))
        # flight/list returns the latest contiguous slice on page 1. Preserve that slice:
        # a delayed departure next to an unscheduled one need not be sorted on either local clock.
        # departure_bound requires a date on every item and ignores not-yet-due departures.
        return FetchResult(query=q, kind=kind, http_status=sc, rows=rows, more=bool(flag), fetched_at=at,
                           oldest_dep_ts=departure_bound(rows, at) if first else None,
                           has_more=bool(flag) if type(flag) in (bool, int) and flag in (0, 1) else None,
                           history_page_ok=first)

    def _airport_payload(self, code: str, page: int, limit: int) -> tuple[int, dict]:
        url = self._Core.api_airport_data_url
        sc, data = self._get_json(url, {"format": "json", "code": code, "limit": limit, "page": page},
                                  f"airport {code} p{page}")
        return sc, (data.get("result") or {}).get("response") or {}

    def airport_board(self, icao: str, *, pages: int = 1) -> FetchResult:
        """Optional (--boards): arrivals+departures board rows for target operators, normalised to FlightRow.
        ``pages`` = number of forward pages (1, 2, ...); one request per page (the caller rate-limits per call,
        so keep pages=1 inside fr24_fetch)."""
        code = str(icao).strip().upper()
        rows: list[FlightRow] = []
        more = False
        sc = None
        for p in range(1, max(1, pages) + 1):
            sc, res = self._airport_payload(code, p, 100)
            sched = ((res.get("airport") or {}).get("pluginData") or {}).get("schedule") or {}
            for block_name, direction in (("arrivals", "arrival"), ("departures", "departure")):
                block = sched.get(block_name) or {}
                pg = block.get("page") or {}
                if int(pg.get("total") or 1) > p:
                    more = True
                for item in block.get("data") or []:
                    fl = (item or {}).get("flight") or {}
                    if is_target_board_flight(fl, self.cfg.target_ops, self.cfg.number_prefix):
                        rows.append(normalize_board_item(code, direction, item))
        return FetchResult(query=code, kind="board", http_status=sc, rows=rows, more=more, fetched_at=int(time.time()))

    def search(self, query: str, *, limit: int = 50) -> dict[str, Any]:
        """Optional (--search): raw FR24 search payload for a flight number / callsign
        ({'schedule': [...], 'live': [...], ...} as returned by FlightRadar24API.search)."""
        if not self.is_logged_in:
            self.login()
        self.requests_sent += 1
        try:
            return self._api.search(str(query).strip().upper(), limit=limit)
        except Exception as e:  # noqa: BLE001
            sc = _status_of_exc(e)
            if sc == 429:
                raise FR24RateLimited(f"search {query}: HTTP 429") from None
            if sc in (401, 403):
                raise FR24AuthError(f"search {query}: HTTP {sc}", sc) from None
            raise FR24Error(f"search {query}: {_safe_err(e)}", sc) from None

    def airport_info(self, code: str) -> AirportInfo | None:
        """Name/IATA lookup for AIRPORT_ADD rows (plan 5.8 D). None when FR24 does not know the airport."""
        c = str(code).strip().upper()
        try:
            _, res = self._airport_payload(c, 1, 1)
        except FR24Error as e:
            if e.http_status in (400, 404):
                return None
            raise
        det = ((res.get("airport") or {}).get("pluginData") or {}).get("details") or {}
        codes = det.get("code") or {}
        if not det:
            return None
        return AirportInfo(icao=_code(codes.get("icao")) or c, iata=_code(codes.get("iata")),
                           name=str(det.get("name") or "").strip())

    def close(self) -> None:
        self._subkey = ""

    def __enter__(self) -> "FR24Client":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def credentials_available(cfg: "Config | None" = None) -> bool:
    """True when an FR24 account is configured (web page or environment; never returns/prints the values)."""
    return fr24_credentials() != (None, None)
