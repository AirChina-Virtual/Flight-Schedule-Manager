"""Capture or compare the offline CLI baseline for R1 (docs/判定逻辑优化.md §6).

Examples, from the checkout (the optional --repo selects another source tree):
    python -B tools/compare_slot_evidence.py capture tests/__pycache__/r1_reference/b1 --repo <B1 source>
    python -B tools/compare_slot_evidence.py compare tests/__pycache__/r1_reference/b1 tests/__pycache__/r1_reference/r1

Each run uses a fresh, writable copy of the saved fixture inputs. The only
capture hooks freeze the clock, observe the dry-run plan and read the OS peak
of the build child. Capture directories must not already exist.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
FIXTURE = Path("tests/fixtures/home")
# The last successful fixture scrape was 2026-11-26 05:57:15 UTC.
# This instant exercises both due and still-fresh P1 targets after build.
NOW = "2026-11-27T05:45:00+00:00"
PREVIEWS = {
    "default": [],
    "deep": ["--deep"],
    "forced": ["--flights", "CA101", "--regs", "B-6513", "--boards", "RCTP,VHHH", "--search"],
}
DECISIONS = "decisions.json.gz"
REPORT = "report.json.gz"
DETAIL = "report_detail.json.gz"
TARGETS = "target_states.json"
PREVIEW = "fetch_preview.json"
MISSING = object()


def read_json(path):
    if path.suffix == ".gz":
        import gzip

        with gzip.open(path, "rt", encoding="utf-8") as f:
            return json.load(f)
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def peak_working_set_reader():
    """Prepare the OS reader before build, then read the high-water mark in bytes."""
    if sys.platform == "win32":
        import ctypes as ct
        from ctypes import wintypes as wt

        class Counters(ct.Structure):
            _fields_ = [("cb", wt.DWORD), ("PageFaultCount", wt.DWORD)] + [
                (name, ct.c_size_t) for name in (
                    "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                    "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage",
                )
            ]

        current = ct.WinDLL("kernel32").GetCurrentProcess
        current.restype = wt.HANDLE
        get_counters = ct.WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
        get_counters.argtypes = [wt.HANDLE, ct.POINTER(Counters), wt.DWORD]
        get_counters.restype = wt.BOOL
        handle, counters = current(), Counters()
        counters.cb = ct.sizeof(counters)

        def peak():
            if not get_counters(handle, ct.byref(counters), counters.cb):
                raise ct.WinError(ct.get_last_error())
            return counters.PeakWorkingSetSize

        return "GetProcessMemoryInfo.PeakWorkingSetSize", peak

    import resource

    scale = 1 if sys.platform == "darwin" else 1024
    return "getrusage(RUSAGE_SELF).ru_maxrss", lambda: resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale


def cli_child(stage, season, out):
    """Call vcca_plan.main in a clean child process, including parsing and dispatch."""
    import datetime as dt
    import time

    frozen = dt.datetime.fromisoformat(NOW)

    class FrozenDatetime(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(frozen.timestamp(), tz)

    dt.datetime = FrozenDatetime
    time.time = frozen.timestamp

    def offline(event, args):
        if event in ("socket.getaddrinfo", "socket.connect", "socket.sendto"):
            raise RuntimeError("The R1 comparison must run offline")

    sys.addaudithook(offline)
    if stage == "build":
        method, peak = peak_working_set_reader()

    sys.path.insert(0, str(Path.cwd()))
    from vcca_plan import main

    args = ["--season", season]
    if stage != "fetch":
        rc = main([*args, stage])
        if stage == "build" and not rc:
            write_json(out / "build_peak.json", {"bytes": peak(), "method": method})
        return rc

    from dataclasses import asdict

    from vcca import fr24_fetch

    plans = {}
    print_plan = fr24_fetch._print_plan

    def record(plan, targets, cfg, *args, **kwargs):
        plans[case] = {"targets": [asdict(t) for t in targets], "fetch_settings": asdict(cfg.fetch),
                       "plan": asdict(plan), "estimated_requests": plan.est_requests,
                       "by_kind_priority": plan.by_kind_priority(), "by_reason": plan.by_reason()}
        return print_plan(plan, targets, cfg, *args, **kwargs)

    fr24_fetch._print_plan = record
    for case, options in PREVIEWS.items():
        print(f"\n=== {case} ===")
        rc = main([*args, "fetch", "--dry-run", *options])
        if rc or case not in plans:
            raise RuntimeError(f"fetch preview {case!r} failed (exit {rc})")
    write_json(out / PREVIEW, plans)
    return 0


def run_cli(repo, home, out, stage, season):
    import os
    import subprocess

    env = dict(os.environ, VCCA_HOME=str(home), VCCA_PLAN_CACHE="0",
               PYTHONHASHSEED="0", PYTHONIOENCODING="utf-8")
    # Resolve the wrapper against its own location even when running the B1 checkout.
    cmd = [sys.executable, "-B", str(Path(__file__).resolve()), "_cli", stage, season, str(out)]
    log = out / f"{stage}.log"
    with log.open("wb") as f:
        proc = subprocess.run(cmd, cwd=repo, env=env, stdout=f, stderr=subprocess.STDOUT, timeout=120)
    if proc.returncode:
        raise RuntimeError(f"{stage} exited {proc.returncode}; see {log}")


def csv_rows(path):
    import csv

    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.reader(f))


def capture(repo, out, *, inputs=None):
    from datetime import datetime
    from shutil import copytree

    if not (repo / "vcca_plan.py").is_file():
        raise ValueError(f"Missing CLI in {repo}")
    out.mkdir(parents=True)
    if inputs is None:
        inputs = out / "inputs"
        copytree(repo / FIXTURE, inputs)
    fixture = read_json(inputs / "fixture.json")
    season = fixture["season"]
    home = out / "home"
    copytree(inputs, home)
    # Build starts with the original, unmigrated DB. The later preview sees the
    # target tiers actually written by build, as it would in normal CLI usage.
    for stage in ("build", "export", "fetch"):
        run_cli(repo, home, out, stage, season)
    now = datetime.fromisoformat(NOW)
    run = home / "seasons" / season / "output" / now.strftime("%Y-%m-%d_%H%M")
    data, report = read_json(run / DECISIONS), read_json(run / REPORT)
    detail, summary = read_json(run / DETAIL), read_json(run / "summary.json")
    n = len(data["decisions"])
    if (data["meta"]["generated_at"] != now.strftime("%Y-%m-%d %H:%M:%S")
            or summary["exported_at"] != data["meta"]["generated_at"]
            or not summary["closure_ok"] or summary["plan"]["rows"] != fixture["plan"]["rows"]
            or not data["meta"]["fr24_rows"] or not n == len(report["rows"]) == len(detail)):
        raise RuntimeError(f"Unexpected clock, fixture scope or incomplete pipeline outputs in {run}")
    metrics = {
        "source_checkout": str(repo),
        "python": {"executable": sys.executable, "version": sys.version.split()[0], "platform": sys.platform},
        "fixed_now": NOW,
        "run": run.relative_to(out).as_posix(),
        "decisions": n,
        "decision_counts": data["meta"]["counts"],
        "fr24_observations": data["meta"]["fr24_rows"],
        "csv_rows": {p.name: len(csv_rows(p)) - 1 for p in sorted(run.glob("*.csv"))},
        "build_targets": len(read_json(run / TARGETS)),
        "fetch_previews": {case: {"targets": len(p["targets"]), "requests": p["estimated_requests"],
                                  "skipped_fresh": p["plan"]["skipped_fresh"],
                                  "items_by_kind_priority": p["by_kind_priority"]}
                           for case, p in read_json(out / PREVIEW).items()},
        "gzip_bytes": {name: (run / name).stat().st_size for name in (DECISIONS, DETAIL)},
        "build_peak_working_set": read_json(out / "build_peak.json"),
    }
    write_json(out / "metrics.json", metrics)
    return metrics


def show(value):
    return "<missing>" if value is MISSING else json.dumps(value, ensure_ascii=False)[:400]


def differences(before, after, loc, allow_added=lambda key: False):
    """Compare typed JSON, every old key and list position included."""
    if type(before) is not type(after):
        yield f"{loc}: B1 {show(before)} -> R1 {show(after)}"
    elif isinstance(before, dict):
        for key in sorted(before.keys() | after.keys()):
            if key in before or not allow_added((key,)):
                yield from differences(before.get(key, MISSING), after.get(key, MISSING), f"{loc}.{key}",
                                       lambda path, key=key: allow_added((key, *path)))
    elif isinstance(before, list):
        yield from compare_rows(before, after, loc)
    elif before != after:
        yield f"{loc}: B1 {show(before)} -> R1 {show(after)}"


def compare_rows(before, after, loc, additions=(), label=lambda row: ""):
    from itertools import zip_longest

    if len(before) != len(after):
        yield f"{loc}: length B1 {len(before)} -> R1 {len(after)}"
    for i, (left, right) in enumerate(zip_longest(before, after, fillvalue=MISSING), 1):
        row = right if left is MISSING else left
        yield from differences(left, right, f"{loc}[row {i}{label(row)}]",
                               lambda path: len(path) == 1 and path[0] in additions)


def decision_label(row):
    t = row["target"]
    key = " ".join(t[k] for k in ("callsign", "orig", "dest")).strip()
    return f" {row['vroute_id'] or key or row['category']}"


def compare_runs(b1, r1, base_metrics, candidate_metrics):
    before, after = b1 / base_metrics["run"], r1 / candidate_metrics["run"]
    left, right = read_json(before / DECISIONS), read_json(after / DECISIONS)
    yield from compare_rows(left.pop("decisions"), right.pop("decisions"), f"{DECISIONS}.decisions",
                            {"slot_evidence"}, decision_label)
    # Only new provenance keys and the new R1 thresholds are exempt; never
    # discard any old metadata value (including warnings and old thresholds).
    yield from differences(left, right, DECISIONS, lambda p: (
        len(p) == 2 and p[0] == "meta" or p in {
            ("meta", "thresholds", "absent_min_weeks"), ("meta", "thresholds", "fresh_max_days"),
        }
    ))
    yield from compare_rows(read_json(before / REPORT)["rows"], read_json(after / REPORT)["rows"],
                            f"{REPORT}.rows", {"se", "ss"})
    yield from compare_rows(read_json(before / DETAIL), read_json(after / DETAIL), DETAIL, {"sev"})
    yield from differences(read_json(before / TARGETS), read_json(after / TARGETS), TARGETS)
    yield from differences(read_json(b1 / PREVIEW), read_json(r1 / PREVIEW), PREVIEW)

    left_files, right_files = ({p.name for p in d.glob("*.csv")} for d in (before, after))
    for name in sorted(left_files - right_files):
        yield f"{name}: CSV missing in R1"
    for name in sorted(right_files - left_files):
        yield f"{name}: added CSV in R1"
    for name in sorted(left_files & right_files):
        a, b = before / name, after / name
        if a.read_bytes() != b.read_bytes():
            delta = list(compare_rows(csv_rows(a), csv_rows(b), name))
            yield from delta or [f"{name}: CSV text/encoding differs although parsed cells match"]


def print_sizes(base, candidate=None):
    def fmt(value, old=None):
        change = "" if old is None else f" ({value - old:+,} B, {value / old - 1:+.1%})"
        return f"{value:,} B{change}"

    for name, n in base["gzip_bytes"].items():
        newer = f" -> R1 {fmt(candidate['gzip_bytes'][name], n)}" if candidate else ""
        print(f"{name}: B1 {fmt(n)}{newer}")
    peak = base["build_peak_working_set"]
    newer = ""
    if candidate:
        value = candidate["build_peak_working_set"]
        comparable = base["python"] == candidate["python"] and peak["method"] == value["method"]
        newer = f" -> R1 {fmt(value['bytes'], peak['bytes'] if comparable else None)}"
        if not comparable:
            newer += " (different Python runtime or measurement method)"
    print(f"Build peak working set ({peak['method']}): B1 {fmt(peak['bytes'])}{newer}")


def main():
    import argparse

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="mode", required=True)
    for mode in ("capture", "compare"):
        cmd = sub.add_parser(mode)
        if mode == "compare":
            cmd.add_argument("baseline", type=Path)
        cmd.add_argument("output", type=Path)
        cmd.add_argument("--repo", type=Path, default=REPO)
    a = p.parse_args()
    out, repo = a.output.resolve(), a.repo.resolve()
    if a.mode == "capture":
        metrics = capture(repo, out)
        print(f"B1 captured: {metrics['decisions']} decisions, {metrics['build_targets']} build targets; {out}")
        print_sizes(metrics)
        return 0
    b1 = a.baseline.resolve()
    base = read_json(b1 / "metrics.json")
    if base["fixed_now"] != NOW:
        raise ValueError(f"Baseline clock is {base['fixed_now']}, expected {NOW}")
    candidate = capture(repo, out, inputs=b1 / "inputs")
    delta = list(compare_runs(b1, out, base, candidate))
    report = out / "differences.txt"
    result = f"{len(delta)} differences (including missing/added rows or files)" if delta else (
        f"PASS: {base['decisions']} decisions and matching report rows, "
        f"{len(base['csv_rows'])} CSV files, {base['build_targets']} build targets, all fetch previews match"
    )
    report.write_text("\n".join([result, *delta]) + "\n", encoding="utf-8")
    print(result)
    print_sizes(base, candidate)
    for line in delta[:12]:
        print(line)
    print(f"Evidence: {report} and {out / 'metrics.json'}")
    return int(bool(delta))


if __name__ == "__main__":
    if sys.argv[1:2] == ["_cli"]:
        _, _, stage, season, out = sys.argv
        raise SystemExit(cli_child(stage, season, Path(out)))
    raise SystemExit(main())
