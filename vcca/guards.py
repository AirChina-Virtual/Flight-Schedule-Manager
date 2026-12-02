"""R4 checks on import targets. Only I1 changes a decision; warnings describe the frozen run."""
from dataclasses import replace

from . import export_csv as csv, util_time as ut
from .models import DecisionCategory as C, ReasonCode as RC
from .reconcile import CREATE_CATS, RETIRE_CATS, _changes, _day_shift
from .slot_actions import (create_weekdays, current_rate, future_plan_days, published_change, published_near,
                           retime_clock, scope, sequence, supported)
from .slot_history import DAY
from .slot_inputs import _utc_bound


class Guards:
    def __init__(self):
        self.rules = {f"I{i}":{"n":0,"keys":[]} for i in range(1,7)}
        self.warnings = []

    def hit(self, rule, key, message):
        item = self.rules[rule]
        item["n"] += 1
        if len(item["keys"]) < 50 and list(key) not in item["keys"]:
            item["keys"].append(list(key))
        kind = "程序错误" if rule in ("I2","I3","I4","I5") else "兜底降级" if rule=="I1" else "重复班次"
        self.warnings.append(f"{rule} {kind} [{' '.join(key)}]：{message}")


def guard_creates(rows, cfg, cutoff, effective, guards, line_flights):
    """Check the final *subset* and clock destined for 04, not the pre-conflict bank totals."""
    downgraded = False
    for row in rows:
        d, t = row.d, row.d.target
        if d.category not in CREATE_CATS:
            continue
        good = create_weekdays(row,t,cfg,cutoff)
        eligible = t.days & good.keys()
        if row.planned and eligible:
            eligible &= future_plan_days(row,t,eligible,cfg,effective)
        n = sum(len(good[w]) for w in eligible)
        line_ok = row.planned or (len(line_flights)>=cfg.thresholds.fr24_add_min_acts and len({
            ut.week_index(f.clock_dep,cfg.season_start_ts) for f in line_flights})>=cfg.thresholds.fr24_add_min_weeks)
        if (d.category==row.create_as and not row.exception and row.minimum and d.slot_evidence["status"]=="flown"
                and line_ok and t.days and t.days==eligible and n>=cfg.thresholds.create_min_acts):
            continue
        original = str(d.category)
        guards.hit("I1",t.key,f"{original} {t.dep}–{t.arr} {scope(t.days)}；合格星期"
                   f"{scope(eligible) if eligible else '无'}，本时段 {n} 次"
                   + ("；整线实飞次数或周数不足" if not line_ok else "") + "，转待观察")
        d.category, d.target, d.changes = C.WATCH_PLAN, replace(t,start_date=""), []
        d.add_reason(RC.GUARD_DOWNGRADED,review=True,rule="I1",**{"from":original})
        downgraded = True
    return downgraded


def check_airports(decisions, vamsys, aliases, effective, guards):
    """I2: check report airport identities and the two airport cells the exporter actually writes."""
    added = {d.target.orig for d in decisions if d.category==C.AIRPORT_ADD}
    old = {raw for raw,code in aliases.mapping.items() if raw!=code}
    for d in decisions:
        codes = {d.target.orig,d.target.dest,*d.depends_on_airports}
        if d.group_key:
            codes.update(d.group_key[2:])
        if d.current:
            codes.update((d.current.orig,d.current.dest))
        for a,b,_ in d.evidence.other_ods:
            codes.update((a,b))
        for r in d.reasons:
            codes.update(r.params.get("airports",()))
            for od in r.params.get("other_ods",()):
                codes.update(od.split("-"))
        errors = []
        if codes & old:
            errors.append("航线输出含已映射的机场原码："+"、".join(sorted(codes & old)))
        stem = csv.stem_for(d)
        if stem and stem!=csv.AIRPORT_STEM and not csv.skip_reason(stem,d):
            out = csv.decision_to_row(stem,d,effective_time=effective)
            missing = {out[c] for c in ("Departure Airport (ICAO/IATA)","Arrival Airport (ICAO/IATA)")
                       if out[c] not in added and not vamsys.has_airport(out[c])}
            if missing:
                errors.append(f"{stem} 的机场不在库中，也没有 AIRPORT_ADD："+"、".join(sorted(missing)))
        if errors:
            guards.hit("I2",d.target.key,"；".join(errors))


def negative_proof(row, wd, cfg, cutoff):
    """Source of the cells used by this weekday, excluding old negatives when judging a stop."""
    e = row.d.slot_evidence
    state = e["days"][str(wd)]["s"]
    seq, proof = sequence(e,wd), e["daily_proof"].get(str(wd),"")
    if state not in ("A","D","S") or len(seq)!=len(proof):
        return None
    used = []
    if state=="S":
        if not cutoff or row.slot.window.dep is None:
            return None
        first = _utc_bound(e["week0"],0) + wd*DAY + row.slot.window.dep*60
        recent = cutoff-cfg.thresholds.recent_window_days*DAY
        used = [p for i,(s,p) in enumerate(zip(seq,proof)) if s in "AD" and first+i*7*DAY>=recent]
    else:
        used = [p for s,p in zip(seq,proof) if s==state]
        if state=="A" and len(used)<cfg.thresholds.absent_min_weeks:
            return None
    return {frozenset("t"):"target",frozenset("f"):"fleet",frozenset("tf"):"mixed"}.get(frozenset(used))


def retirement_error(row, handoffs, cfg, cutoff, effective):
    d, e = row.d, row.d.slot_evidence
    if (not d.current or d.target!=replace(d.current,end_date=d.current.end_date or effective)
            or d.changes!=_changes(d.current,d.target)):
        return "停用没有保留原 ID 对应的航线和截止时间"
    if not fleet_review_ok(d,e):
        return "已成立的机队负星期没有保留复核标记"
    if row.exception:
        # Lines.exceptional evaluated the raw movements / dated coverage before initial chose a category.
        cat, code, params = row.exception
        if row.planned or cat!=d.category or not any(r.code==code and r.params==params for r in d.reasons):
            return "停用与独立整线证据或缺段保护不符"
        return None
    status = e["status"]
    states = {x["s"] for x in e["days"].values()}
    if not ((status=="duplicate" and states=={"D"}) or (status=="absent" and states=={"A"})
            or (status=="stopped" and "S" in states and states <= {"S","A"})):
        return f"{status} 没有可停用的整段证据"
    observed = {w:negative_proof(row,int(w),cfg,cutoff) for w in e["days"]}
    proofs = set(observed.values())
    if None in proofs or any(x["proof"]!=observed[w] for w,x in e["days"].items()):
        return "负星期的证明来源与逐日记录不符"
    proof = next(iter(proofs)) if len(proofs)==1 else "mixed"
    if e["proof"]!=proof:
        return "整段证明来源与负星期不符"
    if status=="duplicate":
        expected = C.RETIRE_REDUNDANT if proof=="target" else C.RETIRE_DEFERRED
        code = RC.SLOT_DUPLICATE
        carriers = {rid for w in e["days"] for rid in handoffs.get((row,int(w)),())}
        if not all(handoffs.get((row,int(w))) for w in e["days"]) or not any(
                r.code==code and set(r.params.get("ids","").split("、"))==carriers for r in d.reasons):
            return "重复停用没有覆盖全部班次的确定承接 ID"
    else:
        expected = C.RETIRE_DEFERRED if row.planned or proof!="target" else C.RETIRE
        code = RC.SLOT_STOPPED if status=="stopped" else RC.SLOT_ABSENT
    if d.category!=expected or not any(r.code==code for r in d.reasons):
        return f"{status}/{proof} 应为 {expected} 并列明 {code}"
    required = {code} if expected==C.RETIRE_DEFERRED or status!="absent" else set()
    if proof!="target":
        required.add(RC.FLEET_PROOF_REVIEW)
    if required and not (d.needs_review and required <= set(d.review_flags)):
        return "停用缺少复核标记："+"、".join(sorted(required))


def fleet_review_ok(d, e):
    needs = any(v["s"] in ("A","D","S") and v["proof"] in ("fleet","mixed") for v in e["days"].values())
    return not needs or (d.needs_review and RC.FLEET_PROOF_REVIEW in d.review_flags)


def action_error(row, handoffs, admitted, cfg, cutoff):
    d, t, cur, e = row.d, row.d.target, row.d.current, row.d.slot_evidence
    if not cur:
        return "既有航线动作没有库内现值"
    day = {int(w):v for w,v in e["days"].items()}
    saved = d.details.get("suppressed_changes",[])
    if saved and not (d.needs_review and RC.SLOT_EVIDENCE_INSUFFICIENT in d.review_flags):
        return "缺证压下了字段修改，但没有标复核"
    if not fleet_review_ok(d,e):
        return "依赖机队负证的星期没有标复核"
    if d.category==C.HOLD:
        if t!=cur or d.changes:
            return "HOLD 必须保留全部原值，实际 changes 必须为空"
        if not row.exception and (e["status"]=="moved" or (e["status"]=="unknown" and any(
                v["s"]=="M" for v in day.values()))) and not (
                d.needs_review and set(d.review_flags) & {RC.SLOT_MOVED,RC.SLOT_CONFLICT}):
            return "改时未能安全落到原 ID，缺少复核标记"
        if e["status"]=="unknown" and not row.exception:
            diffs = [c.to_dict() for c in _changes(cur,row.proposal) if c.field in csv.UPDATE_FIELDS]
            if saved!=diffs:
                return "HOLD 未如实列出因缺证压下的候选字段差异"
        return None
    if row.exception and row.exception[0]==C.HOLD:
        return "缺段保护的库行未保持原值"
    if any(day[w]["s"]=="M" and not handoffs.get((row,w)) for w in row.deferred_days) and not (
            d.needs_review and RC.SLOT_MOVED in d.review_flags):
        return "局部改时没有可靠承接，缺少改时复核标记"
    if row.planned and e["status"]=="flown" and d.category in (C.KEEP,C.KEEP_UNPLANNED,C.UPDATE):
        # Compare at the clock at which evidence was judged. A later conflict can restore the
        # library clock or veto a supported addition; neither is a rejection for lack of evidence.
        at = _day_shift(cur.dep,admitted.dep)
        final_shift = _day_shift(admitted.dep,t.dep)
        proposed = ut.shift_days(d.details["plan_days"],_day_shift(d.details["plan_dep"],admitted.dep))
        unresolved = ut.shift_days({w for w,x in day.items() if x["s"]=="U"},at)
        no_add = ut.shift_days(proposed-ut.shift_days(cur.days,at)-admitted.days,final_shift) - t.days
        no_drop = ut.shift_days((admitted.days-proposed) & unresolved,final_shift) & t.days
        if (no_add or no_drop) and not any(c["field"]=="days" and set(c["old"])==t.days
                and no_add<=set(c["new"]) and not no_drop.intersection(c["new"]) for c in saved):
            return "没有列出因缺证压下的星期差异"
    if e["status"]=="flown" and (admitted.dep,admitted.arr)==(cur.dep,cur.arr):
        clocks = [c.to_dict() for c in _changes(cur,row.proposal) if c.field in ("dep","arr")]
        if any(c not in saved for c in clocks):
            return "没有列出因缺证压下的起降时刻差异"
    if d.category in (C.KEEP,C.KEEP_UNPLANNED):
        if e["status"]!="flown" or not any(v["s"]=="F" for v in day.values()) or t!=cur or d.changes:
            return "保持在飞需要本时段的 F，且没有实际改动"
        return None
    if e["status"] not in ("flown","moved") or not d.changes or d.changes!=_changes(cur,t) or not t.days:
        return "UPDATE 缺少在飞/改时依据、有效星期或对应的实际字段差异"
    # Business fields must come from the calibrated proposal; the timetable needs its own evidence.
    if replace(row.proposal,dep=t.dep,arr=t.arr,days=t.days,end_date=t.end_date)!=t or (
            t.end_date not in (cur.end_date,row.proposal.end_date)):
        return "更新字段与该库行有依据的候选值不符"
    if cur.end_date and not t.end_date and RC.END_DATE_CLEARED not in d.review_flags:
        return "清空 End Date 未复核"
    rounded = cur.arr and t.dep==cur.dep and t.days!=cur.days and t.arr==ut.fmt_hm(ut.round_ts(
        ut.parse_hhmm(cur.arr)*60,5)//60)
    if cur.arr and (t.dep,t.arr)==(cur.dep,cur.arr) and t.days!=cur.days and not rounded:
        return "03 改星期时沿用的到达时刻没有就近取整五分钟"
    shift = _day_shift(cur.dep,t.dep)
    kept = {w for w in cur.days if (w+shift)%7 in t.days}
    required = ut.shift_days(kept,shift)
    if (t.dep,t.arr)!=(cur.dep,cur.arr) and not rounded:
        hits = supported(row,t,cfg,cutoff)
        if (any(day.get(w,{}).get("s") not in ("F","M") for w in kept) or not required<=hits.keys()
                or not (retime_clock(row,t,kept,cfg,cutoff)==(t.dep,t.arr) or published_change(row,t,required,cfg,cutoff))):
            return "目标起降时刻没有覆盖保留星期的改时实飞"
        if e["status"]=="moved" and e["bank"]!=f"{t.dep}-{t.arr}":
            return "改时目标与已确认的时段不符"
        if t.dep==cur.dep and any(any(f.projected_arr is not None for _,f in hits[w].values()) and not any(
                published_near(f,t,cfg.thresholds) and not published_near(f,cur,cfg.thresholds)
                for _,f in hits[w].values()) for w in required):
            return "仅凭推算到达改动了既有库行的到达"
    # A retained arrival rounded solely for 03 is still the library clock for evidence.
    clock = replace(t,arr=cur.arr) if rounded else t
    added = t.days-ut.shift_days(cur.days,shift)
    if added and not added<=supported(row,clock,cfg,cutoff,min_weeks=cfg.thresholds.weekday_add_min_weeks).keys():
        return f"{scope(added)} 加星期缺少跨周、近期的独立实飞"
    for w in sorted(cur.days-kept):
        v = day.get(w,{})
        state = v.get("s")
        if state in ("A","S","D"):
            if v["proof"]!="target" or negative_proof(row,w,cfg,cutoff)!="target":
                return f"{scope({w})} 减星期没有纯 target 证明"
            flag = {"A":RC.WEEKDAY_DROPPED,"S":RC.SLOT_STOPPED,"D":RC.WEEKDAY_COVERED_ELSEWHERE}[state]
            if not d.needs_review or flag not in d.review_flags:
                return f"{scope({w})} 减星期没有标复核"
            if state=="A" and (not kept or any(current_rate(e,x)<cfg.thresholds.weekday_drop_min_coverage for x in kept)):
                return f"{scope({w})} 减星期后其余星期的覆盖执飞率不足"
        elif state!="M":
            return f"{scope({w})} 状态 {state} 不支持减星期"
        if state in ("M","D") and not handoffs.get((row,w)):
            return f"{scope({w})} 减星期没有确定承接全部班次的目标"


def check_actions(rows, handoffs, admitted, cfg, cutoff, effective, guards):
    for row in rows:
        d = row.d
        if d.category in RETIRE_CATS:
            rule, error = "I3", retirement_error(row,handoffs,cfg,cutoff,effective)
        elif d.category in (C.KEEP,C.KEEP_UNPLANNED,C.UPDATE,C.HOLD):
            rule, error = "I5", action_error(row,handoffs,admitted[row],cfg,cutoff)
        else:
            continue
        if error:
            guards.hit(rule,d.target.key,f"ID {d.vroute_id} {d.category}：{error}")
