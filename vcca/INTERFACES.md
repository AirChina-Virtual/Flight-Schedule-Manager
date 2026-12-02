# vcca package — module interfaces

See the [package design](../docs/重构计划.md), [decision rules](../docs/判定逻辑优化.md) and [report contracts C1–C4](../docs/工作计划.md). Shared schema fields and reason codes are append-only. Add a `REASON_TEXT` entry with each new reason code.

## Conventions (all modules)

| Thing | Representation |
|---|---|
| route key | `RouteKey = (op, callsign, orig, dest)`; build and status resolve plan and FR24 airports to VAMSYS codes before grouping or detecting rotation gaps. `PlanLeg.orig/dest` retain the source codes. With no alias argument, `detect_rotation_gaps` still returns plan codes. |
| time of day | `'HH:MM'` UTC string (plus `*_min` ints where useful). Fields named `bjt_*` are plan-local. |
| weekdays | `frozenset[int]`, 0 = Monday. Convert with `util_time.days_to_vdays / vdays_to_days / days_to_fd3 / fd3_to_days`. |
| timestamps | int UNIX seconds UTC. |
| fleet IDs | `str` (`'26071'`); sets are `frozenset[str]`, tuples sorted ascending. |
| reasons and labels | Decisions carry `Reason(code, params)`. Use `models.describe_reason` and `models.CATEGORY_ZH` for Chinese display text; diagnostic warnings are already formatted. |
| config | one frozen `Config` passed explicitly; no module-level globals / paths. |
| VAMSYS DB | read-only (`vamsys.connect_ro`), never written. |
| FlightRadarAPI | only `fr24_client` imports it, after `config.ensure_flightradarapi_on_path()`. |

## Data flow

```
settings.toml + season.toml + rules/*.toml ($VCCA_HOME) ──> config.load_config() ──> Config
                                                        │
 CAAC .xls ──> caac.load_plan(cfg) ──> PlanData(rows, legs: [PlanLeg])
                caac.group_legs(legs, effective_aliases) ──> {RouteKey: PlanGroup(raw_slots: [PlanSlot])}
                caac.detect_rotation_gaps(legs, prefix, effective_aliases) ──> {RouteKey: RotationGap}
 workspaces.db ──> vamsys.load_vamsys(cfg) ──> VamsysSnapshot(airports, fleets, aircraft, routes: [VRoute], revision)

 fetch:  fr24_fetch.fetch(cfg, ...) : derive_targets(plan, vamsys, store) -> plan_fetch -> run_fetch(client)
           fr24_client.FR24Client.flight_list() ──FetchResult(rows: [FlightRow])──> fr24_store.FR24Store.upsert_rows()
                                                                                   $VCCA_HOME/cache/fr24_cache.db
 build:  reconcile.build(cfg):
           store.build_rows() + store.read_slot_history(...) ──> fr24_obs.build_observations(...) ──> ObsIndex
           evidence.build_all_evidence(keys, index, cfg) ──> {RouteKey: Evidence(state, banks: [Bank])}
           fleets.recommend_fleets / audit_fleets
           reconcile.reconcile(cfg, plan, groups, gaps, vamsys, evidence, index) ──> BuildResult
           check_closure() -> models.dump_decisions(run_dir/'decisions.json.gz', meta, decisions)
           store.upsert_targets(result.target_states)          (refresh tiers for next fetch)
 export: models.load_decisions(run_dir) ──> (RunMeta, [Decision])      (decisions.json.gz, or legacy decisions.json)
           export_csv.export_csv / export_html.write_report_files / report_summary.write_summary
```

`build` writes; `export` only reads the decisions (re-exportable). `config.decisions_file(run_dir)` /
`has_decisions(run_dir)` find `decisions.json.gz` (compact gzip, written since 2026-11-27) or a legacy indented
`decisions.json`; `models.read_json_any` reads either. Run dir: `cfg.new_run_dir()` =
`<season>/output/<YYYY-MM-DD_HHMM>/` (UTC clock); `cfg.latest_run()`, `cfg.resolve_run(name)`.

## Implemented modules

### `config`
- Data directory: `vcca_home()` = `$VCCA_HOME` (default `/srv/vcca`; `ConfigError` "数据目录不存在" when missing) — the ONLY path setting. `layout(home=None) -> Layout(home)` with `settings` (`settings.toml`), `settings_history` (`.config_history/`), `seasons`, `rules`, `cache`, `state`, `vamsys_dir`, `vamsys_db` (`vamsys/workspaces.db`); shortcuts `seasons_dir()`, `rules_dir()`, `state_dir()`, `settings_path()`, `vamsys_db_path()`, `fr24_cache_dir()` (all read the environment at call time).
- `load_config(season=None, *, strict=True, derive_dates=True, home=None) -> Config` — season = folder name/path under `seasons/`; default = latest (`discover_seasons()`: folders with `season.toml` OR a standard CAAC plan file, `is_season_dir`). Merge per key: `DEFAULTS` → `settings.toml` (site sections `SITE_SECTIONS`; `[season]` there is warned about and ignored) → `season.toml` (optional; `[season]` + overrides). `REMOVED_KEYS` (`[vamsys] db_path`, `[fetch] cache_dir`) are warned about and ignored. `strict=False` downgrades missing plan files / DB to `cfg.warnings`. Raises `ConfigError(errors: list[str])`; empty `workspace_id` → "请在数据页上传 workspaces.db 并选择工作区".
- `effective_values(season=None, *, home=None) -> {rows: [{section, key, value, default, source: default|site|season, source_label, changed}], warnings, settings_file, season_file, season}` — works without validation (web "全部生效值" view); `default_values()`.
- `migrate_config(old_season_toml, season_name=None) -> Migration(season_name, settings, season, dropped, settings_text, season_text)` — keeps only keys that differ from the defaults (CLI `migrate-config --from F [--write] [--force]`); `dump_toml(sections, header)`, `toml_value(v)`.
- `Config` (frozen): `season_name, season_label, season_dir, start_date, end_date, dates_source, plan_files, plan_groups, plan_tz_offset_min, vamsys_db, workspace_id, collection, target_ops, cargo_ops, number_prefix, airport_alias, airport_names, effective_time_mode, default_cost_index, fetch: FetchSettings, thresholds: Thresholds, airport_rules: AirportRules, fleet_rules: FleetRules, cache_dir, output_root, warnings, raw (season.toml), home, settings_file, site_raw, sources ('sect.key' -> 'site'|'season')`;
  props `cache_db, season_start_ts, season_end_ts`; methods `effective_time(now=None)`, `new_run_dir(now=None, create=False)`, `list_runs()`, `latest_run()`, `resolve_run(name)`, `callsign_to_number()`, `number_to_callsign(op, num)`, `op_of_callsign()`, `vamsys_airport(code)`, `is_cargo_op(op)`, `map_ac_to_fleet(op, ac)`.
- `Thresholds` (plan 5.9 + extras: `micro_split_merge, extra_slot_separation, extra_slot_min_acts, dst_shift_min, bank_weight_actual, bank_weight_recent, real_time_round_min, never_flown_lookback_days, rotation_gap_add_min_acts`); pairs are `(dep, arr)` tuples; helpers `Thresholds.within(pair, dd, da)`, `bank_merge_ok(dd, da)`, `as_dict()`.
- `AirportRules`: `grade(icao) -> str|None` (None = unrated), `grade_or_fallback`, `route_min_grade(o, d) -> (g_o, g_d, g_min, unrated_tuple)`, `airport_allows_b752`, `route_allows_b752`, `route_fleet_exclusions(o, d)`; data `airport_grade, high_plateau, historic_b757, fleet_exclusions, fleet_groups`.
- `FleetRules`: `cca_narrowbody['3C'|'4C'|'4D']`, `cca_widebody['4D'|'4E'|'4F']` (fully expanded sets), `fixed_fleets[op]`, `dirty`, `air_force`, `excluded`, `cargo_ac_codes`, `widebody_fd2_extra`, `ac_to_fleet_pax`, `ac_to_fleet_cargo`, `nb_all`, `wb_all`, `map_ac_to_fleet(op, ac, cargo=)`.
- `ensure_flightradarapi_on_path()`; credentials: `fr24_credentials() -> (user, pw) | (None, None)` — the account saved on the web config page (`$VCCA_HOME/state/fr24_account.json`, 0600; `read_fr24_account` / `save_fr24_account` / `clear_fr24_account`) first, else FR24_USER / FR24_PASSWORD (systemd EnvironmentFile `/etc/vcca/vcca.env`); `credential_status(cfg=None) -> {'source': 'WEB'|'ENV'|None, 'checked': [(label, has_user, has_pw), ...]}` (web first; never values).
- `text_overrides({path: text})` context manager: `load_config` / `effective_values` read those TOML files from the given text instead of disk (web config editor validates unsaved text without writing; works for files that do not exist yet).

### `util_time`
`parse_hhmm, fmt_hm, norm_hhmm, circ_diff, abs_circ_diff, hm_circ_diff, duration_min, fd3_to_days, days_to_fd3, vdays_to_days, days_to_vdays, days_to_zh, shift_days, local_to_utc(local_min, tz, day_offset) -> (utc_min, day_shift), local_days_to_utc, ts_to_dt, ts_utc_weekday, ts_utc_hm, ts_utc_min, ts_utc_date, ts_utc_str, round_ts, local_midnight_utc_ts(date, tz), next_local_midnight_utc(now, tz), monday_anchor_ts, week_index(ts, anchor_ts), iso_week_key`.

### `caac`
`load_plan(cfg) -> PlanData`, `iter_plan_rows(path)`, `parse_row_legs(row, ...) -> [PlanLeg]`, `group_legs(legs, alias) -> {key: PlanGroup}`, `build_slots(legs) -> [PlanSlot]`, `detect_rotation_gaps(legs, number_prefix="CA", alias=None) -> {key: RotationGap}`, `fd23_fd24_modes(paths, ops)`, `fd5_as_utc_alternative(leg) -> (dep, days)`, `bjt_block_min(leg)`, `legacy_leg_dict(leg)`.
Parity: legs equal legacy `load_raw_preplan()` field-by-field (3475 rows, 3571 legs, 2087 numbers, 29 gaps).
`PlanGroup.raw_slots` = raw plan slots (identical UTC dep/arr merged, no FR24 calibration); single-day legs are kept in `legs` (`single_day_legs`, `is_single_day_only`).

### Airport aliases (B1)
`airport_aliases.resolve` applies manual overrides (season over site), then unique IATA matches in the VAMSYS airport table, then built-ins. FR24's airport catalogue fills missing source IATAs only when the recorded ICAO/IATA pairs agree. `RunMeta.airport_aliases` records the winning source for each code; historical reports read this snapshot. In `audit.aliases`, `routes` counts distinct canonical route keys: multiple legs, dates and sources for the same route count once per alias. Unresolved IATA collisions are listed in `audit.alias_conflicts`. For the status and settings-form payloads, see [C1](../docs/工作计划.md#c1-机场别名).

### `vamsys`
`load_vamsys(cfg) -> VamsysSnapshot(workspace_id, workspace_name, revision, storage_revision, airports{code: VAirport}, fleets{id: VFleet}, aircraft[VAircraft], routes[VRoute], routings)`; views `commercial_routes, special_routes, routes_by_key(), route_by_id(), has_airport(code), fleet_labels(fids), registrations_by_fleet(), counts()`; `read_revision(cfg)`, `connect_ro(path)`, `parse_route(row, ops)`.
`VRoute.is_special` = type training/repositioning, op not in target ops, or tag MIL/TRAINING (`special_reason` says which).

### `models`
Dataclasses: `PlanLeg, PlanSlot, PlanGroup, RotationGap, PlanData, VRoute, Obs, Bank, Evidence, TargetState, Reason, RouteTarget, FieldChange, EvidenceSummary, Decision, RunMeta`.
Enums (StrEnum): `EvidenceState, StoppedKind, DecisionCategory, Confidence, BodyTier, TargetKind, Priority, ReasonCode`.
Tables: `CSV_FILE[category]`, `VROUTE_CATEGORIES`, `CATEGORY_ZH`, `REASON_TEXT`.
Functions: `describe_reason(reason)`, `describe_reasons(list)`, `dump_decisions(path, meta, decisions)`, `load_decisions(path)`.
`Decision.add_reason(code, review=False, **params)` appends a reason and (review=True) sets `needs_review` + `review_flags`.

## Processing and export modules

| Module | Step | Public API |
|---|---|---|
| `fr24_client` | 3 | `FR24Client(cfg).login/flight_list(query, kind, page)/airport_board/search/airport_info/close`; `FetchResult`, `AirportInfo`, `FR24Error/FR24AuthError/FR24RateLimited`; `normalize_flight_list_item`; `ROW_KEYS`; `credentials_available`; data pages `airline_directory() -> {ICAO: slug}`, `fleet_page(slug, icao) -> {reg: type}` (`parse_airline_directory`, `parse_fleet_page`, `FR24ParseError`); session cache `default_session_cache_path()` = `$VCCA_HOME/state/fr24_session.json` (0600) (done) |
| `fr24_store` | 3 | `FR24Store(db_path, readonly)` / `.open(cfg)`: `init_schema, upsert_rows, iter_rows, count_rows, log_fetch, last_fetch, get_target, iter_targets, upsert_targets, delete_targets, upsert_airport_info, airport_info, iata_to_icao, get_meta, set_meta, search_index, stats`; `synthetic_id`; `validate_db(path)` (web import: schema + quick_check). The DB is the only FR24 source — no JSON import/fallback (done) |
| `fr24_fetch` | 3 | `derive_targets, plan_fetch -> FetchPlan, run_fetch -> FetchRunReport, fetch (CLI)`; `TokenBucket`; fleet pages: `refresh_fleet_pages -> FleetRefresh` (never raises for a page), `fleet_pages_due`, `fleet_page_requests`, `fleet_page_regs`; store meta `last_fleet_page_at`, `fleet_page_lists`, `fleet_page_slugs` |
| `fr24_obs` | 4 | `build_observations(cfg, rows, *, cao_numbers, iata_to_icao=None, search_index=None, fetched_numbers=(), fetched_callsigns=(), slot_history=None) -> ObsIndex`; `ObsIndex.slot_facts` carries frozen input for slot decisions. Helpers: `build_attribution_context`, `attribute_row`, `normalize_airport`, `is_actual_row`. |
| `evidence` | 4 | `build_evidence(key, index, cfg)`, `build_all_evidence`, `cluster_banks`, `drop_superseded`, `time_pairs`, `unplanned_keys`, `fd5_utc_check -> Fd5Check` |
| `fleets` | 5 | `recommend_fleets(cfg, op, orig, dest, route_type=, plan_fd2=, fr24_fleet_ids=, vamsys_fleet_ids=) -> FleetRecommendation`, `audit_fleets -> FleetAudit`, `body_tier_from_codes`, `fleet_usage` |
| `reconcile` | 5 | `reconcile(...) -> BuildResult` (pure), `calibrate_slots -> [CalibratedSlot]`, `pair_slots`, `check_closure`, `apply_decisions`, `target_states_from`, `build(cfg) -> run_dir` (CLI) |
| `export_csv` | 6 | `export_csv(run_dir, meta, decisions, cfg, vamsys) -> [Path]`, `decision_to_row`, `validate_rows`; `COLUMNS`, `STEM_CATEGORIES` (data, done) |
| `export_html` | 6 | `build_payload` (report payload `v` = `REPORT_VERSION`, `rows` with `rn`/`dd`/`gap`, `airports`, `audit` = `fleet_airport_audit`, `detail`), `write_report_files` / `ensure_report_files` / `iter_report_html`, `export_html(run_dir, meta, decisions, cfg, previous_run_dir=None) -> Path`, `diff_runs` |
| `report_summary` | 6 | `summarize, write_summary, print_summary`; `setup_run_log` (done) |

Slot processing starts with `slot_history` (fetch receipts and fleet proof), `slot_inputs` (flight facts), and `fr24_clock` (published and inferred times). `slot_matching` allocates flights; `slot_evidence.evaluate_route` records the outcomes. `slot_decisions` classifies routes, `slot_actions` changes fields, `slot_transfers` resolves handoffs and duplicates, and `guards` checks the final batch.

## FR24 row (`FlightRow`) — store ⇄ obs contract

`{"id", "number", "callsign", "airline_icao", "origin_icao", "origin_iata", "dest_icao", "dest_iata",
"aircraft_code", "registration", "sched_dep", "sched_arr", "real_dep", "real_arr", "status_live",
"status_text", "status_generic"}` (+ `"source"`, `"first_seen"`, `"last_seen"` from the store).
Same shape as legacy `flight_histories.json` rows, so fixtures can be cut from the old cache.

## decisions.json schema (version 1)

```jsonc
{
  "schema_version": 1,
  "meta": {                                   // models.RunMeta
    "season": "2026-27-1", "season_label": "2026-2027 冬春",
    "generated_at": "2026-11-26 01:30:00",    // UTC
    "effective_time": "2026-11-26 16:00:00",  // End/Start Date written to CSVs
    "season_start": "2026-10-25", "season_end": "2027-03-27",
    "plan_rows": 3475, "plan_legs": 3571, "plan_numbers": 2087,
    "vamsys_revision": 26056, "vamsys_storage_revision": 26055,
    "vamsys_routes": 2369, "vamsys_commercial_routes": 2364,
    "fr24_rows": 0, "fr24_latest_ts": null, "fr24_last_fetch": "",
    "slot_cutoff_ts": null, "plan_tz_offset_min": 480,
    "thresholds": {"recent_window_days": 21, "bank_merge": [[45, 60], [20, 75], [65, 20]], ...},
    "threshold_hits": {"time_override_min_acts": 37, ...},
    "counts": {"UPDATE": 120, "KEEP": 1800, ...},
    "guard": {"I1": {"n": 0, "keys": []}, ...}, // all six rules on checked runs; null if unchecked
    "warnings": []
  },
  "decisions": [{                             // models.Decision
    "category": "UPDATE",                     // DecisionCategory
    "vroute_id": "11507830",                  // VAMSYS route ID; required for VROUTE_CATEGORIES, else null
    "target":  {"op": "CCA", "callsign": "CCA1109", "number": "CA1109", "orig": "ZBAA", "dest": "ZBXH",
                "type": "scheduled", "dep": "02:55", "arr": "04:20", "days": [0,1,2,3,4,5,6],
                "fleet_ids": ["26071", "..."], "cost_index": 80, "hidden": false,
                "start_date": "", "end_date": ""},
    "current": { ...same shape, VAMSYS before change... } | null,
    "changes": [{"field": "days", "old": [6], "new": [0,1,2,3,4,5,6]}],   // RouteTarget attribute names
    "reasons": [{"code": "MICRO_SPLIT_MERGED", "params": {"n": 2}}],      // ReasonCode + params
    "evidence": {"state": "active", "acts": 40, "obs": 44, "recent_acts": 18, "last_act": "2026-11-24",
                 "banks": [{"dep": "02:55", "arr": "04:20", "fd3": "1234567", "acts": 40, "obs": 44, "recent_obs": 18}],
                 "ac": {"AJ27": 30}, "regs": [], "dates": [], "other_ops": [], "other_ods": []},
    "confidence": "high",                     // high | medium | low
    "needs_review": false,
    "review_flags": [],                       // ReasonCode values that set needs_review
    "group_key": ["CCA", "CCA1109", "ZBAA", "ZBXH"] | null,
    "plan_refs": ["国内航司国内航班计划（三字码）.xls:2315"],
    "depends_on_airports": [],                // AIRPORT_ADD ICAOs this route needs first
    "slot_index": "1/1",
    "slot_evidence": null,                    // C4 snapshot below; null for non-route / older decisions
    "details": {}                             // category-specific JSON (AIRPORT_ADD: {"name": ...}; CHARTER: ...)
  }]
}
```
Every commercial VAMSYS route ID must occur exactly once in `VROUTE_CATEGORIES`. A `HOLD` retains the current target with no applied changes. A new retirement sets `end_date = meta.effective_time`; a route already ending keeps its end date and produces no duplicate retirement CSV. An `UPDATE` that proposes clearing End Date requires review: 03 cannot carry that column, and an end-date-only change produces no 03 row. For `CREATE_*`, `vroute_id` is null, `target.start_date = meta.effective_time` and `cost_index = cfg.default_cost_index[op]`. For `AIRPORT_ADD`, read the ICAO from `target.orig` and the name from `details.name`.

## Slot evidence and decision consumers (C4)

`Decision.slot_evidence` is the frozen evidence for this run; non-route decisions such as `AIRPORT_ADD` and historical decisions without the field load as `null`. For an existing VAMSYS ID, `days`, the daily grid and its `F/M` outcomes refer to the **original** UTC time and weekday, not the proposed target. Without an ID they refer to the plan or FR24 candidate being evaluated. An optional `target: {dep, arr, days: {"0": {acts, recent}, ...}}` counts the same owned flights at a different proposed/import target; it is not a second allocation of flights. It is omitted when unnecessary or for retirement. For `HOLD` and `WATCH_PLAN`, it can describe the proposal rather than the retained target.

`status` is `flown`, `duplicate`, `moved`, `absent`, `stopped` or `unknown`. `bank` is a UTC time pair such as `"11:20-13:10"`, or null. `bank_acts` counts flights in the selected bank; for a moved slot it counts supporting moved flights allocated to that slot. It is not a weekday count.

`days` is keyed by `"0"`–`"6"` (Monday–Sunday). Each entry gives state `s`, allocated `F/M` counts (`acts`, `recent`), latest actual departure date in UTC (`last`), and `proof`. Negative conclusions record `target`, `fleet` or `mixed` proof at weekday and whole-slot level; otherwise `proof` is null. Optional `covered_unknown` counts covered but indeterminate opportunities. In the weekday flown rate these add to the denominator with `F/M/D/A`; only `F/M` count in the numerator.

`week0` is the UTC Monday anchoring the first observation week; `weeks` includes the cutoff week. Each `daily[wd]` string has `weeks` positions. Position `i` is the date `week0 + 7*i + wd` days. `F` = flown at the slot, `M` = moved, `D` = covered by other retained flights, `A` = absent with reliable coverage, `U` = indeterminate, `.` = no due opportunity. `S` (stopped) occurs only in the weekday summary. If a weekday exists in `days` but has no `daily` string, all its cells are `F`; if absent from `days`, it is not applicable.

`daily_proof[wd]` aligns with the grid: `t` and `f` identify target-history and fleet proof for `A/D`; other cells are `.`. A weekday string is omitted when it has no `A/D` cells. Older runs without `daily_proof` did not record proof sources. `exceptions[]` locates a cell by `weekday` and zero-based `week`. A `D` cell lists `covered_by: [{vroute_id, flight}, ...]`; `M` gives the flight ID and bank; `U` gives a reason and, when available, the flight ID and the two separate proof gaps (`target_reason`, `fleet_reason`). Ordinary `A` cells have no exception.

`RunMeta.slot_cutoff_ts` is the UTC epoch-second cutoff from the latest trustworthy actual departure used for slot facts, or null when none is available; `plan_tz_offset_min` freezes the plan-local offset for historical reconstruction. Expected service days and coverage use that plan timezone, but evidence is attributed to the scheduled UTC weekday. `slot_evidence.last_fetch` is a UTC **date**, derived from the latest eligible attributable source after applying source-specific rules (a fleet proof uses its least-recent member and requires a valid fleet list); null means no attributable successful source. It is distinct from run-wide `fr24_last_fetch` and from the cutoff. `fresh` requires a cutoff and a sufficiently recent eligible source; it does not guarantee coverage for every weekday, so `fresh: true` may coexist with `U`.

`details.suppressed_changes`, when present, is a list of `{field, old, new}` business-field differences withheld for insufficient evidence. These are not applied `changes`; the decision carries `SLOT_EVIDENCE_INSUFFICIENT` and review when such differences are saved. A difference only in an inferred arrival is not a suppressed change.

### Published-time decisions

- Actual departure proves a flight occurred; use FR24 scheduled departure and arrival for slot matching, moved decisions and new slots when available, falling back to actual times for a flight without scheduled departure. Recency and cutoff use actual departure.
- A trusted scheduled arrival is date-normalized from the UTC clocks, has positive duration at most 20 hours, and both times lie exactly on five-minute marks. If arrival must instead be inferred from scheduled departure plus actual block time, it may distinguish candidates or set a new/moved slot arrival; for an existing ID compare only departure, retain its arrival, and do not flag an arrival-only difference as suppressed. With no usable arrival, assign by departure only if unique.
- `CREATE_PLAN` counts only weekdays with a recent in-slot flight at the final target: at least two flights in total, including one recent flight. For `CREATE_FR24` and `CREATE_EXTRA_SLOT`, the route must also have at least three flights across two weeks, and each exported weekday needs flights in two distinct weeks and a recent flight at that target. Recheck after removing unsupported or conflicting weekdays. A FR24 candidate with no eligible weekdays normally becomes `CHARTER` (report only).
- When a confirmed weekday update writes a whole 03 row while retaining existing clocks, round an old arrival off the five-minute grid to the nearest five minutes and include that change in the report. Rounding alone does not produce a 03 row; kept or held rows remain unchanged.

### Guards and report projections (C2)

`RunMeta.guard` and the report payload's top-level `guard` have the same shape: `{ "I1": {"n": 0, "keys": []}, ..., "I6": {"n": 0, "keys": []} }`. Each `n` counts hits, not unique routes; `keys` lists up to 50 distinct `[op, callsign, orig, dest]` keys per rule. `meta.warnings` retains each finding. An unchecked historical run returns null.

- **I1** downgrades an ineligible final create to `WATCH_PLAN`, adds review reason `GUARD_DOWNGRADED` with `rule: "I1"` and the original category in `from`, and rechecks affected weekday removals against the targets still certain to take effect.
- **I2–I5** flag program errors: unresolved airports or aliases (I2), retirement evidence or 02/02b assignment (I3), route closure or an actionable second pass (I4), and unsupported keep/hold/update decisions (I5).
- **I6** reports pairs of the same callsign and segment that could both take effect, including existing database duplicates. Compare the scheduled UTC departures as instants: at most 12 hours apart, inclusive, even across midnight. Both slots need distinct attributed flights whose departure instants under the same clock rule are also at most 12 hours apart. A warning identifies both slots and gives an example date; it never changes the decision. See the [precise guard definitions (§4 C2)](../docs/判定逻辑优化.md#c2-补充兜底检查取代工作计划原-b3-的-i1i4).

`summary.json.guard` and each `GET /api/runs` entry expose only counts (`{I1: n, ..., I6: n}`) or null. A build-only run without a summary reads counts from the decisions header.

Report payload **v7** and the run list expose `cat_zh`, the code-to-Chinese-label map including zero-count categories. Use `cats[].zh` for the report's category entries. In a report row, `rk[k]` is a reason code and `rz[k]` its display text; `rf` holds the review flags. Group by code when present and by text for legacy rows without `rk`.

For rows with slot evidence, `se` is a seven-character Monday–Sunday summary (`F/D/M/A/S/U` or `.`); `ss` is the first character of the whole-slot status (`f/d/m/a/s/u`). Open `detail[i].sev` for the full evidence. Missing evidence on legacy reports means it was not computed.

## Web front end (`webapp`, `jobs`, `status`, `web/`)

### `status`
- `collect_status(season=None) -> dict` — everything `vcca_plan.py status` shows, JSON-able: `{ok, season, config{..., home, settings_file, warnings}, plan{files[{name,exists,size,mtime}], ok, rows, legs, ...}, vamsys{path, exists, ok, revision, counts, unrated, error?}, credentials{source, checked[{path,user,password}]}, cache{dir, db, stats{rows,last_fetch_at,targets_by_priority,stale_targets}|None}, runs{count, latest, ...}}`; config error → `{ok: False, error, errors}`. Epoch `mtime` plus the CLI's local `*_fmt` strings.
- `print_status(d) -> int` prints the CLI text. `vcca_plan.collect_status` re-exports it.

### `export_html` (additions)
- `payload_for_run(cfg, run_dir, *, prev="auto"|run name|path|None, vamsys=None) -> dict` — `load_decisions` + previous run (`previous_run(cfg, run_dir)` for "auto") + `build_payload`; shared by export and the web app. Payload `csv[]` entries now also carry `key` (file key → name).
- `build_payload` splits each decision into a table/search row (`rows[i]`; `cd` = VAMSYS weekdays when changed, `pr` = plan refs) and on-demand `detail[i]` (`ty, fl, ci, hid, sd, ed, cur, ra, rc, ev, plan, dap, si, det`, plus `sev` when slot evidence exists).
- Run folder files: `write_report_files(run_dir, payload)` -> `report.json.gz` (payload without `detail`, diff against the previous run) + `report_detail.json.gz`; JSON is script-safe (`<>&` escaped). `report_files_fresh(run_dir)` (both not older than the decisions), `ensure_report_files(cfg, run_dir, vamsys=)`, `diff_for_runs(run_dir, prev_dir)`.
- `render_html(payload)` / `iter_report_html(run_dir, title)` (streamed from the two files) / `write_report_html(run_dir, title)` (`export --html`): single offline file inlining `vcca/web/report.css` + `report.js` (`report_assets()`) and both JSON blobs.

### `worker`
- `python -m vcca.worker <task>` (JSON arguments on stdin, `{"ok", "result"|"error", "type"}` on stdout): tasks `status`, `report`, `diff`, `check_plan`, `vamsys_check`. `run_task(task, args)` is the web side (raises `WorkerError`; `VCCA_WORKER_INPROCESS=1` runs in-process). Heavy, short-lived work stays out of the long-lived web process.

### `caac` plan cache
- `read_plan_tables(path)` (used by `iter_plan_rows`) caches the parsed tables in `$VCCA_HOME/cache/plan/<sha1(content)>.json.gz` (so the upload check's parse of the temporary file also serves the final file), newest-used `PLAN_CACHE_KEPT` (10) kept; `VCCA_PLAN_CACHE=0` disables it (the tests do).

### `web/report.js` — `VccaReport`
- `mount(root, payload, opts) -> {go(tab), destroy()}`; `opts`: `header`, `themeButton`, `hash` (report.html: all true), `tab`, `onTab(id)`, `fileUrl(name)` (CSV names become links), `diffRuns[]` + `onDiffChange(run)` (compare with any earlier run), `loadDetail()` -> Promise of `payload.detail` (fetched once, when a detail pane is first opened; report.html has it inline). No fixed element ids. Theme helpers `applyTheme/getTheme/setTheme` (localStorage `vcca-theme`, `<html data-theme>`), CSS tokens in `report.css` shared with `app.css`.

### `jobs`
- `JobManager(state_dir, *, python=sys.executable, script=<code dir>/vcca_plan.py, grace_s=10, kill_s=5)`: `start(cmd, season, opts, user=) -> job` (raises `JobBusy` when one is running, `ValueError` for anything not whitelisted), `current()`, `get(id)`, `list(limit)`, `read_log(id, since=byte) -> {text, next, job}`, `cancel(id)`, `wait(id, timeout)`, `shutdown()`.
- `build_argv(cmd, season, opts)`: cmd ∈ status/fetch/build/export/run/test; opts fetch `deep, dry_run, search, flights, regs, boards`; export `run`; run `deep`; test `verbose`.
- Files `STATE_DIR/jobs/<id>.log` (merged stdout+stderr) and `<id>.json` (`status` running/done/failed/cancelled/interrupted, `rc`, `started/ended`, `user`, `progress{done,total,elapsed,eta}` from fetch's `[done/total] … 已用 … 预计剩余 …`, `run_dir` from `decisions.json -> …` / `输出目录 …`).
- Interrupt (Linux): `start_new_session` + `os.killpg(pid, SIGINT)` (fetch saves progress like Ctrl+C); then terminate after `grace_s`, kill after `kill_s`. Where `os.killpg` is missing (Windows dev machines) cancel just terminates.

### `webapp`
- WSGI `application` (gunicorn `vcca.webapp:application`, **1 worker**, threads) / `create_app(state_dir) -> App` (state dir default `$VCCA_HOME/state`); `vcca_plan.py serve` runs it on wsgiref + threads, 127.0.0.1 only (development).
- Accounts `STATE_DIR/users.toml` (`hash_password` PBKDF2-SHA256, `set_user`, `delete_user`, `load_users`); sessions `STATE_DIR/sessions.json` (sha256 of the token), cookie `vcca_session` (HttpOnly, SameSite=Strict, Secure over HTTPS / `X-Forwarded-Proto` when `VCCA_TRUST_PROXY=1`), 12 h; writes need header `X-VCCA-CSRF`; failed logins locked out per IP (2^(n-3) s, max 300).
- API: see the module docstring (`/api/login|logout|me`, `/api/seasons`, `/api/status`, `/api/runs[/<run>[/report|/report/detail|/report.html|/diff?prev=|/zip]]`, `/files/<season>/<run>/<file>`, `/api/jobs[/<id>[/cancel]]`, `/api/config[/history|validate|save|restore]`, `/api/data`, `/api/upload/vamsys|plan|fr24cache`, `/api/vamsys/workspace`). `/api/config` also returns `effective` (`config.effective_values`). Errors are JSON `{error, ...}` with 400/401/403/404/409/413/422/429.
- Config files (`CONFIG_KEYS`): `settings` ($VCCA_HOME/settings.toml), `season`, `airport_grades`, `fleets`. Save: mtime check (409) → TOML syntax (line/col) → full `load_config` via `text_overrides` (settings.toml without any season: syntax + known keys only) → backup to `$VCCA_HOME/.config_history/`, `<season>/.config_history/` or `rules/.history/` → atomic write → re-check from disk (restore backup on failure).
- Uploads (raw request body, `X-Filename` for .xls; fixed limit `MAX_UPLOAD_BYTES` = 512 MB): VAMSYS — SQLite header → temp file → `vamsys.slim_copy` (only `workspaces`, `workspace_revisions`, `resource_rows` + their indexes; `secrets`, `app_settings`, `batch_*`, `resource_history_*`, `resource_metadata` dropped; VACUUM) → every workspace loaded with `vamsys.load_vamsys` → old file renamed `workspaces.<time>.db` (5 kept) → atomic replace; response lists `workspaces[{id,name,revision,storage_revision,routes,ok}]`, `selected` (`vamsys.pick_workspace`: configured, else named "vCCA", else the only one), `needs_selection`. `POST /api/vamsys/workspace {season, workspace_id}` writes `[vamsys] workspace_id` into settings.toml through the config save path. FR24 cache — SQLite header → `fr24_store.validate_db` → WAL checkpoint of the old file → renamed `fr24_cache.<time>.db` (3 kept) → atomic replace. Plan — OLE header + `caac.iter_plan_rows` → old copy to `<season>/.plan_history/` → optional `plan_files` (+ `plan_groups`) update through the config save path. Both refused (409) while a job runs.
- Security headers: CSP `default-src 'self'` (no inline script), `X-Content-Type-Options`, `Referrer-Policy`, `X-Frame-Options`; path parameters regex-checked and files served only when listed directly in their run folder.
