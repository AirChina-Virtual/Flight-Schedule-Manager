"""Apply tables A/B and the weekday rules to one route's exclusive flight assignments."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from itertools import takewhile

from . import util_time as ut
from .models import Confidence, Decision, DecisionCategory as C, ReasonCode as RC, RouteTarget
from .reconcile import RETIRE_CATS, _changes, _day_shift
from .slot_evidence import Slot, bank_pair, observed_bank
from .slot_history import DAY
from .slot_matching import within


def scope(days):
    return "周" + "、".join("一二三四五六日"[w] for w in sorted(days))


def window(t, bounds):
    return replace(bounds, dep=ut.parse_hhmm(t.dep), arr=ut.parse_hhmm(t.arr), days=t.days)


@dataclass(eq=False)
class Row:
    d: Decision
    slot: Slot
    proposal: RouteTarget
    planned: bool = False
    claims: list = field(default_factory=list)  # (original service day, Movement)
    create_as: C | None = None
    exception: tuple | None = None  # independent gap / whole-line / report-only decision
    minimum: int = 0                # zero if this FR24-only line fails its line-level gate
    deferred_days: set = field(default_factory=set)
    absent_days: set = field(default_factory=set)

    def samples(self, t, cfg, *, retained_clock=False):
        """Evidence at the proposed clock pair, keyed by its *scheduled* UTC weekday."""
        w = window(t, self.slot.positive_window or self.slot.window)
        out = defaultdict(dict)
        if w.dep is None or w.arr is None:
            return out
        cur = self.d.current
        library = retained_clock or bool(cur and cur.key==t.key and (t.dep,t.arr)==(cur.dep,cur.arr))
        for service, f in self.claims:
            day = (f.clock_dep - w.dep*60 + DAY//2)//DAY
            dep = day*DAY + w.dep*60
            if w.active(dep) and within(dep,dep+((w.arr-w.dep)%1440)*60,f,cfg.thresholds.plan_attach,library=library):
                out[(day+3)%7][f.fid] = (day, f)
        return out


def supported(row, t, cfg, cutoff, *, min_weeks=1):
    if cutoff is None:
        return {}
    th = cfg.thresholds
    return {wd: hits for wd, hits in row.samples(t,cfg).items()
            if len({(day+3)//7 for day,f in hits.values()}) >= min_weeks and any(
                f.dep >= cutoff-th.recent_window_days*DAY and f.seen and f.seen >= cutoff-th.fresh_max_days*DAY
                for _,f in hits.values())}


def create_weekdays(row, t, cfg, cutoff):
    return supported(row,t,cfg,cutoff,min_weeks=1 if row.planned else 2)


def future_plan_days(row, t, days, cfg, effective):
    """Weekdays with an actual plan occurrence left at the import clock and effective date."""
    from .slot_inputs import _utc_bound, library_window
    eff = _utc_bound(effective,cfg.season_start_ts)
    offset = cfg.plan_tz_offset_min*60
    future = set()
    for p in row.slot.plans:
        proposed = ut.shift_days(p.days,_day_shift(ut.fmt_hm(p.dep),t.dep))
        extrapolated = t.days-ut.shift_days(row.d.details["plan_days"],_day_shift(row.d.details["plan_dep"],t.dep))
        w = replace(library_window(cfg,t,(p,)),days=days & (proposed|extrapolated))
        future.update((time//DAY+3)%7 for _,(time,_) in w.occurrences(w.end,offset) if time>=eff)
    return future


def _original_flights(row, days, cfg):
    """Owned flights on the original UTC weekdays, latest timetable clock first."""
    shift = (ut.parse_hhmm(row.d.current.dep) + cfg.plan_tz_offset_min)//1440
    return sorted((f for service,f in row.claims if (service-shift+3)%7 in days),
                  key=lambda f:f.clock_dep, reverse=True)


def retime_clock(row, t, keep, cfg, cutoff):
    """Resolve a proposed retime from owned offsets on the retained original weekdays."""
    if cutoff is None:
        return None
    evidence, cur, th = row.d.slot_evidence, row.d.current, cfg.thresholds
    ids = {x["flight"] for x in evidence["exceptions"] if x.get("bank")}
    if evidence["status"] == "flown":
        # The original slot still flies. Only its uninterrupted trailing M flights
        # can establish a switch; a nearby plan gives a candidate, not either clock.
        tail = list(takewhile(lambda f:f.fid in ids, _original_flights(row,keep,cfg)))
        pair = observed_bank([bank_pair(f,th) for f in tail],th)
        if pair is None or not th.within(th.plan_attach,ut.circ_diff(pair[0],ut.parse_hhmm(t.dep)),
                                       ut.circ_diff(pair[1],ut.parse_hhmm(t.arr))):
            return None
        t = replace(t,dep=ut.fmt_hm(pair[0]),arr=ut.fmt_hm(pair[1]))
        ids = {f.fid for f in tail}
    days = ut.shift_days(keep,_day_shift(cur.dep,t.dep))
    hits = [(wd,f) for wd,by_id in row.samples(t,cfg).items() if wd in days
            for fid,(_,f) in by_id.items() if fid in ids]
    if evidence["status"]=="flown" and not days<={wd for wd,_ in hits}:
        return None
    if len(hits)>=th.time_override_min_acts and any(
            f.dep>=cutoff-th.recent_window_days*DAY and f.seen and f.seen>=cutoff-th.fresh_max_days*DAY for _,f in hits):
        return t.dep,t.arr
    return None


def published_near(f, dst, th):
    """Compare published times, not the wider tolerance used to assign a flight to a slot."""
    return (f.sched_dep is not None and f.sched_arr is not None
            and abs(ut.circ_diff(f.sched_dep//60%1440,ut.parse_hhmm(dst.dep)))<=th.time_tolerance_min
            and abs(ut.circ_diff(f.sched_arr//60%1440,ut.parse_hhmm(dst.arr)))<=th.time_tolerance_min)


def published_change(row, t, required, cfg, cutoff):
    """Two nearby timetables can both be F. Require an observed old timetable followed by the new one."""
    cur, th = row.d.current, cfg.thresholds
    if cutoff is None:
        return 0
    original = _original_flights(row,cur.days,cfg)
    suffix, weekdays = [], set()
    for f in original:
        if not published_near(f,t,th) or published_near(f,cur,th):
            break
        suffix.append(f)
        weekdays.add(((f.sched_dep-ut.parse_hhmm(t.dep)*60+DAY//2)//DAY+3)%7)
    if (len(suffix)>=th.time_override_min_acts and required<=weekdays and any(published_near(f,cur,th) for f in original)
            and any(f.dep>=cutoff-th.recent_window_days*DAY and f.seen and f.seen>=cutoff-th.fresh_max_days*DAY
                    for f in suffix)):
        return len(suffix)
    return 0


def held(row):
    d = row.d
    d.category, d.target, d.changes = C.HOLD, d.current, []


def retire(row, cat, effective):
    d = row.d
    d.category = cat
    d.target = replace(d.current, end_date=d.current.end_date or effective)
    if d.current.end_date:
        d.add_reason(RC.ALREADY_RETIRING,end_date=d.current.end_date)


def suppress(row, fields, *, actual=None, candidate=None):
    d = row.d
    diffs = [c for c in _changes(actual or d.current, candidate or row.proposal) if c.field in fields]
    if not diffs:
        return False
    saved = d.details.setdefault("suppressed_changes", [])
    if not saved:
        d.add_reason(RC.SLOT_EVIDENCE_INSUFFICIENT, review=True)
    saved.extend(c.to_dict() for c in diffs)
    return True


def sequence(e, wd):
    return e["daily"].get(str(wd), "F"*e["weeks"])


def current_rate(e, wd):
    seq = sequence(e,wd)
    covered = sum(seq.count(c) for c in "FMDA") + e["days"][str(wd)].get("covered_unknown",0)
    return (seq.count("F")+seq.count("M")) / covered if covered else 0


def covered_by(e, wd=None):
    return {ref["vroute_id"] for x in e["exceptions"] if wd is None or x["weekday"]==wd
            for ref in x.get("covered_by",())}


def initial(row, cfg, cutoff, effective):
    d, e, t, cur = row.d, row.d.slot_evidence, row.proposal, row.d.current
    status, proof = e["status"], e["proof"]
    day = {int(w): v for w,v in e["days"].items()}
    states = {v["s"] for v in day.values()}
    n_f = sum(sequence(e,w).count("F") for w in day)
    d.confidence = (Confidence.LOW if status == "unknown" else Confidence.HIGH
                    if states == {"F"} and n_f >= 5 else Confidence.MEDIUM)
    fleet_days = {w for w,v in day.items() if v["s"] in ("A","D","S") and v["proof"] in ("fleet","mixed")}
    if cur and fleet_days:
        d.add_reason(RC.FLEET_PROOF_REVIEW,review=True,scope=scope(fleet_days),
                     proof=proof or "/".join(sorted({day[w]["proof"] for w in fleet_days})))
    if row.exception:
        cat, code, params = row.exception
        if cat in RETIRE_CATS:
            retire(row,cat,effective)
        elif cat == C.HOLD:
            held(row)
        else:
            d.category = cat
            d.target = replace(t,start_date="")
        d.add_reason(code,**params)
        if cat == C.HOLD and not e["fresh"]:
            d.add_reason(RC.DATA_STALE)
        return
    if cur is None:
        good = create_weekdays(row,t,cfg,cutoff)
        days = t.days & good.keys()
        expired = False
        if row.planned and days:
            days &= future_plan_days(row,t,days,cfg,effective)
            expired = not days
        if status == "flown" and row.minimum and days and sum(len(good[w]) for w in days) >= row.minimum:
            d.category = row.create_as
            d.target = replace(t,days=frozenset(days),start_date=effective)
            if row.planned:
                d.add_reason(RC.PLAN_FR24_CONFIRMED,acts=sum(len(good[w]) for w in days))
        else:
            d.category = C.WATCH_PLAN if row.planned else C.CHARTER
            d.target = replace(t,start_date="")
            if row.planned:
                d.target = replace(d.target,dep=d.details["plan_dep"],arr=d.details["plan_arr"],
                                   days=frozenset(d.details["plan_days"]))
            if status == "moved":
                d.add_reason(RC.SLOT_MOVED,bank=e["bank"],action="原计划时段待观察")
            elif status in ("absent","stopped"):
                d.add_reason(RC.SLOT_ABSENT if status=="absent" else RC.SLOT_STOPPED,scope=scope(day))
            else:
                why = "导入生效后，计划已没有对应星期的班次" if expired else "最终星期上的近期实飞或本季次数不足"
                d.add_reason(RC.SLOT_EVIDENCE_INSUFFICIENT,why=why)
        return

    if status == "unknown" or t.key != cur.key and status not in ("duplicate","absent","stopped"):
        held(row)
        from .export_csv import UPDATE_FIELDS
        if not suppress(row,UPDATE_FIELDS):
            d.add_reason(RC.SLOT_EVIDENCE_INSUFFICIENT,why="保留库行原值")
        if not e["fresh"]:
            d.add_reason(RC.DATA_STALE)
        if "M" in states:
            d.add_reason(RC.SLOT_MOVED,review=True,bank=move_labels(e),action="未确认整班改时，保留原星期")
        return
    if status in ("duplicate","absent","stopped"):
        if status == "duplicate":
            ids = sorted(covered_by(e))
            d.add_reason(RC.SLOT_DUPLICATE,review=True,ids="、".join(ids))
            cat = C.RETIRE_REDUNDANT if proof=="target" else C.RETIRE_DEFERRED
        else:
            cat = C.RETIRE_DEFERRED if row.planned or proof!="target" else C.RETIRE
            d.add_reason(RC.SLOT_STOPPED if status=="stopped" else RC.SLOT_ABSENT,
                         review=cat==C.RETIRE_DEFERRED or status=="stopped",scope=scope(day))
        retire(row,cat,effective)
        return

    drop = {w for w,v in day.items() if v["s"]=="S" and v["proof"]=="target"}
    absent = {w for w,v in day.items() if v["s"]=="A" and v["proof"]=="target"}
    pending = {w for w,v in day.items() if v["s"]=="M" or (v["s"]=="D" and v["proof"]=="target")}
    if not row.planned and any(r.code==RC.VAMSYS_MATCHES_BANK for r in d.reasons):
        # A single offset is still M on its day, but it isn't a proposed change to a
        # matching library timetable. Only a substantiated partial move needs a handoff.
        pending = {w for w in pending if day[w]["s"]!="M" or len({x["flight"] for x in e["exceptions"]
                   if x["weekday"]==w and x.get("bank")})>=cfg.thresholds.time_override_min_acts}
    row.absent_days = absent
    if drop:
        stopped = {w for w in drop if day[w]["s"]=="S"}
        if stopped:
            d.add_reason(RC.SLOT_STOPPED,review=True,scope=scope(stopped))
    if status == "moved":
        dep, arr = e["bank"].split("-")
        t = replace(t,dep=dep,arr=arr)
    keep = cur.days-drop
    published = 0
    if not row.planned and status=="flown" and (t.dep,t.arr)==(cur.dep,cur.arr):
        # A season-wide bank may still contain the old timetable after the operator
        # moved it. Replace the matched proposal only for a proven published transition.
        latest = max((f for _,f in row.claims if f.sched_dep is not None and f.sched_arr is not None),
                     key=lambda f:f.sched_dep,default=None)
        if latest:
            dep,arr = latest.sched_dep//60%1440, latest.sched_arr//60%1440
            dt,at = cfg.thresholds.vamsys_bank_match
            if abs(ut.circ_diff(dep,ut.parse_hhmm(cur.dep)))>dt or abs(ut.circ_diff(arr,ut.parse_hhmm(cur.arr)))>at:
                new = replace(t,dep=ut.fmt_hm(dep),arr=ut.fmt_hm(arr))
                published = published_change(row,new,ut.shift_days(keep,_day_shift(cur.dep,new.dep)),cfg,cutoff)
                if published:
                    t = new
    new_clock = (t.dep,t.arr)!=(cur.dep,cur.arr)
    shift = _day_shift(cur.dep,t.dep)
    required = ut.shift_days(keep,shift)
    if not published and new_clock and status=="flown":
        published = published_change(row,t,required,cfg,cutoff)
    offset_clock = retime_clock(row,t,keep,cfg,cutoff) if new_clock and not published else None
    if offset_clock and offset_clock!=(t.dep,t.arr):
        t = replace(t,dep=offset_clock[0],arr=offset_clock[1])
        required = ut.shift_days(keep,_day_shift(cur.dep,t.dep))
    good = supported(row,t,cfg,cutoff)
    # A shorter observed block at an unchanged scheduled departure is useful for
    # matching, but cannot by itself establish that the airline changed its arrival.
    unconfirmed = set()
    if t.dep==cur.dep and cur.arr and t.arr!=cur.arr:
        for wd in required & good.keys():
            hits = good[wd].values()
            if any(f.projected_arr is not None for _,f in hits) and not any(
                    published_near(f,t,cfg.thresholds) and not published_near(f,cur,cfg.thresholds)
                    for _,f in hits):
                unconfirmed.add(wd)
    if new_clock and (unconfirmed or not all(day[w]["s"] in ("M","F") for w in keep)
                      or not required <= good.keys()
                      or not (published or offset_clock)):
        if status=="moved":
            held(row)
            why = (scope(unconfirmed)+"起飞未改，新到达缺少排班佐证，保持原值" if unconfirmed
                   else "目标起降或星期无法确认，保持原值")
            d.add_reason(RC.SLOT_MOVED,review=True,bank=e["bank"],action=why)
            return
        suppress(row,{"dep","arr"})
        t = replace(t,dep=cur.dep,arr=cur.arr)
        required = keep
    elif status == "moved":
        d.add_reason(RC.SLOT_MOVED,bank=e["bank"],action="调整原 ID")
    elif published:
        d.reasons[:] = [r for r in d.reasons if r.code!=RC.VAMSYS_MATCHES_BANK]
        d.add_reason(RC.SCHEDULE_RETIMED,old=cur.dep,new=t.dep,acts=published)
    add = (supported(row,t,cfg,cutoff,min_weeks=cfg.thresholds.weekday_add_min_weeks).keys()
           & ut.shift_days(row.proposal.days,_day_shift(row.proposal.dep,t.dep))) - required
    if add:
        d.add_reason(RC.WEEKDAY_ADDED,old=sorted(required),new=sorted(required|add))
    row.deferred_days = pending if status != "moved" else set()
    d.target = replace(t,days=frozenset(required|add))
    d.category = C.UPDATE if _changes(cur,d.target) else (C.KEEP if row.planned else C.KEEP_UNPLANNED)
    if row.planned and status=="flown":
        d.add_reason(RC.PLAN_FR24_CONFIRMED,acts=n_f)
    if not row.planned and status=="flown":
        d.add_reason(RC.UNPLANNED_ACTIVE,state="本时段在飞")
    if row.planned and status=="flown":
        proposed = ut.shift_days(d.details["plan_days"], _day_shift(d.details["plan_dep"],t.dep))
        unresolved = ut.shift_days({w for w,v in day.items() if v["s"]=="U"}, _day_shift(cur.dep,t.dep))
        refused_drop = (d.target.days-proposed) & unresolved
        refused_add = proposed - ut.shift_days(cur.days,_day_shift(cur.dep,t.dep)) - d.target.days
        candidate = replace(d.target,days=(d.target.days-refused_drop)|refused_add)
        suppress(row,{"days"},actual=d.target,candidate=candidate)


def move_labels(e, wd=None):
    return "、".join(sorted({x["bank"] for x in e["exceptions"] if x.get("bank")
                             and (wd is None or x["weekday"]==wd)})) or "未确定"


def finish(row, cfg, cutoff):
    d, cur = row.d, row.d.current
    # 03 imports a whole row. Show a retained arrival's precision change explicitly
    # when a separately established weekday update already needs that row.
    rounded_arr = False
    if (cur and d.category in (C.KEEP,C.KEEP_UNPLANNED,C.UPDATE) and d.target.days!=cur.days
            and (d.target.dep,d.target.arr)==(cur.dep,cur.arr) and cur.arr):
        arr = ut.fmt_hm(ut.round_ts(ut.parse_hhmm(cur.arr)*60,5)//60)
        if arr!=cur.arr:
            rounded_arr = True
            d.target = replace(d.target,arr=arr)
    # A handoff or a moved bank can change the target after the original assignment.
    # Keep the original weekday grid; count the same owned flights at the actual import target.
    t = row.proposal if d.category in (C.HOLD,C.WATCH_PLAN) else d.target
    originals = row.slot.plans if row.planned and not cur else (row.slot.window,)
    clocks = (ut.parse_hhmm(t.dep),ut.parse_hhmm(t.arr))
    different = (any((w.dep,w.arr)!=clocks for w in originals)
                 or set().union(*(w.days for w in originals))!=t.days)
    if not different or d.category in RETIRE_CATS:
        d.slot_evidence.pop("target",None)
    elif t.key==row.proposal.key and (not cur or cur.key==t.key):
        fs = row.samples(t,cfg,retained_clock=rounded_arr)
        recent = cutoff-cfg.thresholds.recent_window_days*DAY if cutoff else float("inf")
        d.slot_evidence["target"] = {"dep":t.dep, "arr":t.arr, "days":{
            str(w): {"acts":len(fs[w]), "recent":sum(f.dep>=recent for _,f in fs[w].values())}
            for w in sorted(t.days)}}
    if not cur:
        return
    saved = d.details.get("suppressed_changes")
    if saved:
        labels = {"dep":"起飞", "arr":"到达", "days":"星期", "callsign":"呼号", "number":"班号",
                  "type":"航线类型", "fleet_ids":"机队", "orig":"起飞机场", "dest":"到达机场", "cost_index":"成本指数"}
        for change in saved:
            if change["field"]=="days" and d.category!=C.HOLD:
                old, new = set(change["old"]), set(change["new"])
                change.update(old=sorted(d.target.days), new=sorted((d.target.days-(old-new))|(new-old)))
        def describe(c):
            def value(v):
                return scope(v) if c["field"]=="days" else str(v) or "空"
            return f"{labels[c['field']]}：{value(c['old'])} → {value(c['new'])}"
        reason = next(r for r in d.reasons if r.code==RC.SLOT_EVIDENCE_INSUFFICIENT and "why" not in r.params)
        reason.params["why"] = "；".join(map(describe,saved))
    d.changes = _changes(cur,d.target)
    if d.category in (C.KEEP,C.KEEP_UNPLANNED,C.UPDATE):
        d.category = C.UPDATE if d.changes else (C.KEEP if row.planned else C.KEEP_UNPLANNED)
        for c in d.changes:
            if c.field=="end_date" and not c.new:
                d.add_reason(RC.END_DATE_CLEARED,review=True,end_date=c.old)
            elif c.field not in ("fleet_ids","end_date"):
                d.add_reason(RC.FIELD_CHANGED,field=c.field,old=c.old,new=c.new)
