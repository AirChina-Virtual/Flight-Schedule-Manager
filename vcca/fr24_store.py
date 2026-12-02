"""SQLite FR24 cache ``$VCCA_HOME/cache/fr24_cache.db`` (plan 6.4; step 3) — the only FR24 cache.

Schema (SCHEMA_VERSION 1; created by ``FR24Store.init_schema``):

  flight_rows(fr24_id TEXT PRIMARY KEY, number, callsign, airline_icao, reg, ac_code,
              orig_icao, orig_iata, dest_icao, dest_iata,
              sched_dep INT, sched_arr INT, real_dep INT, real_arr INT,
              status_generic, status_live INT, status_text,
              first_seen INT, last_seen INT, source TEXT)
      -- upsert by fr24_id; rows without an FR24 id get a synthetic id
      --   'nid:' + sha1(callsign|number|orig|dest|sched_dep)[:16]   (see ``synthetic_id``)
      -- history accumulates: rows are never deleted by a fetch
  fetch_log(id INTEGER PRIMARY KEY, query, kind, fetched_at INT, http_status INT, rows INT, error TEXT)
  targets(query, kind, priority, last_ok_at INT, last_state, reason, PRIMARY KEY(query, kind))
  airport_info(icao PRIMARY KEY, iata, name)
  search_queries(query PRIMARY KEY, payload TEXT, fetched_at INT)   -- aux: search index (by_query)
  meta(key PRIMARY KEY, value)         -- schema_version, last_deep_scan_at, ...

Merge rule (``upsert_rows``): a row seen at ``seen_at >= last_seen`` overwrites every column with its non-null
values (and takes over ``source``); an older observation only fills NULL columns. ``first_seen`` = min,
``last_seen`` = max. Empty strings are stored as NULL.

Row dicts returned by ``iter_rows`` use the ``fr24_client.FlightRow`` keys (``id`` = fr24_id) plus
``first_seen``, ``last_seen``, ``source``; absent strings/timestamps are ``None``,
``status_live`` is bool/None.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Iterator

from .models import Priority, TargetKind, TargetState
from .slot_history import LEGACY_SEED, Receipt, number_sighting, receipt_number

if TYPE_CHECKING:
    from .config import Config

SCHEMA_VERSION = 1

# FlightRow key -> flight_rows column
ROW_COLS: dict[str, str] = {
    "number": "number", "callsign": "callsign", "airline_icao": "airline_icao", "registration": "reg",
    "aircraft_code": "ac_code", "origin_icao": "orig_icao", "origin_iata": "orig_iata",
    "dest_icao": "dest_icao", "dest_iata": "dest_iata",
    "sched_dep": "sched_dep", "sched_arr": "sched_arr", "real_dep": "real_dep", "real_arr": "real_arr",
    "status_generic": "status_generic", "status_live": "status_live", "status_text": "status_text",
}
_DATA_COLS = tuple(ROW_COLS.values())
_ALL_COLS = ("fr24_id",) + _DATA_COLS + ("first_seen", "last_seen", "source")
_ROW_KEYS = ("id", *ROW_COLS, "first_seen", "last_seen", "source")
_ROW_INDEX = {k: i for i, k in enumerate(_ROW_KEYS)}


class _BuildRow(Mapping):
    """A read-only build snapshot. All rows share one column index instead of a dict per flight."""
    __slots__ = ("values_tuple",)

    def __init__(self, values):
        self.values_tuple = values

    def __getitem__(self, key):
        return self.values_tuple[_ROW_INDEX[key]]

    def get(self, key, default=None):
        i = _ROW_INDEX.get(key)
        return default if i is None else self.values_tuple[i]

    def __iter__(self):
        return iter(_ROW_KEYS)

    def __len__(self):
        return len(_ROW_KEYS)

_UPPER_KEYS = {"number", "callsign", "airline_icao", "registration", "aircraft_code",
               "origin_icao", "origin_iata", "dest_icao", "dest_iata"}
_TS_KEYS = {"sched_dep", "sched_arr", "real_dep", "real_arr"}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS flight_rows(
    fr24_id TEXT PRIMARY KEY, number TEXT, callsign TEXT, airline_icao TEXT, reg TEXT, ac_code TEXT,
    orig_icao TEXT, orig_iata TEXT, dest_icao TEXT, dest_iata TEXT,
    sched_dep INTEGER, sched_arr INTEGER, real_dep INTEGER, real_arr INTEGER,
    status_generic TEXT, status_live INTEGER, status_text TEXT,
    first_seen INTEGER, last_seen INTEGER, source TEXT);
CREATE INDEX IF NOT EXISTS ix_rows_number ON flight_rows(number);
CREATE INDEX IF NOT EXISTS ix_rows_callsign ON flight_rows(callsign);
CREATE INDEX IF NOT EXISTS ix_rows_reg ON flight_rows(reg);
CREATE INDEX IF NOT EXISTS ix_rows_sched_dep ON flight_rows(sched_dep);
CREATE TABLE IF NOT EXISTS fetch_log(
    id INTEGER PRIMARY KEY, query TEXT, kind TEXT, fetched_at INTEGER, http_status INTEGER, rows INTEGER, error TEXT);
CREATE INDEX IF NOT EXISTS ix_fetch_log_q ON fetch_log(query, kind, fetched_at);
CREATE TABLE IF NOT EXISTS targets(
    query TEXT, kind TEXT, priority TEXT, last_ok_at INTEGER, last_state TEXT, reason TEXT,
    PRIMARY KEY(query, kind));
CREATE TABLE IF NOT EXISTS airport_info(icao TEXT PRIMARY KEY, iata TEXT, name TEXT);
CREATE TABLE IF NOT EXISTS search_queries(query TEXT PRIMARY KEY, payload TEXT, fetched_at INTEGER);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
"""

_BATCH = 2000

_RESOLVE_SEED = """UPDATE slot_number_sightings SET number=?,seed_unknown=0
    WHERE callsign=? AND fr24_id=? AND seed_unknown=1"""

_NUMBER_UPSERT = """INSERT INTO slot_number_sightings AS old
    (callsign,number,fr24_id,real_dep,reg,independent,identified,seed_unknown) VALUES (?,?,?,?,?,?,?,?)
    ON CONFLICT(callsign,fr24_id,real_dep) DO UPDATE SET
    number=CASE WHEN old.seed_unknown OR excluded.seed_unknown OR old.number=excluded.number
                THEN old.number ELSE '' END,
    reg=coalesce(nullif(excluded.reg,''),old.reg), independent=max(old.independent,excluded.independent),
    identified=max(old.identified,excluded.identified)"""


@dataclass(slots=True)
class UpsertStats:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0

    def add(self, o: "UpsertStats") -> None:
        self.inserted += o.inserted
        self.updated += o.updated
        self.unchanged += o.unchanged


@dataclass(slots=True)
class StoreStats:
    rows: int = 0
    min_ts: int | None = None            # min(sched_dep/real_dep)
    max_ts: int | None = None
    last_fetch_at: int | None = None
    fetches_by_kind: dict[str, int] = field(default_factory=dict)
    targets_by_priority: dict[str, int] = field(default_factory=dict)
    stale_targets: int = 0               # targets whose TTL has expired (per cfg.fetch)


@dataclass(slots=True)
class AirportCatalog:
    info: dict[str, tuple[str, str]]      # ICAO -> (IATA, name)
    iata_to_icao: dict[str, str]          # observation lookup, not proof of a unique VAMSYS airport
    used: set[str]                        # ICAOs actually used, including resolved IATA-only endpoints


def _now() -> int:
    return int(time.time())


def _norm_value(key: str, v: Any) -> Any:
    if v is None:
        return None
    if key in _TS_KEYS:
        try:
            iv = int(v)
        except (TypeError, ValueError):
            return None
        return iv or None
    if key == "status_live":
        return 1 if v else 0
    s = str(v).strip()
    if not s:
        return None
    if key in _UPPER_KEYS:
        return s.upper()
    if key == "status_generic":
        return s.lower()
    return s


def _norm_row(row: dict[str, Any]) -> tuple[str, dict[str, Any], bool]:
    """FlightRow -> (fr24_id, {column: value}, synthetic?)."""
    cols = {col: _norm_value(key, row.get(key)) for key, col in ROW_COLS.items()}
    rid = row.get("id")
    rid = str(rid).strip() if rid not in (None, "") else ""
    if rid:
        return rid, cols, False
    return synthetic_id(row), cols, True


def _db_row_to_dict(r: sqlite3.Row) -> dict[str, Any]:
    d: dict[str, Any] = {"id": r["fr24_id"]}
    for key, col in ROW_COLS.items():
        v = r[col]
        if key == "status_live" and v is not None:
            v = bool(v)
        d[key] = v
    d["first_seen"] = r["first_seen"]
    d["last_seen"] = r["last_seen"]
    d["source"] = r["source"]
    return d


class FR24Store:
    """Thin DAO over fr24_cache.db. Use as a context manager. ``readonly=True`` opens with mode=ro
    (status/build); fetch opens read-write."""

    def __init__(self, db_path: Path, *, readonly: bool = False, init_schema: bool = True):
        self.db_path = Path(db_path)
        self.readonly = readonly
        if readonly:
            if not self.db_path.is_file():
                raise FileNotFoundError(f"fr24_cache.db 不存在: {self.db_path}")
            uri = "file:" + self.db_path.resolve().as_posix() + "?mode=ro"
            self.conn = sqlite3.connect(uri, uri=True, isolation_level=None)
        else:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self.conn = sqlite3.connect(str(self.db_path), isolation_level=None, timeout=30)
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.row_factory = sqlite3.Row
        if not readonly and init_schema:
            self.init_schema()

    @classmethod
    def open(cls, cfg: "Config", *, readonly: bool = False, init_schema: bool = True) -> "FR24Store":
        """Open ``cfg.cache_db`` (creating schema when writable)."""
        return cls(cfg.cache_db, readonly=readonly, init_schema=init_schema)

    def init_schema(self) -> None:
        self.conn.executescript(_SCHEMA)
        self._begin()
        try:
            cols = {r[1] for r in self.conn.execute("PRAGMA table_info(fetch_log)")}
            if "oldest_dep_ts" not in cols:
                self.set_meta("slot_legacy_fetch_id", str(self.conn.execute("SELECT coalesce(max(id),0) FROM fetch_log").fetchone()[0]))
                self.conn.execute("ALTER TABLE fetch_log ADD COLUMN oldest_dep_ts INTEGER")
            if "has_more" not in cols:
                self.conn.execute("ALTER TABLE fetch_log ADD COLUMN has_more INTEGER")
            self.conn.execute("CREATE TABLE IF NOT EXISTS fleet_page_snapshots(op TEXT, fetched_at INTEGER, total INTEGER, regs TEXT)")
            self.conn.execute("CREATE TABLE IF NOT EXISTS slot_unverified_fetch(id INTEGER PRIMARY KEY)")
            self.conn.execute("""CREATE TABLE IF NOT EXISTS slot_actual_receipts(fr24_id TEXT PRIMARY KEY, real_dep INTEGER,
                               callsign TEXT, orig TEXT, dest TEXT, source TEXT, fetched_at INTEGER,
                               real_arr INTEGER, reg TEXT, number TEXT)""")
            if not self.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='slot_number_sightings'").fetchone():
                self.conn.execute("""CREATE TABLE slot_number_sightings(
                    callsign TEXT, number TEXT NOT NULL, fr24_id TEXT, real_dep INTEGER, reg TEXT,
                    independent INTEGER NOT NULL, identified INTEGER NOT NULL, seed_unknown INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(callsign,fr24_id,real_dep)
                    ) WITHOUT ROWID""")
                self._seed_number_sightings()
            elif "seed_unknown" not in {r[1] for r in self.conn.execute("PRAGMA table_info(slot_number_sightings)")}:
                self.conn.execute("ALTER TABLE slot_number_sightings ADD COLUMN seed_unknown INTEGER NOT NULL DEFAULT 0")
                self.conn.execute(f"UPDATE slot_number_sightings SET seed_unknown=1 WHERE {LEGACY_SEED}")
                self._resolve_old_numbers()
            self._commit()
        except BaseException:
            self._rollback()
            raise
        if self.get_meta("schema_version") is None:
            self.set_meta("schema_version", str(SCHEMA_VERSION))

    # ---- transactions
    def _begin(self) -> None:
        self.conn.execute("BEGIN IMMEDIATE")

    def _commit(self) -> None:
        self.conn.execute("COMMIT")

    def _rollback(self) -> None:
        try:
            self.conn.execute("ROLLBACK")
        except sqlite3.OperationalError:
            pass

    # ---- flight rows
    def upsert_rows(self, rows: Iterable[dict[str, Any]], *, source: str, seen_at: int, fetch_result=None) -> UpsertStats:
        """Insert/update FlightRows (keys per fr24_client.ROW_KEYS). Newer non-null values win; first_seen kept.
        One transaction per call (per fetch result), committed before returning."""
        stats = UpsertStats()
        batch: dict[str, dict[str, Any]] = {}
        self._begin()
        try:
            for row in rows:
                rid, cols, _ = _norm_row(row)
                prev = batch.get(rid)
                batch[rid] = cols if prev is None else {k: (cols[k] if cols[k] is not None else prev[k]) for k in cols}
                if len(batch) >= _BATCH:
                    stats.add(self._upsert_batch(batch, source, int(seen_at)))
                    batch = {}
            if batch:
                stats.add(self._upsert_batch(batch, source, int(seen_at)))
            if fetch_result is not None:
                p = fetch_result
                kind, query = source.split(":", 1)
                self.log_fetch(query, kind, seen_at, p.http_status, len(p.rows), oldest_dep_ts=p.oldest_dep_ts,
                               has_more=p.has_more, history_page_ok=p.history_page_ok)
                self.record_actual_receipts(p.rows, source, seen_at)
                self._record_number_sightings(p.rows, source, seen_at, p.ok and p.history_page_ok
                                              and p.http_status is not None and 200 <= p.http_status < 300)
            self._commit()
        except BaseException:
            self._rollback()
            raise
        return stats

    def _upsert_batch(self, batch: dict[str, dict[str, Any]], source: str, seen_at: int) -> UpsertStats:
        st = UpsertStats()
        ids = list(batch)
        existing: dict[str, sqlite3.Row] = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            q = f"SELECT * FROM flight_rows WHERE fr24_id IN ({','.join('?' * len(chunk))})"
            for r in self.conn.execute(q, chunk):
                existing[r["fr24_id"]] = r
        inserts, updates = [], []
        for rid, cols in batch.items():
            old = existing.get(rid)
            if old is None:
                inserts.append((rid, *[cols[c] for c in _DATA_COLS], seen_at, seen_at, source))
                st.inserted += 1
                continue
            newer = old["last_seen"] is None or seen_at >= old["last_seen"]
            merged = {}
            for c in _DATA_COLS:
                nv, ov = cols[c], old[c]
                merged[c] = (nv if nv is not None else ov) if newer else (ov if ov is not None else nv)
            changed = any(merged[c] != old[c] for c in _DATA_COLS)
            first = min(x for x in (old["first_seen"], seen_at) if x is not None)
            last = max(x for x in (old["last_seen"], seen_at) if x is not None)
            src = source if newer else old["source"]
            if changed or first != old["first_seen"] or last != old["last_seen"] or src != old["source"]:
                updates.append((*[merged[c] for c in _DATA_COLS], first, last, src, rid))
            if changed:
                st.updated += 1
            else:
                st.unchanged += 1
        if inserts:
            self.conn.executemany(
                f"INSERT INTO flight_rows({','.join(_ALL_COLS)}) VALUES ({','.join('?' * len(_ALL_COLS))})", inserts)
        if updates:
            sets = ",".join(f"{c}=?" for c in _DATA_COLS + ("first_seen", "last_seen", "source"))
            self.conn.executemany(f"UPDATE flight_rows SET {sets} WHERE fr24_id=?", updates)
        return st

    def iter_rows(self, *, number: str | None = None, callsign: str | None = None, reg: str | None = None,
                  since_ts: int | None = None) -> Iterator[dict[str, Any]]:
        """Rows filtered by any combination (AND). No filter = all rows. ``since_ts`` compares the event time
        coalesce(real_dep, sched_dep, real_arr, sched_arr)."""
        where, args = [], []
        for col, v in (("number", number), ("callsign", callsign), ("reg", reg)):
            if v:
                where.append(f"{col}=?")
                args.append(str(v).strip().upper())
        if since_ts is not None:
            where.append("coalesce(real_dep, sched_dep, real_arr, sched_arr) >= ?")
            args.append(int(since_ts))
        for values in self._row_values(where, args):
            yield dict(zip(_ROW_KEYS, values))

    def build_rows(self):
        return [_BuildRow(values) for values in self._row_values((), ())]

    def _row_values(self, where, args):
        q = (f"SELECT {', '.join(_ALL_COLS)} FROM flight_rows" + (" WHERE " + " AND ".join(where) if where else "")
             + " ORDER BY fr24_id")
        live = _ROW_INDEX["status_live"]
        share = {}.setdefault
        cur = self.conn.cursor()
        cur.row_factory = None
        for t in cur.execute(q, args):
            vals = [t[0]] + [v if v is None else share(v, v) for v in t[1:]]
            if vals[live] is not None:
                vals[live] = bool(vals[live])
            yield tuple(vals)

    def count_rows(self) -> int:
        return int(self.conn.execute("SELECT count(*) FROM flight_rows").fetchone()[0])

    def has_row_ids(self, ids: Iterable[str]) -> set[str]:
        """Subset of ``ids`` present in flight_rows."""
        ids = list(ids)
        found: set[str] = set()
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            q = f"SELECT fr24_id FROM flight_rows WHERE fr24_id IN ({','.join('?' * len(chunk))})"
            found.update(r[0] for r in self.conn.execute(q, chunk))
        return found

    # ---- fetch log
    def log_fetch(self, query: str, kind: str, fetched_at: int, http_status: int | None, rows: int,
                  error: str | None = None, *, oldest_dep_ts: int | None = None, has_more: bool | None = None,
                  history_page_ok: bool = True) -> None:
        log = self.conn.execute("INSERT INTO fetch_log(query,kind,fetched_at,http_status,rows,error,oldest_dep_ts,has_more)"
                          " VALUES (?,?,?,?,?,?,?,?)", (str(query), str(kind), int(fetched_at), http_status, int(rows),
                                                       error, oldest_dep_ts, has_more))
        if not history_page_ok:
            self.conn.execute("INSERT INTO slot_unverified_fetch VALUES (?)", (log.lastrowid,))

    def record_fleet_page(self, op, at, total, regs):
        self.conn.execute("INSERT INTO fleet_page_snapshots VALUES (?,?,?,?)", (op, at, total, json.dumps(sorted(set(regs)))))

    def record_actual_receipts(self, rows, source, at):
        # upsert_rows coalesces missing fields. A later schedule-only sighting must not refresh an older actual.
        same_flight = "(old.real_dep,old.callsign,old.orig,old.dest) = (excluded.real_dep,excluded.callsign,excluded.orig,excluded.dest)"
        self.conn.executemany(f"""INSERT INTO slot_actual_receipts AS old VALUES (?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(fr24_id) DO UPDATE SET real_dep=excluded.real_dep,callsign=excluded.callsign,
            orig=excluded.orig,dest=excluded.dest,source=excluded.source,fetched_at=excluded.fetched_at,
            real_arr=coalesce(excluded.real_arr, CASE WHEN {same_flight} THEN old.real_arr END),
            reg=coalesce(excluded.reg, CASE WHEN {same_flight} THEN old.reg END),number=excluded.number
            WHERE excluded.fetched_at >= old.fetched_at AND
                (old.callsign IS NULL OR old.orig IS NULL OR old.dest IS NULL
                 OR (excluded.callsign IS NOT NULL AND excluded.orig IS NOT NULL AND excluded.dest IS NOT NULL)
                 OR excluded.real_dep != old.real_dep OR excluded.callsign != old.callsign
                 OR excluded.orig != old.orig OR excluded.dest != old.dest)""",
            ((r.get("id") or synthetic_id(r), r["real_dep"], r.get("callsign") or None,
              r.get("origin_icao") or r.get("origin_iata") or None, r.get("dest_icao") or r.get("dest_iata") or None,
              source, at, r.get("real_arr"), r.get("registration"), r.get("number")) for r in rows if r.get("real_dep")))

    def _record_number_sightings(self, rows, source, at, good_page):
        """Keep the observed number (including missing) and independent discovery before flight_rows coalesces."""
        if not good_page:
            return
        observations = (number_sighting(r.get("id") or synthetic_id(r), r.get("real_dep"), r.get("callsign"),
                                       r.get("number"), r.get("registration"), r.get("origin_icao") or r.get("origin_iata"),
                                       r.get("dest_icao") or r.get("dest_iata"), r.get("status_generic"), source, at, good_page)
                        for r in rows)
        for s in observations:
            if not s:
                continue
            if s.identified and not s.fid.startswith("nid:"):
                # A corrected takeoff minute is still the same ID. Retire every seed alias
                # without turning it into another independent discovery or clearing raw vetoes.
                self.conn.execute(_RESOLVE_SEED,(s.number,s.cs,s.fid))
            self.conn.execute(_NUMBER_UPSERT,(*s,False))

    def _verified_batches(self):
        return {(r[0],r[1]) for r in self.conn.execute("""
            SELECT kind||':'||query,fetched_at FROM fetch_log
            GROUP BY kind,query,fetched_at HAVING count(*)=1 AND rows>0 AND http_status BETWEEN 200 AND 299
            AND error IS NULL AND id NOT IN (SELECT id FROM slot_unverified_fetch)""")}

    def _resolve_old_numbers(self):
        """First writer of the new column: save existing receipts before another fetch replaces them."""
        verified = self._verified_batches()
        for r in self.conn.execute("""SELECT r.fr24_id,r.real_dep,r.callsign,r.orig,r.dest,r.source,r.fetched_at,
                r.real_arr,r.reg,r.number,f.status_generic FROM slot_actual_receipts r JOIN flight_rows f USING(fr24_id)
                WHERE EXISTS (SELECT 1 FROM slot_number_sightings s WHERE s.callsign=upper(r.callsign)
                    AND s.fr24_id=r.fr24_id AND s.seed_unknown=1)"""):
            fid,rec,status = r[0],Receipt(*r[1:-1]),r[-1]
            if (rec.source,rec.at) in verified:
                cs = rec.callsign.upper()
                number = receipt_number(fid,cs,rec,status)
                if number is not None:
                    self.conn.execute(_RESOLVE_SEED,(number,cs,fid))

    def _seed_number_sightings(self):
        """First writer only: retain evidence still recoverable before new fetches replace old receipts."""
        verified = self._verified_batches()
        ambiguous = {r[0] for r in self.conn.execute("""SELECT fetched_at FROM fetch_log
            WHERE kind IN ('flight','reg','board') GROUP BY fetched_at HAVING count(*)>1""")}
        old = self.conn.execute("""SELECT r.fr24_id,r.real_dep,r.callsign,r.number,r.reg,r.orig,r.dest,
                f.status_generic,r.source,r.fetched_at,1 AS receipt,0 AS single_seen
            FROM slot_actual_receipts r LEFT JOIN flight_rows f USING(fr24_id)
            UNION ALL
            SELECT f.fr24_id,f.real_dep,f.callsign,f.number,f.reg,coalesce(f.orig_icao,f.orig_iata),
                coalesce(f.dest_icao,f.dest_iata),f.status_generic,f.source,f.last_seen,0,f.first_seen=f.last_seen
            FROM flight_rows f WHERE f.real_dep>0 AND NOT EXISTS
                (SELECT 1 FROM slot_actual_receipts r WHERE r.fr24_id=f.fr24_id)""")
        def observations():
            for fid, dep, cs, num, reg, orig, dest, status, source, at, receipt, single_seen in old:
                original = receipt or single_seen and at not in ambiguous
                sighting = number_sighting(fid, dep, cs, num if original else None, reg, orig, dest, status,
                                           source, at, original and (source, at) in verified)
                if sighting is not None:
                    yield (*sighting, not original)
        self.conn.executemany(_NUMBER_UPSERT, observations())

    def read_slot_history(self, rows, *, season=None):
        """Read C4 provenance. Supply [start, end) for the whole-season flight-number audit."""
        from .slot_history import read_history
        return read_history(self.conn, rows, season=season)

    def last_fetch(self, query: str, kind: str) -> dict[str, Any] | None:
        r = self.conn.execute("SELECT * FROM fetch_log WHERE query=? AND kind=? ORDER BY fetched_at DESC, id DESC LIMIT 1",
                              (str(query), str(kind))).fetchone()
        return dict(r) if r else None

    def last_fetches(self, kind: str | None = None) -> dict[tuple[str, str], dict[str, Any]]:
        """(query, kind) -> latest fetch_log entry, plus 'last_ok_at' (latest successful fetch time or None)."""
        q = "SELECT * FROM fetch_log" + (" WHERE kind=?" if kind else "") + " ORDER BY fetched_at, id"
        out: dict[tuple[str, str], dict[str, Any]] = {}
        for r in self.conn.execute(q, (str(kind),) if kind else ()):
            k = (r["query"], r["kind"])
            prev_ok = out[k]["last_ok_at"] if k in out else None
            d = dict(r)
            d["last_ok_at"] = r["fetched_at"] if r["error"] is None else prev_ok
            out[k] = d
        return out

    # ---- targets (plan 6.2)
    @staticmethod
    def _target(r: sqlite3.Row) -> TargetState:
        try:
            kind = TargetKind(r["kind"])
        except ValueError:
            kind = r["kind"]
        try:
            pr = Priority(r["priority"])
        except ValueError:
            pr = Priority.P0
        return TargetState(query=r["query"], kind=kind, priority=pr, last_ok_at=r["last_ok_at"],
                           last_state=r["last_state"] or "", reason=r["reason"] or "")

    def get_target(self, query: str, kind: TargetKind) -> TargetState | None:
        r = self.conn.execute("SELECT * FROM targets WHERE query=? AND kind=?", (str(query), str(kind))).fetchone()
        return self._target(r) if r else None

    def iter_targets(self, kind: TargetKind | None = None) -> Iterator[TargetState]:
        q = "SELECT * FROM targets" + (" WHERE kind=?" if kind else "") + " ORDER BY kind, query"
        for r in self.conn.execute(q, (str(kind),) if kind else ()):
            yield self._target(r)

    def upsert_targets(self, targets: Iterable[TargetState]) -> int:
        """Insert or update; returns count. Used by fr24_fetch (last_ok_at) and by build (priority/last_state).
        An incoming ``last_ok_at=None`` never erases a stored one (build passes tiers without fetch times);
        the other columns are replaced."""
        vals = [(t.query, str(t.kind), str(t.priority), t.last_ok_at, t.last_state or "", t.reason or "")
                for t in targets]
        if not vals:
            return 0
        self._begin()
        try:
            self.conn.executemany(
                "INSERT INTO targets(query, kind, priority, last_ok_at, last_state, reason) VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(query, kind) DO UPDATE SET priority=excluded.priority, "
                "last_ok_at=coalesce(excluded.last_ok_at, targets.last_ok_at), "
                "last_state=excluded.last_state, reason=excluded.reason", vals)
            self._commit()
        except BaseException:
            self._rollback()
            raise
        return len(vals)

    def delete_targets(self, keys: Iterable[tuple[str, TargetKind]]) -> int:
        """Drop targets (e.g. registrations unseen for reg_drop_after_days)."""
        keys = [(str(q), str(k)) for q, k in keys]
        if not keys:
            return 0
        self._begin()
        try:
            n = 0
            for q, k in keys:
                n += self.conn.execute("DELETE FROM targets WHERE query=? AND kind=?", (q, k)).rowcount
            self._commit()
        except BaseException:
            self._rollback()
            raise
        return n

    # ---- airports
    def upsert_airport_info(self, icao: str, iata: str, name: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO airport_info(icao, iata, name) VALUES (?,?,?)",
                          (str(icao).strip().upper(), str(iata or "").strip().upper(), str(name or "").strip()))

    def airport_info(self, *, observed: Iterable[tuple] = ()) -> dict[str, tuple[str, str]]:
        """ICAO -> (IATA, name). For alias resolution, fill missing IATAs only from unanimous FR24 code pairs."""
        info = {r["icao"]: (r["iata"] or "", r["name"] or "") for r in self.conn.execute("SELECT * FROM airport_info")}
        seen = defaultdict(set)
        for ia, ic, _ in observed:
            if ic and ia:
                seen[ic].add(ia)
        for ic, iatas in seen.items():
            iata, name = info.get(ic, ("", ""))
            if not iata and len(iatas) == 1:
                info[ic] = (next(iter(iatas)), name)
        return info

    def iata_to_icao(self) -> dict[str, str]:
        """IATA -> ICAO built from airport_info and flight_rows (orig/dest pairs; most frequent pair wins)."""
        return self.airport_catalog().iata_to_icao

    def airport_catalog(self) -> AirportCatalog:
        """Read the same compact endpoint inventory for build and status; no per-flight objects needed."""
        q = """SELECT iata, icao, sum(n) AS n FROM (
                 SELECT orig_iata AS iata, orig_icao AS icao, count(*) AS n FROM flight_rows
                   GROUP BY 1, 2
                 UNION ALL
                 SELECT dest_iata, dest_icao, count(*) FROM flight_rows
                   GROUP BY 1, 2)
               GROUP BY iata, icao ORDER BY n DESC, icao"""
        pairs = list(self.conn.execute(q))
        i2i = {r["iata"]: r["icao"] for r in self.conn.execute(
            "SELECT iata, icao FROM airport_info WHERE iata IS NOT NULL AND iata != ''")}
        for ia, ic, _ in pairs:
            if ia and ic:
                i2i.setdefault(ia, ic)
        used = {c for ia, ic, _ in pairs if (c := ic or i2i.get(ia))}
        return AirportCatalog(self.airport_info(observed=pairs), i2i, used)

    # ---- aux
    def get_meta(self, key: str) -> str | None:
        r = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r[0] if r else None

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (key, str(value)))

    def upsert_search_payload(self, query: str, payload: dict[str, Any], fetched_at: int) -> None:
        """Store one search result ({'schedule': [...], 'live': [...]}) under its query (legacy by_query)."""
        slim = {"schedule": payload.get("schedule") or [], "live": payload.get("live") or []}
        self.conn.execute("INSERT OR REPLACE INTO search_queries(query, payload, fetched_at) VALUES (?,?,?)",
                          (str(query).upper(), json.dumps(slim, ensure_ascii=False), int(fetched_at)))

    def search_index(self, target_ops: Iterable[str] = ("CCA", "CAO", "CCD", "BJN"),
                     number_prefixes: Iterable[str] = ("CA", "BJN", "CAO", "CCD")) -> dict[str, Any]:
        """Search index ({'by_flight': {...}, 'by_callsign': {...}, 'by_query': {...}}) rebuilt from the stored
        queries exactly like the former fetch_search_index.py script, or {} when nothing is stored."""
        ops = tuple(target_ops)
        prefixes = tuple(number_prefixes)
        by_query: dict[str, Any] = {}
        for r in self.conn.execute("SELECT query, payload FROM search_queries ORDER BY rowid"):
            by_query[r["query"]] = json.loads(r["payload"])
        if not by_query:
            return {}
        by_flight: dict[str, Any] = {}
        by_callsign: dict[str, Any] = {}
        for d in by_query.values():
            for item in d.get("schedule", []):
                det = item.get("detail") or {}
                op, cs = det.get("operator"), det.get("callsign")
                fl = det.get("flight") or item.get("id")
                if op in ops or str(fl).startswith(prefixes):
                    if fl:
                        by_flight[fl] = item
                    if cs:
                        by_callsign[cs] = item
        return {"by_flight": by_flight, "by_callsign": by_callsign, "by_query": by_query}

    def stats(self, cfg: "Config | None" = None) -> StoreStats:
        s = StoreStats()
        s.rows = self.count_rows()
        r = self.conn.execute("SELECT min(coalesce(real_dep, sched_dep)), max(coalesce(real_dep, sched_dep)) "
                              "FROM flight_rows").fetchone()
        s.min_ts, s.max_ts = r[0], r[1]
        s.last_fetch_at = self.conn.execute("SELECT max(fetched_at) FROM fetch_log WHERE error IS NULL").fetchone()[0]
        s.fetches_by_kind = {r[0]: r[1] for r in self.conn.execute("SELECT kind, count(*) FROM fetch_log GROUP BY kind")}
        s.targets_by_priority = {r[0]: r[1] for r in
                                 self.conn.execute("SELECT priority, count(*) FROM targets GROUP BY priority ORDER BY 1")}
        if cfg is not None:
            fs = cfg.fetch
            ttl = {"P1": fs.ttl_uncertain_h * 3600, "P2": fs.ttl_stable_h * 3600}
        else:
            ttl = {"P1": 24 * 3600, "P2": 168 * 3600}
        now = _now()
        stale = 0
        for t in self.conn.execute("SELECT priority, last_ok_at FROM targets"):
            if t[0] not in ttl or t[1] is None or now - int(t[1]) >= ttl[t[0]]:
                stale += 1
        s.stale_targets = stale
        return s

    def close(self) -> None:
        try:
            self.conn.close()
        except sqlite3.Error:
            pass

    def __enter__(self) -> "FR24Store":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def synthetic_id(row: dict[str, Any]) -> str:
    """Stable id for rows without an FR24 id: 'nid:' + sha1(callsign|number|orig|dest|sched_dep)[:16]."""
    def s(k: str) -> str:
        v = row.get(k)
        return str(v).strip().upper() if v not in (None, "") else ""

    orig = s("origin_icao") or s("origin_iata")
    dest = s("dest_icao") or s("dest_iata")
    sd = row.get("sched_dep")
    try:
        sd = str(int(sd)) if sd not in (None, "") else ""
    except (TypeError, ValueError):
        sd = ""
    key = "|".join((s("callsign"), s("number"), orig, dest, sd))
    return "nid:" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


REQUIRED_TABLES = ("flight_rows", "fetch_log", "targets", "airport_info", "search_queries", "meta")


def validate_db(path: Path) -> dict[str, Any]:
    """Check that ``path`` is an fr24_cache.db with this schema (web import). Read-only. Returns
    {'rows', 'last_fetch_at', 'targets', 'schema_version'}; raises ValueError with a readable message otherwise."""
    uri = "file:" + Path(path).resolve().as_posix() + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as e:
        raise ValueError(f"无法打开: {e}") from None
    try:
        try:
            ok = conn.execute("PRAGMA quick_check").fetchone()[0]
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        except sqlite3.Error as e:
            raise ValueError(f"不是可读的 SQLite 数据库: {e}") from None
        if ok != "ok":
            raise ValueError(f"数据库损坏（quick_check: {ok}）")
        missing = [x for x in REQUIRED_TABLES if x not in tables]
        if missing:
            raise ValueError(f"缺少表 {missing}（不是 fr24_cache.db？）")
        cols = {r[1] for r in conn.execute("PRAGMA table_info(flight_rows)")}
        need = set(_ALL_COLS) - cols
        if need:
            raise ValueError(f"flight_rows 缺少列 {sorted(need)}")
        r = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        ver = r[0] if r else None
        if ver != str(SCHEMA_VERSION):
            raise ValueError(f"schema_version = {ver!r}，本工具需要 {SCHEMA_VERSION}")
        return {"rows": conn.execute("SELECT count(*) FROM flight_rows").fetchone()[0],
                "last_fetch_at": conn.execute("SELECT max(fetched_at) FROM fetch_log WHERE error IS NULL").fetchone()[0],
                "targets": conn.execute("SELECT count(*) FROM targets").fetchone()[0], "schema_version": ver}
    finally:
        conn.close()
