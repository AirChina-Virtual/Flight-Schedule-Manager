"""Adapt the raw FR24 identities and the reconciliation's existing plan/library pairings to C4."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta

from . import util_time as ut
from .fr24_clock import projected_arrival, published_arrival
from .models import DecisionCategory as C
from .slot_evidence import Coverage, Movement, Slot, Undated, Window, evaluate_route
from .slot_history import DAY, History, qualified_numbers


@dataclass(slots=True)
class Facts:
    history: History = field(default_factory=History)
    cutoff: int | None = None
    flights: dict = field(default_factory=lambda: defaultdict(list))
    pre_last: dict = field(default_factory=dict)  # last trustworthy pre-season movement by key
    pre_number: dict = field(default_factory=dict)  # (published number, route key) -> last departure
    visits: dict = field(default_factory=lambda: defaultdict(lambda: defaultdict(set)))
    # Each uncertain flight is indexed by (callsign or number, possible endpoints). Missing
    # fields are wildcards, not a reason to silently lose the flight under a repaired legacy key.
    pending: dict = field(default_factory=lambda: defaultdict(set))

    def uncertain(self, key, number):
        op, cs, orig, dest = key
        times = set()
        for ident in {cs, number, op, ""}:
            for o in (orig, ""):
                for d in (dest, ""):
                    times.update(self.pending.get((ident, o, d), ()))
        return times


def collect_facts(cfg, rows, i2i, history):
    from .fr24_obs import DROP_STATUSES, _int, identity_check, is_actual_row, normalize_airport
    facts = Facts(history=history)
    ops = tuple(cfg.target_ops)
    season = cfg.season_start_ts, cfg.season_end_ts
    if history.audit_season is None:
        if iter(rows) is rows:
            rows = list(rows)
        numbers = qualified_numbers(rows, history, season)
    else:
        numbers = history.qualified_numbers if history.audit_season == season else {}
    physical = {}
    ids, conflicts = {}, set()
    route_pool, reg_pool = {}, {}
    def upper(value):
        return str(value or "").strip().upper()
    def pending(idents, o, d, t):
        for ident in idents:
            facts.pending[(ident, o or "", d or "")].add(t)

    for r in rows:
        if not is_actual_row(r) and r.get("source") != "live":
            continue  # a schedule alone is neither positive evidence nor a suspected movement
        status = str(r.get("status_generic") or "").lower()
        if status in ("canceled", "cancelled"):
            continue
        cs, num, alt = (upper(r.get(k)) for k in ("callsign","number","number_alt"))
        op = upper(r.get("airline_icao"))
        source = str(r.get("source") or "")
        hint = upper(source[7:]) if source.startswith("flight:") else ""
        orig, dest = (normalize_airport(r.get(k+"_icao"), r.get(k+"_iata"), alias=cfg.airport_alias,
                                        iata_to_icao=i2i) for k in ("origin","dest"))
        dep = _int(r.get("real_dep"))
        seen_at = _int(r.get("last_seen"))
        if dep and (dep < 0 or seen_at and dep > seen_at):
            dep = None
        # An explicitly operating alternate identity must be corroborated by the operator.
        operating = cs if cs.startswith(ops) else (alt if not cs and alt[:3] == op and op in ops else "")
        rec = history.receipts.get(r.get("id"))
        conflict = rec and rec[:4] != history.signature(r)
        if conflict:
            # Later schedule updates coalesce missing fields in flight_rows. Do not assign
            # an earlier actual departure to the later schedule's callsign or destination.
            old_dep, old_cs, old_orig, old_dest = rec[:4]
            def endpoint(code):
                code = i2i.get(code, code)
                return cfg.airport_alias.get(code, code) if code and len(code)==4 else ""
            pending({old_cs or rec.number or op}, endpoint(old_orig), endpoint(old_dest), old_dep)
        if (conflict or not operating or len(operating) <= 3 or not dep or not orig or not dest or orig == dest
                or len(orig) != 4 or len(dest) != 4 or status in DROP_STATUSES
                or identity_check(r if cs else dict(r, callsign=operating), ops, cfg.number_prefix) != "ok"
                or alt.startswith(ops) and alt != operating):
            if cs and cs[:3].isalpha() and not cs.startswith(ops) and op not in ops:
                continue
            hints = {v for v in (cs,num,alt,hint) if v}
            if not hints and op not in ops and op:
                continue
            pending(hints or {op}, orig if orig and len(orig)==4 else "",
                    dest if dest and len(dest)==4 else "", dep or Undated(_int(r.get("real_arr")) or seen_at))
            continue
        key = (operating[:3], operating, orig, dest)
        key = route_pool.setdefault(key,key)
        orig, dest = key[2:]
        reg = upper(rec.reg if rec else r.get("registration"))
        reg = reg_pool.setdefault(reg,reg)
        fid = str(r.get("id") or f"{operating}:{orig}:{dest}:{dep}:{reg}")
        arr = _int(rec.arr if rec else r.get("real_arr"))
        arr = arr if arr and arr >= dep else None
        number = upper(rec.number if rec else num)
        sd, sa = _int(r.get("sched_dep")), _int(r.get("sched_arr"))
        sd = sd if sd and sd > 0 else None
        sa = published_arrival(sd,sa)
        flight = Movement(fid,dep,arr,reg,history.positive_at(r),reg_pool.setdefault(number,number),sd,sa)
        token = (reg, dep, orig, dest) if reg else (fid,)
        token = ids.setdefault(fid, token)
        if token in physical:
            old_key, old = physical[token]
            if old_key != key or old.dep != dep or (old.arr and arr and old.arr != arr):
                pending({old_key[1]}, old_key[2], old_key[3], old.dep)
                pending({key[1]}, orig, dest, dep)
                conflicts.add(token)  # neither record is authoritative
            else:
                timetable = _schedule(old,flight)
                physical[token] = (key, replace(old,arr=arr or old.arr,reg=reg or old.reg,
                                                seen=max(old.seen or 0,flight.seen or 0) or None,
                                                number=old.number or flight.number,
                                                sched_dep=timetable.sched_dep,sched_arr=timetable.sched_arr))
        else:
            physical[token] = key, flight
    del ids
    # Some board/history copies have a different FR24 ID but omit the registration.
    # Index only those sparse cases. Never collapse two distinct known aircraft.
    missing = defaultdict(list)
    for token,(key,f) in physical.items():
        if not f.reg and token not in conflicts:
            missing[key,f.dep].append(token)
    if missing:
        registered = defaultdict(list)
        for token,(key,f) in physical.items():
            if f.reg and (key,f.dep) in missing and token not in conflicts:
                registered[key,f.dep].append(token)
        for point,tokens in missing.items():
            known = list(registered.get(point,()))
            for token in tokens:
                key,f = physical[token]
                matches = [k for k in known if f.arr is None or physical[k][1].arr in (None,f.arr)]
                if not matches:
                    known.append(token)
                    continue
                if len(matches)==1:
                    k, old = matches[0], physical[matches[0]][1]
                    timetable = _schedule(old,f)
                    physical[k] = key,replace(old,arr=old.arr or f.arr,seen=max(old.seen or 0,f.seen or 0) or None,
                                              sched_dep=timetable.sched_dep,sched_arr=timetable.sched_arr)
                else:
                    pending({key[1]},key[2],key[3],f.dep)
                del physical[token]
    for token, (key, f) in physical.items():
        if token in conflicts:
            continue
        facts.cutoff = max(facts.cutoff or 0, f.dep)
        if f.reg:
            facts.visits[key[0]][(f.dep+cfg.plan_tz_offset_min*60)//DAY].add(f.reg)
        if season[0]-DAY <= f.dep:
            if f.sched_dep is not None and f.sched_arr is None and f.arr is not None:
                # Duplicates may supply the actual landing. Use the final physical flight's block time.
                f = replace(f,projected_arr=projected_arrival(f.sched_dep,f.dep,f.arr,cfg.thresholds.real_time_round_min))
            facts.flights[key].append(f)
        if f.dep < season[0]:
            facts.pre_last[key] = max(f.dep, facts.pre_last.get(key, 0))
            if f.number:
                nk = (f.number,key)
                facts.pre_number[nk] = max(f.dep, facts.pre_number.get(nk,0))
    sources = {cs: ("flight:"+num,) for cs,num in numbers.items()
               if cs.startswith(ops) and num == cfg.callsign_to_number(cs)}
    # Matching only needs coverage from here on, not the per-FR24-ID receipt index.
    facts.history = replace(history, flight_sources=sources, receipts={}, successful=set(), qualified_numbers={},
                            overlapping_batches=set(), repeated_batches=set(), sample_batches=set())
    return facts


def _schedule(a,b):
    """Select one observed timetable; never splice different schedules across duplicate records."""
    if a.sched_dep == b.sched_dep and (a.sched_arr is None)!=(b.sched_arr is None):
        return a if a.sched_arr is not None else b
    return max((a,b),key=lambda f:(f.sched_dep is not None, f.seen or 0, f.sched_arr is not None))


def _bounds(cfg, leg, utc_dates):
    """FD23/FD24 are operating MMDD dates, before any overnight leg offset."""
    offset = 0 if utc_dates else cfg.plan_tz_offset_min
    for year in range(cfg.start_date.year-1, cfg.end_date.year+1):
        try:
            start = date(year, int(leg.fd23[:2]), int(leg.fd23[2:]))
            end = date(year + (leg.fd24 < leg.fd23), int(leg.fd24[:2]), int(leg.fd24[2:]))
        except ValueError:
            continue
        first, last = max(start, cfg.start_date), min(end, cfg.end_date)
        if first <= last:
            yield (ut.local_midnight_utc_ts(first+timedelta(days=leg.day_offset), offset),
                   ut.local_midnight_utc_ts(last+timedelta(days=leg.day_offset+1), offset))


def plan_windows(cfg, group, subslots):
    windows = []
    for p in subslots:
        # Raw display references need not be unique across workbook sheets.
        for leg in p.source_legs or [l for l in group.legs if l.src_ref in p.src_refs]:
            alt = (p.dep, p.arr) != (leg.utc_dep, leg.utc_arr)
            days = ut.shift_days(ut.fd3_to_days(leg.bjt_days), leg.day_offset) if alt else leg.utc_days
            bounds = list(_bounds(cfg, leg, alt)) or [(cfg.season_start_ts, cfg.season_start_ts)]
            for lo, hi in bounds:
                windows.append(Window(ut.parse_hhmm(p.dep), ut.parse_hhmm(p.arr), days, lo, hi))
    return tuple(dict.fromkeys(windows))


def _utc_bound(value, fallback, *, end=False):
    if not value:
        return fallback
    t = datetime.fromisoformat(value)
    if t.tzinfo is None:
        t = t.replace(tzinfo=ut.UTC)
    return int(t.timestamp()) + (DAY if end and len(value)==10 else 0)


def library_window(cfg, r, plans=()):
    """Validity is operational: paired plan service dates or the season. Library time/days stay original."""
    periods = []
    offset = cfg.plan_tz_offset_min * 60
    for p in plans:
        if p.dep is None or p.start >= p.end:
            continue
        # Project each endpoint onto service-day midnights. This also handles an FD5-as-UTC
        # plan and an original library departure on the opposite side of UTC midnight.
        clock = p.dep * 60
        def midnight(bound):
            utc_day = (bound - clock + DAY - 1) // DAY
            return (utc_day + (clock + offset)//DAY)*DAY - offset
        periods.append((midnight(p.start), midnight(p.end)))
    lo = min((a for a,b in periods), default=cfg.season_start_ts)
    hi = max((b for a,b in periods), default=lo if plans else cfg.season_end_ts)
    try:
        hi = min(hi, _utc_bound(r.end_date, hi, end=True))
    except (ValueError, OverflowError):
        hi = lo  # unknown End Date cannot establish due dates
    return Window(ut.parse_hhmm(r.dep), ut.parse_hhmm(r.arr), r.days, lo, hi, tuple(periods))


def attach(cfg, decisions, groups, bindings, unused, facts):
    """Consume final actions read-only; the sole output is each route decision's slot_evidence."""
    by_key = defaultdict(list)
    for d in decisions:
        if d.category == C.AIRPORT_ADD:
            continue
        orig = d.current or d.target
        dst = d.target
        target = Window(ut.parse_hhmm(dst.dep), ut.parse_hhmm(dst.arr), dst.days, cfg.season_start_ts, cfg.season_end_ts)
        plans = plan_windows(cfg, groups[d.group_key], bindings[id(d)]) if bindings.get(id(d)) else ()
        w = library_window(cfg, orig, plans) if d.current else (plans[0] if plans else target)
        if d.current:
            target = replace(target, start=w.start, end=w.end, periods=w.periods)
        retained = d.category in (C.KEEP, C.KEEP_UNPLANNED, C.UPDATE, C.HOLD)
        originals = plans if not d.current and plans else (w,)
        different = (any((p.dep,p.arr) != (target.dep,target.arr) for p in originals) or
                     set().union(*(p.days for p in originals)) != target.days)
        slot = Slot(d.vroute_id, w, plans, not d.vroute_id and not plans, retained and orig.key == dst.key,
                    target if different and orig.key == dst.key else None)
        by_key[orig.key].append((d, slot, False))
        if orig.key != dst.key:
            by_key[dst.key].append((d, Slot(None, target, plans, not plans, target=target), True))
    for key, group_key, ps in unused:
        windows = plan_windows(cfg, groups[group_key], ps)
        if windows:
            by_key[key].append((None, Slot(None, windows[0], windows), False))
    rosters, target_counts = {}, []
    for key, rows in by_key.items():
        op, cs = key[:2]
        if op not in rosters:
            rosters[op] = Coverage(facts.history, facts.visits.get(op, {}), op, cfg, facts.cutoff)
        ev = evaluate_route(key, [s for _,s,_ in rows], facts.flights.get(key, []),
                            facts.uncertain(key, cfg.callsign_to_number(cs)), facts.history, facts.cutoff,
                            facts.visits.get(op, {}), cfg, coverage=rosters[op])
        for (d, _, secondary), e in zip(rows, ev):
            if secondary:
                target_counts.append((d, e["target"]))
            elif d is not None:
                d.slot_evidence = e
    for d, target in target_counts:
        d.slot_evidence["target"] = target
