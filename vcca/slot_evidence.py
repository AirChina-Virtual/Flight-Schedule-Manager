"""C4 evidence only. Evaluate one route's competing schedules, then discard its dated occurrences."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import util_time as ut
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


@dataclass(frozen=True, slots=True)
class Movement:
    fid: str
    dep: int
    arr: int | None
    reg: str
    seen: int | None
    number: str = ""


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
                out.append(Occurrence(i, day, *ref, *own))
                plans = plans - {ref}
            for ref in sorted(plans):
                out.append(Occurrence(i, day, *ref, *(ref if not slot.rid else (None, None))))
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
        midnight = day*DAY-self.offset
        start = min(midnight, occ.ref-RADIUS)
        end = max(midnight+DAY-1, occ.ref+RADIUS)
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


def _banks(flights, th):
    """Cluster rounded, actual-only clock pairs; schedules never supply a mode or a count."""
    unit = th.real_time_round_min
    def minute(t):
        return (ut.round_ts(t, unit)//60) % 1440
    pairs = [(minute(f.dep), minute(f.arr)) if f.arr is not None else None for f in flights]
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
    start = min(w.start for w in ws)//DAY
    monday = start-_weekday(start)
    weeks = max(0, (horizon//DAY-monday)//7+1) if horizon else 0
    recent = cutoff-th.recent_window_days*DAY if cutoff else float("inf")
    fresh_after = (cutoff or 0)-th.fresh_max_days*DAY
    grid, sources, details, days = {}, {}, [], {}
    duplicates, moved_to, move_count = set(), set(), Counter()
    last_fetch = max((r.last or 0 for r in records), default=0)
    moved = [r for r in records if r.code=="M"]
    local_modes, local_counts = _banks([r.flight for r in moved],th)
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
            changes = {r.bank for r in current if r.code == "M"}
            if any(r.code == "F" for r in current):
                if any(r.code == "F" and r.flight.seen and r.flight.seen >= fresh_after for r in current):
                    state = "F"
            elif changes:
                if len(changes) == 1 and None not in changes and any(
                        r.flight.seen and r.flight.seen >= fresh_after for r in current):
                    state = "M"
                    moved_to.update(changes)
                    move_count.update(r.bank for r in flights if r.code == "M")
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
    bank_acts = local_counts.get(bank,0) if status=="moved" else counts.get(bank,0)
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


def evaluate_route(key, slots, flights, unsure, history, cutoff, visits, cfg, *, coverage=None, allocation=None):
    offset = cfg.plan_tz_offset_min*60
    horizon = cutoff or max((f.dep for f in flights), default=0)
    occs, plans = _expand(slots, horizon, offset)
    coverage = coverage or Coverage(history, visits, key[0], cfg, cutoff)
    available = set(range(len(flights)))
    claims, ambiguous = {}, set()
    target_counts = [defaultdict(Counter) for _ in slots]
    def count_target(row, wd, f):
        count = target_counts[row][str(wd)]
        count["acts"] += 1
        count["recent"] += int(bool(cutoff and flights[f].dep >= cutoff-cfg.thresholds.recent_window_days*DAY))
    for candidate in (False, True):
        if candidate:
            # Existing schedules have first claim. Target-only weekdays can use remaining
            # in-tolerance flights; retimes of an existing service use that very same claim below.
            scheduled = {(o.row, o.service) for o in occs}
            extra = [Occurrence(i, day, dep, arr, None, None)
                     for i,s in enumerate(slots) if s.target and not s.candidate
                     for day,(dep,arr) in s.target.occurrences(horizon, offset)
                     if (i, day) not in scheduled and any(w.active(dep) for w in
                                                          (s.plans if not s.rid and s.plans else (s.window,)))]
            added, _, used = match(extra, flights, available, cfg.thresholds.plan_attach, in_tolerance_only=True)
            for i,f in added.items():
                count_target(extra[i].row, _weekday(extra[i].ref//DAY), f)
                if allocation is not None:
                    allocation.claims[extra[i].row].append((extra[i].service, flights[f]))
                    allocation.target_only[extra[i].row].append((extra[i].service, flights[f]))
            available -= used
        group = [i for i,o in enumerate(occs) if slots[o.row].candidate == candidate]
        won, unclear, used = match([occs[i] for i in group], flights, available, cfg.thresholds.plan_attach)
        claims.update((group[i], f) for i,f in won.items())
        ambiguous.update(group[i] for i in unclear)
        available -= used
    # An owned flight belongs to its assigned service date, even if it crossed local midnight.
    owners = {f: i for i,f in claims.items()}
    if allocation is not None:
        allocation.remaining.extend(flights[f] for f in sorted(available)
                                    if cfg.season_start_ts <= flights[f].dep < cfg.season_end_ts)
        for f, i in owners.items():
            allocation.claims[occs[i].row].append((occs[i].service, flights[f]))
    eligible = [f for f,a in enumerate(flights) if f in owners or cfg.season_start_ts <= a.dep < cfg.season_end_ts]
    assigned, counts = _banks([flights[f] for f in eligible], cfg.thresholds)
    modes = dict(zip(eligible, assigned))
    actual_by_day, carried = defaultdict(set), defaultdict(dict)
    for f, flight in enumerate(flights):
        i = owners.get(f)
        service = (flight.dep+offset)//DAY
        if i is not None:
            occ = occs[i]
            service = occ.service
            s = slots[occ.row]
            if (s.rid and s.retained and occ.own is not None and flight.arr is not None
                    and (allocation is not None or s.target is None or s.target.on_service_day(service, offset) is not None)):
                carried[service][f] = {"vroute_id": s.rid, "flight": flight.fid}
        actual_by_day[service].add(f)
    uncertain_days = {occs[i].service for i in ambiguous}
    records = [[] for _ in slots]
    for i, o in enumerate(occs):
        s = slots[o.row]
        latest, proof, reason, target_reason = coverage.check(key, o)
        f = claims.get(i)
        if f is not None:
            flight = flights[f]
            if s.target:
                w = s.target
                t = w.on_service_day(o.service, offset)
                if (t is not None and (not s.rid or s.window.active(t))
                        and within(t, t+((w.arr-w.dep)%1440)*60, flight, cfg.thresholds.plan_attach)):
                    count_target(o.row, _weekday(t//DAY), f)
        if o.own is None:
            continue
        if f is not None:
            flight = flights[f]
            seen = max(latest or 0, flight.seen or 0) or None
            if flight.arr is None and abs(o.own-flight.dep) <= cfg.thresholds.plan_attach[0]*60:
                r = DayResult(o,"U",seen,flight=flight,reason="arrival_unknown")
            else:
                code = "F" if within(o.own, o.own_arr, flight, cfg.thresholds.plan_attach) else "M"
                r = DayResult(o,code,seen,flight=flight,bank=modes[f])
        elif i in ambiguous:
            r = DayResult(o,"U",latest,reason="ambiguous_assignment")
        elif o.service in uncertain_days or _possible(unsure, min(o.ref-RADIUS,o.service*DAY-offset),
                                                      max(o.ref+RADIUS,(o.service+1)*DAY-offset-1)):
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
