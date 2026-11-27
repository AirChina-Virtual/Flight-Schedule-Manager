"""vCCA season flight-plan tool — single entry point.

    python vcca_plan.py                      text menu
    python vcca_plan.py status               config, plan files, VAMSYS, credentials, FR24 cache
    python vcca_plan.py fetch [--deep] [--flights CA1,CA2] [--regs B-1,B-2] [--boards ZBAA] [--search] [--fleet-pages]
                              [--dry-run]
    python vcca_plan.py build                compute -> output/<time>/decisions.json.gz
    python vcca_plan.py export [--run NAME]  decisions -> xlsx / csv / report data / summary (--html: report.html)
    python vcca_plan.py compact-runs [--write]  shrink older run folders (gzip decisions, drop report.html)
    python vcca_plan.py run [--deep]         fetch + build + export
    python vcca_plan.py test [--full]        unittest discovery in tests/ (fixture data; --full: real $VCCA_HOME, read only)
    python vcca_plan.py serve [--port 8770]  development web server on 127.0.0.1 (production: gunicorn)
    python vcca_plan.py web-user set NAME | list | delete NAME      web front end accounts
    python vcca_plan.py migrate-config --from OLD/season.toml [--write]   old season.toml -> settings.toml + season.toml

Global: --season 2026-27-1 (default: the latest season under $VCCA_HOME/seasons)
Data directory: $VCCA_HOME (default /srv/vcca), see README.md.
"""

from __future__ import annotations

import argparse
import sys
import unittest
from pathlib import Path

WORK_DIR = Path(__file__).resolve().parent
if str(WORK_DIR) not in sys.path:
    sys.path.insert(0, str(WORK_DIR))

for _s in (sys.stdout, sys.stderr):  # never fail on a non-UTF-8 console
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from vcca import config as C  # noqa: E402


EXIT_NOT_IMPLEMENTED = 2
DEV_HOST = "127.0.0.1"


def _csv_list(s: str | None) -> list[str] | None:
    return [x.strip().upper() for x in s.split(",") if x.strip()] if s else None


# ------------------------------------------------------------------ status -------------------------------------------
def collect_status(season: str | None = None) -> dict:
    """Structured status (the web app's /api/status); ``cmd_status`` prints the same data."""
    from vcca.status import collect_status as _collect

    return _collect(season)


def cmd_status(args) -> int:
    from vcca.status import print_status

    return print_status(collect_status(args.season))


# ------------------------------------------------------------------ pipeline commands --------------------------------
def _load_cfg(args):
    return C.load_config(args.season)


def cmd_fetch(args) -> int:
    from vcca import fr24_fetch

    cfg = _load_cfg(args)
    rep = fr24_fetch.fetch(cfg, deep=args.deep, flights=_csv_list(args.flights), regs=_csv_list(args.regs),
                           boards=_csv_list(args.boards), search=args.search, dry_run=args.dry_run,
                           fleet_pages=getattr(args, "fleet_pages", False))          # `run` has no such flag
    return 1 if rep.stopped_early else 0


def cmd_build(args) -> int:
    from vcca import reconcile

    cfg = _load_cfg(args)
    run_dir = reconcile.build(cfg)
    print(f"decisions.json -> {run_dir}")
    return 0


def cmd_export(args) -> int:
    """Decisions of one run (default: latest) -> xlsx + FlightOpsDesk CSVs + report.json.gz / report_detail.json.gz
    (the result page; ``--html``: also the single-file report.html) + summary.json."""
    from vcca import export_csv, export_html, export_xlsx, report_summary, vamsys
    from vcca.models import load_decisions

    cfg = _load_cfg(args)
    run_dir = cfg.resolve_run(getattr(args, "run", None))
    if run_dir is None or not C.has_decisions(run_dir):
        print(f"找不到含决策文件的运行目录（{getattr(args, 'run', None) or '最新'}），请先 build。")
        return 1
    log = report_summary.setup_run_log(run_dir)
    log.info("export %s", run_dir)
    meta, decisions = load_decisions(run_dir)
    vs = vamsys.load_vamsys(cfg)
    prev_dir = export_html.previous_run(cfg, run_dir)
    paths = [export_xlsx.export_xlsx(run_dir, meta, decisions, cfg, vs)]
    previous = (prev_dir.name, load_decisions(prev_dir)[1]) if prev_dir else None
    payload = export_html.build_payload(meta, decisions, cfg, vamsys=vs, previous=previous)
    del previous
    paths += export_html.write_report_files(run_dir, payload)
    del payload
    html = run_dir / export_html.HTML_NAME
    if getattr(args, "html", False):
        paths.append(export_html.write_report_html(run_dir, export_html.report_title(meta.to_dict())))
    elif html.is_file():
        html.unlink()               # an older export's report.html would no longer match; the web app streams it
    csv_plan = export_csv.plan_csv(meta, decisions, cfg)
    warnings = list(csv_plan.warnings)
    rc = 0
    try:
        csvs = export_csv.export_csv(run_dir, meta, decisions, cfg, vs)
    except export_csv.CsvValidationError as e:
        log.error("%s", e)
        export_csv.remove_old_csvs(run_dir)  # never leave CSVs from an older export next to a failed one
        warnings.append(f"CSV 自检失败 {len(e.errors)} 条，未写出 CSV（详见 run.log）")
        csvs, rc = [], 1
    paths += csvs
    summary = report_summary.summarize(meta, decisions, csv_counts=export_csv.csv_counts(csvs),
                                       files=paths, warnings=warnings, vamsys=vs)
    paths.append(report_summary.write_summary(run_dir, meta, decisions, summary=summary))
    summary["files"] = [p.name for p in paths]
    report_summary.print_summary(summary)
    print(f"\n输出目录 {run_dir}")
    log.info("export done: %s", ", ".join(p.name for p in paths))
    return rc


def cmd_run(args) -> int:
    """fetch + build + export (the new run directory)."""
    from vcca import reconcile

    args.flights = args.regs = args.boards = None
    args.search = args.dry_run = False
    rc = cmd_fetch(args)
    if rc:
        print("fetch 未完成（已保存进度）；继续用现有缓存 build。")
    cfg = _load_cfg(args)
    run_dir = reconcile.build(cfg)
    print(f"decisions.json -> {run_dir}")
    args.run = str(run_dir)
    return cmd_export(args)


def cmd_compact_runs(args) -> int:
    """Shrink run folders written before the lightweight format: decisions.json -> decisions.json.gz (same content,
    compact), report.json.gz / report_detail.json.gz written, report.html removed (the web app streams it; ``export
    --html`` writes it again). Lossless; preview unless --write."""
    from vcca import export_html as H, vamsys
    from vcca.models import read_json_any, write_json_gz

    seasons = [C.load_config(args.season, strict=False).season_dir] if args.season else C.discover_seasons()
    total_before = total_after = 0
    for sdir in seasons:
        cfg = C.load_config(sdir, strict=False, derive_dates=False)
        vs = None
        for rd in cfg.list_runs():
            old_json, html = rd / C.DECISIONS_JSON, rd / H.HTML_NAME
            todo = []
            if old_json.is_file() and not (rd / C.DECISIONS_GZ).is_file():
                todo.append("decisions.json -> .gz")
            if C.has_decisions(rd) and not H.report_files_fresh(rd):
                todo.append("报告数据")
            if html.is_file():
                todo.append("删除 report.html")
            if not todo:
                continue
            before = sum(f.stat().st_size for f in rd.iterdir() if f.is_file())
            if args.write:
                if old_json.is_file() and not (rd / C.DECISIONS_GZ).is_file():
                    data = read_json_any(old_json)
                    tmp = rd / (C.DECISIONS_GZ + ".tmp")
                    write_json_gz(tmp, data)
                    if read_json_any(tmp) != data:
                        tmp.unlink()
                        raise RuntimeError(f"{rd.name}: 压缩后内容不一致，未改动")
                    tmp.replace(rd / C.DECISIONS_GZ)
                    del data
                    old_json.unlink()
                if C.has_decisions(rd) and not H.report_files_fresh(rd):
                    if vs is None:
                        try:
                            vs = vamsys.load_vamsys(cfg)
                        except Exception:  # noqa: BLE001 - labels fall back to fleet IDs
                            vs = False
                    H.ensure_report_files(cfg, rd, vamsys=vs or None)
                html.unlink(missing_ok=True)
                after = sum(f.stat().st_size for f in rd.iterdir() if f.is_file())
            else:
                after = before
            total_before += before
            total_after += after
            print(f"{sdir.name}/{rd.name}: {'；'.join(todo)}" +
                  (f"  {before / 2**20:.1f} MB -> {after / 2**20:.1f} MB" if args.write else f"  ({before / 2**20:.1f} MB)"))
    if not total_before:
        print("没有需要压缩的运行目录。")
    elif args.write:
        print(f"合计 {total_before / 2**20:.1f} MB -> {total_after / 2**20:.1f} MB")
    else:
        print(f"合计 {total_before / 2**20:.1f} MB。加 --write 执行（无损，可随时重新导出）。")
    return 0


def cmd_test(args) -> int:
    """Plain: the bundled fixture data (tests/fixtures/home). --full: also the acceptance tests on the real data in
    $VCCA_HOME, which the tests only read (VCCA_TEST_HOME, see tests/_support.py)."""
    import os

    if getattr(args, "full", False):
        home = C.vcca_home()                       # ConfigError when $VCCA_HOME does not exist
        os.environ["VCCA_TEST_HOME"] = str(home)
        print(f"测试数据：{home}（只读，含全量数据验收测试）")
    else:
        os.environ.pop("VCCA_TEST_HOME", None)
        print("测试数据：tests/fixtures/home（随代码的样本数据；全量数据验收用 test --full）")
    suite = unittest.defaultTestLoader.discover(str(WORK_DIR / "tests"), pattern="test_*.py",
                                                top_level_dir=str(WORK_DIR))
    res = unittest.TextTestRunner(verbosity=2 if args.verbose else 1).run(suite)
    return 0 if res.wasSuccessful() else 1


def cmd_serve(args) -> int:
    """Development web server: stdlib wsgiref, one thread per request, 127.0.0.1 only (production: gunicorn behind
    nginx, see deploy/)."""
    from socketserver import ThreadingMixIn
    from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

    from vcca import webapp

    state = C.state_dir()
    if not webapp.load_users(state):
        print(f"还没有网页账号（{state / webapp.USERS_FILE}）。")
        if sys.stdin is not None and sys.stdin.isatty():
            name = input("现在创建账号，输入用户名（直接回车跳过）: ").strip()
            if name:
                _web_user_set(name)
        else:
            print("请先运行: vcca_plan.py web-user set <用户名>")

    class _Server(ThreadingMixIn, WSGIServer):
        daemon_threads = True
        allow_reuse_address = False

    class _Handler(WSGIRequestHandler):
        def log_request(self, code="-", size="-"):  # only errors and writes; polling GETs stay quiet
            if self.command != "GET" or not str(code).startswith(("2", "3")):
                super().log_request(code, size)

    app = webapp.create_app()
    try:
        httpd = make_server(DEV_HOST, args.port, app, server_class=_Server, handler_class=_Handler)
    except OSError as e:
        print(f"无法监听 {DEV_HOST}:{args.port}: {e}")
        return 1
    print(f"vCCA 开发服务器: http://{DEV_HOST}:{args.port}/   （数据目录 {C.vcca_home()}）  Ctrl+C 停止")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n停止中…")
    finally:
        httpd.server_close()
        app.shutdown()
    return 0


def _web_user_set(name: str) -> int:
    import getpass

    from vcca import webapp

    if not webapp.USERNAME_RE.fullmatch(name):
        print("用户名只能包含字母、数字、. _ -（1–32 个字符）")
        return 1
    pw = getpass.getpass(f"{name} 的新密码: ")
    if len(pw) < 8:
        print("密码至少 8 个字符。")
        return 1
    if getpass.getpass("再输入一次: ") != pw:
        print("两次输入不一致。")
        return 1
    created = webapp.set_user(C.state_dir(), name, pw)
    print(f"{'已创建' if created else '已修改密码'}: {name}  （{C.state_dir() / webapp.USERS_FILE}）")
    return 0


def cmd_web_user(args) -> int:
    from vcca import webapp

    if args.action == "set":
        if not args.name:
            print("用法: web-user set <用户名>")
            return 1
        return _web_user_set(args.name)
    if args.action == "delete":
        ok = webapp.delete_user(C.state_dir(), args.name or "")
        print("已删除" if ok else "没有这个账号")
        return 0 if ok else 1
    users = webapp.load_users(C.state_dir())
    for n, u in sorted(users.items()):
        print(f"{n}  创建 {u.get('created', '-')}  修改 {u.get('updated', '-')}")
    if not users:
        print("（无账号）")
    return 0


def cmd_migrate_config(args) -> int:
    """Old all-in-one season.toml -> slim $VCCA_HOME/settings.toml + seasons/<name>/season.toml."""
    m = C.migrate_config(args.from_file, args.name)
    print(f"# ===== settings.toml =====\n{m.settings_text}")
    print(f"# ===== seasons/{m.season_name}/season.toml =====\n{m.season_text}")
    print(f"# 已省略（等于默认值或不再是配置项）: {', '.join(m.dropped) or '无'}")
    if not args.write:
        print("\n（预览；加 --write 写入 $VCCA_HOME）")
        return 0
    lay = C.layout()
    targets = [(lay.settings, m.settings_text), (lay.seasons / m.season_name / C.SEASON_FILE, m.season_text)]
    exists = [str(f) for f, _ in targets if f.exists()]
    if exists and not args.force:
        print(f"\n已存在，未写入（确认覆盖请加 --force）: {', '.join(exists)}")
        return 1
    for f, text in targets:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
        print(f"已写入 {f}")
    return 0


COMMANDS = {"status": cmd_status, "fetch": cmd_fetch, "build": cmd_build, "export": cmd_export,
            "run": cmd_run, "test": cmd_test, "serve": cmd_serve, "web-user": cmd_web_user,
            "migrate-config": cmd_migrate_config, "compact-runs": cmd_compact_runs}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="vcca_plan.py", description="vCCA 航季航班计划工具（CAAC 计划 + FR24 vs VAMSYS）")
    p.add_argument("--season", help="航季文件夹名或路径（默认：$VCCA_HOME/seasons 下最新的航季）")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("status", help="配置、文件、账号、缓存覆盖率与新鲜度")
    f = sub.add_parser("fetch", help="增量抓取 FR24")
    f.add_argument("--deep", action="store_true", help="全机队注册号扫描")
    f.add_argument("--flights", help="只抓这些班号（逗号分隔）")
    f.add_argument("--regs", help="只抓这些注册号（逗号分隔）")
    f.add_argument("--boards", help="抓这些机场看板（逗号分隔 ICAO）")
    f.add_argument("--search", action="store_true", help="刷新搜索索引")
    f.add_argument("--fleet-pages", action="store_true", help="先读取 FR24 机队页面（默认每 7 天一次，--deep 也会读）")
    f.add_argument("--dry-run", action="store_true", help="只列出将抓的目标与请求数")
    sub.add_parser("build", help="计算 → output/<时间>/decisions.json.gz")
    e = sub.add_parser("export", help="决策 → xlsx / csv / 报告数据 / summary")
    e.add_argument("--run", help="运行目录名（默认最新）")
    e.add_argument("--html", action="store_true", help="另写单文件离线报告 report.html")
    cr = sub.add_parser("compact-runs", help="压缩旧运行目录（decisions.json → .gz，删 report.html；默认只预览）")
    cr.add_argument("--write", action="store_true", help="执行（默认只列出）")
    r = sub.add_parser("run", help="fetch + build + export")
    r.add_argument("--deep", action="store_true")
    t = sub.add_parser("test", help="运行规则测试")
    t.add_argument("-v", "--verbose", action="store_true")
    t.add_argument("--full", action="store_true", help="用 $VCCA_HOME 的真实数据（只读）跑全部测试，含全量验收")
    s = sub.add_parser("serve", help="开发用网页服务器（只监听 127.0.0.1，默认端口 8770）")
    s.add_argument("--port", type=int, default=8770)
    w = sub.add_parser("web-user", help="网页前端账号：set <名字>（创建/改密码）、list、delete <名字>")
    w.add_argument("action", choices=["set", "list", "delete"])
    w.add_argument("name", nargs="?")
    mc = sub.add_parser("migrate-config", help="旧 season.toml → 精简的 settings.toml + seasons/<名>/season.toml")
    mc.add_argument("--from", dest="from_file", required=True, help="旧的 season.toml")
    mc.add_argument("--name", help="航季文件夹名（默认：旧文件所在文件夹名）")
    mc.add_argument("--write", action="store_true", help="写入 $VCCA_HOME（默认只预览）")
    mc.add_argument("--force", action="store_true", help="覆盖已存在的文件")
    return p


def dispatch(args) -> int:
    try:
        return COMMANDS[args.cmd](args)
    except NotImplementedError as e:
        what = str(e) or "该功能"
        print(f"\n[尚未实现] {what}\n这一步属于后续重构阶段（见 docs/重构计划.md 第 9 节），当前可用：status、test。")
        return EXIT_NOT_IMPLEMENTED
    except C.ConfigError as e:
        print(str(e))
        return 1
    except KeyboardInterrupt:
        print("\n已中断。")
        return 130


MENU = [
    ("状态检查 (status)", ["status"]),
    ("增量抓取 FR24 (fetch)", ["fetch"]),
    ("抓取预览 (fetch --dry-run)", ["fetch", "--dry-run"]),
    ("计算决策 (build)", ["build"]),
    ("导出最新结果 (export)", ["export"]),
    ("全流程 (run)", ["run"]),
    ("运行测试 (test)", ["test"]),
    ("网页前端 (serve)", ["serve"]),
]


def menu(season: str | None) -> int:
    parser = build_parser()
    while True:
        print("\n==== vCCA 航季计划工具 ====")
        for i, (label, _) in enumerate(MENU, 1):
            print(f"  {i}. {label}")
        print("  0. 退出")
        try:
            choice = input("选择: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if choice in ("0", "q", ""):
            return 0
        if not choice.isdigit() or not 1 <= int(choice) <= len(MENU):
            print("无效选择。")
            continue
        argv = (["--season", season] if season else []) + MENU[int(choice) - 1][1]
        dispatch(parser.parse_args(argv))


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.cmd:
        return menu(args.season)
    return dispatch(args)


if __name__ == "__main__":
    sys.exit(main())
