"""One-shot heavy tasks of the web app, run in a short-lived child process (``python -m vcca.worker <task>``).

Why: the web server is ONE long-lived process. Parsing CAAC plans, loading VAMSYS snapshots or a run's decisions
needs 50-200 MB for a moment, and CPython rarely hands that memory back to the system, so doing it in the server
keeps its footprint high for good (and holds the GIL while other requests wait). A child process returns all of it
when it exits. The web process only reads the small results.

Protocol: the task arguments arrive as one JSON object on stdin; the result is one JSON object on stdout:
``{"ok": true, "result": ...}`` or ``{"ok": false, "error": "...", "type": "<exception class>"}``. Anything the task
itself prints goes to stderr. ``run_task`` is the caller side (``VCCA_WORKER_INPROCESS=1`` runs tasks in the calling
process instead, for debugging).

Tasks:
  status        {season_dir}                         -> vcca.status.collect_status
  report        {season_dir, run}                    -> writes report.json.gz + report_detail.json.gz when stale
  diff          {season_dir, run, prev}              -> payload["diff"] against another run
  check_plan    {path, season_dir}                   -> {rows, sheets, fd23?, fd24?} of an uploaded plan .xls
  vamsys_check  {src, dst, site}                     -> slim copy src -> dst, then every workspace must load
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

WORK_DIR = Path(__file__).resolve().parent.parent
DEFAULT_TIMEOUT_S = 600


class WorkerError(Exception):
    """The task raised (``type`` = its exception class name) or the child process failed."""

    def __init__(self, message: str, type_: str = ""):
        super().__init__(message)
        self.type = type_


# =====================================================================================================================
# tasks (run in the child)
# =====================================================================================================================
def _cfg(season_dir: str, **kw):
    from . import config as C

    return C.load_config(Path(season_dir), strict=False, **kw)


def t_status(a: dict) -> Any:
    from .status import collect_status

    return collect_status(Path(a["season_dir"]))


def _labels_vamsys(cfg):
    try:
        from .vamsys import load_vamsys

        return load_vamsys(cfg)
    except Exception:  # noqa: BLE001 - fleet labels are cosmetic; fall back to fleet IDs
        return None


def t_report(a: dict) -> Any:
    from . import export_html as H

    cfg = _cfg(a["season_dir"], derive_dates=False)
    rd = cfg.output_root / a["run"]
    if H.report_files_fresh(rd):
        return {"written": False}
    H.write_report_files(rd, H.payload_for_run(cfg, rd, vamsys=_labels_vamsys(cfg)))
    return {"written": True}


def t_diff(a: dict) -> Any:
    from . import export_html as H

    cfg = _cfg(a["season_dir"], derive_dates=False)
    return H.diff_for_runs(cfg.output_root / a["run"], cfg.output_root / a["prev"])


def t_check_plan(a: dict) -> Any:
    from . import caac, config as C

    path = Path(a["path"])
    rows, sheets = 0, set()
    for sname, _, _ in caac.iter_plan_rows(path):
        rows += 1
        sheets.add(sname)
    if not rows:
        raise ValueError("没有数据行")
    info: dict[str, Any] = {"rows": rows, "sheets": sorted(sheets)}
    try:
        cfg = _cfg(a["season_dir"], derive_dates=False)
        fd23, fd24 = caac.fd23_fd24_modes([path], cfg.target_ops)
        info.update(fd23=fd23, fd24=fd24)
    except C.ConfigError:
        pass
    return info


def t_vamsys_check(a: dict) -> Any:
    """Slim copy (only the tables this tool reads; no secrets) + every workspace of it must load."""
    from . import vamsys

    src, dst, site = Path(a["src"]), Path(a["dst"]), a["site"]
    dropped = vamsys.slim_copy(src, dst)
    wss = vamsys.list_workspaces(dst, site["collection"])
    if not wss:
        raise ValueError("数据库里没有工作区")
    for w in wss:
        try:
            vs = vamsys.load_vamsys(db_path=dst, workspace_id=w["id"], collection=site["collection"],
                                    target_ops=site["ops"])
            c = vs.counts()
            w.update(ok=True, airports=c["airports"], commercial_routes=c["commercial_routes"])
        except Exception as e:  # noqa: BLE001
            w.update(ok=False, error=f"{type(e).__name__}: {e}")
    if not any(w["ok"] for w in wss):
        raise ValueError("没有可读取的工作区: " + "; ".join(f"{w['name']}: {w['error']}" for w in wss))
    sel = vamsys.pick_workspace([w for w in wss if w["ok"]], site["workspace_id"])
    info: dict[str, Any] = {"workspaces": wss, "selected": sel, "configured": site["workspace_id"] or None,
                            "needs_selection": sel is None or sel != site["workspace_id"], "dropped_tables": dropped}
    cur = next((w for w in wss if w["id"] == sel), None)
    if cur:
        info.update(workspace_name=cur["name"], revision=cur["revision"],
                    storage_revision=cur["storage_revision"], routes=cur["routes"])
    return info


TASKS: dict[str, Callable[[dict], Any]] = {"status": t_status, "report": t_report, "diff": t_diff,
                                           "check_plan": t_check_plan, "vamsys_check": t_vamsys_check}


def _run_here(task: str, args: dict) -> dict:
    try:
        return {"ok": True, "result": TASKS[task](args)}
    except Exception as e:  # noqa: BLE001 - reported to the caller as data
        return {"ok": False, "error": str(e) or type(e).__name__, "type": type(e).__name__}


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in TASKS:
        print(f"usage: python -m vcca.worker {{{'|'.join(TASKS)}}}  (JSON arguments on stdin)", file=sys.stderr)
        return 2
    args = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
    out = sys.stdout.buffer
    sys.stdout = sys.stderr                     # task output must not mix with the result
    res = _run_here(argv[0], args)
    out.write(json.dumps(res, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8"))
    out.flush()
    return 0


# =====================================================================================================================
# caller side (the web process)
# =====================================================================================================================
def run_task(task: str, args: dict, *, timeout: float = DEFAULT_TIMEOUT_S) -> Any:
    """Run ``task`` in a child process and return its result; raises WorkerError."""
    if task not in TASKS:
        raise ValueError(task)
    if os.environ.get("VCCA_WORKER_INPROCESS") == "1":
        res = _run_here(task, args)
    else:
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        try:
            p = subprocess.run([sys.executable, "-m", "vcca.worker", task], cwd=str(WORK_DIR), env=env,
                               input=json.dumps(args, ensure_ascii=False).encode("utf-8"),
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise WorkerError(f"{task} 超时（{int(timeout)} 秒）") from None
        try:
            res = json.loads(p.stdout.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            tail = p.stderr.decode("utf-8", "replace").strip().splitlines()[-5:]
            raise WorkerError(f"{task} 子进程失败（退出码 {p.returncode}）: " + " | ".join(tail)) from None
        if p.stderr:
            sys.stderr.write(p.stderr.decode("utf-8", "replace"))
    if not res.get("ok"):
        raise WorkerError(res.get("error", "?"), res.get("type", ""))
    return res.get("result")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
