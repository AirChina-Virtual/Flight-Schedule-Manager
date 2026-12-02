"""Read-only evidence about FR24 query coverage. A recent fetch and a covered day are separate facts."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from heapq import merge
from itertools import groupby
from operator import attrgetter
from typing import Iterable, NamedTuple

DAY = 86400


def wrong_target(row, kind, query):
    identity = row.get("registration" if kind == "reg" else "number")
    return bool(identity and identity != query)


def independent_source(source, reg):
    kind, _, query = (source or "").partition(":")
    return bool(query) and (kind == "board" or kind == "reg" and (not reg or reg == query))


def departure_bound(rows: Iterable[dict], at: int) -> int | None:
    """Oldest dated, already-due departure on a known history page. An undatable item breaks the boundary."""
    oldest = None
    for row in rows:
        ts = row.get("real_dep") or row.get("sched_dep")
        if not ts or ts <= 0:
            return None
        if ts <= at:
            oldest = ts if oldest is None else min(oldest, ts)
    return oldest


def union(intervals):
    out = []
    for a, b in sorted(intervals):
        if out and a <= out[-1][1] + 1:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        elif a <= b:
            out.append((a, b))
    return out


@dataclass(frozen=True, slots=True)
class FleetSnapshot:
    at: int
    total: int | None
    regs: frozenset[str]

    @property
    def complete(self):
        return bool(self.regs) and self.total == len(self.regs)


class Receipt(NamedTuple):
    dep: int
    callsign: str | None
    orig: str | None
    dest: str | None
    source: str
    at: int
    arr: int | None
    reg: str | None
    number: str | None


class Sighting(NamedTuple):
    cs: str
    number: str                  # empty = missing, changed, or not attributable to the original actual
    fid: str
    dep: int
    reg: str
    independent: bool
    identified: bool


def number_sighting(fid, dep, cs, number, reg, orig, dest, status, source, at, verified):
    if (not cs or not dep or dep <= 0 or at is not None and dep > at
            or (status or "").lower() in ("canceled", "cancelled", "diverted")):
        return None
    if orig and dest and orig == dest:
        return None
    known = len(orig or "") in (3, 4) and len(dest or "") in (3, 4)
    reg = (reg or "").upper()
    return Sighting(cs.upper(), (number or "").upper(), fid, dep, reg,
                    bool(known and verified and independent_source(source, reg)), known)


def _qualified_number(sightings):
    # For this callsign only, link all FR24 IDs and their observed (registration, takeoff)
    # aliases. A corrected takeoff can link two earlier samples even after the third arrived.
    number = None
    parent, times, independent = {}, {}, set()
    def root(fid):
        while fid in parent:
            p = parent[fid]
            if p in parent:
                parent[fid] = parent[p]
            fid = p
        return fid
    for s in sightings:
        if not s.identified:
            continue
        if not s.number or number is not None and s.number != number:
            return None
        number = s.number
        fid = s.fid or (s.dep, s.reg)
        peers = times.setdefault(s.dep, {})
        others = peers.values() if not s.reg else (peers.get(""), peers.get(s.reg))
        for other in others:
            if other is not None:
                a, b = root(other), root(fid)
                if a != b:
                    parent[a] = b
        peers[s.reg] = fid
        if s.independent:
            independent.add(fid)
    return number if len({root(f) for f in independent}) >= 3 else None


def qualified_numbers(rows, history, season, ledger=()):
    """Stream both sources by original callsign; retain identity aliases for just one callsign at a time."""
    receipts = history.receipts
    names = {}.setdefault
    def callsign(r):
        rec = receipts.get(r.get("id"))
        cs = ((rec.callsign if rec else r.get("callsign")) or "").upper()
        return names(cs, cs)
    def originals():
        for r in sorted(rows, key=callsign):
            fid = r.get("id")
            rec = receipts.get(fid)
            if rec:
                dep, cs, o, d, source, at, _, reg, number = rec
                good = (source, at) in history.sample_batches and (source, at) not in history.repeated_batches
            else:
                dep, cs, o, d = history.signature(r)
                source, at, reg, number = (r.get(k) for k in ("source","last_seen","registration","number"))
                good = True  # an original row supplied directly, not a coalesced store row
                if "first_seen" in r or "last_seen" in r:
                    single = at and at == r.get("first_seen") and at not in history.overlapping_batches
                    if not single:
                        number = None  # the number may have come from a later schedule-only response
                    good = single and (source, at) in history.sample_batches
            if dep and season[0] <= dep < season[1]:
                s = number_sighting(fid,dep,cs,number,reg,o,d,r.get("status_generic"),source,at,good)
                if s and s.identified:
                    yield s
    by_cs = attrgetter("cs")
    return {cs: n for cs, group in groupby(merge(originals(), ledger, key=by_cs), key=by_cs)
            if (n := _qualified_number(group))}


# Old R1 tables did not distinguish an unknown seeded from coalesced legacy rows from
# a raw numberless observation. Only IDs present before the R1 migration can be old seeds.
LEGACY_SEED = """number='' AND EXISTS (SELECT 1 FROM flight_rows f
    WHERE f.fr24_id=slot_number_sightings.fr24_id AND f.first_seen <=
        (SELECT max(fetched_at) FROM fetch_log WHERE id <=
          (SELECT CAST(value AS INTEGER) FROM meta WHERE key='slot_legacy_fetch_id')))"""


def receipt_number(fid,cs,rec,status):
    """None: cannot resolve this seed. Empty string: an identifiable raw flight explicitly had no number."""
    if fid.startswith("nid:") or (rec.callsign or "").upper()!=cs:
        return None
    observed = number_sighting(fid,rec.dep,cs,rec.number,rec.reg,rec.orig,rec.dest,status,rec.source,rec.at,True)
    return observed.number if observed and observed.identified else None


def number_ledger(db, history, season):
    fields = {r[1] for r in db.execute("PRAGMA table_info(slot_number_sightings)")}
    seed = "seed_unknown" if "seed_unknown" in fields else LEGACY_SEED
    for cs,num,fid,dep,reg,ind,identified,unknown,status in db.execute(f"""SELECT callsign,number,fr24_id,real_dep,
            reg,independent,identified,{seed},CASE WHEN number='' THEN
            (SELECT status_generic FROM flight_rows f WHERE f.fr24_id=slot_number_sightings.fr24_id) END
            FROM slot_number_sightings
            WHERE identified AND real_dep>=? AND real_dep<? ORDER BY callsign""",season):
        rec = history.receipts.get(fid) if unknown else None
        if (rec and season[0]<=rec.dep<season[1]
                and (rec.source,rec.at) in history.successful and (rec.source,rec.at) not in history.repeated_batches):
            replacement = receipt_number(fid,cs,rec,status)
            if replacement is not None:
                num = replacement
        yield Sighting(cs,num,fid,dep,reg,ind,identified)


@dataclass(slots=True)
class History:
    latest: dict[str, int] = field(default_factory=dict)
    intervals: dict[str, list[tuple[int, int]]] = field(default_factory=dict)
    successful: set[tuple[str, int]] = field(default_factory=set)
    snapshots: dict[str, list[FleetSnapshot]] = field(default_factory=dict)
    receipts: dict[str, Receipt] = field(default_factory=dict)
    # Explicit per-date attestations take precedence over the season's observed-number rule.
    targets: dict[tuple[tuple, int], tuple[str, ...]] = field(default_factory=dict)
    flight_sources: dict[str, tuple[str, ...]] = field(default_factory=dict)
    qualified_numbers: dict[str, str] = field(default_factory=dict)
    audit_season: tuple[int, int] | None = None
    overlapping_batches: set[int] = field(default_factory=set)
    repeated_batches: set[tuple[str, int]] = field(default_factory=set)
    sample_batches: set[tuple[str, int]] = field(default_factory=set)

    def proof(self, sources, start, end, cutoff, fresh_days):
        if not sources or any(s not in self.latest for s in sources):
            return None, False
        last = min(self.latest[s] for s in sources)
        ok = last >= cutoff - fresh_days * DAY and end <= cutoff and all(
            any(a <= start and b >= end for a, b in self.intervals.get(s, ())) for s in sources)
        return last, ok

    def positive_at(self, row):
        rid, source, at = row.get("id"), row.get("source"), row.get("last_seen")
        receipt = self.receipts.get(rid)
        if receipt:
            if receipt[:4] == self.signature(row) and (receipt.source, receipt.at) in self.successful:
                return receipt.at
            return None
        # A legacy row seen only once can't have inherited a real departure from an older batch.
        if at and at == row.get("first_seen") and (source, at) in self.successful:
            return at
        return None

    @staticmethod
    def signature(row):
        return (row.get("real_dep"), row.get("callsign"),
                row.get("origin_icao") or row.get("origin_iata"), row.get("dest_icao") or row.get("dest_iata"))


def read_history(db, rows, *, season=None):
    """Never migrate or write. Old rows are usable only when the exact, unique homepage batch survived."""
    h = History()
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    columns = {r[1] for r in db.execute("PRAGMA table_info(fetch_log)")}
    migrated = {"oldest_dep_ts", "has_more"} <= columns
    mark = db.execute("SELECT value FROM meta WHERE key='slot_legacy_fetch_id'").fetchone() if migrated else None
    legacy_end = int(mark[0]) if mark else 0
    bounds = "oldest_dep_ts" if migrated else "NULL"
    excluded = ({r[0] for r in db.execute("SELECT id FROM slot_unverified_fetch")}
                if "slot_unverified_fetch" in tables else set())
    batches, spans, logged_at, logged_batches = {}, defaultdict(list), set(), set()
    for i, k, q, at, sc, n, err, oldest in db.execute(
            f"SELECT id,kind,query,fetched_at,http_status,rows,error,{bounds} FROM fetch_log"):
        source = f"{k}:{q}"
        if k in ("reg", "board", "flight"):
            if at in logged_at:
                h.overlapping_batches.add(at)
            logged_at.add(at)
        old = not migrated or i <= legacy_end
        batch = (source, at)
        if batch in logged_batches:
            h.repeated_batches.add(batch)
        logged_batches.add(batch)
        success = not err and sc is not None and 200 <= sc < 300 and i not in excluded
        if old and k in ("flight", "reg"):
            # Same target and second twice cannot be split into the two original responses.
            batches[batch] = n if success and batch not in batches else 0
        if not success or old and not n:
            continue
        h.successful.add(batch)
        if n and k in ("reg", "board"):
            h.sample_batches.add(batch)
        h.latest[source] = max(at, h.latest.get(source, 0))
        if k in ("flight", "reg") and n and oldest and 0 < oldest <= at:
            spans[source].append((oldest, at))
    counts, earliest = defaultdict(int), {}
    for r in rows:
        batch = (r.get("source"), r.get("last_seen"))
        if batches.get(batch):
            counts[batch] += 1  # store rows are distinct by fr24_id
            dep = r.get("real_dep") or r.get("sched_dep")
            kind, query = batch[0].split(":", 1)
            if (not dep or r.get("first_seen") != batch[1] or wrong_target(r, kind, query)):
                # SQLite merges non-null fields across fetches. Only fields originating in
                # this one identifiable batch can establish its lower boundary.
                batches[batch] = 0
            elif 0 < dep <= batch[1]:
                earliest[batch] = min(dep, earliest.get(batch, dep))
    for batch, lower in earliest.items():
        if counts[batch] == batches[batch]:
            source, at = batch
            spans[source].append((lower, at))
    h.intervals = {s: union(xs) for s, xs in spans.items()}
    if "fleet_page_snapshots" in tables:
        import json
        for op, at, total, regs in db.execute("SELECT op,fetched_at,total,regs FROM fleet_page_snapshots ORDER BY fetched_at"):
            h.snapshots.setdefault(op, []).append(FleetSnapshot(at, total, frozenset(json.loads(regs))))
    if "slot_actual_receipts" in tables:
        h.receipts = {r[0]: Receipt(*r[1:]) for r in db.execute(
            "SELECT fr24_id,real_dep,callsign,orig,dest,source,fetched_at,real_arr,reg,number FROM slot_actual_receipts")}
    h.audit_season = season or (0, 0)
    if season:
        ledger = ()
        if "slot_number_sightings" in tables:
            ledger = number_ledger(db,h,season)
        h.qualified_numbers = qualified_numbers(rows, h, season, ledger)
    return h
