"""C4 evidence only. Evaluate one route's competing schedules, then discard its dated occurrences."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, timedelta

from . import util_time as ut
from .fr24_clock import bank_times
from .slot_history import DAY
from .slot_matching import RADIUS, match, within


def _weekday(day):
    return (day + 3) % 7  # 1970-01-01 was Thursday


def _date(day):
    return (date(1970, 1, 1) + timedelta(days=day)).isoformat()


@dataclass(frozen=True, slots=True)
class Window:
    dep: int | None  # UTC minutes, not local wall time
    arr: int | None
    days: frozenset[int]
    start: int
    end: int  # exclusive
    periods: tuple[tuple[int, int], ...] = ()  # disjoint paired plan periods; otherwise [start,end)

    def active(self, t):
        return self.start <= t < self.end and (not self.periods or any(a <= t < b for a,b in self.periods))

    def on_service_day(self, service, offset):
        """Return this schedule's UTC departure on a local date, if the window operates."""
        if self.dep is None or self.arr is None:
            return None
        day = service - (self.dep*60+offset)//DAY
        t = day*DAY+self.dep*60
        return t if _weekday(day) in self.days and self.active(t) else None

    def occurrences(self, until, offset):
        """One absolute UTC pair per local service date for this effective timetable."""
        if self.dep is None or self.arr is None:
            return
        for day in range(self.start//DAY, min(until, self.end-1)//DAY+1):
            dep = day*DAY + self.dep*60
            if _weekday(day) in self.days and self.active(dep) and dep <= until:
                yield (dep+offset)//DAY, (dep, dep + ((self.arr-self.dep) % 1440)*60)


@dataclass(frozen=True, slots=True)
class Slot:
    rid: str | None
    window: Window
    plans: tuple[Window, ...] = ()
    candidate: bool = False
    retained: bool = True
    target: Window | None = None
    positive_window: Window | None = None  # promoted single-day plan: existing ID's actuals, never negative coverage


@dataclass(frozen=True, slots=True)
class Movement:
    fid: str
    dep: int
    arr: int | None
    reg: str
    seen: int | None
    number: str = ""
    sched_dep: int | None = None
    sched_arr: int | None = None  # validated published arrival, on the correct UTC date
    admitted: tuple[int,int] | None = None  # original UTC occurrence proven by departure alone
    projected_arr: int | None = None  # scheduled takeoff + observed duration, not a published timetable

    @property
    def clock_dep(self):
        return self.sched_dep if self.sched_dep is not None else self.dep

    @property
    def clock_arr(self):
        return (self.sched_arr or self.projected_arr) if self.sched_dep is not None else self.arr


@dataclass(frozen=True, slots=True)
class Undated:
    """A real or suspected movement without takeoff time. A known landing bounds it from above."""
    latest: int | None


def _possible(times, lo, hi):
    for t in times:
        if isinstance(t, Undated):
            if t.latest is None or lo <= t.latest:
                return True
        elif t is None or lo <= t <= hi:
            return True
    return False


@dataclass(slots=True)
class Occurrence:
    row: int
    service: int
    ref: int             # pairing reference (effective plan preferred)
    ref_arr: int
    own: int | None      # displayed original UTC occurrence; None for an off-library-day plan
    own_arr: int | None
    library: bool = False
    positive_only: bool = False

    def anchors(self):
        if self.library and (self.own,self.own_arr)!=(self.ref,self.ref_arr):
            return ((self.own,self.own_arr),(self.ref,self.ref_arr))
        return ((self.ref,self.ref_arr),)

    def interval(self, offset):
        midnight = self.service*DAY-offset
        anchors = self.anchors()
        return min(midnight,min(t for t,_ in anchors)-RADIUS), max(midnight+DAY-1,max(t for t,_ in anchors)+RADIUS)


def _expand(slots, cutoff, offset):
    out, planned = [], defaultdict(set)
    for i, slot in enumerate(slots):
        by_service = defaultdict(set)
        for p in slot.plans:
            for service, pair in p.occurrences(cutoff, offset):
                by_service[service].add(pair)
                planned[service].add(pair)
        lib = dict(slot.window.occurrences(cutoff, offset)) if slot.rid or not slot.plans else {}
        for day in sorted(lib.keys() | by_service.keys()):
            own, plans = lib.get(day), by_service.get(day, set())
            if own:
                ref = min(plans, key=lambda p: (abs(p[0]-own[0]), abs(p[1]-own[1]), p)) if plans else own
                out.append(Occurrence(i, day, *ref, *own, library=bool(slot.rid)))
                plans = plans - {ref}
            for ref in sorted(plans):
                out.append(Occurrence(i, day, *ref, *(ref if not slot.rid else (None, None))))
        if slot.positive_window:
            for day,pair in slot.positive_window.occurrences(cutoff,offset):
                if day not in lib:
                    out.append(Occurrence(i, day, *pair, *pair, library=True, positive_only=True))
    return out, planned


def _intersect(a, b):
    i = j = 0
    overlap = []
    while i < len(a) and j < len(b):
        start, end = max(a[i][0], b[j][0]), min(a[i][1], b[j][1])
        if start <= end:
            overlap.append((start, end))
        if a[i][1] <= b[j][1]:
            i += 1
        else:
            j += 1
    return overlap


class Coverage:
    """Share fleet membership by operator/service date, and intersect each roster's histories just once."""
    def __init__(self, history, visits, op, cfg, cutoff):
        self.history, self.visits, self.cfg, self.cutoff = history, visits, cfg, cutoff
        self.offset = cfg.plan_tz_offset_min*60
        self.snapshots = [((s.at+self.offset)//DAY, s.regs) for s in history.snapshots.get(op, ()) if s.complete]
        self.members, self.rosters = {}, {}

    def fleet(self, day):
        if day not in self.members:
            regs = set()
            for d, fleet in self.snapshots:
                if abs(day-d) <= self.cfg.fetch.fleet_page_every_days:
                    regs.update(fleet)
            if regs:
                for d in range(day-7, day+8):
                    regs.update(self.visits.get(d, ()))
            key = frozenset(regs)
            if key not in self.rosters:
                sources = ["reg:"+r for r in sorted(regs)]
                last, reason = None, "no_complete_fleet_snapshot"
                spans = []
                if sources:
                    if all(s in self.history.latest for s in sources):
                        last = min(self.history.latest[s] for s in sources)
                        spans = self.history.intervals.get(sources[0], ())
                        for s in sources[1:]:
                            if not spans:
                                break
                            spans = _intersect(spans, self.history.intervals.get(s, ()))
                        reason = "coverage_insufficient"
                    else:
                        reason = "member_history_missing"
                self.rosters[key] = (last, spans, reason)
            self.members[day] = self.rosters[key]
        return self.members[day]

    def check(self, key, occ):
        if self.cutoff is None:
            return None, None, "cutoff_unknown", "cutoff_unknown"
        day = occ.service
        start,end = occ.interval(self.offset)
        limit = self.cfg.thresholds.fresh_max_days
        target = self.history.targets.get((key, day), self.history.flight_sources.get(key[1], ()))
        tl, tok = self.history.proof(target, start, end, self.cutoff, limit)
        fl, spans, reason = self.fleet(day)
        latest = max(tl or 0, fl or 0) or None
        if end > self.cutoff:
            return latest, None, "window_open", "window_open"
        if tok:
            return latest, "target", None, None
        if fl and fl >= self.cutoff-limit*DAY and any(a <= start and b >= end for a,b in spans):
            return latest, "fleet", None, None
        if fl and fl < self.cutoff-limit*DAY:
            reason = "source_stale"
        target_reason = ("target_identity_unproven" if not target else "target_history_missing" if tl is None
                         else "source_stale" if tl < self.cutoff-limit*DAY else "coverage_insufficient")
        return latest, None, reason, target_reason


def _diff(a, b):
    return abs((a-b+720)%1440-720)


def bank_pair(f, th):
    if f.clock_arr is None:
        return None
    return tuple(t//60%1440 for t in bank_times(f.sched_dep,f.dep,f.clock_arr,th.real_time_round_min))


def projected_members(bank, flights, th, *, at_clock=False):
    """Flights with inferred arrivals only, at the proposed clock or across its whole cluster."""
    dep,arr = ut.parse_hhmm(bank.mode_dep),ut.parse_hhmm(bank.mode_arr)
    members = []
    for f in flights:
        pair = bank_pair(f,th)
        if pair is None:
            continue
        dd,da = _diff(dep,pair[0]),_diff(arr,pair[1])
        close = max(dd,da)<=th.time_tolerance_min if at_clock else th.bank_merge_ok(dd,da)
        if close:
            if f.projected_arr is None:
                return []
            members.append(f)
    return members


def _banks(flights, th):
    """Cluster only actual flights. Preserve scheduled minutes; round observed clocks on fallback."""
    pairs = [bank_pair(f,th) for f in flights]
    modes, assignment, counts = [], {}, Counter()
    for pair, n in sorted(Counter(p for p in pairs if p is not None).items(), key=lambda x: (-x[1], x[0])):
        def distance(m):
            return _diff(pair[0], m[0]), _diff(pair[1], m[1])
        near = [m for m in modes if th.bank_merge_ok(*distance(m))]
        mode = min(near, key=lambda m: (sum(distance(m)), m)) if near else pair
        if not near:
            modes.append(mode)
        counts[mode] += n
        assignment[pair] = mode
    return [assignment.get(p) for p in pairs], counts


def _label(pair):
    return "-".join(ut.fmt_hm(m) for m in pair) if pair else None


def scheduled_move(records, th, *, published_only=False):
    """One scheduled departure band, one supported arrival. A timetable transition needs published pairs."""
    if any(r.flight.sched_dep is None or r.flight.clock_arr is None
           or published_only and r.flight.sched_arr is None for r in records):
        return None
    return observed_bank([bank_pair(r.flight,th) for r in records],th)


def observed_bank(pairs, th):
    """Select an observed pair with one departure band and no competing supported arrival."""
    dep_tol,arr_tol = th.plan_attach
    def hits(b):
        return {i for i,(d,a) in enumerate(pairs) if _diff(d,b[0])<=dep_tol and _diff(a,b[1])<=arr_tol}
    supported = {b:hits(b) for b in set(pairs)}
    supported = {b:idx for b,idx in supported.items() if len(idx)>=th.time_override_min_acts}
    centers = [b for b,idx in supported.items() if all(_diff(d,b[0])<=dep_tol for d,_ in pairs)
               and all(idx & other for other in supported.values())]
    return min(centers,key=lambda b:(-len(supported[b]),sum(_diff(d,b[0]) for d,_ in pairs),b),default=None)


def _proof(values):
    values = set(values) - {None}
    return next(iter(values)) if len(values) == 1 else ("mixed" if values else None)


@dataclass(slots=True)
class DayResult:
    occ: Occurrence
    code: str
    last: int | None
    flight: Movement | None = None
    bank: tuple | None = None
    proof: str | None = None
    reason: str | None = None
    covered_by: list | None = None
    target_reason: str | None = None
    fleet_reason: str | None = None
    covered: bool = False


_UNRESOLVED = {"ambiguous_assignment", "unresolved_flight", "arrival_unknown", "unassigned_service_flight",
               "multiple_planned_times"}


def _summarize(slot, records, cutoff, horizon, counts, cfg):
    th = cfg.thresholds
    ws = slot.plans if not slot.rid and slot.plans else (slot.window,)
    weekdays = set().union(*(w.days for w in ws))
    start = min(min(w.start for w in ws), min((r.occ.own for r in records),default=ws[0].start))//DAY
    monday = start-_weekday(start)
    weeks = max(0, (horizon//DAY-monday)//7+1) if horizon else 0
    recent = cutoff-th.recent_window_days*DAY if cutoff else float("inf")
    fresh_after = (cutoff or 0)-th.fresh_max_days*DAY
    grid, sources, details, days = {}, {}, [], {}
    duplicates, moved_to, move_count = set(), set(), Counter()
    last_fetch = max((r.last or 0 for r in records), default=0)
    moved = [r for r in records if r.code=="M"]
    local_modes, _ = _banks([r.flight for r in moved],th)
    for r,mode in zip(moved,local_modes):
        r.bank = mode  # Only this slot's owned offsets can determine its retime.
    if slot.window.dep is not None and slot.window.arr is not None:
        dd, aa = slot.window.dep, slot.window.arr
        near = [b for b in counts if _diff(b[0], dd) <= th.plan_attach[0] and _diff(b[1], aa) <= th.plan_attach[1]]
        bank = min(near, key=lambda b: (_diff(b[0],dd)+_diff(b[1],aa), -counts[b], b), default=None)
    else:
        bank = None
    by_weekday, actuals = defaultdict(dict), defaultdict(list)
    for r in records:
        day = r.occ.own//DAY
        wd, wi = _weekday(day), (day-monday)//7
        if r.code in ("F", "M"):
            actuals[wd].append(r)
        if wi in by_weekday[wd] and not (r.code == by_weekday[wd][wi].code == "F"):
            r = DayResult(r.occ, "U", r.last, reason="multiple_planned_times")
        by_weekday[wd][wi] = r
    for wd in sorted(weekdays):
        k = str(wd)
        entries = by_weekday[wd]
        codes, p = ["."]*weeks, ["."]*weeks
        for wi, r in sorted(entries.items()):
            codes[wi] = r.code
            if r.proof:
                p[wi] = r.proof[0]
            x = {"weekday": wd, "week": wi}
            if r.code == "U":
                x["reason"] = r.reason
                if r.target_reason:
                    x["target_reason"] = r.target_reason
                if r.fleet_reason:
                    x["fleet_reason"] = r.fleet_reason
                if r.flight:
                    x["flight"] = r.flight.fid
            elif r.code == "M":
                x.update(flight=r.flight.fid, bank=_label(r.bank))
            elif r.code == "D":
                x["covered_by"] = r.covered_by
            else:
                continue
            details.append(x)
        if not weeks or codes != ["F"]*weeks:
            grid[k] = "".join(codes)
        if any(c != "." for c in p):
            sources[k] = "".join(p)
        values = list(entries.values())
        flights = actuals[wd]
        current = [r for r in flights if r.flight.dep >= recent]
        due = [r for r in values if r.occ.own >= recent]
        resolved = [r for r in values if r.code != "U" or r.reason in _UNRESOLVED]
        a = [r for r in values if r.code == "A"]
        used, state = [], "U"
        fresh = cutoff and any(r.last and r.last >= fresh_after for r in values)
        if fresh:
            # Old F days stay in the strip. If an observed timetable then changes
            # and the last two services both fly the new timetable, judge the new run.
            evidence = current
            on = [r for r in current if r.code=="F"]
            if on and len(current)-len(on)>=th.time_override_min_acts:
                last_on = max(on,key=lambda r:r.flight.clock_dep)
                later = [r for r in current if r.flight.clock_dep>last_on.flight.clock_dep]
                if (last_on.flight.sched_dep is not None
                        and len(later)>=th.time_override_min_acts and scheduled_move(later,th,published_only=True) is not None):
                    evidence = later
            changes = {r.bank for r in evidence if r.code == "M"}
            if any(r.code == "F" for r in evidence):
                if any(r.code == "F" and r.flight.seen and r.flight.seen >= fresh_after for r in current):
                    state = "F"
            elif changes:
                dest = next(iter(changes)) if len(changes)==1 else None
                # The clustering tolerance can merge two repeatable arrival times. A single
                # import target must also fit the narrower evidence tolerance.
                if dest is None or any(r.flight.clock_arr is not None and r.flight.sched_dep is not None and
                        (_diff(r.flight.clock_dep//60%1440,dest[0])>th.plan_attach[0] or
                         _diff(r.flight.clock_arr//60%1440,dest[1])>th.plan_attach[1]) for r in evidence):
                    dest = scheduled_move(evidence,th)
                if dest is not None and any(r.flight.seen and r.flight.seen >= fresh_after for r in evidence):
                    state = "M"
                    moved_to.add(dest)
                    move_count[dest] += sum(r.code=="M" and r.flight.clock_arr is not None
                        and _diff(r.flight.clock_dep//60%1440,dest[0])<=th.plan_attach[0]
                        and _diff(r.flight.clock_arr//60%1440,dest[1])<=th.plan_attach[1] for r in flights)
            elif resolved and all(r.code == "D" for r in resolved):
                state, used = "D", resolved
                duplicates.update(r.occ.service for r in used)
            elif any(r.code == "F" for r in flights) and due and all(r.code in ("A","D") for r in due):
                state, used = "S", due
            elif len({r.occ.service for r in a}) >= th.absent_min_weeks and not flights and not any(
                    r.reason in _UNRESOLVED for r in values):
                state, used = "A", a
        days[k] = dict(s=state, acts=len(flights), recent=len(current),
                       last=_date(max(r.flight.dep for r in flights)//DAY) if flights else None,
                       proof=_proof(r.proof for r in used))
        covered_unknown = sum(r.code=="U" and r.covered for r in values)
        if covered_unknown:
            days[k]["covered_unknown"] = covered_unknown
    states = {day["s"] for day in days.values()}
    status = "unknown"
    if "F" in states:
        status = "flown"
    elif states == {"D"} and len(duplicates) >= th.absent_min_weeks:
        status = "duplicate"
    elif states == {"M"} and len(moved_to) == 1 and move_count[next(iter(moved_to))] >= th.time_override_min_acts:
        status, bank = "moved", next(iter(moved_to))
    elif states == {"A"}:
        status = "absent"
    elif "S" in states and states <= {"S","A"}:
        status = "stopped"
    proof = _proof(day["proof"] for day in days.values()) if status in ("duplicate","stopped","absent") else None
    bank_acts = move_count[bank] if status=="moved" else counts.get(bank,0)
    result = dict(status=status, bank=_label(bank), bank_acts=bank_acts, fresh=bool(
        cutoff and last_fetch and last_fetch >= fresh_after), last_fetch=_date(last_fetch//DAY) if last_fetch else None,
        days=days, proof=proof, week0=_date(monday), weeks=weeks, daily=grid, daily_proof=sources, exceptions=details)
    return result


@dataclass
class Allocation:
    """Short-lived, exclusive claims for one key; never serialized with the report."""
    claims: dict = field(default_factory=lambda: defaultdict(list))  # row -> [(service date, Movement)]
    remaining: list = field(default_factory=list)
    target_only: dict = field(default_factory=lambda: defaultdict(list))
    unsettled: list = field(default_factory=list)  # contested departures relevant to remaining FR24 candidates


def departure_claims(occs, flights, incomplete, residual, occupied, cfg):
    """Resolve departures without an arrival after full clock pairs expose independent extra services."""
    from bisect import bisect_left, bisect_right
    th = cfg.thresholds
    entries = sorted((dep,i,arr) for i,o in enumerate(occs) for dep,arr in o.anchors())
    times = [p[0] for p in entries]
    modes,_ = _banks([flights[f] for f in residual],th)
    extra = {(b,((flights[f].clock_dep-b[0]*60+DAY//2)//DAY+3)%7)
             for f,b in zip(residual,modes) if b}
    possible, unclear, reserved = defaultdict(list), set(), set()
    for f in incomplete:
        t = flights[f].clock_dep
        radius = th.plan_attach[0]*60
        near = defaultdict(list)
        for dep,i,arr in entries[bisect_left(times,t-radius):bisect_right(times,t+radius)]:
            near[i].append((dep,arr))
        extras = [b for b,wd in extra if ((t-b[0]*60+DAY//2)//DAY+3)%7==wd
                  and _diff(t//60%1440,b[0])<=th.plan_attach[0]]
        if near or len(extras)>1:
            reserved.add(f)
        if len(near)==1 and not extras:
            i, pairs = next(iter(near.items()))
            if i not in occupied:
                own = (occs[i].own,occs[i].own_arr)
                possible[i].append((f,own if own in pairs else min(pairs,key=lambda p:abs(t-p[0]))))
        elif near or len(extras)>1:
            unclear.update(near)
        elif not extras:
            far = {i for _,i,_ in entries[bisect_left(times,t-RADIUS):bisect_right(times,t+RADIUS)]
                   if not occs[i].positive_only}
            if far:
                unclear.update(far)
                reserved.add(f)
    won = {}
    for i,options in possible.items():
        if len(options)==1 and i not in unclear:
            won[i] = options[0]
        else:
            unclear.add(i)
    return won, unclear, reserved


def assign_complete(slots, occs, extra, flights, complete, tolerance, fixed=()):
    available = set(complete)
    claims, ambiguous = {}, set()
    for candidate in (False, True):
        if candidate:
            idx = [i for i in range(len(extra)) if len(occs)+i not in fixed]
            tmp, _, used = match([extra[i] for i in idx], flights, available, tolerance, in_tolerance_only=True)
            added = {idx[i]:f for i,f in tmp.items()}
            available -= used
        group = [i for i,o in enumerate(occs) if slots[o.row].candidate == candidate and i not in fixed]
        won, unclear, used = match([occs[i] for i in group], flights, available, tolerance)
        claims.update((group[i], f) for i,f in won.items())
        ambiguous.update(group[i] for i in unclear)
        available -= used
    return claims, ambiguous, added, available


def evaluate_route(key, slots, flights, unsure, history, cutoff, visits, cfg, *, coverage=None, allocation=None):
    offset = cfg.plan_tz_offset_min*60
    horizon = cutoff or max((f.dep for f in flights), default=0)
    occs, plans = _expand(slots, horizon, offset)
    coverage = coverage or Coverage(history, visits, key[0], cfg, cutoff)
    scheduled = {(o.row,o.service) for o in occs}
    extra = [Occurrence(i,day,dep,arr,dep,arr,library=bool(s.rid and
                        (s.target.dep,s.target.arr)==(s.window.dep,s.window.arr)))
             for i,s in enumerate(slots) if s.target and not s.candidate
             for day,(dep,arr) in s.target.occurrences(horizon,offset)
             if (i,day) not in scheduled and any(w.active(dep) for w in
                                                 (s.plans if not s.rid and s.plans else (s.window,)))]
    incomplete = [i for i,f in enumerate(flights) if f.clock_arr is None]
    complete = [i for i,f in enumerate(flights) if f.clock_arr is not None]
    tolerance = cfg.thresholds.plan_attach
    claims,ambiguous,added,available = assign_complete(slots,occs,extra,flights,complete,tolerance)
    admitted = {}
    if incomplete:
        n = len(occs)
        # A global optimum using only complete pairs may have put an off-time flight on this ID.
        # A uniquely on-time departure wins instead; return the displaced flight to the matching graph.
        on_time = {i for i,f in claims.items() if within(*occs[i].anchors()[0],flights[f],tolerance,
                                                         library=occs[i].library)}
        won,unclear,reserved = departure_claims(occs+extra,flights,incomplete,sorted(available),
                                               on_time|ambiguous|{n+i for i in added},cfg)
        # A complete match at a paired plan time only yields to the ID's original clock.
        won = {i:(f,p) for i,(f,p) in won.items() if i not in claims or p==occs[i].anchors()[0]
               or not within(occs[i].ref,occs[i].ref_arr,flights[claims[i]],tolerance)}
        if any(i in claims for i in won):
            claims,ambiguous,added,available = assign_complete(slots,occs,extra,flights,complete,tolerance,won)
            # Only genuinely released flights can establish a rival extra bank. An M
            # still owned by another occurrence is not a second service on this weekday.
            checked,contested,more = departure_claims(occs+extra,flights,incomplete,sorted(available),
                                                      claims.keys()|ambiguous|{n+i for i in added},cfg)
            won = {i:v for i,v in won.items() if checked.get(i)==v}
            unclear.update(contested)
            reserved.update(more)
        ambiguous.update(i for i in unclear if i<n and i not in claims)
        for i,(f,pair) in won.items():
            admitted[f] = replace(flights[f],admitted=pair)
            if i<n:
                claims[i] = f
            else:
                added[i-n] = f
        if allocation is not None:
            allocation.unsettled.extend(flights[f].clock_dep for f in reserved if f not in admitted)
        available.update(set(incomplete)-reserved)
    target_counts = [defaultdict(Counter) for _ in slots]
    def count_target(row, wd, f):
        count = target_counts[row][str(wd)]
        count["acts"] += 1
        count["recent"] += int(bool(cutoff and flights[f].dep >= cutoff-cfg.thresholds.recent_window_days*DAY))
    for i,f in added.items():
        o = extra[i]
        count_target(o.row,_weekday(o.ref//DAY),f)
        if allocation is not None:
            pair = (o.service,admitted.get(f,flights[f]))
            allocation.claims[o.row].append(pair)
            allocation.target_only[o.row].append(pair)
    # An owned flight belongs to its assigned service date, even if it crossed local midnight.
    owners = {f: i for i,f in claims.items()}
    if allocation is not None:
        allocation.remaining.extend(flights[f] for f in sorted(available)
                                    if cfg.season_start_ts <= flights[f].clock_dep < cfg.season_end_ts)
        for f, i in owners.items():
            allocation.claims[occs[i].row].append((occs[i].service, admitted.get(f,flights[f])))
    eligible = [f for f,a in enumerate(flights) if f in owners or cfg.season_start_ts <= a.clock_dep < cfg.season_end_ts]
    assigned, counts = _banks([flights[f] for f in eligible], cfg.thresholds)
    modes = dict(zip(eligible, assigned))
    actual_by_day, carried = defaultdict(set), defaultdict(dict)
    for f, flight in enumerate(flights):
        i = owners.get(f)
        service = (flight.clock_dep+offset)//DAY
        if i is not None:
            occ = occs[i]
            service = occ.service
            s = slots[occ.row]
            if (s.rid and s.retained and occ.own is not None and (flight.clock_arr is not None or f in admitted)
                    and (allocation is not None or s.target is None or s.target.on_service_day(service, offset) is not None)):
                carried[service][f] = {"vroute_id": s.rid, "flight": flight.fid}
        actual_by_day[service].add(f)
    uncertain_days = {occs[i].service for i in ambiguous}
    records = [[] for _ in slots]
    for i, o in enumerate(occs):
        s = slots[o.row]
        f = claims.get(i)
        if o.positive_only and f is None:
            continue
        latest, proof, reason, target_reason = coverage.check(key, o)
        if f is not None:
            flight = admitted.get(f,flights[f])
            if s.target:
                w = s.target
                t = w.on_service_day(o.service, offset)
                if (t is not None and (not s.rid or s.window.active(t))
                        and within(t, t+((w.arr-w.dep)%1440)*60, flight, tolerance,
                                   library=bool(s.rid and (w.dep,w.arr)==(s.window.dep,s.window.arr)))):
                    count_target(o.row, _weekday(t//DAY), f)
        if o.own is None:
            continue
        if f is not None:
            flight = admitted.get(f,flights[f])
            seen = max(latest or 0, flight.seen or 0) or None
            if flight.clock_arr is None and flight.admitted != (o.own,o.own_arr):
                r = DayResult(o,"U",seen,flight=flight,reason="arrival_unknown")
            else:
                code = "F" if within(o.own,o.own_arr,flight,tolerance,library=o.library) else "M"
                r = DayResult(o,code,seen,flight=flight,bank=modes[f])
        elif i in ambiguous:
            r = DayResult(o,"U",latest,reason="ambiguous_assignment")
        elif o.service in uncertain_days or _possible(unsure,*o.interval(offset)):
            r = DayResult(o,"U",latest,reason="unresolved_flight")
        elif not proof:
            r = DayResult(o,"U",latest,reason=reason)
        elif not actual_by_day[o.service] or len(actual_by_day[o.service]) < len(plans[o.service]):
            r = DayResult(o,"A",latest,proof=proof)
        elif actual_by_day[o.service] == carried[o.service].keys():
            r = DayResult(o,"D",latest,proof=proof,covered_by=list(carried[o.service].values()))
        else:
            r = DayResult(o,"U",latest,reason="unassigned_service_flight")
        r.covered = proof is not None
        if r.code=="U" and not proof:
            r.target_reason = target_reason
            if reason!=r.reason:
                r.fleet_reason = reason
        records[o.row].append(r)
    result = []
    for i,s in enumerate(slots):
        e = _summarize(s, records[i], cutoff, horizon, counts, cfg)
        if s.target:
            e["target"] = {"dep": ut.fmt_hm(s.target.dep), "arr": ut.fmt_hm(s.target.arr),
                           "days": {str(wd): dict(acts=target_counts[i][str(wd)]["acts"],
                                                  recent=target_counts[i][str(wd)]["recent"])
                                    for wd in sorted(s.target.days)}}
        result.append(e)
    return result
