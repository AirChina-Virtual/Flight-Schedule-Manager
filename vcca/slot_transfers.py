"""Resolve cross-row claims before emitting the independently importable 02/02b/03/04 files."""
from bisect import bisect_left, bisect_right
from dataclasses import replace
from itertools import combinations

from . import export_csv as csv, util_time as ut
from .guards import guard_creates
from .models import DecisionCategory as C, ReasonCode as RC
from .reconcile import CREATE_CATS, _day_shift
from .slot_actions import covered_by, create_weekdays, current_rate, held, move_labels, scope, sequence, supported, window
from .slot_history import DAY
from .slot_inputs import _utc_bound
from .slot_matching import RADIUS


KEPT = {C.KEEP,C.KEEP_UNPLANNED,C.UPDATE}


def departures(row,t,cfg,eff,*,bound_plan=False,departure_only=False):
    """Effective UTC departures. Start Date matters for import, not historical evidence."""
    w = window(t,row.slot.window)
    if departure_only and w.arr is None:
        w = replace(w,arr=w.dep)  # occupancy needs only a scheduled departure
    if departure_only:
        # For I6, an unknown boundary cannot invalidate the other, known boundary.
        lo = max(eff,_audit_bound(t.start_date,cfg.season_start_ts)[0])
        hi = _audit_bound(t.end_date,cfg.season_end_ts,end=True)[0]
    else:
        try:
            lo = max(eff,_utc_bound(t.start_date,cfg.season_start_ts))
            hi = _utc_bound(t.end_date,cfg.season_end_ts,end=True)
        except (ValueError,OverflowError):
            # With unknown dates the ID cannot guarantee a handoff, but it could still occupy this day.
            if bound_plan:
                return []
            lo,hi = eff,cfg.season_end_ts
    if bound_plan:
        w = replace(w,start=max(lo,w.start),end=min(hi,w.end))
    else:
        w = replace(w,start=lo,end=min(hi,cfg.season_end_ts),periods=())
    return [dep for _,(dep,_) in w.occurrences(w.end,0)]


def operated(row,t,cfg,eff,*,bound_plan=False):
    offset = cfg.plan_tz_offset_min*60
    return {(dep+offset)//DAY:(dep//DAY+3)%7 for dep in departures(row,t,cfg,eff,bound_plan=bound_plan)}


def close_pairs(left,right):
    """Indices of departures in the same matching window; both lists are sorted UTC times."""
    for i,t in enumerate(left):
        for j in range(bisect_left(right,t-RADIUS),bisect_right(right,t+RADIUS)):
            yield i,j


def overlaps(sa,sb):
    """First concrete UTC date pair per pair of scheduled weekdays (also across midnight)."""
    pairs = {}
    for i,j in close_pairs(sa,sb):
        pairs.setdefault(((sa[i]//DAY+3)%7,(sb[j]//DAY+3)%7),(sa[i],sb[j]))
    return pairs


def _audit_bound(value, fallback, *, end=False):
    try:
        return _utc_bound(value,fallback,end=end), True
    except (ValueError,OverflowError):
        return fallback, False


def witness(a,ta,aw,b,tb,bw,cfg,*,imported=False):
    def flights(r,t,w):
        cur = r.d.current
        # 03 may round a retained arrival to the nearest five minutes solely to write the row.
        retained = bool(imported and cur and cur.arr and cur.dep==t.dep and cur.days!=t.days and
                        t.arr==ut.fmt_hm(ut.round_ts(ut.parse_hhmm(cur.arr)*60,5)//60))
        hits = r.samples(t,cfg,retained_clock=retained).get(w,{})
        return sorted((f.clock_dep,f.fid) for _,f in hits.values())
    x,y = flights(a,ta,aw),flights(b,tb,bw)
    found = any(x[i][1]!=y[j][1] for i,j in close_pairs([t for t,_ in x],[t for t,_ in y]))
    return found,len(x),len(y)


def check_duplicates(rows,cfg,effective,guards):
    """I6: audit final schedules, including untouched IDs and independently importable files."""
    if len(rows)<2:
        return
    eff = _utc_bound(effective,cfg.season_start_ts)
    def versions(row):
        d,cur = row.d,row.d.current
        stem = csv.stem_for(d)
        if not stem or csv.skip_reason(stem,d):
            return [(cur,None,False)] if cur else []
        if stem in csv.RETIRE_STEMS:
            return [(cur,csv.file_key(stem,d),False)] if d.needs_review or d.category==C.RETIRE_DEFERRED else []
        # 03 cannot clear End Date or change Start Date. Both the main and reviewed 03
        # are independent of 04; pair a pre-03 row with 04, but never with its own post-03 self.
        target = replace(d.target,start_date=cur.start_date,end_date=cur.end_date) if cur else d.target
        file = csv.file_key(stem,d)
        out = [(target,file,True)]
        if cur and (cur.dep,cur.arr,cur.days)!=(target.dep,target.arr,target.days):
            out.append((cur,file,False))
        return out
    active = [(r,versions(r)) for r in rows]
    active = [(r,vs) for r,vs in active if vs]
    if len(active)<2:
        return
    def timetable(r,vs):
        return [(t,file,after,departures(r,t,cfg,eff,departure_only=True)) for t,file,after in vs]
    for (a,av),(b,bv) in combinations([(r,timetable(r,vs)) for r,vs in active],2):
        warned = set()
        for ta,fa,after_a,sa in av:
            for tb,fb,after_b,sb in bv:
                if fa and fa==fb and not fa.endswith(csv.REVIEW_SUFFIX) and after_a!=after_b:
                    continue  # main 03 is one batch; reviewed rows can be accepted individually
                # Only an optional 03 (or an independently imported 04) can leave its old row in place.
                if any(file==csv.UPDATE_STEM and not after and not (other and
                       (other.startswith(csv.CREATE_STEM) or other.endswith(csv.REVIEW_SUFFIX)))
                       for file,after,other in ((fa,after_a,fb),(fb,after_b,fa))):
                    continue
                for (aw,bw),(ad,bd) in sorted(overlaps(sa,sb).items()):
                    clocks = (aw,ta.dep,ta.arr,bw,tb.dep,tb.arr)
                    if clocks in warned:
                        continue
                    ok,na,nb = witness(a,ta,aw,b,tb,bw,cfg,imported=True)
                    if ok:
                        continue
                    warned.add(clocks)
                    existing = all(r.d.current and r.d.current.dep==t.dep and w in r.d.current.days
                                   for r,t,w in ((a,ta,aw),(b,tb,bw)))
                    cause = "库内原有" if existing else "本批导入"
                    def label(r,t,wd,stamp,file,after):
                        rid = "ID "+r.d.vroute_id if r.d.vroute_id else "新增"
                        choice = f"；{file} {'采纳' if after else '未采纳'}" if file else ""
                        unknown = [name for name,value in (("Start Date",t.start_date),("End Date",t.end_date))
                                   if not _audit_bound(value,0)[1]]
                        bounds = "；"+"、".join(unknown)+" 不明，可能占位" if unknown else ""
                        return f"{rid} {scope({wd})} {t.dep}–{t.arr}（{ut.ts_utc_str(stamp)} UTC{choice}{bounds}）"
                    guards.hit("I6",ta.key,f"{cause}：{label(a,ta,aw,ad,fa,after_a)} 与 {label(b,tb,bw,bd,fb,after_b)}"
                               f" 起飞相距不超过 12 小时；两个时段分别有 {na}、{nb} 次可归属实飞，"
                               "没有相距不超过 12 小时的两班独立实飞")


def settle(rows,cfg,cutoff,effective,guards,line_flights):
    if not rows:
        return {}
    eff = _utc_bound(effective,cfg.season_start_ts)
    by_id = {r.d.vroute_id:r for r in rows if r.d.current}
    def reliable(r):
        d = r.d
        return (d.category in KEPT and not d.needs_review and not (d.current.end_date and not d.target.end_date)
                and not r.deferred_days and not r.absent_days)

    def active(row):
        d = row.d
        if d.category in KEPT or d.category in CREATE_CATS or d.category==C.HOLD:
            return d.target
        # Already-ending IDs have no 02 row; their original End Date still controls occupancy.
        return d.current if d.current and (d.current.end_date or d.category==C.RETIRE_DEFERRED or d.needs_review) else None

    def collision_pass():
        active_rows = [(r,t) for r in rows if (t:=active(r))]
        if len(active_rows)<2:
            return
        denied = {}
        schedules = {r:departures(r,t,cfg,eff) for r,t in active_rows}
        for (a,ta),(b,tb) in combinations(active_rows,2):
            def introduced(r,t,wd):
                cur = r.d.current
                return not cur or ((t.dep,t.arr)!=(cur.dep,cur.arr) or wd not in cur.days
                                   or bool(cur.end_date and not t.end_date))
            def compare(ta,sa,tb,sb):
                for aw,bw in overlaps(sa,sb):
                    changes = [(r,w) for r,t,w in ((a,ta,aw),(b,tb,bw)) if introduced(r,t,w)]
                    if changes and not witness(a,ta,aw,b,tb,bw,cfg)[0]:
                        for r,w in changes:
                            denied.setdefault(r,set()).add(w)
            compare(ta,schedules[a],tb,schedules[b])
            if a.d.current and ta!=a.d.current and (b.d.category in CREATE_CATS or a.d.needs_review or a.absent_days):
                compare(a.d.current,departures(a,a.d.current,cfg,eff),tb,schedules[b])
            if b.d.current and tb!=b.d.current and (a.d.category in CREATE_CATS or b.d.needs_review or b.absent_days):
                compare(ta,schedules[a],b.d.current,departures(b,b.d.current,cfg,eff))
        for r,days in denied.items():
            d,t = r.d,r.d.target
            d.add_reason(RC.SLOT_CONFLICT,review=True,scope=scope(days))
            keep = t.days-days
            if not d.current:
                good = create_weekdays(r,t,cfg,cutoff)
                keep &= good.keys()
                if keep and sum(len(good.get(w,())) for w in keep)>=r.minimum:
                    d.target = replace(t,days=frozenset(keep))
                else:
                    d.category = C.WATCH_PLAN if r.planned else C.CHARTER
                    d.target = replace(t,start_date="")
            elif r.d.slot_evidence["status"]=="moved":
                held(r)
            else:
                cur = d.current
                if (t.dep,t.arr,t.end_date)!=(cur.dep,cur.arr,cur.end_date):
                    # One ID has only one clock; leave that clock and its original weekdays together.
                    d.target = replace(t,dep=cur.dep,arr=cur.arr,days=cur.days,end_date=cur.end_date)
                else:
                    d.target = replace(t,days=frozenset(keep|cur.days.intersection(days)))
                for reason in list(d.reasons):
                    if reason.code==RC.WEEKDAY_ADDED:
                        new = d.target.days & set(reason.params["new"])
                        if new - set(reason.params["old"]):
                            reason.params["new"] = sorted(new)
                        else:
                            d.reasons.remove(reason)
        return bool(denied)

    # Test coverage at the *final* clock, not at the guessed calibration used to pair the rows.
    def verified_carriers(row, wd):
        e = row.d.slot_evidence
        ids = covered_by(e,wd)
        if not ids or any(rid not in by_id or not reliable(by_id[rid]) for rid in ids):
            return set()
        services = operated(row,row.d.current,cfg,eff)
        required = {s for s,w in services.items() if w==wd}
        supplied = set()
        carried_fids = {}
        for rid in ids:
            other = by_id[rid]
            # The source goes to a different CSV (02/02b or reviewed 03). Its carrier
            # must work both before and after the recipient's own update is imported.
            dates, fids = [], []
            for t in (other.d.current,other.d.target):
                dates.append(operated(other,t,cfg,eff,bound_plan=True).keys())
                fids.append({fid for w,fs in other.samples(t,cfg).items() if w in t.days for fid in fs})
            supplied.update(dates[0] & dates[1])
            carried_fids[rid] = fids[0] & fids[1]
        return ids if required <= supplied and all(
            ref["flight"] in carried_fids[ref["vroute_id"]] for x in e["exceptions"] if x["weekday"]==wd
            for ref in x.get("covered_by",())) else set()

    # No 04 can assume that a separate 03 was imported. An existing source that still
    # occupies the weekday wins unless its transfer to another existing ID is certain.
    while collision_pass():
        pass  # rejecting a retime restores its original weekdays, which may expose another conflict
    transfers = []
    duplicates = []
    for r in rows:
        d,e = r.d,r.d.slot_evidence
        if not d.current:
            continue
        if e["status"]=="duplicate" and d.category in (C.RETIRE_REDUNDANT,C.RETIRE_DEFERRED):
            if not all(verified_carriers(r,int(w)) for w in e["days"]):
                held(r)
                d.add_reason(RC.SLOT_EVIDENCE_INSUFFICIENT,review=True,why="承接库行未确定保留全部班次")
            else:
                duplicates.append((r,None))
        if d.category not in KEPT or not r.deferred_days:
            continue
        for wd in sorted(r.deferred_days):
            if wd not in d.target.days or len(d.target.days)<=1:
                continue
            if e["days"][str(wd)]["s"]=="D":
                ids = verified_carriers(r,wd)
                if ids:
                    d.target = replace(d.target,days=d.target.days-{wd})
                    d.add_reason(RC.WEEKDAY_COVERED_ELSEWHERE,review=True,scope=scope({wd}),ids="、".join(sorted(ids)))
                    duplicates.append((r,wd))
                else:
                    d.add_reason(RC.SLOT_EVIDENCE_INSUFFICIENT,review=True,why=scope({wd})+"没有确定承接的库行")
                continue
            # Local M: a retained ID must cover every future source service date, not just observed dates.
            # Both changes can travel together in 03 only when the recipient is already an unreviewed library ID.
            moved_fids = {x["flight"] for x in e["exceptions"] if x["weekday"]==wd and x.get("bank")}
            moved_claims = [pair for pair in r.claims if pair[1].fid in moved_fids]
            source_dates = {s for s,w in operated(r,d.current,cfg,eff).items() if w==wd}
            options = []
            for other in by_id.values():
                if other is r or not reliable(other):
                    continue
                t = other.d.target
                w = (wd+_day_shift(d.current.dep,t.dep))%7
                t = replace(t,days=t.days|{w})
                transfer = replace(other,claims=moved_claims)
                good = supported(transfer,t,cfg,cutoff,min_weeks=1 if w in other.d.target.days
                                 else cfg.thresholds.weekday_add_min_weeks)
                already = (t.dep,t.arr)==(other.d.current.dep,other.d.current.arr) and source_dates <= operated(
                    other,other.d.current,cfg,eff,bound_plan=True).keys()
                if (len(good.get(w,())) >= cfg.thresholds.time_override_min_acts and source_dates
                        and (already or not d.needs_review and not r.absent_days and len(r.deferred_days)==1)
                        and source_dates <= operated(other,t,cfg,eff,bound_plan=True).keys()):
                    options.append((other,t,w,already))
            if len(options)==1:
                other,t,w,already = options[0]
                # A third retained or proposed operation on these dates would make the handoff ambiguous.
                offset = cfg.plan_tz_offset_min*60
                receiving = [dep for dep in departures(other,t,cfg,eff,bound_plan=True) if (dep+offset)//DAY in source_dates]
                if not any(t3 and next(close_pairs(receiving,departures(third,t3,cfg,eff)),None) is not None
                           for third in rows if third not in (r,other)
                           for t3 in (active(third),third.d.current if third.d.needs_review or third.absent_days else None)):
                    added = w not in other.d.target.days
                    other.d.target = t
                    other.claims.extend(moved_claims)
                    d.target = replace(d.target,days=d.target.days-{wd})
                    transfers.append((r,wd,other,w,already,added,moved_claims,source_dates))
                    continue
            d.add_reason(RC.SLOT_MOVED,review=True,bank=move_labels(e,wd),action=scope({wd})+"无可靠承接，保留原值")

    # A later conflict can restore a timetable or send a previously accepted 03 to
    # the review file. Withdraw its dependent deletions, never just one half of a move.
    while True:
        while collision_pass():
            pass
        downgraded = guard_creates(rows,cfg,cutoff,effective,guards,line_flights)
        revoked = False
        for link in transfers[:]:
            src,wd,dst,w,already,added,claims,dates = link
            sd, dd = src.d, dst.d
            flights = supported(replace(dst,claims=claims),dd.target,cfg,cutoff,
                                min_weeks=cfg.thresholds.weekday_add_min_weeks if added else 1)
            if (reliable(dst) and w in dd.target.days and wd not in sd.target.days
                    and (already or not sd.needs_review)
                    and len(flights.get(w,())) >= cfg.thresholds.time_override_min_acts
                    and dates <= operated(dst,dd.target,cfg,eff,bound_plan=True).keys()):
                continue
            transfers.remove(link)
            revoked = True
            if added and dd.target!=dd.current:
                dd.target = replace(dd.target,days=dd.target.days-{w})
            for claim in claims:
                dst.claims.remove(claim)
            sd.target = replace(sd.target,days=sd.target.days|{wd})
            sd.add_reason(RC.SLOT_MOVED,review=True,bank=move_labels(sd.slot_evidence,wd),
                          action=scope({wd})+"承接不能同时生效，保留原值")
        for item in duplicates[:]:
            src,wd = item
            d = src.d
            checks = (int(w) for w in d.slot_evidence["days"]) if wd is None else (wd,)
            if all(verified_carriers(src,w) for w in checks):
                continue
            duplicates.remove(item)
            revoked = True
            if wd is None:
                held(src)
            else:
                d.target = replace(d.target,days=d.target.days|{wd})
                d.reasons[:] = [x for x in d.reasons if not (
                    x.code==RC.WEEKDAY_COVERED_ELSEWHERE and x.params["scope"]==scope({wd}))]
                if not any(x.code==RC.WEEKDAY_COVERED_ELSEWHERE for x in d.reasons):
                    d.review_flags.remove(str(RC.WEEKDAY_COVERED_ELSEWHERE))
            d.add_reason(RC.SLOT_EVIDENCE_INSUFFICIENT,review=True,why="承接库行未确定保留全部班次")
        if downgraded:
            # Recheck even a reduction proposed before settle: only surviving, dated ID
            # handoffs count. An omitted or downgraded CREATE cannot carry a source weekday.
            moves = {(src,wd) for src,wd,*_ in transfers}
            for r in rows:
                d = r.d
                if not d.current or d.category not in KEPT or d.slot_evidence["status"]=="moved":
                    continue
                shift = _day_shift(d.current.dep,d.target.dep)
                for wd in sorted(d.current.days):
                    target_day = (wd+shift)%7
                    if target_day in d.target.days:
                        continue
                    state = d.slot_evidence["days"].get(str(wd),{}).get("s")
                    if (state=="M" and (r,wd) not in moves) or (state=="D" and not verified_carriers(r,wd)):
                        if (d.target.dep,d.target.arr)!=(d.current.dep,d.current.arr):
                            held(r)  # an ID cannot keep its original weekday at a second clock
                        else:
                            d.target = replace(d.target,days=d.target.days|{wd})
                        d.add_reason(RC.SLOT_EVIDENCE_INSUFFICIENT,review=True,why=scope({wd})+"无确定承接，保留原星期")
                        revoked = True
        if not revoked:
            break
    for src,wd,dst,w,_,added,_,_ in transfers:
        if added:
            dst.d.add_reason(RC.WEEKDAY_ADDED,old=sorted(dst.d.target.days-{w}),new=sorted(dst.d.target.days))
        src.d.add_reason(RC.WEEKDAY_COVERED_ELSEWHERE,scope=scope({wd}),ids=dst.d.vroute_id)
    for r in rows:
        d = r.d
        if r.absent_days and d.category in KEPT:
            keep = d.target.days-r.absent_days
            existing = keep & d.current.days
            if existing and all(current_rate(d.slot_evidence,w)>=cfg.thresholds.weekday_drop_min_coverage
                                for w in existing):
                before = d.target.days
                d.target = replace(d.target,days=keep)
                d.add_reason(RC.WEEKDAY_DROPPED,review=True,old=sorted(before),new=sorted(keep),
                             weeks=min(sequence(d.slot_evidence,w).count("A") for w in r.absent_days))
    handoffs = {(src,wd):{dst.d.vroute_id} for src,wd,dst,*_ in transfers}
    for src,wd in duplicates:
        for w in (map(int,src.d.slot_evidence["days"]) if wd is None else (wd,)):
            handoffs[src,w] = verified_carriers(src,w)
    return handoffs
