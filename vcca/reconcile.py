"""Plan x FR24 x VAMSYS reconciliation -> decisions (plan 5.5 / 5.6 / 5.8; step 5).

Ports the decision part of the former ``rebuild_vamsys_plan.main`` (script removed; see git history) and ``calibrate_slots_with_fr24``.
Inputs are fully typed (no string-matching on notes). Output: ``BuildResult`` -> decisions.json.

Flow of ``build`` (CLI ``vcca_plan.py build``):
  cfg -> caac.load_plan -> caac.group_legs(alias) + caac.detect_rotation_gaps
      -> vamsys.load_vamsys
      -> fr24_store (readonly) rows -> fr24_obs.build_observations -> evidence.build_all_evidence
      -> reconcile(...) -> BuildResult
      -> check_closure (abort on error) -> models.dump_decisions(run_dir/'decisions.json')
      -> store.upsert_targets(result.target_states)   (refresh tiers for the next fetch, plan 6.2)

R2 calibrates plans with flown banks. R3 pairs plans and IDs, allocates each verified flight once, then uses
the per-slot evidence for actions (slot_decisions.py). The dated evidence and the action are saved together.

Export contract: RETIRE* decisions carry ``changes=[end_date '' -> effective_time]``; already-retiring ones have
``changes == []`` and must not be written to the retire CSVs (same rule as UPDATE: only rows with changes).
"""

from __future__ import annotations

import dataclasses
import datetime as _dt
import json
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterable, Mapping, Sequence

from . import util_time as ut
from .airport_aliases import Aliases, resolve as resolve_aliases
from .evidence import build_evidence, fd5_utc_check
from .fleets import FleetRecommendation, audit_fleets, recommend_fleets
from .models import (VROUTE_CATEGORIES, Bank, Decision, DecisionCategory, Evidence, EvidenceState,
                     EvidenceSummary, FieldChange, PlanData, PlanGroup, PlanSlot, Priority, Reason, ReasonCode,
                     RotationGap, RouteKey, RouteTarget, RunMeta, TargetKind, TargetState, VRoute)

if TYPE_CHECKING:
    from .config import Config
    from .fr24_obs import ObsIndex
    from .vamsys import VamsysSnapshot

LogFn = Callable[[str], None]
C = DecisionCategory
RC = ReasonCode
S = EvidenceState

CREATE_CATS = frozenset({C.CREATE_PLAN, C.CREATE_EXTRA_SLOT, C.CREATE_FR24})
RETIRE_CATS = frozenset({C.RETIRE, C.RETIRE_REDUNDANT, C.RETIRE_DEFERRED})
REPORT_CATS = frozenset({C.WATCH_PLAN, C.CHARTER, C.POSITIONING})
COMPARED_FIELDS = ("callsign", "number", "type", "dep", "arr", "days", "fleet_ids", "end_date")


@dataclass(slots=True)
class CalibratedSlot:
    """A plan slot after FR24 calibration (5.5) — the unit that becomes one VAMSYS route."""
    dep: str
    arr: str
    days: frozenset[int]
    plan_dep: str = ""             # '' for FR24-only extra slots
    plan_arr: str = ""
    plan_days: frozenset[int] = frozenset()
    bank_index: int | None = None  # index into Evidence.banks
    from_fr24_extra: bool = False
    subslots: list[PlanSlot] = field(default_factory=list)
    reasons: list = field(default_factory=list)          # list[models.Reason]
    needs_review: bool = False
    review_flags: list = field(default_factory=list)
    unflown: bool = False          # plan slot with no FR24 bank although the key was observed >= drop weeks

    @property
    def src_refs(self) -> list[str]:
        return [r for s in self.subslots for r in s.src_refs]

    def add(self, code: str, review: bool = False, **params) -> None:
        self.reasons.append(Reason(str(code), params))
        if review:
            self.needs_review = True
            if str(code) not in self.review_flags:
                self.review_flags.append(str(code))


@dataclass(slots=True)
class BuildResult:
    decisions: list[Decision]
    meta: RunMeta
    target_states: list[TargetState] = field(default_factory=list)
    threshold_hits: Counter = field(default_factory=Counter)
    warnings: list[str] = field(default_factory=list)


# =====================================================================================================================
# small helpers
# =====================================================================================================================
def _d(a: str, b: str) -> int:
    return abs(ut.hm_circ_diff(a, b))


def _within(pair: tuple[int, int], dep1: str, arr1: str, dep2: str, arr2: str) -> bool:
    if not (dep1 and arr1 and dep2 and arr2):
        return False
    return _d(dep1, dep2) <= pair[0] and _d(arr1, arr2) <= pair[1]


WEEKDAY_DROP_MIN_COVERAGE = 0.75


def _drop_coverage(th) -> float:
    return float(getattr(th, "weekday_drop_min_coverage", WEEKDAY_DROP_MIN_COVERAGE))


def _weekday_occurrences(wd: int, t0: int, t1: int) -> int:
    """Number of UTC dates with weekday ``wd`` between the dates of t0 and t1 (inclusive)."""
    d0, d1 = ut.ts_to_dt(t0).date(), ut.ts_to_dt(t1).date()
    n = (d1 - d0).days + 1
    if n <= 0:
        return 0
    first = (wd - d0.weekday()) % 7
    return 0 if first >= n else (n - 1 - first) // 7 + 1


def _day_shift(from_hm: str, to_hm: str) -> int:
    """Weekday shift when a departure moves from ``from_hm`` to ``to_hm`` by the shortest way round the clock
    (23:55 -> 00:25 = +1, 00:10 -> 23:50 = -1, else 0)."""
    if not from_hm or not to_hm:
        return 0
    m1 = ut.parse_hhmm(from_hm)
    return (m1 + ut.circ_diff(ut.parse_hhmm(to_hm), m1)) // 1440


def _shift_wd(d: Mapping[int, Any], k: int) -> dict:
    return {(wd + k) % 7: v for wd, v in d.items()} if k else dict(d)


def _bank_recent_on(b: Bank, wd: int | None, recent_start: int | None) -> bool:
    """Bank has an actual in the recent window (on weekday ``wd`` when given)."""
    if recent_start is None:
        return True
    return any(t >= recent_start and (wd is None or ut.ts_utc_weekday(t) == wd) for t in b.act_ts)


def _is_confirmed(ev: Evidence | None) -> bool:
    return ev is not None and ev.state in (S.ACTIVE, S.SCHED_ONLY)


def _plan_slots_with_fd5(cfg: "Config", legs, ev: Evidence | None) -> tuple[list[PlanSlot], dict[tuple, str]]:
    """Raw plan slots (identical UTC dep/arr merged) after the FD5-as-UTC check against FR24 banks."""
    days: dict[tuple[str, str], set[int]] = defaultdict(set)
    ref: dict[tuple[str, str], Any] = {}
    sources: dict[tuple[str, str], list] = defaultdict(list)
    fd5: dict[tuple[str, str], str] = {}
    for l in legs:
        dep, arr, ds = l.utc_dep, l.utc_arr, l.utc_days
        if ev is not None and ev.banks:
            chk = fd5_utc_check(l, ev, tz_offset_min=cfg.plan_tz_offset_min)
            if chk.suspect:
                dep, arr, ds = chk.utc_dep, chk.utc_arr, chk.days
                fd5[(dep, arr)] = l.bjt_dep
        k = (dep, arr)
        days[k] |= ds
        ref[k] = l
        sources[k].append(l)
    out = []
    for k in sorted(days):
        l = ref[k]
        out.append(PlanSlot(dep=k[0], arr=k[1], days=frozenset(days[k]),
                            bjt=f"{l.bjt_days_label} {l.bjt_dep}-{l.bjt_arr}", fd2=l.fd2, fd19=l.fd19,
                            src_refs=tuple(x.src_ref for x in sources[k]), single_day=l.single_day,
                            source_legs=tuple(sources[k])))
    return out, fd5


# =====================================================================================================================
# 5.5 / 5.6 calibration
# =====================================================================================================================
def _projected_library_reference(slot, bank, routes, flights, th):
    """Disambiguate a listed ID and a flown ID without treating inferred arrivals as a timetable."""
    if len(routes)<2 or not flights:
        return None
    listed = next((v for v in routes if not v.has_end_date and
                   (v.dep,v.arr,v.days)==(slot.plan_dep,slot.plan_arr,slot.plan_days)),None)
    if listed is None:
        return None
    # A bank can take its representative from future schedule-only observations.
    # Look at the flights that actually operated in it before attaching the plan to an ID.
    from .slot_evidence import projected_members
    members = projected_members(bank,flights,th)
    if not members:
        return None
    def supports(f,v):
        day = (f.clock_dep-v.dep_min*60+43200)//86400
        return (day+3)%7 in v.days and abs(day*86400+v.dep_min*60-f.clock_dep)<=th.vamsys_bank_match[0]*60
    owners = [v for v in routes if not v.has_end_date and v.dep_min is not None and v.arr and
              sum(supports(f,v) for f in members)>=th.time_override_min_acts]
    if len(owners)!=1 or owners[0] is listed:
        return None
    flown = owners[0]
    # If the full pairs already support this ID, keep the ordinary calibration.
    if sum(supports(f,flown) and _d(ut.ts_utc_hm(f.clock_arr),flown.arr)<=th.vamsys_bank_match[1]
           for f in members)>=th.time_override_min_acts:
        return None
    # A nearby plan can be calibrated to this flown departure. A distant bank
    # already explained by another ID cannot take the plan from its own listed ID.
    return flown if _d(slot.plan_dep,flown.dep)<=th.plan_calibrate[0] else listed


def calibrate_slots(cfg: "Config", group: PlanGroup, evidence: Evidence | None,
                    vamsys_routes: Sequence[VRoute] = (), *, promoted: bool = False,
                    hits: Counter | None = None, flights=()) -> list[CalibratedSlot]:
    """Propose plan times and weekdays from flown banks. R3 validates changes and extra slots after assignment."""
    th = cfg.thresholds
    hits = hits if hits is not None else Counter()
    confirmed = _is_confirmed(evidence)
    ev = evidence if confirmed else None
    # Keep Evidence.banks indices: the report and the pairing code dereference bank_index there.
    banks = {i: b for i, b in enumerate(ev.banks) if b.acts} if ev else {}
    legs = group.regular_legs or group.legs
    raw, fd5 = _plan_slots_with_fd5(cfg, legs, ev)

    # --- step 1: attach to the closest FR24 bank, merge micro-splits
    # A cluster can contain two genuine departures on the same local date. Keep those
    # plan occurrences independent even when they are less than plan_attach apart.
    from .slot_inputs import plan_windows
    service_dates = {}
    def dates(sl):
        if id(sl) not in service_dates:
            service_dates[id(sl)] = {day for w in plan_windows(cfg,group,[sl])
                                     for day,_ in w.occurrences(w.end,cfg.plan_tz_offset_min*60)}
        return service_dates[id(sl)]
    def disjoint(left,right):
        return all(dates(a).isdisjoint(dates(b)) for a in left for b in right)
    single_bank = confirmed and len(banks) == 1
    grouped: list[dict] = []
    for sl in raw:
        c_idx = None
        if banks:
            bi = min(banks, key=lambda i: _d(sl.dep, banks[i].mode_dep) + _d(sl.arr, banks[i].mode_arr))
            if _within(th.plan_attach, sl.dep, sl.arr, banks[bi].mode_dep, banks[bi].mode_arr):
                c_idx = bi
        for g in grouped:
            same = c_idx is not None and g["c_idx"] == c_idx
            close = single_bank and _within(th.micro_split_merge, sl.dep, sl.arr, g["dep"], g["arr"])
            if (same or close) and disjoint(g["subslots"],[sl]):
                g["days"] |= sl.days
                g["subslots"].append(sl)
                if close and not same:
                    g["close_merge"] = True
                if c_idx is not None and g["c_idx"] is None:
                    g["c_idx"] = c_idx
                break
        else:
            grouped.append({"dep": sl.dep, "arr": sl.arr, "days": set(sl.days), "plan_dep": sl.dep,
                            "plan_arr": sl.arr, "c_idx": c_idx, "subslots": [sl], "close_merge": False})

    # --- step 2a: bank of each grouped slot (attach, else calibrate within plan_calibrate); slots that end up on
    # the same FR24 bank are one operation (5.5 "同组内落入同一 FR24 时段" -> merge, weekdays = union)
    n_grouped = len(grouped)
    for g in grouped:
        g["bank"] = g["c_idx"]
        g["how"] = "attach" if g["c_idx"] is not None else ""
        if banks and g["bank"] is None:
            bi = min(banks, key=lambda i: _d(g["dep"], banks[i].mode_dep) + _d(g["arr"], banks[i].mode_arr))
            cand = banks[bi]
            if (_within(th.plan_calibrate, g["dep"], g["arr"], cand.mode_dep, cand.mode_arr)
                    or (n_grouped == 1 and cand.acts >= th.time_override_min_acts)):
                g["bank"], g["how"] = bi, "calibrate"
    merged: list[dict] = []
    for g in grouped:
        tgt = next((m for m in merged if g["bank"] is not None and m["bank"] == g["bank"]
                    and disjoint(m["subslots"],g["subslots"])), None)
        if tgt is None:
            merged.append(g)
        else:
            tgt["days"] |= g["days"]
            tgt["subslots"].extend(g["subslots"])
            tgt["how"] = tgt["how"] or g["how"]
    for g in merged:
        # representative plan time = the sub-slot carrying most weekdays (ties: earliest dep)
        rep = max(g["subslots"], key=lambda s: (len(s.days), -ut.parse_hhmm(s.dep)))
        g["dep"] = g["plan_dep"] = rep.dep
        g["arr"] = g["plan_arr"] = rep.arr

    total_act_days = frozenset().union(*(b.act_days for b in banks.values()))
    out: list[CalibratedSlot] = []
    for g in merged:
        cs = CalibratedSlot(dep=g["dep"], arr=g["arr"], days=frozenset(g["days"]), plan_dep=g["plan_dep"],
                            plan_arr=g["plan_arr"], plan_days=frozenset(g["days"]), subslots=g["subslots"])
        for sl in g["subslots"]:
            if (sl.dep, sl.arr) in fd5:
                cs.add(RC.FD5_UTC_SUSPECT, fd5=fd5[(sl.dep, sl.arr)])
        cl = None
        if g["bank"] is not None:
            cs.bank_index = g["bank"]
            hits["plan_attach" if g["how"] == "attach" else "plan_calibrate"] += 1
            cl = banks[cs.bank_index]
        if len(g["subslots"]) > 1:
            cs.add(RC.MICRO_SPLIT_MERGED, n=len(g["subslots"]))
            if g["close_merge"]:
                hits["micro_split_merge"] += 1
        reference = _projected_library_reference(cs,cl,vamsys_routes,flights,th) if cl and len(merged)==1 else None
        if reference and (reference.dep,reference.arr)==(cs.plan_dep,cs.plan_arr):
            cl = cs.bank_index = None
        if cl is not None:
            if cl.superseded:
                cs.add(RC.BANK_SUPERSEDED, old=[f"{x['mode_dep']}-{x['mode_arr']}({ut.ts_utc_date(x['last_ts'])})"
                                                for x in cl.superseded])
                hits["bank_supersede_days"] += 1
            dep,arr = (reference.dep,reference.arr) if reference else (cl.mode_dep,cl.mode_arr)
            dd, da = _d(cs.plan_dep, dep), _d(cs.plan_arr, arr)
            dst = cl.recent_obs >= th.time_override_min_acts and dd in th.dst_shift_min
            trust = cl.acts >= th.time_override_min_acts or dst
            shared = any(m is not g and m["bank"]==g["bank"] for m in merged)
            if trust and not shared and (dd > th.time_tolerance_min or da > th.time_tolerance_min):
                k = _day_shift(cs.dep, dep)
                if k:
                    cs.days = ut.shift_days(cs.days, k)
                cs.dep, cs.arr = dep,arr
                if cl.acts < th.time_override_min_acts:
                    cs.add(RC.DST_SHIFT, diff=dd)
                    hits["dst_shift_min"] += 1
                else:
                    cs.add(RC.TIME_CALIBRATED, plan_dep=cs.plan_dep, plan_arr=cs.plan_arr, diff=max(dd, da))
                    hits["time_override_min_acts"] += 1
        # weekdays (plan is the base)
        if promoted:
            nd = (ut.shift_days(cl.act_days, _day_shift(cl.mode_dep, cs.dep))
                  if cl is not None and cl.act_days else total_act_days)
            if nd and nd != cs.days:
                cs.add(RC.WEEKDAYS_FROM_FR24, old=sorted(cs.days), new=sorted(nd))
                cs.days = frozenset(nd)
        elif cl is not None and cl.acts:
            rs = ev.info.get("recent_start_ts") if ev else None
            k2 = _day_shift(cl.mode_dep, cs.dep)            # bank frame -> slot frame
            dweeks = _shift_wd(cl.day_weeks, k2)
            add = {wd for wd, ws in dweeks.items()
                   if len(ws) >= th.weekday_add_min_weeks and _bank_recent_on(cl, (wd - k2) % 7, rs)} - cs.days
            blocked = {wd for wd, ws in dweeks.items() if len(ws) >= th.weekday_add_min_weeks} - cs.days - add
            if blocked:
                hits["weekday_add_min_weeks(not recent)"] += 1
            if add:
                new = cs.days | add
                cs.add(RC.WEEKDAY_ADDED, old=sorted(cs.days), new=sorted(new))
                cs.days = frozenset(new)
                hits["weekday_add_min_weeks"] += 1
        out.append(cs)

    return out


def pair_slots(cfg: "Config", vroutes: Sequence[VRoute], slots: Sequence[CalibratedSlot]
               ) -> tuple[list[tuple[VRoute, CalibratedSlot]], list[VRoute], list[CalibratedSlot]]:
    """Greedy pairing (score = |dep diff| (300 when VAMSYS has no time) + slot_pair_day_penalty x |days ^|).
    Returns (pairs, unpaired_vroutes, unpaired_slots)."""
    pen = cfg.thresholds.slot_pair_day_penalty
    scored = []
    for vi, v in enumerate(vroutes):
        for si, s in enumerate(slots):
            sc = abs(ut.circ_diff(v.dep_min, ut.parse_hhmm(s.dep))) if v.dep_min is not None and s.dep else 300
            sc += pen * len(v.days ^ s.days)
            scored.append((sc, vi, si))
    scored.sort()
    uv, us, pairs = set(), set(), {}
    for _, vi, si in scored:
        if vi not in uv and si not in us:
            uv.add(vi)
            us.add(si)
            pairs[vi] = si
    return ([(vroutes[vi], slots[si]) for vi, si in sorted(pairs.items())],
            [v for vi, v in enumerate(vroutes) if vi not in uv],
            [s for si, s in enumerate(slots) if si not in us])


# =====================================================================================================================
# reconcile
# =====================================================================================================================
class _R:
    """Mutable working state of one reconcile run."""

    def __init__(self, cfg: "Config", vamsys: "VamsysSnapshot", evidence: Mapping[RouteKey, Evidence],
                 index: "ObsIndex", eff_time: str):
        self.cfg = cfg
        self.th = cfg.thresholds
        self.vamsys = vamsys
        self.index = index
        self.ev_cache: dict[RouteKey, Evidence] = dict(evidence)
        self.eff = eff_time
        self.hits: Counter = Counter()
        self.decisions: list[Decision] = []
        self.consumed: set[str] = set()
        from .guards import Guards
        self.guards = Guards()
        self.warnings = self.guards.warnings

    def ev(self, key: RouteKey) -> Evidence:
        key = tuple(key)
        e = self.ev_cache.get(key)
        if e is None:
            e = build_evidence(key, self.index, self.cfg)
            self.ev_cache[key] = e
        return e

    # ---------------------------------------------------------------- decision factory
    def add(self, d: Decision) -> Decision:
        if d.category in REPORT_CATS and d.needs_review:
            d.review_flags = [f for f in d.review_flags if f in (RC.SLOT_CONFLICT, RC.GUARD_DOWNGRADED)]
            d.needs_review = bool(d.review_flags)
        if d.vroute_id:
            self.consumed.add(d.vroute_id)
        self.decisions.append(d)
        return d

    def number(self, cs: str) -> str:
        return self.cfg.callsign_to_number(cs)

    def rec(self, op, orig, dest, rtype, fd2=(), ev: Evidence | None = None, vfleets=()) -> FleetRecommendation:
        return recommend_fleets(self.cfg, op, orig, dest, route_type=rtype, plan_fd2=fd2,
                                fr24_fleet_ids=ev.fleet_ids if ev else (), vamsys_fleet_ids=vfleets)

    def fr24_rec(self, op, orig, dest, rtype, ev: Evidence) -> FleetRecommendation:
        """Fleets for a route known only from FR24 (C: CREATE_FR24 / CHARTER / POSITIONING). Body tier from the
        filtered ``ev.fleet_ids`` (one-off substitutions below fr24_ac_min_share ignored), exactly what the route
        gets on the next run once it is in VAMSYS (table B) — passing the raw ``ev.ac_counter`` as plan
        types here made a single narrowbody substitution turn a widebody route MIXED, so the next run reported
        FLEET_EXTRA (not idempotent). The raw codes are only a fallback when none of them maps to a fleet."""
        return self.rec(op, orig, dest, rtype, fd2=() if ev.fleet_ids else list(ev.ac_counter), ev=ev)

    @staticmethod
    def apply_rec(d: Decision, rec: FleetRecommendation) -> None:
        for r in rec.reasons:
            d.add_reason(r.code, review=r.code in rec.review_flags, **r.params)

    def create(self, cat: DecisionCategory, key: RouteKey, rtype: str, slot_dep: str, slot_arr: str,
               days: Iterable[int], rec: FleetRecommendation, ev: Evidence | None, **kw) -> Decision:
        op, cs, orig, dest = key
        tgt = RouteTarget(op=op, callsign=cs, number=self.number(cs), orig=orig, dest=dest, type=rtype,
                          dep=slot_dep, arr=slot_arr, days=frozenset(days), fleet_ids=tuple(sorted(rec.fleet_ids)),
                          cost_index=self.cfg.default_cost_index.get(op),
                          start_date=self.eff if cat in CREATE_CATS else "")
        d = Decision(category=cat, target=tgt, evidence=EvidenceSummary.from_evidence(ev), **kw)
        self.apply_rec(d, rec)
        return d

    def vroute_decision(self, vr: VRoute, *, cat_change: DecisionCategory, cat_same: DecisionCategory,
                        key: RouteKey, rtype: str, dep: str, arr: str, days: frozenset[int],
                        rec: FleetRecommendation, ev: Evidence | None, bank: Bank | None = None,
                        extra_times: Sequence[tuple[str, str]] = (), **kw) -> Decision:
        """UPDATE/KEEP-style decision for an existing VAMSYS route."""
        op, cs, orig, dest = key
        cur = RouteTarget.from_vroute(vr)
        tol = self.th.time_tolerance_min
        if vr.dep and vr.arr and dep and arr:
            refs = [(dep, arr), *extra_times]
            if bank is not None:
                refs.append((bank.mode_dep, bank.mode_arr))
            if any(_d(vr.dep, a) <= tol and _d(vr.arr, b) <= tol for a, b in refs):
                if (vr.dep, vr.arr) != (dep, arr):
                    self.hits["time_tolerance_min"] += 1
                    if days:
                        days = ut.shift_days(days, _day_shift(dep, vr.dep))
                dep, arr = vr.dep, vr.arr
        elif not dep:
            dep, arr = vr.dep, vr.arr
        tgt = RouteTarget(op=op, callsign=cs, number=self.number(cs), orig=orig, dest=dest, type=rtype,
                          dep=dep, arr=arr, days=frozenset(days) if days else vr.days,
                          fleet_ids=tuple(sorted(rec.fleet_ids)), cost_index=cur.cost_index, hidden=cur.hidden,
                          start_date=cur.start_date, end_date="")
        changes = _changes(cur, tgt)
        d = Decision(category=cat_change if changes else cat_same, target=tgt, vroute_id=vr.id, current=cur,
                     changes=changes, evidence=EvidenceSummary.from_evidence(ev), **kw)
        audit = audit_fleets(self.cfg, vr.fleet_ids, rec)
        for r in audit.reasons:
            d.add_reason(r.code, **r.params)
        self.apply_rec(d, rec)
        return d

def _changes(cur: RouteTarget, tgt: RouteTarget) -> list[FieldChange]:
    out = []
    for f in COMPARED_FIELDS:
        a, b = getattr(cur, f), getattr(tgt, f)
        if f == "days":
            if frozenset(a) != frozenset(b):
                out.append(FieldChange(f, sorted(a), sorted(b)))
        elif f == "fleet_ids":
            if tuple(sorted(a)) != tuple(sorted(b)):
                out.append(FieldChange(f, list(sorted(a)), list(sorted(b))))
        elif (a or "") != (b or ""):
            out.append(FieldChange(f, a, b))
    return out


def _callsign_ok(cs: str, has_number: bool = False) -> bool:
    """Regular flight callsign. Zero-padded / short numbers (CCA051 = CA51) are regular when FR24 publishes a flight
    number for them; letter suffixes (CCA123R) and 0 are positioning/test callsigns."""
    digits = re.sub(r"^[A-Z]+", "", cs)
    if not re.fullmatch(r"\d{1,4}", digits) or int(digits) == 0:
        return False
    if digits.startswith("0") or len(digits) <= 2:
        return has_number
    return True


def reconcile(cfg: "Config", plan: PlanData, groups: Mapping[RouteKey, PlanGroup],
              rotation_gaps: Mapping[RouteKey, RotationGap], vamsys: "VamsysSnapshot",
              evidence: Mapping[RouteKey, Evidence], index: "ObsIndex", *, now: int | None = None,
              airport_names: Mapping[str, str] | None = None, aliases: Aliases | None = None) -> BuildResult:
    """Pure reconciliation. With a resolved alias snapshot, groups, gaps and observations already use its codes.
    Existing callers may supply gaps in plan codes without a snapshot."""
    now_dt = ut.ts_to_dt(now) if now is not None else _dt.datetime.now(ut.UTC)
    def one(snapshot):
        return _reconcile_once(cfg,plan,groups,rotation_gaps,snapshot,evidence,index,now_dt,airport_names,aliases)

    result, guards = one(vamsys)
    # An unchanged snapshot with identical inputs and clock necessarily yields the same decisions.
    if not guards.rules["I4"]["n"] and any(_effective(d) for d in result.decisions):
        replay, _ = one(_applied_snapshot(vamsys,result.decisions))
        for d in replay.decisions:
            if _effective(d):
                fields = "；".join(f"{'星期' if c.field=='days' else c.field} {c.old} → {c.new}" for c in d.changes)
                guards.hit("I4",d.target.key,f"套用本批后重算仍有 {d.category}（{d.vroute_id or d.target.dep or d.target.orig}）"
                           + (f"：{fields}" if fields else ""))
    return result


def _reconcile_once(cfg, plan, groups, rotation_gaps, vamsys, evidence, index, now_dt, airport_names, aliases):
    """One pass on an immutable input snapshot (also used for the I4 in-memory replay)."""
    eff = cfg.effective_time(now_dt)
    R = _R(cfg, vamsys, evidence, index, eff)
    th = cfg.thresholds
    comm = vamsys.commercial_routes
    if aliases is None:
        aliases = resolve_aliases(cfg.manual_airport_alias, vamsys.airports, None, ())
        gaps_v = {(g.op, g.out_callsign, cfg.vamsys_airport(g.orig), cfg.vamsys_airport(g.dest)): g
                  for g in rotation_gaps.values()}
    else:
        gaps_v = rotation_gaps

    from .slot_decisions import classify
    classify(R, groups, gaps_v)

    # ------------------------------------------------------------------ D. airports
    names = dict(airport_names or {})
    names.update(cfg.airport_names)
    missing: dict[str, list[Decision]] = defaultdict(list)
    for d in R.decisions:
        if d.category in REPORT_CATS or d.category in RETIRE_CATS or d.category == C.HOLD:
            continue
        for ap in (d.target.orig, d.target.dest):
            if ap and not vamsys.has_airport(ap):
                missing[ap].append(d)
    for ap in sorted(missing):
        for d in missing[ap]:
            if ap not in d.depends_on_airports:
                d.depends_on_airports.append(ap)
        a = Decision(category=C.AIRPORT_ADD, target=RouteTarget(op="", callsign="", number="", orig=ap, dest="",
                                                                type=""),
                     details={"name": names.get(ap, ""), "routes": len(missing[ap])})
        a.add_reason(RC.AIRPORT_MISSING, review=not a.details["name"], airports=[ap])
        R.decisions.append(a)
    for ap_list in {id(d): d for ds in missing.values() for d in ds}.values():
        ap_list.add_reason(RC.DEPENDS_ON_AIRPORT_ADD, airports=list(ap_list.depends_on_airports))

    # ------------------------------------------------------------------ meta
    decisions = R.decisions
    from .guards import check_airports
    check_airports(decisions,vamsys,aliases,eff,R.guards)
    for key,error in _closure_issues(decisions,vamsys):
        R.guards.hit("I4",key,error)
    counts = Counter(str(d.category) for d in decisions)
    alias_routes = {k: set(v) for k, v in index.alias_routes.items()}
    for key, group in groups.items():
        for leg in group.legs:
            for raw, code in ((leg.orig, key[2]), (leg.dest, key[3])):
                if raw != code:
                    alias_routes.setdefault(raw, set()).add(key)
    for c in aliases.conflicts:
        R.warnings.append(f"机场 {c['code']} 的 IATA {c['iata']} 对应多个 ICAO："
                          + "、".join(c["candidates"]) + "，未自动映射")
    meta = RunMeta(
        season=cfg.season_name, season_label=cfg.season_label,
        generated_at=now_dt.astimezone(ut.UTC).strftime("%Y-%m-%d %H:%M:%S"), effective_time=eff,
        season_start=cfg.start_date.isoformat(), season_end=cfg.end_date.isoformat(),
        plan_rows=len(plan.rows), plan_legs=len(plan.legs), plan_numbers=len(plan.numbers),
        vamsys_revision=vamsys.revision, vamsys_storage_revision=vamsys.storage_revision,
        vamsys_routes=len(vamsys.routes), vamsys_commercial_routes=len(comm),
        fr24_rows=len(index.obs), fr24_latest_ts=index.latest_ts,
        slot_cutoff_ts=index.slot_facts.cutoff, plan_tz_offset_min=cfg.plan_tz_offset_min,
        thresholds={**{k: (list(map(list, v)) if k == "bank_merge" else (list(v) if isinstance(v, tuple) else v))
                       for k, v in th.as_dict().items()}, "weekday_drop_min_coverage": _drop_coverage(th)},
        threshold_hits=dict(sorted(R.hits.items())), counts=dict(sorted(counts.items())),
        guard=R.guards.rules, warnings=R.warnings,
        airport_aliases=aliases.rows, alias_conflicts=aliases.conflicts,
        alias_route_counts={k: len(v) for k, v in alias_routes.items()},
    )
    res = BuildResult(decisions=decisions, meta=meta, threshold_hits=R.hits, warnings=R.warnings)
    res.target_states = target_states_from(R.ev_cache, decisions, cfg)
    return res, R.guards


# =====================================================================================================================
# closure / apply / targets
# =====================================================================================================================
def check_closure(decisions: Iterable[Decision], vamsys: "VamsysSnapshot") -> list[str]:
    """Plan 5.8 E / 8.1: each commercial VAMSYS route id in exactly one VROUTE_CATEGORIES decision; returns
    error strings (empty = closed)."""
    return [error for _,error in _closure_issues(decisions,vamsys)]


def _closure_issues(decisions, vamsys):
    comm = {r.id:r.key for r in vamsys.commercial_routes}
    seen = Counter()
    referenced = {}
    for d in decisions:
        if d.category in VROUTE_CATEGORIES:
            if not d.vroute_id:
                yield d.target.key,f"{d.category} 决策缺少 vroute_id: {d.target.key}"
                continue
            seen[d.vroute_id] += 1
            referenced[d.vroute_id] = d.target.key
            if d.vroute_id not in comm:
                yield d.target.key,f"{d.category} 引用的 {d.vroute_id} 不是 VAMSYS 商业航线"
        elif d.vroute_id:
            yield d.target.key,f"{d.category} 决策不应带 vroute_id ({d.vroute_id})"
    for rid, n in sorted(seen.items()):
        if n > 1:
            yield referenced[rid],f"VAMSYS 航线 {rid} 出现在 {n} 条决策中"
    for rid in sorted(comm.keys() - seen.keys()):
        yield comm[rid],f"VAMSYS 航线 {rid} 没有去向"


def _vroute_from_target(base: VRoute | None, t: RouteTarget, rid: str) -> VRoute:
    dep_min, arr_min = ut.parse_hhmm(t.dep), ut.parse_hhmm(t.arr)
    ci = "" if t.cost_index is None else str(t.cost_index)
    if base is None:
        return VRoute(id=rid, op=t.op, callsign=t.callsign, number=t.number, orig=t.orig, dest=t.dest, type=t.type,
                      dep=t.dep, arr=t.arr, dep_min=dep_min, arr_min=arr_min, days=frozenset(t.days),
                      fleet_ids=frozenset(t.fleet_ids), start_date=t.start_date, end_date=t.end_date,
                      cost_index=ci, hidden=t.hidden, tags="", is_special=False)
    return dataclasses.replace(base, op=t.op, callsign=t.callsign, number=t.number, orig=t.orig, dest=t.dest,
                               type=t.type, dep=t.dep, arr=t.arr, dep_min=dep_min, arr_min=arr_min,
                               days=frozenset(t.days), fleet_ids=frozenset(t.fleet_ids), end_date=t.end_date,
                               cost_index=ci if t.cost_index is not None else base.cost_index, hidden=t.hidden)


def apply_decisions(routes: Sequence[VRoute], decisions: Iterable[Decision]) -> list[VRoute]:
    """In-memory application of decisions to VAMSYS routes (for the idempotency test, plan 8.2)."""
    by_id = {r.id: r for r in routes}
    order = [r.id for r in routes]
    new: list[VRoute] = []
    for i, d in enumerate(decisions):
        if d.category in CREATE_CATS:
            new.append(_vroute_from_target(None, d.target, f"new:{i}"))
        elif d.category in (C.UPDATE,) and d.vroute_id in by_id:
            by_id[d.vroute_id] = _vroute_from_target(by_id[d.vroute_id], d.target, d.vroute_id)
        elif d.category in RETIRE_CATS and d.vroute_id in by_id and d.changes:
            by_id[d.vroute_id] = dataclasses.replace(by_id[d.vroute_id], end_date=d.target.end_date)
    return [by_id[i] for i in order] + new


def effective_changes(decisions: Iterable[Decision]) -> Counter:
    """Count decisions that would change VAMSYS (CREATE_*, UPDATE with changes, RETIRE* with changes)."""
    return Counter(str(d.category) for d in decisions if d.category!=C.AIRPORT_ADD and _effective(d))


def _effective(d):
    return d.category in CREATE_CATS or d.category==C.AIRPORT_ADD or (
        (d.category==C.UPDATE or d.category in RETIRE_CATS) and bool(d.changes))


_UNCERTAIN_CATS = RETIRE_CATS | CREATE_CATS | {C.WATCH_PLAN, C.CHARTER, C.HOLD}


def target_states_from(evidence: Mapping[RouteKey, Evidence], decisions: Iterable[Decision],
                       cfg: "Config") -> list[TargetState]:
    """Assign stale slot targets to P0 for the next fetch.
    P1 (uncertain): any key of the number not ACTIVE, recent actuals < carrier_change_min_acts, or a decision in
    retire/deferred/create/watch/charter/hold, or needs_review. Otherwise P2."""
    th = cfg.thresholds
    state: dict[str, str] = {}
    why: dict[str, list[str]] = defaultdict(list)
    nums: set[str] = set()
    stale = set()
    published = defaultdict(set)
    for d in decisions:
        if d.category in (C.AIRPORT_ADD, C.POSITIONING) or not d.target.callsign:
            continue
        identity = d.current or d.target
        num = (identity.number or cfg.callsign_to_number(identity.callsign)).strip().upper()
        if not num.startswith(cfg.number_prefix):
            continue
        nums.add(num)
        published[identity.key].add(num)
        if any(r.code == RC.DATA_STALE for r in d.reasons) or (
                d.category == C.WATCH_PLAN and d.slot_evidence and d.slot_evidence["status"]=="unknown"
                and not d.slot_evidence["fresh"]):
            stale.add(num)
            why[num].append(str(RC.DATA_STALE))
        if d.category in _UNCERTAIN_CATS:
            why[num].append(str(d.category))
        elif d.needs_review:
            why[num].append("review")
        if d.evidence.state:
            state.setdefault(num, d.evidence.state)
    for key, ev in evidence.items():
        for num in published.get(key, {cfg.callsign_to_number(key[1])}) & nums:
            if ev.state != S.ACTIVE:
                why[num].append(str(ev.state))
            elif ev.recent_acts < th.carrier_change_min_acts:
                why[num].append("recent_acts<min")
            if ev.state == S.ACTIVE:
                state[num] = str(ev.state)
    out = []
    for num in sorted(nums):
        r = sorted(set(why.get(num, ())))
        priority = Priority.P0 if num in stale else Priority.P1 if r else Priority.P2
        out.append(TargetState(query=num, kind=TargetKind.FLIGHT, priority=priority,
                               last_state=state.get(num, ""), reason=",".join(r)))
    return out


# =====================================================================================================================
# data sources
# =====================================================================================================================
def _load_fr24_rows(cfg: "Config", log: LogFn) -> tuple[list[Mapping], dict[str, Any], str]:
    """Rows from FR24Store (fr24_cache.db, the only FR24 source); no rows when it is missing/empty. Never creates
    the DB."""
    if cfg.cache_db.is_file():
        try:
            from .fr24_store import FR24Store
            with FR24Store.open(cfg, readonly=True) as st:
                st.conn.execute("BEGIN")  # flight rows and the logs/snapshots proving their coverage must agree
                n = st.count_rows()
                try:
                    catalog = st.airport_catalog()
                except sqlite3.Error as e:
                    catalog = None
                    log(f"FR24 机场对照读取失败，仅使用手写和内置别名：{e}")
                if n:
                    rows = st.build_rows()
                    extras: dict[str, Any] = {"search_index": st.search_index() or {}, "fetched_numbers": set(),
                                              "last_fetch": "", "catalog": catalog}
                    try:
                        extras["slot_history"] = st.read_slot_history(
                            rows, season=(cfg.season_start_ts, cfg.season_end_ts))
                    except (sqlite3.Error, ValueError, TypeError) as e:
                        log(f"FR24 时段覆盖记录不可用，保留航班记录，不使用该库作负证：{e}")
                    try:
                        extras["fetched_numbers"] = {t.query for t in st.iter_targets(TargetKind.FLIGHT) if t.last_ok_at}
                        stt = st.stats(cfg)
                        if stt.last_fetch_at:
                            extras["last_fetch"] = ut.ts_utc_str(stt.last_fetch_at)
                    except Exception as e:  # noqa: BLE001 - optional extras
                        log(f"FR24 缓存附加信息读取失败（忽略）：{e}")
                    log(f"FR24 数据源：{cfg.cache_db}（{n} 行）")
                    return rows, extras, "store"
                log(f"!! FR24 缓存 {cfg.cache_db} 为空（先运行 fetch，或在数据页导入 fr24_cache.db）")
                return [], {"catalog": catalog}, "none"
        except Exception as e:  # noqa: BLE001
            log(f"!! FR24 缓存 {cfg.cache_db} 打开失败：{e}")
    else:
        log(f"!! FR24 缓存 {cfg.cache_db} 不存在（先运行 fetch，或在数据页导入 fr24_cache.db）")
    return [], {}, "none"


@dataclass(slots=True)
class BuildInputs:
    """Everything reconcile needs (also used by tests / the idempotency check)."""
    plan: PlanData
    groups: dict
    gaps: dict
    vamsys: Any
    index: Any
    evidence: dict
    airport_names: dict
    source: str
    last_fetch: str = ""
    aliases: Aliases | None = None


def load_inputs(cfg: "Config", log: LogFn = print) -> BuildInputs:
    from . import caac
    from .evidence import build_all_evidence
    from .fr24_obs import build_observations
    from .vamsys import load_vamsys

    plan = caac.load_plan(cfg)
    vam = load_vamsys(cfg)
    log(f"VAMSYS：rev {vam.revision}，航线 {len(vam.routes)}（商业 {len(vam.commercial_routes)}）")
    rows, extras, source = _load_fr24_rows(cfg, log)
    catalog = extras.get("catalog")
    used = {c for leg in plan.legs for c in (leg.orig, leg.dest)}
    if catalog:
        used.update(catalog.used)
    aliases = resolve_aliases(cfg.manual_airport_alias, vam.airports, catalog.info if catalog else None, used)
    mapping = aliases.mapping
    cfg = dataclasses.replace(cfg, airport_alias=mapping)
    groups = caac.group_legs(plan.legs, mapping)
    gaps = caac.detect_rotation_gaps(plan.legs, cfg.number_prefix, mapping)
    log(f"计划：{len(plan.rows)} 行 / {len(plan.legs)} 航段 / {len(groups)} 组 / 去回程缺失段 {len(gaps)}")
    cao = {l.number for l in plan.legs if cfg.is_cargo_op(l.op)}
    cao |= {cfg.callsign_to_number(v.callsign) for v in vam.routes if cfg.is_cargo_op(v.op)}
    index = build_observations(cfg, rows, cao_numbers=cao, iata_to_icao=catalog.iata_to_icao if catalog else None,
                               search_index=extras.get("search_index"),
                               slot_history=extras.pop("slot_history", None),
                               fetched_numbers=extras.get("fetched_numbers") or ())
    del rows                    # the raw rows (the largest object of a build) are not needed past this point
    n_season = sum(1 for o in index.obs if o.window == "season")
    log(f"FR24 观测：{len(index.obs)} 条（本季 {n_season}，最新实飞 {ut.ts_utc_str(index.latest_ts)}），剔除 {index.dropped}")
    keys = set(groups) | {v.key for v in vam.commercial_routes}
    evidence = build_all_evidence(sorted(keys), index, cfg)
    return BuildInputs(plan=plan, groups=groups, gaps=gaps, vamsys=vam, index=index, evidence=evidence,
                       airport_names={k: name for k, (_, name) in catalog.info.items() if name} if catalog else {},
                       source=source,
                       last_fetch=str(extras.get("last_fetch") or ""), aliases=aliases)


def run_reconcile(cfg: "Config", inp: BuildInputs, *, vamsys=None, now: int | None = None) -> BuildResult:
    res = reconcile(cfg, inp.plan, inp.groups, inp.gaps, vamsys or inp.vamsys, inp.evidence, inp.index, now=now,
                    airport_names=inp.airport_names, aliases=inp.aliases)
    res.meta.fr24_last_fetch = inp.last_fetch
    if inp.source != "store":
        res.meta.warnings.append(f"FR24 数据源为 {inp.source}（fr24_cache.db 不可用）")
    return res


def idempotency_check(cfg: "Config", inp: BuildInputs, result: BuildResult, *, now: int | None = None
                      ) -> tuple[Counter, BuildResult]:
    """Plan 8.2: apply ``result`` to the VAMSYS snapshot in memory and rebuild; returns (remaining effective
    changes by category, second result). Empty Counter = idempotent."""
    res2 = run_reconcile(cfg, inp, vamsys=_applied_snapshot(inp.vamsys,result.decisions), now=now)
    return effective_changes(res2.decisions), res2


def _applied_snapshot(vam, decisions):
    from .vamsys import VAirport
    routes = apply_decisions(vam.routes, decisions)
    airports = dict(vam.airports)
    for d in decisions:
        if d.category == C.AIRPORT_ADD:
            airports[d.target.orig] = VAirport(code=d.target.orig, icao=d.target.orig, iata="",
                                               name=d.details.get("name", ""))
    return dataclasses.replace(vam, routes=routes, airports=airports)


def build(cfg: "Config", *, run_dir: Path | None = None, log: LogFn = print, write_targets: bool = True) -> Path:
    """CLI entry for ``vcca_plan.py build``: run the full flow, write <run_dir>/decisions.json.gz, return run_dir.

    Fetch tiers always go to <run_dir>/target_states.json; with ``write_targets`` (default) and the store as data
    source they are also upserted into fr24_cache.db (flight targets only: priority/last_state/reason; the store
    keeps last_ok_at via coalesce, and existing last_ok_at is passed through as well). Reg targets are never touched."""
    from .config import DECISIONS_GZ
    from .models import dump_decisions

    inp = load_inputs(cfg, log)
    res = run_reconcile(cfg, inp)
    errs = check_closure(res.decisions, inp.vamsys)
    if errs:
        # Keep the existing fail-closed build contract, but leave a readable guard report.
        from . import export_html as H, report_summary as RS
        from tempfile import mkdtemp
        rd = Path(run_dir) if run_dir else cfg.new_run_dir()
        rd.mkdir(parents=True,exist_ok=True)
        if any(rd.iterdir()):
            rd = Path(mkdtemp(prefix="I4-",dir=rd))  # never overwrite an earlier successful run
        payload = H.build_payload(res.meta,res.decisions,cfg,vamsys=inp.vamsys)
        payload["summary"]["warnings"].append("去向核账失败，本次未生成导入 CSV")
        files = H.write_report_files(rd,payload)
        RS.write_summary(rd,res.meta,res.decisions,files=files,vamsys=inp.vamsys,
                         warnings=["去向核账失败，本次未生成导入 CSV"])
        raise RuntimeError(f"去向核账不平（{len(errs)} 处），未写出 decisions.json；诊断报告：{rd}")
    log(f"去向核账通过：{len(inp.vamsys.commercial_routes)} 条商业航线各有一个去向")
    source = inp.source
    del inp  # the archive only needs final decisions, not the FR24/plan indexes
    run_dir = Path(run_dir) if run_dir else cfg.new_run_dir(create=True)
    path = dump_decisions(run_dir / DECISIONS_GZ, res.meta, res.decisions)
    log("决策：" + ", ".join(f"{k}={v}" for k, v in res.meta.counts.items()))
    log(f"需人工复核：{sum(1 for d in res.decisions if d.needs_review)}；阈值命中：{res.meta.threshold_hits}")
    (run_dir / "target_states.json").write_text(
        json.dumps([{"query": t.query, "kind": str(t.kind), "priority": str(t.priority),
                     "last_state": t.last_state, "reason": t.reason} for t in res.target_states],
                   ensure_ascii=False, indent=1), encoding="utf-8")
    tiers = Counter(t.priority for t in res.target_states)
    tier_counts = f"P0={tiers[Priority.P0]}，P1={tiers[Priority.P1]}，P2={tiers[Priority.P2]}"
    if write_targets and source == "store":
        try:
            from .fr24_store import FR24Store
            with FR24Store.open(cfg, init_schema=False) as st:
                merged = []
                for t in res.target_states:
                    old = st.get_target(t.query, t.kind)
                    merged.append(dataclasses.replace(t, last_ok_at=old.last_ok_at if old else None))
                n = st.upsert_targets(merged)
            log(f"已回写抓取分级 {n} 条（{tier_counts}，保留 last_ok_at）")
        except Exception as e:  # noqa: BLE001
            log(f"回写抓取分级失败（忽略）：{e}")
    else:
        log(f"抓取分级 {len(res.target_states)} 条（{tier_counts}）写入 target_states.json（未回写 SQLite）")
    log(f"decisions.json -> {path}")
    return run_dir
