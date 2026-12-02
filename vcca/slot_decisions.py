"""Pair plan slots and library IDs, allocate actuals, then decide one route key at a time (R3)."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace

from . import util_time as ut
from .models import Bank, DecisionCategory as C, EvidenceState as S, ReasonCode as RC
from .reconcile import _callsign_ok, _day_shift, calibrate_slots, pair_slots
from .slot_actions import Row, finish, initial, window
from .slot_evidence import Allocation, Coverage, Slot, Window, _banks, _possible, bank_pair, evaluate_route, projected_members
from .slot_history import DAY
from .slot_inputs import library_window, plan_windows


class Lines:
    """Index uniquely attributable, deduplicated movements; the old route-level label is only a lead."""
    def __init__(self, R):
        self.cfg, self.facts = R.cfg, R.index.slot_facts
        self.cutoff = self.facts.cutoff
        self.recent = (self.cutoff or 0)-R.th.recent_window_days*DAY
        self.fresh = (self.cutoff or 0)-R.th.fresh_max_days*DAY
        self.by_number_od, self.by_cs = defaultdict(set), defaultdict(set)
        self.history = self.facts.history
        self.pre_cs, self.pre_od = defaultdict(list), defaultdict(list)
        for k, at in self.facts.pre_last.items():
            self.pre_cs[k[1]].append((k,at))
        for (number,k),at in self.facts.pre_number.items():
            self.pre_od[number,*k[2:]].append((k,at))
        self.season = {}
        for k,flights in self.facts.flights.items():
            fs = [f for f in flights if R.cfg.season_start_ts <= f.clock_dep < R.cfg.season_end_ts]
            if fs:
                self.season[k] = fs
                self.by_cs[k[1]].add(k)
                for n in {f.number for f in fs if f.number}:
                    self.by_number_od[n,*k[2:]].add(k)

    def others(self, key, number):
        return {k: [f for f in self.season[k] if f.number==number]
                for k in self.by_number_od.get((number,*key[2:]),()) if k[0]!=key[0]}

    def switched(self, key, number):
        if self.season.get(key):
            return None
        other = self.others(key,number)
        counts = {k:sum(f.dep>=self.recent for f in fs) for k,fs in other.items()
                  if any(f.dep>=self.recent and f.seen and f.seen>=self.fresh for f in fs)}
        return max((k for k in counts if counts[k]>=self.cfg.thresholds.carrier_change_min_acts),
                   key=lambda k:(counts[k],k),default=None)

    def exceptional(self, R, key, ev, plan_keys, gap, status, slot):
        number = R.number(key[1])
        fs = self.season.get(key,())
        if gap and not fs:
            return C.HOLD,RC.HOLD_ROTATION_GAP_BLIND,{}
        others = self.others(key,number)
        if (key not in plan_keys and 1 <= len(fs) <= 2
                and any(k[0]!=key[0] and k[2:]==key[2:] and R.number(k[1])==number for k in plan_keys)
                and sum(map(len,others.values())) >= 5):
            return C.RETIRE,RC.RETIRE_OCCASIONAL_OLD_CARRIER,{"acts":len(fs)}
        if status!="unknown" or not self.cutoff or any(f.dep>=self.recent for f in fs):
            return None
        unsure = self.facts.uncertain(key,number)
        if _possible(unsure,self.recent,self.cutoff):
            return None
        changed = self.switched(key,number)
        if changed:
            return C.RETIRE,RC.RETIRE_CARRIER_CHANGED,{"new_callsign":changed[1]}
        legs = sorted(k for k in self.by_cs.get(key[1],()) if k!=key and any(
            f.dep>=self.recent and f.seen and f.seen>=self.fresh for f in self.season[k]))
        # A connection can keep the same callsign on both legs. Require replacement
        # operations at the old departure/arrival on the old operating weekdays.
        replaced = set()
        for k in legs:
            for f in self.season[k]:
                if f.dep<self.recent or not f.seen or f.seen<self.fresh:
                    continue
                svc = (f.clock_dep+R.cfg.plan_tz_offset_min*60)//DAY
                t = slot.window.on_service_day(svc,R.cfg.plan_tz_offset_min*60)
                if t is None:
                    continue
                arrival = t+((slot.window.arr-slot.window.dep)%1440)*60
                if (k[2]==key[2] and abs(t-f.clock_dep)<=R.th.plan_attach[0]*60
                        or k[3]==key[3] and f.clock_arr and abs(arrival-f.clock_arr)<=R.th.plan_attach[1]*60):
                    replaced.add((t//DAY+3)%7)
        if legs and not fs and slot.window.days and slot.window.days <= replaced:
            return C.RETIRE,RC.RETIRE_ROUTE_CHANGED,{"other_ods":[f"{k[2]}-{k[3]}" for k in legs]}
        # The negative part of these whole-line reasons requires independently identified target
        # history, not fleet coverage or the fact that a query was once made.
        sources = self.history.flight_sources.get(key[1],())
        def complete(start):
            if start>self.cutoff or _possible(unsure,start,self.cutoff):
                return False
            if not self.history.targets:
                return self.history.proof(sources,start,self.cutoff,self.cutoff,R.th.fresh_max_days)[1]
            offset = R.cfg.plan_tz_offset_min*60
            for day in range((start+offset)//DAY,(self.cutoff+offset)//DAY+1):
                lo = day*DAY-offset
                day_sources = self.history.targets.get((key,day),sources)
                if not self.history.proof(day_sources,max(lo,start),min(lo+DAY-1,self.cutoff),self.cutoff,
                                          R.th.fresh_max_days)[1]:
                    return False
            return True
        if not fs and complete(R.cfg.season_start_ts):
            start = self.cutoff-R.th.never_flown_lookback_days*DAY
            other_op = self.pre_od.get((number,*key[2:]),())
            for kind,pre in (("same_op",self.facts.pre_last.get(key,0)),
                             ("other_op",max((at for k,at in other_op if k[0]!=key[0]),default=0)),
                             ("other_route",max((at for k,at in self.pre_cs.get(key[1],()) if k!=key),default=0))):
                if pre and pre>=start:
                    return C.RETIRE,RC.RETIRE_STOPPED_PRE_SEASON,{"kind":kind,"last_date":ut.ts_utc_date(pre)}
            if ev.state==S.STALE_SCHED and ev.last_obs and ev.last_obs<self.recent:
                return C.RETIRE,RC.RETIRE_STALE_SCHED,{"last_date":ut.ts_utc_date(ev.last_obs)}
            if complete(start):
                return C.RETIRE,RC.RETIRE_NEVER_FLOWN,{"days":R.th.never_flown_lookback_days}
        return None


def prepare(R, groups, lines):
    """Pair genuine plan times first, live IDs before ending IDs. FR24 extras never consume a plan ID."""
    cfg = R.cfg
    rows, by_key, used = defaultdict(list), defaultdict(list), set()
    for v in R.vamsys.commercial_routes:
        by_key[v.key].append(v)
    plans = set(groups)
    for raw,g in sorted(groups.items()):
        alt = lines.switched(raw,g.number) if R.ev(raw).state==S.CARRIER_CHANGED else None
        key = alt if alt and alt not in plans else raw
        plans.add(key)
        op,cs,orig,dest = key
        ev = R.ev(key)
        lib = [v for v in by_key[key] if v.id not in used]
        if not lib and key!=raw:
            lib = [v for v in by_key[raw] if v.id not in used]
        promoted = g.is_single_day_only and len(lines.season.get(key,()))>=R.th.single_day_promote_acts
        slots = calibrate_slots(cfg,g,ev,lib,promoted=promoted,hits=R.hits,flights=lines.season.get(key,()))
        pairs,_,left = pair_slots(cfg,[v for v in lib if not v.has_end_date],slots)
        ending,_,left = pair_slots(cfg,[v for v in lib if v.has_end_date],left)
        assignment = {id(s):v for v,s in pairs+ending}
        dtype = "cargo" if cfg.is_cargo_op(op) else g.route_type
        rec = R.rec(op,orig,dest,dtype,fd2=g.fd2_codes,ev=ev,
                    vfleets={f for v in lib for f in v.fleet_ids})
        for i,s in enumerate(slots,1):
            v = assignment.get(id(s))
            common = dict(plan_refs=s.src_refs,group_key=raw,slot_index=f"{i}/{len(slots)}")
            if v:
                used.add(v.id)
                arr = s.arr
                bank = ev.banks[s.bank_index] if s.bank_index is not None else None
                if (bank and s.dep==v.dep and (arr!=v.arr or s.plan_arr!=v.arr)
                        and projected_members(bank,lines.season.get(key,()),R.th,at_clock=True)):
                    # This bank does not propose a new library arrival. Keep a genuinely
                    # different listed arrival as an independent plan proposal at that departure.
                    arr = s.plan_arr if s.plan_dep==v.dep else v.arr
                    bank = None  # Its projection cannot cancel the independent plan in vroute_decision.
                d = R.vroute_decision(v,cat_change=C.UPDATE,cat_same=C.KEEP,key=key,rtype=dtype,dep=s.dep,
                                      arr=arr,days=s.days,rec=rec,ev=ev,bank=bank,**common)
            else:
                d = R.create(C.WATCH_PLAN,key,dtype,s.dep,s.arr,s.days,rec,ev,**common)
            for r in s.reasons:
                if v and r.code==RC.TIME_CALIBRATED and (d.target.dep,d.target.arr)==(s.plan_dep,s.plan_arr):
                    continue
                if r.code!=RC.WEEKDAY_ADDED:  # only report an addition that survives exclusive assignment
                    d.add_reason(r.code,**r.params)
            if promoted:
                d.add_reason(RC.SINGLE_DAY_PROMOTED,acts=len(lines.season[key]))
                R.hits["single_day_promote_acts"] += 1
            if key!=raw:
                d.add_reason(RC.CARRIER_CHANGED,new_callsign=cs,old_callsign=raw[1])
                if v and v.key==raw:
                    d.add_reason(RC.MATCHED_VIA_OLD_OPERATOR,old_callsign=raw[1])
            d.details.update(plan_dep=s.plan_dep,plan_arr=s.plan_arr,plan_days=sorted(s.plan_days))
            ps = plan_windows(cfg,g,s.subslots)
            bounds = library_window(cfg,d.current if v else d.target,ps)
            if v:
                ps = tuple(replace(p,end=min(p.end,bounds.end)) for p in ps)
            target = window(d.target,bounds)
            # Matching and the saved weekday strip refer to the original time. A planned
            # micro-split retains each leg's own dates and time, not their bounding rectangle.
            orig = bounds if v else replace(bounds,dep=ps[0].dep,arr=ps[0].arr,days=ps[0].days)
            positives = library_window(cfg,d.current) if v and promoted else None
            row = Row(d,Slot(v.id if v else None,orig,ps,target=target,positive_window=positives),d.target,True,
                      create_as=C.CREATE_PLAN,minimum=R.th.create_min_acts)
            if g.is_single_day_only and not promoted and not v:
                row.exception = (C.WATCH_PLAN,RC.SINGLE_DAY_IGNORED,{"why":"本季可信实飞不足"})
            rows[v.key if v else key].append(row)
    for key, vs in sorted(by_key.items()):
        ev = R.ev(key)
        available = lines.season.get(key,())
        assignments, counts = _banks(available,R.th)
        actual_days = defaultdict(set)
        members, projected = {}, set()
        for f,b in zip(available,assignments):
            if b:
                actual_days[b].add(((f.clock_dep-b[0]*60+DAY//2)//DAY+3)%7)
                pair = bank_pair(f,R.th)
                members[pair] = b
                if f.projected_arr is not None:
                    projected.add(pair)
        banks = {b:Bank(ut.fmt_hm(b[0]),ut.fmt_hm(b[1]),acts=n,act_days=frozenset(actual_days[b]))
                 for b,n in counts.items()}
        for v in vs:
            if v.id in used:
                continue
            # These are proposals, not evidence. A bank never retires an unpaired ID.
            bank = None
            matched_pair = None
            if banks and v.dep and v.arr:
                vd,va = ut.parse_hhmm(v.dep),ut.parse_hhmm(v.arr)
                def distance(pair):
                    return abs(ut.circ_diff(vd,pair[0])),abs(ut.circ_diff(va,pair[1]))
                dt,at = R.th.vamsys_bank_match
                # Ties between observed pairs can put a cluster's representative outside the
                # library tolerance, even when several members match the library exactly.
                matched_pair = min((p for p in members if distance(p)[0]<=dt and distance(p)[1]<=at),
                                   key=lambda p:(sum(distance(p)),p),default=None)
                if matched_pair is None:
                    matched_pair = min((p for p in projected if distance(p)[0]<=dt),
                                       key=lambda p:(distance(p),p),default=None)
                b = members[matched_pair] if matched_pair else min(banks,key=lambda p:(sum(distance(p)),p))
                bank = banks[b]
            dep,arr,days = v.dep,v.arr,v.days
            if bank:
                if not matched_pair:
                    dep,arr = bank.mode_dep,bank.mode_arr
                days = ut.shift_days(v.days,_day_shift(v.dep,dep)) | ut.shift_days(bank.act_days,_day_shift(bank.mode_dep,dep))
            rec = R.rec(v.op,v.orig,v.dest,v.type,ev=ev,vfleets=v.fleet_ids)
            d = R.vroute_decision(v,cat_change=C.UPDATE,cat_same=C.KEEP_UNPLANNED,key=key,rtype=v.type,
                                  dep=dep,arr=arr,days=days,rec=rec,ev=ev,bank=bank)
            if matched_pair:
                d.add_reason(RC.VAMSYS_MATCHES_BANK,bank="-".join(ut.fmt_hm(m) for m in matched_pair))
            if not bank:  # without a proposed operation, there is no unplanned change to suppress
                d.target = d.current
            w = library_window(cfg,d.current)
            rows[key].append(Row(d,Slot(v.id,w,target=window(d.target,w)),d.target))
    return rows, plans


def candidates(R, key, remaining, lines, plans, existing, gap, minority, coverage, unsettled):
    """Cluster only unclaimed movements. Each bank still has to pass its own final weekday gate."""
    if not remaining:
        return []
    cfg,ev = R.cfg,R.ev(key)
    op,cs,orig,dest = key
    fs = lines.season.get(key,())
    weeks = len({ut.week_index(f.clock_dep,cfg.season_start_ts) for f in fs})
    qualifies = len(fs)>=R.th.fr24_add_min_acts and weeks>=R.th.fr24_add_min_weeks
    minimum = R.th.create_min_acts if qualifies and (key in plans or key not in existing) else 0
    rtype = "cargo" if cfg.is_cargo_op(op) else "scheduled"
    rec = R.fr24_rec(op,orig,dest,rtype,ev)
    assigned,_ = _banks(remaining,R.th)
    grouped = defaultdict(list)
    for f,b in zip(remaining,assigned):
        if b:
            grouped[b].append(f)
    bank_days = {b:{((f.clock_dep-b[0]*60+DAY//2)//DAY+3)%7 for f in fs} for b,fs in grouped.items()}
    for f,b in zip(remaining,assigned):
        if b is None:
            possible = [m for m,days in bank_days.items() if ((f.clock_dep-m[0]*60+DAY//2)//DAY+3)%7 in days
                        and abs(ut.circ_diff(f.clock_dep//60%1440,m[0]))<=R.th.plan_attach[0]]
            if len(possible)<=1:
                grouped[possible[0] if possible else None].append(f)
    rows = []
    for mode,flights in sorted(grouped.items(),key=lambda pair:pair[0] or (-1,-1)):
        dep,arr = (ut.fmt_hm(m) for m in mode) if mode else ("","")
        days = frozenset(((f.clock_dep-(mode[0]*60-DAY//2 if mode else 0))//DAY+3)%7 for f in flights)
        d = R.create(C.CHARTER,key,rtype,dep,arr,days,rec,ev)
        w = window(d.target,Window(None,None,days,cfg.season_start_ts,cfg.season_end_ts))
        row = Row(d,Slot(None,w,candidate=True),d.target,create_as=C.CREATE_EXTRA_SLOT if key in plans
                  else C.CREATE_FR24,minimum=minimum)
        if key in plans:
            d.details["fr24_extra_slot"] = True
            d.add_reason(RC.EXTRA_SLOT,acts=len(flights),obs=len(flights))
        if gap:
            d.add_reason(RC.ROTATION_GAP_LEG,out_callsign=gap.out_callsign,ret_callsign=gap.ret_callsign)
        dates = sorted({ut.ts_utc_date(f.dep) for f in flights})
        d.evidence.dates, d.evidence.regs = dates, sorted({f.reg for f in flights if f.reg})
        if not _callsign_ok(cs,any(f.number for f in fs)):
            row.exception = C.POSITIONING,RC.POSITIONING_FLIGHT,{"why":f"呼号{cs}不规范"}
        elif minority:
            row.exception = C.CHARTER,RC.MIXED_OP_MINORITY,minority
        elif not qualifies or not mode:
            row.exception = C.CHARTER,RC.CHARTER_IRREGULAR,{"days":len(dates),"dates":dates[:6]}
        elif key not in plans and key not in existing:
            d.add_reason(RC.FR24_ONLY_ROUTE,acts=len(fs),weeks=weeks)
        if not any(f.dep>=lines.recent for f in flights):
            d.add_reason(RC.NOT_RECENT,last_date=dates[-1],days=R.th.recent_window_days)
            R.hits["recent_window_days(create)"] += 1
        rows.append(row)
    allocation = Allocation()
    evidence = evaluate_route(key,[r.slot for r in rows],remaining,unsettled,lines.history,lines.cutoff,{},cfg,
                              coverage=coverage,allocation=allocation)
    for i,(row,e) in enumerate(zip(rows,evidence)):
        row.d.slot_evidence, row.claims = e,allocation.claims[i]
        initial(row,cfg,lines.cutoff,R.eff)
    return rows


def classify(R, groups, gaps):
    from .guards import check_actions
    from .slot_transfers import check_duplicates, settle
    lines = Lines(R)
    by_key, plans = prepare(R,groups,lines)
    secondary, redirected = defaultdict(list), []
    for rows in by_key.values():
        for r in rows:
            if r.d.current and r.d.current.key != r.proposal.key:
                w = r.slot.target
                secondary[r.proposal.key].append((r,Slot(None,w,r.slot.plans,target=w)))
                r.slot = replace(r.slot,target=None)
    existing = {v.key for v in R.vamsys.routes}
    known = plans | existing
    rosters = {}
    for key in sorted(set(by_key) | set(lines.season) | set(secondary)):
        rows = by_key.pop(key,[])
        op,cs = key[:2]
        if op not in rosters:
            rosters[op] = Coverage(lines.history,lines.facts.visits.get(op,{}),op,R.cfg,lines.cutoff)
        coverage = rosters[op]
        a = Allocation()
        slots = [r.slot for r in rows] + [s for _,s in secondary.get(key,())]
        evs = evaluate_route(key,slots,lines.facts.flights.get(key,()),
                             lines.facts.uncertain(key,R.number(cs)),lines.history,lines.cutoff,{},R.cfg,
                             coverage=coverage,allocation=a) if slots else []
        remaining = a.remaining if slots else list(lines.season.get(key,()))
        for (r,_),e in zip(secondary.get(key,()),evs[len(rows):]):
            redirected.append((r.d,e["target"]))
        for i,(row,e) in enumerate(zip(rows,evs)):
            d = row.d
            d.slot_evidence, row.claims = e,a.claims[i]
            if not row.planned:
                row.exception = lines.exceptional(R,key,R.ev(key),plans,gaps.get(key),e["status"],row.slot)
                if key in gaps:
                    g = gaps[key]
                    d.add_reason(RC.ROTATION_GAP_LEG,out_callsign=g.out_callsign,ret_callsign=g.ret_callsign)
            initial(row,R.cfg,lines.cutoff,R.eff)
            if d.current and d.category==C.HOLD:
                remaining.extend(f for _,f in a.target_only[i])
            if not d.current and d.category==C.WATCH_PLAN and row.claims and not any(
                    f.dep>=lines.recent for _,f in row.claims):
                d.add_reason(RC.NOT_RECENT,last_date=ut.ts_utc_date(max(f.dep for _,f in row.claims)),
                             days=R.th.recent_window_days)
                R.hits["recent_window_days(create)"] += 1
            if row.planned and not d.current:
                moved = {x["flight"] for x in e["exceptions"] if x.get("bank") and
                         (e["status"]=="moved" and x["bank"]==e["bank"] or d.category==C.CREATE_PLAN
                          and e["days"][str(x["weekday"])]["s"]=="M" and
                          (x["weekday"]+_day_shift(d.details["plan_dep"],d.target.dep))%7 not in d.target.days)}
                # Release a confirmed transfer or an off-plan weekday that the rejected proposal
                # alone reserved. Ambiguous movements never entered row.claims.
                remaining.extend(f for service,f in row.claims if f.fid in moved or d.category==C.WATCH_PLAN and not any(
                    p.on_service_day(service,R.cfg.plan_tz_offset_min*60) is not None for p in row.slot.plans))
        minority = None
        alternatives = lines.others(key,R.number(cs))
        mains = [k for k in alternatives if k in known]
        if mains:
            main = max(mains,key=lambda k:(sum(f.dep>=lines.recent for f in alternatives[k]),len(alternatives[k]),k))
            fs = lines.season.get(key,())
            other = sum(f.dep>=lines.recent for f in alternatives[main])
            recent = sum(f.dep>=lines.recent for f in fs)
            if key not in known and (recent<=other or len(fs)<R.th.fr24_add_min_acts or len(
                    {ut.week_index(f.clock_dep,R.cfg.season_start_ts) for f in fs})<R.th.fr24_add_min_weeks):
                minority = dict(callsign=cs,acts=len(fs),recent=recent,main=main[1],main_recent=other)
                R.hits["mixed_op_minority"] += 1
        if key in known and alternatives:
            for row in rows:
                row.d.add_reason(RC.MIXED_CARRIER,op=op,acts=len(lines.season.get(key,())),
                                 others={k[1]:len(v) for k,v in alternatives.items()})
        if key not in existing or rows or key in plans:
            rows.extend(candidates(R,key,remaining,lines,plans,existing,gaps.get(key),minority,coverage,a.unsettled))
        admitted = {r:r.d.target for r in rows}
        handoffs = settle(rows,R.cfg,lines.cutoff,R.eff,R.guards,lines.season.get(key,()))
        for row in rows:
            finish(row,R.cfg,lines.cutoff)
            R.add(row.d)
            if row.create_as in (C.CREATE_EXTRA_SLOT,C.CREATE_FR24) and row.d.category!=C.POSITIONING:
                R.hits["fr24_add_min_acts/min_weeks"] += 1
            if row.d.category in (C.CREATE_PLAN,C.CREATE_EXTRA_SLOT,C.CREATE_FR24):
                R.hits["create_min_acts"] += 1
            if any(r.code==RC.SLOT_ABSENT for r in row.d.reasons):
                R.hits["absent_min_weeks"] += 1
        check_actions(rows,handoffs,admitted,R.cfg,lines.cutoff,R.eff,R.guards)
        check_duplicates(rows,R.cfg,R.eff,R.guards)
    for d,target in redirected:
        d.slot_evidence["target"] = target
