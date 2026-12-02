"""Self-contained HTML report ``report.html`` (plan 7.3; step 6).

One file, inline CSS/JS (``vcca/web/report.css`` + ``report.js``, the renderer shared with the web app, inlined by
``render_html``), no external requests (works offline): overview cards (RunMeta + counts), a table
per decision category with search / filter / sort, per-route detail (plan / VAMSYS current / recommended / FR24
evidence side by side, reasons via models.describe_reason), and a diff against the previous run
(``diff_runs``: added / removed / changed decisions keyed by vroute_id, else route key + slot).
The decisions are embedded as one JSON blob and rendered client-side (incremental rendering keeps ~3000 rows fast).
Light / dark follow ``prefers-color-scheme``; a header button overrides it.

Besides the rows the payload has ``airports`` (display names of the airports used: the Chinese comment in
rules/airport_grades.toml, else the VAMSYS name), ``audit`` (fleet use and airport problems, summary tab) and per row
the short review note (``rn``, dropped weekdays ``dd``) and the missing-rotation-leg flag (``gap``).

Run folder files (``write_report_files``, written by ``export`` or on first view in the web app): ``report.json.gz``
= the payload with the table rows only (what the result page loads) and ``report_detail.json.gz`` = the per-row
detail (plan / VAMSYS / target / FR24 evidence, ~2/3 of the bytes), loaded when a detail pane is first opened.
``report.html`` is optional (``export --html`` / web download): ``iter_report_html`` streams it from those two files.
"""

from __future__ import annotations

import gzip
import json
import os
import re
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterator, Sequence

from . import export_csv as XC
from . import report_summary as RS
from .config import decisions_file, layout
from .fleets import fleet_usage
from .models import (CATEGORY_ZH, CSV_FILE, Decision, DecisionCategory, ReasonCode, RunMeta, load_decisions,
                     write_json_gz)
from .util_time import days_to_fd3, ts_utc_date

if TYPE_CHECKING:
    from .config import Config
    from .vamsys import VamsysSnapshot

HTML_NAME = "report.html"
REPORT_FILE = "report.json.gz"                 # payload without the per-row detail
DETAIL_FILE = "report_detail.json.gz"          # [detail of row i, ...]
#: bump when the payload changes: older report files are then rewritten on first view
REPORT_VERSION = 7

#: reasons of the "去回程缺失" filter (a rotation with one leg missing from the plan)
ROTATION_CODES = (ReasonCode.ROTATION_GAP_LEG, ReasonCode.HOLD_ROTATION_GAP_BLIND)
AUDIT_ROUTES_SHOWN = 12

#: review flag -> short note shown in the result table
REVIEW_NOTE = {
    "GUARD_DOWNGRADED": "兜底降级",
    "FLEET_PROOF_REVIEW": "机队证明", "SLOT_MOVED": "改时待核", "SLOT_DUPLICATE": "时段重复",
    "SLOT_ABSENT": "时段未执行", "SLOT_STOPPED": "季中停飞", "SLOT_CONFLICT": "同日班次冲突",
    "SLOT_EVIDENCE_INSUFFICIENT": "建议修改缺证", "WEEKDAY_COVERED_ELSEWHERE": "星期已有承接",
    ReasonCode.NO_DATA_REFETCH: "缺 FR24 数据", ReasonCode.END_DATE_CLEARED: "清空 End Date",
    ReasonCode.UNRATED_AIRPORT: "机场未定级", ReasonCode.FLEET_NO_TYPE_INFO: "缺机型信息",
    ReasonCode.FLEET_WB_DOWNGRADED: "宽体降为窄体", ReasonCode.FLEET_EXCLUSION_FALLBACK: "机队回退",
    ReasonCode.AIRPORT_MISSING: "新增机场缺名称",
}
#: export_csv.skip_reason -> why a decision is left out of its CSV
SKIP_ZH = {"already_retiring": "已设 End Date", "no_changes": "无变化", "no_csv_fields": "需手工处理",
           "no_vroute_id": "缺 ID"}
#: ``ZBAA = "4F"  # 北京首都 (...)`` in airport_grades.toml -> ("ZBAA", "北京首都")
_AIRPORT_COMMENT_RE = re.compile(r'(?m)^[ \t]*([A-Z0-9]{4})[ \t]*=[ \t]*"[^"\r\n]*"[ \t]*#[ \t]*([^\r\n(（;；,，]+)')

#: RouteTarget fields compared by diff_runs (start/end dates are excluded: they follow the run's effective time)
DIFF_FIELDS = ("type", "dep", "arr", "days", "fleet_ids", "cost_index", "hidden")


# =====================================================================================================================
# diff
# =====================================================================================================================
def decision_key(d: Decision) -> str:
    """Stable identity of a decision across runs: VAMSYS route ID, else route key + slot (or dep time)."""
    if d.vroute_id:
        return f"V:{d.vroute_id}"
    t = d.target
    if d.category == DecisionCategory.AIRPORT_ADD:
        return f"A:{t.orig}"
    key = d.group_key or t.key
    return "K:" + "|".join(key) + "|" + (d.slot_index or t.dep)


def _keyed(decisions: Sequence[Decision]) -> dict[str, Decision]:
    out: dict[str, Decision] = {}
    seen: Counter = Counter()
    for d in decisions:
        k = decision_key(d)
        seen[k] += 1
        out[k if seen[k] == 1 else f"{k}#{seen[k]}"] = d
    return out


def _brief(key: str, d: Decision) -> dict[str, Any]:
    t = d.target
    return {"key": key, "category": str(d.category), "category_zh": RS.category_zh(str(d.category)),
            "vroute_id": d.vroute_id, "label": RS.route_label(t), "op": t.op, "callsign": t.callsign,
            "orig": t.orig, "dest": t.dest, "dep": t.dep, "arr": t.arr,
            "days": days_to_fd3(t.days) if t.days else "", "needs_review": d.needs_review}


def _fval(field: str, v: Any) -> Any:
    if field == "days":
        return sorted(v)
    if field == "fleet_ids":
        return sorted(v)
    return v


def diff_runs(prev: Sequence[Decision], cur: Sequence[Decision]) -> dict[str, list[dict]]:
    """{'added': [...], 'removed': [...], 'changed': [...]} decision summaries between two runs.
    ``changed`` entries carry ``prev_category`` and ``diffs`` ([{'field','old','new'}] with display strings)."""
    a, b = _keyed(prev), _keyed(cur)
    added = [_brief(k, d) for k, d in b.items() if k not in a]
    removed = [_brief(k, d) for k, d in a.items() if k not in b]
    changed = []
    for k, d in b.items():
        p = a.get(k)
        if p is None:
            continue
        diffs = []
        if p.category != d.category:
            diffs.append({"field": "category", "old": RS.category_zh(str(p.category)),
                          "new": RS.category_zh(str(d.category))})
        for f in DIFF_FIELDS:
            ov, nv = _fval(f, getattr(p.target, f)), _fval(f, getattr(d.target, f))
            if ov != nv:
                diffs.append({"field": f, "old": RS.fmt_value(f, ov), "new": RS.fmt_value(f, nv)})
        pc, dc = sorted(c.field for c in p.changes), sorted(c.field for c in d.changes)
        if pc != dc:
            diffs.append({"field": "changes", "old": ",".join(pc) or "（无）", "new": ",".join(dc) or "（无）"})
        if p.needs_review != d.needs_review or sorted(p.review_flags) != sorted(d.review_flags):
            diffs.append({"field": "review", "old": ",".join(p.review_flags) if p.needs_review else "否",
                          "new": ",".join(d.review_flags) if d.needs_review else "否"})
        if p.evidence.state != d.evidence.state:
            diffs.append({"field": "evidence", "old": p.evidence.state, "new": d.evidence.state})
        if diffs:
            e = _brief(k, d)
            e["prev_category"] = str(p.category)
            e["diffs"] = diffs
            changed.append(e)
    order = {c: i for i, c in enumerate(RS.ordered_categories())}
    for lst in (added, removed, changed):
        lst.sort(key=lambda e: (order.get(e["category"], 99), e["op"], e["callsign"], e["orig"], e["dest"], e["dep"]))
    return {"added": added, "removed": removed, "changed": changed}


# =====================================================================================================================
# payload
# =====================================================================================================================
def _tgt(t, fleet_label) -> dict[str, Any]:
    return {"op": t.op, "cs": t.callsign, "num": t.number, "o": t.orig, "d": t.dest, "ty": t.type, "dep": t.dep,
            "arr": t.arr, "days": days_to_fd3(t.days) if t.days else "", "fl": fleet_label(t.fleet_ids),
            "ci": "" if t.cost_index is None else t.cost_index, "hid": t.hidden, "sd": t.start_date,
            "ed": t.end_date}


def airport_names(codes: Sequence[str] | set[str], cfg: "Config | None" = None,
                  vamsys: "VamsysSnapshot | None" = None) -> dict[str, str]:
    """{ICAO: display name} for ``codes``: the Chinese comment in rules/airport_grades.toml, else the VAMSYS airport
    name, else settings [airports] names. Airports without any name are left out."""
    zh: dict[str, str] = {}
    if cfg is not None:
        try:
            text = (layout(cfg.home).rules / "airport_grades.toml").read_text(encoding="utf-8")
        except OSError:
            text = ""
        zh = {m[1]: m[2].strip() for m in _AIRPORT_COMMENT_RE.finditer(text) if not m[2].isascii()}
    out = {}
    for a in sorted(codes):
        name = zh.get(a)
        if not name and vamsys is not None and a in vamsys.airports:
            name = vamsys.airports[a].name.title()
        if not name and cfg is not None:
            name = cfg.airport_names.get(a, "")
        if name:
            out[a] = name
    return out


def _review_notes(d: Decision) -> tuple[str, str]:
    """(short note of the review flags, weekdays dropped for lack of FR24 flights as digits '46')."""
    dropped: set[int] = set()
    if str(ReasonCode.WEEKDAY_DROPPED) in d.review_flags:
        for r in d.reasons:
            if str(r.code) == str(ReasonCode.WEEKDAY_DROPPED):
                dropped |= set(r.params.get("old") or ()) - set(r.params.get("new") or ())
        dropped -= set(d.target.days or ())
    days = "".join(str(x + 1) for x in sorted(dropped))
    notes = []
    for f in d.review_flags:
        if f == str(ReasonCode.WEEKDAY_DROPPED):
            notes.append("周" + "、".join("一二三四五六日"[int(x) - 1] for x in days) + "未执行" if days else "删减班期")
        else:
            notes.append(REVIEW_NOTE.get(f, f))
    return "，".join(notes), days


def _row(i: int, d: Decision, fleet_label, csv_target: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """(table row, detail) of one decision. The table row has what the table, filters, search and the slot table
    need; ``cd`` = VAMSYS weekdays when the days change. The detail (loaded on demand) completes ``tgt`` / ``cur``
    and carries the evidence, plan and reason codes."""
    t = d.target
    det = d.details or {}
    ev = d.evidence
    plan = None
    if d.group_key or d.plan_refs:
        plan = {"key": " ".join(d.group_key) if d.group_key else "", "refs": d.plan_refs,
                "dep": det.get("plan_dep", ""), "arr": det.get("plan_arr", ""),
                "days": days_to_fd3(det["plan_days"]) if det.get("plan_days") else ""}
    ch = [{"f": c.field, "o": RS.fmt_value(c.field, c.old), "n": RS.fmt_value(c.field, c.new)} for c in d.changes]
    r: dict[str, Any] = {
        "i": i, "c": str(d.category), "v": d.vroute_id or "", "op": t.op, "cs": t.callsign, "num": t.number,
        "o": t.orig, "d": t.dest, "dep": t.dep, "arr": t.arr,
        "days": days_to_fd3(t.days) if t.days else "", "conf": str(d.confidence), "rv": int(d.needs_review),
        "rf": d.review_flags, "rk": [str(x.code) for x in d.reasons], "rz": [RS.reason_text(x) for x in d.reasons],
        "st": ev.state, "acts": ev.acts, "la": ev.last_act, "csv": csv_target, "ch": ch,
    }
    if d.plan_refs:
        r["pr"] = d.plan_refs                                   # searchable
    if d.needs_review:
        r["rn"], days = _review_notes(d)
        if days:
            r["dd"] = days
    if RS.has_reason(d, *ROTATION_CODES):
        r["gap"] = 1
    tgt = _tgt(t, fleet_label)
    cur: Any = _tgt(d.current, fleet_label) if d.current is not None else None
    if cur == tgt:
        cur = "same"
    if isinstance(cur, dict) and any(c["f"] == "days" for c in ch):
        r["cd"] = cur["days"]
    x: dict[str, Any] = {
        "ty": t.type, "fl": tgt["fl"], "ci": tgt["ci"], "hid": tgt["hid"], "sd": tgt["sd"], "ed": tgt["ed"],
        "cur": cur, "ra": ev.recent_acts, "rc": [str(x.code) for x in d.reasons],
        "ev": {"obs": ev.obs, "banks": ev.banks, "ac": ev.ac, "regs": ev.regs, "dates": ev.dates,
               "oo": ev.other_ops, "od": ev.other_ods, "cal": ev.cal},
        "plan": plan, "dap": d.depends_on_airports, "si": d.slot_index,
        "det": {k: v for k, v in det.items() if k not in ("plan_dep", "plan_arr", "plan_days")},
    }
    if d.slot_evidence is not None:
        se = d.slot_evidence
        r["se"] = "".join(se["days"].get(str(w), {}).get("s", ".") for w in range(7))
        r["ss"] = se["status"][0]
        x["sev"] = se
    return r, x


def fleet_airport_audit(decisions: Sequence[Decision], cfg: "Config | None", vamsys: "VamsysSnapshot | None",
                        csv_target: Callable[[Decision], str]) -> dict[str, Any]:
    """Fleet and airport audit shown on the report's summary tab:
      fleets    every VAMSYS fleet with aircraft, routes now / after the decisions (None without VAMSYS + config)
      unrated   airports of kept or new routes without a grade in airport_grades.toml (None without config)
      missing   airports not in VAMSYS: the AIRPORT_ADD decisions, then any other airport a target still points at
    Route lists are cut to the first ``AUDIT_ROUTES_SHOWN`` (``n`` is the full count)."""
    retire = {DecisionCategory.RETIRE, DecisionCategory.RETIRE_REDUNDANT, DecisionCategory.RETIRE_DEFERRED}
    live = [d for d in decisions
            if d.category not in retire and d.category != DecisionCategory.AIRPORT_ADD and d.target.dest]

    def entry(icao: str, routes: list[str], **kw: Any) -> dict[str, Any]:
        uniq = sorted(set(routes))
        return {"icao": icao, "n": len(routes), "routes": uniq[:AUDIT_ROUTES_SHOWN],
                "more": max(0, len(uniq) - AUDIT_ROUTES_SHOWN), **kw}

    def by_airport(items: Sequence[Decision], label: Callable[[Decision], str], keep: Callable[[str], bool]):
        out: dict[str, list[str]] = {}
        for d in items:
            for a in (d.target.orig, d.target.dest):
                if a and keep(a):
                    out.setdefault(a, []).append(label(d))
        return sorted(out.items())

    fleets = unrated = None
    if cfg is not None and vamsys is not None:
        fleets = fleet_usage(cfg, vamsys, decisions)
    if cfg is not None:
        rated = cfg.airport_rules.is_rated
        unrated = [entry(a, routes) for a, routes in
                   by_airport(live, lambda d: RS.route_label(d.target), lambda a: not rated(a))]
    adds = [d for d in decisions if d.category == DecisionCategory.AIRPORT_ADD]
    deps: dict[str, list[str]] = {}
    for d in decisions:
        for a in d.depends_on_airports:
            deps.setdefault(a, []).append(RS.route_label(d.target))
    missing = [entry(d.target.orig, deps.get(d.target.orig, []), name=(d.details or {}).get("name", ""),
                     csv=csv_target(d), rv=int(d.needs_review)) for d in adds]
    if vamsys is not None:
        added = {d.target.orig for d in adds}
        missing += [entry(a, routes, name="", csv="", rv=0, unlisted=1) for a, routes in by_airport(
            live, lambda d: f"{RS.route_label(d.target)}（{RS.category_zh(str(d.category))}）",
            lambda a: a not in added and not vamsys.has_airport(a))]
    return {"fleets": fleets, "unrated": unrated, "missing": missing}


def build_payload(meta: RunMeta, decisions: Sequence[Decision], cfg: "Config | None" = None, *,
                  vamsys: "VamsysSnapshot | None" = None, previous: tuple[str, Sequence[Decision]] | None = None
                  ) -> dict[str, Any]:
    csv_plan = XC.plan_csv(meta, decisions, cfg)
    if vamsys is not None:
        def fleet_label(fids):
            return vamsys.fleet_labels(fids) if fids else ""
    else:
        def fleet_label(fids):
            return ",".join(fids)

    def csv_target(d: Decision) -> str:
        stem = XC.stem_for(d)
        if stem is None:
            return ""
        why = XC.skip_reason(stem, d)
        return f"不导出（{SKIP_ZH.get(why, why)}）" if why else XC.file_key(stem, d)

    counts = Counter(str(d.category) for d in decisions)
    cats = []
    for c in RS.ordered_categories(counts):
        try:
            stem = CSV_FILE.get(DecisionCategory(c))
        except ValueError:
            stem = None
        cats.append({"code": c, "zh": RS.category_zh(c), "csv": stem or "", "n": counts.get(c, 0),
                     "rv": sum(1 for d in decisions if str(d.category) == c and d.needs_review)})
    summary = RS.summarize(meta, decisions, csv_counts=csv_plan.counts, warnings=csv_plan.warnings, vamsys=vamsys)
    codes = {a for d in decisions for a in (d.target.orig, d.target.dest) if a}
    audit = fleet_airport_audit(decisions, cfg, vamsys, csv_target)
    audit["aliases"] = [dict(a, routes=meta.alias_route_counts.get(a["from"], 0)) for a in meta.airport_aliases]
    audit["alias_conflicts"] = meta.alias_conflicts
    payload: dict[str, Any] = {
        "v": REPORT_VERSION,                      # first key: report_files_fresh reads it from the file's start
        "meta": meta.to_dict(),
        "meta_fmt": {"generated_at": RS.fmt_utc_str(meta.generated_at),
                     "effective_time": RS.fmt_utc_str(meta.effective_time),
                     "fr24_latest": RS.fmt_ts(meta.fr24_latest_ts),
                     "fr24_last_fetch": RS.fmt_utc_str(meta.fr24_last_fetch)},
        "summary": summary,
        "guard": meta.guard,
        "csv": [{"key": k, "name": XC.csv_filename(k, n), "n": n} for k, n in csv_plan.counts.items()],
        "cats": cats, "cat_zh": CATEGORY_ZH,
        "airports": airport_names(codes, cfg, vamsys),
        "audit": audit,
        "rows": [],
        # calendar frame of the per-day FR24 grid: season dates + last day with FR24 data (UTC)
        "cal_range": {"start": meta.season_start, "end": meta.season_end,
                      "latest": ts_utc_date(meta.fr24_latest_ts) if meta.fr24_latest_ts else "",
                      "tol": cfg.thresholds.plan_attach[0] if cfg is not None else 45},
        "diff": None,
        "detail": [],
    }
    for i, d in enumerate(decisions):
        r, x = _row(i, d, fleet_label, csv_target(d))
        payload["rows"].append(r)
        payload["detail"].append(x)
    if previous is not None:
        name, prev = previous
        dr = diff_runs(prev, decisions)
        payload["diff"] = {"prev_run": name, **dr}
    return payload


def previous_run(cfg: "Config", run_dir: Path) -> Path | None:
    """The newest run older than ``run_dir`` that has decisions (what export diffs against)."""
    prev = [r for r in cfg.list_runs() if decisions_file(r) and r.name < Path(run_dir).name]
    return prev[-1] if prev else None


def payload_for_run(cfg: "Config", run_dir: Path, *, prev: str | Path | None = "auto",
                    vamsys: "VamsysSnapshot | None" = None) -> dict[str, Any]:
    """Report payload of one run (shared by ``export`` and the web app).

    prev: "auto" = the previous run with decisions (export behaviour), a run name / path = diff against that run,
    None = no diff. ``vamsys`` (optional) labels fleets like the exported report."""
    run_dir = Path(run_dir)
    meta, decisions = load_decisions(run_dir)
    if prev == "auto":
        prev_dir = previous_run(cfg, run_dir)
    elif prev:
        prev_dir = cfg.resolve_run(str(prev))
    else:
        prev_dir = None
    previous = None
    if prev_dir is not None and decisions_file(prev_dir):
        _, pd = load_decisions(prev_dir)
        previous = (prev_dir.name, pd)
    return build_payload(meta, decisions, cfg, vamsys=vamsys, previous=previous)


def diff_for_runs(run_dir: Path, prev_dir: Path | None) -> dict[str, Any] | None:
    """``payload["diff"]`` of ``run_dir`` against another run (None without one): the web "compare with" choice."""
    if prev_dir is None or not decisions_file(prev_dir):
        return None
    _, cur = load_decisions(run_dir)
    _, prev = load_decisions(prev_dir)
    return {"prev_run": Path(prev_dir).name, **diff_runs(prev, cur)}


# =====================================================================================================================
# run folder files: report.json.gz + report_detail.json.gz
# =====================================================================================================================
def report_files_fresh(run_dir: Path) -> bool:
    """Both report files exist, are not older than the run's decisions and have the current payload version."""
    run_dir = Path(run_dir)
    dec = decisions_file(run_dir)
    if dec is None:
        return False
    try:
        t = dec.stat().st_mtime_ns
        if any((run_dir / n).stat().st_mtime_ns < t for n in (REPORT_FILE, DETAIL_FILE)):
            return False
        head = b'{"v":%d,' % REPORT_VERSION
        with gzip.open(run_dir / REPORT_FILE, "rb") as f:
            return f.read(len(head)) == head
    except (OSError, EOFError):
        return False


def write_report_files(run_dir: Path, payload: dict[str, Any]) -> list[Path]:
    """``payload`` -> <run_dir>/report.json.gz (without ``detail``) + report_detail.json.gz. The JSON is also safe to
    inline in a ``<script type="application/json">`` (``<``, ``>``, ``&`` escaped), so report.html is a plain
    concatenation. The detail file is written first: a fresh report.json.gz implies a matching detail file."""
    run_dir = Path(run_dir)
    out = []
    main = {k: v for k, v in payload.items() if k != "detail"}
    for name, obj in ((DETAIL_FILE, payload.get("detail") or []), (REPORT_FILE, main)):
        p = run_dir / name
        tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
        write_json_gz(tmp, text=_json_for_script(obj))
        os.replace(tmp, p)
        out.append(p)
    return out


def ensure_report_files(cfg: "Config", run_dir: Path, *, vamsys: "VamsysSnapshot | None" = None) -> bool:
    """Write the report files when missing or older than the decisions (diff against the previous run, fleet labels
    from ``vamsys``). Returns True when they were (re)written."""
    if report_files_fresh(run_dir):
        return False
    write_report_files(run_dir, payload_for_run(cfg, run_dir, vamsys=vamsys))
    return True


def _json_for_script(obj: Any) -> str:
    s = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    # keep the blob inert inside <script type="application/json">
    return s.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026") \
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def _html_parts(title: str, data: Iterator[str], detail: Iterator[str]) -> Iterator[str]:
    """The offline report.html in pieces: shell + inlined report.css / report.js + the two (script-safe) JSON blobs."""
    css, js = report_assets()
    if "</script" in js.lower() or "</style" in css.lower():
        raise ValueError("report.js / report.css must not contain closing script/style tags")
    parts = {"__TITLE__": iter([_esc(title)]), "__CSS__": iter([css]), "__DATA__": data, "__DETAIL__": detail,
             "__JS__": iter([js])}
    rest = _TEMPLATE
    for key in ("__TITLE__", "__CSS__", "__DATA__", "__DETAIL__", "__JS__"):   # template order; never re-scanned
        head, rest = rest.split(key, 1)
        yield head
        yield from parts[key]
    yield rest


def report_title(meta: dict[str, Any]) -> str:
    return f"vCCA 重算报告 {meta.get('season', '')} {str(meta.get('generated_at', ''))[:16]}"


def render_html(payload: dict[str, Any]) -> str:
    """Single offline HTML file from an in-memory payload (with ``detail``)."""
    main = {k: v for k, v in payload.items() if k != "detail"}
    return "".join(_html_parts(report_title(payload["meta"]), iter([_json_for_script(main)]),
                               iter([_json_for_script(payload.get("detail") or [])])))


def _gz_text(path: Path, chunk: int = 256 * 1024) -> Iterator[str]:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        while True:
            s = f.read(chunk)
            if not s:
                return
            yield s


def iter_report_html(run_dir: Path, title: str) -> Iterator[bytes]:
    """report.html streamed from the run's report files (constant memory; the files are already script-safe)."""
    run_dir = Path(run_dir)
    for s in _html_parts(title, _gz_text(run_dir / REPORT_FILE), _gz_text(run_dir / DETAIL_FILE)):
        yield s.encode("utf-8")


def write_report_html(run_dir: Path, title: str) -> Path:
    """<run_dir>/report.html from the report files (``export --html``)."""
    p = Path(run_dir) / HTML_NAME
    tmp = p.with_name(p.name + ".tmp")
    with open(tmp, "wb") as f:
        for b in iter_report_html(run_dir, title):
            f.write(b)
    tmp.replace(p)
    return p


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def export_html(run_dir: Path, meta: RunMeta, decisions: Sequence[Decision], cfg: "Config",
                *, previous_run_dir: Path | None = None, vamsys: "VamsysSnapshot | None" = None) -> Path:
    """Write <run_dir>/report.html and return its path."""
    previous = None
    if previous_run_dir is not None and decisions_file(previous_run_dir):
        _, prev = load_decisions(previous_run_dir)
        previous = (Path(previous_run_dir).name, prev)
    payload = build_payload(meta, decisions, cfg, vamsys=vamsys, previous=previous)
    p = Path(run_dir) / HTML_NAME
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(render_html(payload), encoding="utf-8")
    tmp.replace(p)
    return p


# =====================================================================================================================
# template (no external resources): the shell below + vcca/web/report.css + report.js, inlined at render time
# =====================================================================================================================
WEB_DIR = Path(__file__).resolve().parent / "web"

_TEMPLATE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
__CSS__
</style>
</head>
<body>
<div id="vcca-report"></div>
<script type="application/json" id="data">__DATA__</script>
<script type="application/json" id="detail">__DETAIL__</script>
<script>
__JS__
(function(){var D=JSON.parse(document.getElementById("data").textContent);
D.detail=JSON.parse(document.getElementById("detail").textContent);
VccaReport.mount(document.getElementById("vcca-report"), D, {header: true, themeButton: true, hash: true});})();
</script>
</body>
</html>
"""


def report_assets() -> tuple[str, str]:
    """(report.css, report.js) text — the renderer shared with the web app."""
    return ((WEB_DIR / "report.css").read_text(encoding="utf-8"),
            (WEB_DIR / "report.js").read_text(encoding="utf-8"))
