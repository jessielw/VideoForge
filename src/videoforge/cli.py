"""Command line entry point: videoforge serve | node | validate | plan | run."""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
import os
from pathlib import Path
import re
import socket
import sys
from typing import TYPE_CHECKING

from rich.console import Console
from rich.markup import escape
from rich.table import Table

from videoforge.core.config import load_app_config
from videoforge.core.models import Issue, Plan, Severity, SourceInfo
from videoforge.core.rule_set import RuleSet
from videoforge.rule_sets import default_rule_set_id, get_rule_set

if TYPE_CHECKING:
    from videoforge.node.agent import Agent
    from videoforge.node.saved import NodeSettings
    from videoforge.server.settings import ServerSettings

console = Console()

_SEV_STYLE = {Severity.BLOCK: "bold red", Severity.WARN: "yellow", Severity.INFO: "dim"}


def _print_issues(issues: list[Issue], min_sev: Severity = Severity.INFO) -> None:
    order = [Severity.INFO, Severity.WARN, Severity.BLOCK]
    for i in issues:
        if order.index(i.severity) >= order.index(min_sev):
            console.print(
                f"  [{_SEV_STYLE[i.severity]}]{i.severity.value:>5}[/] {i.code}: {escape(i.message)}", highlight=False
            )


def report_validation(
    rule_set: RuleSet, targets: list[tuple[str, SourceInfo]], min_sev: Severity, summary: bool
) -> int:
    """Check each release with the rule set's release checks and print the results; 1 if any is blocked."""
    codes: Counter[str] = Counter()
    failed = 0
    for name, info in targets:
        issues = rule_set.validate_release(info)
        shown = [
            i
            for i in issues
            if i.severity is Severity.BLOCK or (min_sev is not Severity.BLOCK and i.severity is Severity.WARN)
        ]
        codes.update(i.code for i in issues if i.severity is not Severity.INFO)
        if any(i.severity is Severity.BLOCK for i in issues):
            failed += 1
        if not summary and shown:
            console.print(f"[bold]{escape(name)}[/]")
            _print_issues(shown, min_sev)

    console.print(f"\n{len(targets) - failed}/{len(targets)} pass (no blocking issues)")
    if codes:
        table = Table("issue", "count")
        for code, n in codes.most_common():
            table.add_row(code, str(n))
        console.print(table)
    return 1 if failed else 0


def cmd_validate(args: argparse.Namespace) -> int:
    from videoforge.core.mediainfo_text import parse_mediainfo_text
    from videoforge.core.probe import probe

    app = load_app_config()
    rule_set = get_rule_set(args.rule_set or default_rule_set_id(app.rule_set))
    targets: list[tuple[str, SourceInfo]] = []
    for path in args.paths:
        if path.suffix == ".txt":
            targets.append((path.name, parse_mediainfo_text(path.read_text(encoding="utf-8"), name=path.stem)))
        else:
            targets.append((path.name, probe(path, app.tools.mkvmerge)))
    return report_validation(rule_set, targets, Severity(args.min_severity), args.summary)


_FLAG_NAMES = (
    ("default", "default"),
    ("forced", "forced"),
    ("hearing_impaired", "sdh"),
    ("commentary", "commentary"),
    ("original", "original"),
    ("visual_impaired", "AD"),
)


def _flags(track) -> str:
    return ", ".join(name for key, name in _FLAG_NAMES if getattr(track, key))


def print_plan(plan: Plan) -> None:
    status = {Severity.BLOCK: "[bold red]BLOCKED[/]", Severity.WARN: "[yellow]WARN[/]", None: "[green]READY[/]"}[
        plan.status
    ]
    console.print(f"\n[bold]{escape(plan.source.name)}[/]  {status}  {plan.resolution}  orig={plan.original_language}")
    table = Table("#", "type", "action", "title", "lang", "flags", "from", show_lines=False)
    for i, a in enumerate(plan.audio, 1):
        src = a.source
        action = a.action.value + (f" {a.bitrate_kbps}k" if a.bitrate_kbps else "") + (" +upmix" if a.upmix_50 else "")
        table.add_row(
            str(i),
            "audio",
            action,
            a.title,
            a.language,
            _flags(a),
            escape(f"#{src.index + 1} {src.format_name} {src.layout} {src.title}"),
        )
    for i, s in enumerate(plan.subs, 1):
        src = s.source
        where = src.external_path.name if src.external_path else f"#{src.index + 1} {src.format.value} {src.title}"
        table.add_row(str(i), "sub", s.slot or src.format.value, s.title, s.language, _flags(s), escape(where))
    console.print(table)
    _print_issues(plan.issues)


def cmd_plan(args: argparse.Namespace) -> int:
    from videoforge.core.jobs import discover_jobs, plan_job, probe_inputs

    app = load_app_config()
    rule_set = get_rule_set(args.rule_set or default_rule_set_id(app.rule_set))
    found = discover_jobs(args.paths, app)
    for e in found.unmatched.encodes:
        console.print(f"[yellow]Unmatched encode:[/] {escape(e.name)}")
    for e in found.unmatched.subtitles + found.unmatched.chapters:
        console.print(f"[yellow]Unmatched file:[/] {escape(e.name)}")
    blocked = shown = 0
    plans: list[Plan] = []
    for job in found.jobs:
        if args.only and not any(o in job.source.name for o in args.only):
            continue
        plan = plan_job(rule_set, probe_inputs(job, app), original_language=args.orig_lang)
        plans.append(plan)
        print_plan(plan)
        if job.subtitles:
            console.print(
                "  [dim]external: " + escape(", ".join(p.name for p in job.subtitles)) + "[/]", highlight=False
            )
        if plan.chapters_path:
            console.print(f"  [dim]chapters: {escape(str(plan.chapters_path))}[/]", highlight=False)
        blocked += plan.blocked
        shown += 1
    console.print(f"\n{shown - blocked}/{shown} ready")
    if args.out:
        from videoforge.core.plan_io import dump_plans

        dump_plans(plans, args.out)
        console.print(f"Wrote {len(plans)} plan(s) to {escape(str(args.out))}")
    return 1 if blocked else 0


_STATUS_STYLE = {
    "done": "[green]DONE[/]",
    "invalid": "[bold red]INVALID[/]",
    "failed": "[bold red]FAILED[/]",
    "skipped": "[yellow]SKIPPED[/]",
    "cancelled": "[yellow]CANCELED[/]",
    "paused": "[yellow]PAUSED[/]",
}


def cmd_run(args: argparse.Namespace) -> int:
    from videoforge.core.execute.process import CancelToken
    from videoforge.core.job import JobStatus, OutputPolicy
    from videoforge.core.pipeline.run import run_plan
    from videoforge.core.plan_io import load_plans

    app = load_app_config()
    plans = load_plans(args.plan)
    if args.only:
        plans = [p for p in plans if any(o in p.source.name for o in args.only)]
    cancel = CancelToken(encoder_priority=app.encoder_priority, tool_priority=app.tool_priority)

    def log(line: str) -> None:
        if args.verbose:
            console.print(f"    [dim]{escape(line)}[/]", highlight=False)

    def progress(p) -> None:
        if p.fraction == 0.0 or p.reused:
            console.print(f"  [{p.index + 1}/{p.total}] {escape(p.step.label)}", highlight=False)

    results = []
    for n, plan in enumerate(plans, 1):
        console.print(f"\n[bold]({n}/{len(plans)}) {escape(plan.source.name)}[/]")
        try:
            result = run_plan(
                plan,
                args.out_dir,
                get_rule_set(plan.rule_set or default_rule_set_id(app.rule_set)),
                app,
                progress=progress,
                log=log,
                cancel=cancel,
                output_policy=OutputPolicy(args.existing_output),
            )
        except KeyboardInterrupt:
            console.print("[yellow]Interrupted[/]")
            return 130
        results.append(result)
        console.print(f"  {_STATUS_STYLE[result.status]} {escape(str(result.output or ''))}", highlight=False)
        if result.error:
            console.print(f"  {escape(result.error)}", highlight=False)
        _print_issues(result.issues, Severity.WARN)

    counts = Counter(r.status for r in results)
    console.print("\n" + ", ".join(f"{counts[s]} {s.value}" for s in JobStatus if counts[s]))
    return 0 if all(r.status is JobStatus.DONE for r in results) else 1


def _already_running(url: str) -> bool:
    """Whether VideoForge already answers at `url`: its address is printed, and there's no need to start again."""
    import json
    import urllib.request

    try:
        with urllib.request.urlopen(url + "/api/health", timeout=1) as r:  # noqa: S310 (our own http URL)
            if not json.load(r).get("ok"):
                return False
    except (OSError, ValueError):
        return False
    console.print(f"VideoForge is already running on [bold]{url}[/]")
    return True


def _env(name: str, default: str | None = None) -> str | None:
    """A `serve` setting from VIDEOFORGE_<name> (a Docker or Unraid template's variable); its flag still wins."""
    return os.environ.get(f"VIDEOFORGE_{name}", "").strip() or default


def _env_list(name: str) -> list[str]:
    """VIDEOFORGE_<name> as a list: comma- or space-separated."""
    return [v for v in re.split(r"[,\s]+", _env(name) or "") if v]


_ENV_BOOL = {"1": True, "true": True, "yes": True, "on": True, "0": False, "false": False, "no": False, "off": False}
_WILDCARD_HOSTS = {"0.0.0.0": "127.0.0.1", "::": "::1"}  # noqa: S104 (local browser targets for wildcard binds)


def _server_url(host: str, port: int) -> str:
    return f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"


def _machine_hostnames() -> list[str]:
    """Read the machine's name from the OS without trusting names returned by DNS lookups."""
    try:
        name = socket.gethostname().rstrip(".").encode("idna").decode("ascii").lower()
    except (OSError, UnicodeError):
        return []
    labels = name.split(".")
    if len(name) > 253 or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels):
        return []
    return [labels[0], name] if len(labels) > 1 else [name]


def _serve_options(args: argparse.Namespace) -> list[str]:
    """serve's options as given, to start it the same way at login. Its variables are there then too, except that a
    folder has to be a full path."""
    out: list[str] = []
    if args.host != _env("HOST"):
        out += ["--host", args.host]
    if args.port != int(_env("PORT", "8765") or 0):
        out += ["--port", str(args.port)]
    for host in args.allow_host:
        out += ["--allow-host", host]
    for origin in args.allow_origin:
        out += ["--allow-origin", origin]
    if args.plugin_management is not None:
        out.append("--plugin-management" if args.plugin_management else "--no-plugin-management")
    if args.data_dir:
        out += ["--data-dir", str(args.data_dir.resolve())]
    return out


def _serve_tray(
    settings: ServerSettings,
    url: str,
    *,
    lan_preference: Path | None,
    plugin_preference: Path | None,
    where: list[str],
    options: list[str],
) -> int:
    """The tray: one per data folder (a second launch prints the first one's address), on the next free port when
    the default is taken by something else. options: what it's started with at login."""
    import time

    from videoforge import applog, autostart
    from videoforge.instance import InstanceLock, find_free_port
    from videoforge.server.app import create_app
    from videoforge.tray import run_tray

    switched = False

    def as_node() -> bool:
        nonlocal switched
        switched = _ask_node(settings.data_dir, where)
        return switched

    lock = InstanceLock(settings.data_dir / "videoforge.lock")
    if not lock.acquire():
        # The other one may still be starting: give it a few seconds to answer before giving up.
        for _ in range(20):
            if _already_running(url):
                return 0
            time.sleep(0.5)
        console.print("VideoForge is already running (starting up); open it from its tray icon")
        return 0
    try:
        port = find_free_port(settings.host, settings.port)
        applog.setup(settings.data_dir)
        windows = sys.platform == "win32"
        if windows:
            autostart.follow_update()
        if port != settings.port:
            import logging

            logging.getLogger("videoforge").info("Requested port %d; using %d", settings.port, port)
            settings.port = port
            url = _server_url(_WILDCARD_HOSTS.get(settings.host, settings.host), port)
        network_url = None
        if not settings.is_loopback:
            names = _machine_hostnames()
            settings.allowed_hosts.extend(names)
            network_host = next(iter(names), None) if settings.host in _WILDCARD_HOSTS else settings.host
            if network_host:
                network_url = _server_url(network_host, port)
        console.print(
            f"VideoForge on [bold]{url}[/], in the tray (Open there for the page; Quit or Ctrl+C here to stop)"
        )
        code = run_tray(
            create_app(settings),
            settings.host,
            port,
            url,
            lan_preference=lan_preference,
            plugin_preference=plugin_preference,
            network_url=network_url,
            as_node=as_node if windows else None,
            autostart=(
                lambda: autostart.current() is not None,
                lambda on: autostart.turn(on, "serve", "--tray", *options),
            )
            if windows
            else None,
        )
    finally:
        lock.release()
    if switched:
        autostart.start("node", "--tray", *where)
    return code


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from videoforge.server.app import create_app
    from videoforge.server.settings import ServerSettings

    plugin_management = args.plugin_management
    if plugin_management is None and (value := _env("PLUGIN_MANAGEMENT")) is not None:
        if value.lower() not in _ENV_BOOL:
            console.print(f"[red]VIDEOFORGE_PLUGIN_MANAGEMENT must be true or false, not {escape(value)!r}[/]")
            return 2
        plugin_management = _ENV_BOOL[value.lower()]
    settings = ServerSettings(
        port=args.port,
        allowed_hosts=[*_env_list("ALLOW_HOST"), *args.allow_host],
        allowed_origins=[*_env_list("ALLOW_ORIGIN"), *args.allow_origin],
        plugin_management=plugin_management,
    )
    if args.data_dir:
        settings.data_dir = args.data_dir.resolve()
    if args.tray:
        from videoforge.node import saved

        if (node := saved.load(settings.data_dir)) and node.on:
            return _node_tray(settings, node, moved=bool(args.data_dir))
    lan_preference = None
    if args.host is not None:
        settings.host = args.host
    elif args.tray and sys.platform == "win32":
        lan_preference = settings.data_dir / "tray-lan-enabled"
        if lan_preference.is_file():
            settings.host = "0.0.0.0"  # noqa: S104 (explicitly enabled in the tray)
    plugin_preference = None
    if args.tray and sys.platform == "win32" and plugin_management is None:
        plugin_preference = settings.data_dir / "tray-plugin-changes"
        if plugin_preference.is_file():
            settings.plugin_management = True
    url = _server_url(_WILDCARD_HOSTS.get(settings.host, settings.host), settings.port)
    if _already_running(url):
        return 0
    if args.tray:
        return _serve_tray(
            settings,
            url,
            lan_preference=lan_preference,
            plugin_preference=plugin_preference,
            where=["--data-dir", str(settings.data_dir)] if args.data_dir else [],
            options=_serve_options(args),
        )
    from videoforge import applog

    applog.setup(settings.data_dir)
    everywhere = ", listening on all addresses" if settings.host in _WILDCARD_HOSTS else ""
    console.print(f"VideoForge on [bold]{url}[/]{everywhere} (Ctrl+C to stop)")
    app = create_app(settings)
    # Open connections get 5 s to close before the app's shutdown runs (it cancels a running job: up to 10 s).
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=settings.host,
            port=settings.port,
            log_level="warning",
            log_config=None,
            timeout_graceful_shutdown=5,
        )
    )
    app.state.shutdown = lambda: setattr(server, "should_exit", True)  # the page's Shut down
    try:
        server.run()
    except KeyboardInterrupt:
        # Uvicorn re-raises SIGINT after its graceful shutdown and lifespan cleanup.
        pass
    return 0


def cmd_node(args: argparse.Namespace) -> int:
    """Run jobs for the VideoForge at --hub, until Ctrl+C (or SIGTERM: `docker stop`), or Quit in the tray."""
    import signal
    import threading

    from videoforge.node import saved
    from videoforge.server.settings import ServerSettings

    settings = ServerSettings()
    if args.data_dir:
        settings.data_dir = args.data_dir.resolve()
    said = {
        "hub": args.hub or "",
        "key": args.key or "",
        "name": args.name or "",
        "work_dir": str(args.work_dir.resolve()) if args.work_dir else "",
        "cache_dir": str(args.cache_dir.resolve()) if args.cache_dir else "",
    }
    known = None if said["hub"] or said["key"] else saved.load(settings.data_dir)
    node = replace(known, **{k: v for k, v in said.items() if v}) if known else saved.NodeSettings(**said)  # ty: ignore[invalid-argument-type]
    problem = node.problem()
    if args.tray:
        if (said["hub"] or said["key"]) and problem:
            console.print(f"[red]{problem}[/]")
            return 2
        return _node_tray(settings, None if problem else node, moved=bool(args.data_dir))
    if problem:
        console.print(f"[red]{problem}[/]")
        return 2

    def until_stopped(_: Agent) -> bool:
        stop = threading.Event()
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
        console.print(f"VideoForge node for [bold]{escape(node.hub)}[/] (Ctrl+C to stop)")
        try:
            while not stop.wait(0.5):
                pass
        except KeyboardInterrupt:
            pass
        return True

    if _run_node(settings, node, until_stopped) is None:
        console.print("[red]This node is already running[/]")
        return 1
    return 0


def _run_node(settings: ServerSettings, node: NodeSettings, until: Callable[[Agent], bool]) -> bool | None:
    """Run jobs for the node's hub until `until` returns: its answer, or None when this node runs already."""
    import logging
    import threading

    from videoforge import applog
    from videoforge.instance import InstanceLock
    from videoforge.node.agent import Agent
    from videoforge.server.settings import installed_config

    folder = settings.data_dir / "node" / node.key.partition(".")[0]
    folder.mkdir(parents=True, exist_ok=True)
    lock = InstanceLock(folder / "node.lock")
    if not lock.acquire():
        return None
    applog.setup(folder)
    try:
        app = installed_config(settings)
        work, cache = (Path(p) if p else None for p in (node.work_dir, node.cache_dir))
        if work:
            work.mkdir(parents=True, exist_ok=True)
        agent = Agent(
            node.hub, node.key, node.name or socket.gethostname(), app, folder, work_root=work, cache_dir=cache
        )
        threading.Thread(target=agent.serve, name="node", daemon=True).start()
        answer = until(agent)
        logging.getLogger("videoforge").info("Stopping")
        agent.close()
        return answer
    finally:
        applog.shutdown()
        lock.release()


def _node_tray(settings: ServerSettings, node: NodeSettings | None, *, moved: bool) -> int:
    """A node with a tray icon; without a node yet, its window asks for one first. moved: the data folder isn't the
    default, so what's started later has to be told."""
    from videoforge import autostart
    from videoforge.instance import InstanceLock
    from videoforge.node import saved
    from videoforge.tray import run_node_tray, say, unavailable

    if problem := unavailable():
        console.print(problem, markup=False)
        return 1
    where = ["--data-dir", str(settings.data_dir)] if moved else []
    lock = InstanceLock(settings.data_dir / "videoforge.lock")  # one VideoForge per data folder, whatever it is
    if not lock.acquire():
        say("VideoForge is already running. Look for its icon next to the clock.")
        return 0
    again = None
    try:
        if node is None:
            if not _ask_node(settings.data_dir, where):
                return 0
            node = saved.load(settings.data_dir)
            if node is None:  # just saved, so something else took it away
                return 1
        else:
            node.on = True
            saved.save(settings.data_dir, node)
        if autostart.current() is not None:
            autostart.turn(True, "node", "--tray", *where)  # from here: an update is in another folder

        def leave() -> None:
            autostart.turn(autostart.current() is not None, "serve", "--tray", *where)  # still at login, if it was
            saved.save(settings.data_dir, replace(node, on=False))

        def ask(agent: Agent) -> bool:
            windows = sys.platform == "win32"
            return run_node_tray(
                agent,
                change=(lambda: _ask_node(settings.data_dir, where)) if windows else None,
                leave=leave,
                autostart=(
                    lambda: autostart.current() is not None,
                    lambda on: autostart.turn(on, "node", "--tray", *where),
                )
                if windows
                else None,
            )

        again = _run_node(settings, node, ask)
        if again is None:
            say("This node is already running.")
    finally:
        lock.release()
    if again:
        autostart.start("serve", "--tray", *where)  # as a node again when one is set
    return 0


def _ask_node(data_dir: Path, where: list[str]) -> bool:
    """The window that asks which node to run as; True once it's saved."""
    from videoforge import autostart
    from videoforge.node import saved, setup_window

    known = saved.load(data_dir)
    starts = autostart.current() is not None if known and known.on else True
    answer = setup_window.ask(known, starts)
    if answer is None:
        return False
    node, at_login = answer
    saved.save(data_dir, node)
    autostart.turn(at_login, "node", "--tray", *where)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="videoforge", description="VideoForge: encode and mux job queue (`videoforge serve` for the web app)"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("validate", help="check finished releases with a rule set's checks (MKV or MediaInfo .txt)")
    p.add_argument("paths", nargs="+", type=Path)
    p.add_argument("--summary", action="store_true", help="only print issue counts")
    p.add_argument("--min-severity", choices=["warn", "block"], default="warn")
    p.add_argument(
        "--rule-set", "--profile", dest="rule_set", help="rules to check against (default: videoforge.toml `rule_set`)"
    )
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("plan", help="pair sources with encodes and show what each output would hold")
    p.add_argument("paths", nargs="+", type=Path, help="MKV files or folders")
    p.add_argument("--orig-lang", help="original language for the batch (e.g. en, ja)")
    p.add_argument(
        "--rule-set", "--profile", dest="rule_set", help="rules to plan with (default: videoforge.toml `rule_set`)"
    )
    p.add_argument("--only", nargs="*", help="only print plans whose source name contains one of these")
    p.add_argument("--out", type=Path, help="write the plans to this plan.json for `videoforge run`")
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("run", help="encode and build the outputs in a plan.json, then check each one")
    p.add_argument("plan", type=Path, help="plan.json from `videoforge plan --out`")
    p.add_argument("--out-dir", type=Path, required=True, help="folder for the finished files")
    p.add_argument(
        "--existing-output",
        choices=("stop", "skip", "rename", "replace"),
        default="stop",
        help="what to do if an unmanaged output already exists (default: stop)",
    )
    p.add_argument("--only", nargs="*", help="only run plans whose source name contains one of these")
    p.add_argument("-v", "--verbose", action="store_true", help="show tool output")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("serve", help="start the web app and print its address (http://127.0.0.1:8765)")
    # Each has a VIDEOFORGE_<NAME> variable too (a string default goes through the option's type).
    p.add_argument(
        "--host", default=_env("HOST"), help="interface to listen on (default: 127.0.0.1 or Windows tray preference)"
    )
    p.add_argument("--port", type=int, default=_env("PORT", "8765"))
    p.add_argument(
        "--allow-host",
        action="append",
        default=[],
        help="additional exact UI hostname/IP (repeatable, no port; adds to VIDEOFORGE_ALLOW_HOST)",
    )
    p.add_argument(
        "--allow-origin",
        action="append",
        default=[],
        help="additional browser origin for a proxy that rewrites Host (repeatable; adds to VIDEOFORGE_ALLOW_ORIGIN)",
    )
    p.add_argument("--no-browser", action="store_true", help=argparse.SUPPRESS)  # does nothing: older commands have it
    p.add_argument(
        "--plugin-management",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="allow plugin ZIP installation, removal and configuration (default: VIDEOFORGE_PLUGIN_MANAGEMENT, else loopback bindings only)",
    )
    p.add_argument(
        "--tray",
        action="store_true",
        help="run from a tray icon (Open for the page, Quit to stop); needs the desktop extra",
    )
    p.add_argument(
        "--data-dir",
        type=Path,
        default=_env("DATA_DIR"),
        help="where the queue database lives (default: %%APPDATA%%/VideoForge)",
    )
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("node", help="run jobs for a VideoForge on another machine (Settings, Nodes has the command)")
    p.add_argument("--hub", default=_env("HUB"), help="that VideoForge's address, e.g. http://192.168.1.10:8765")
    p.add_argument(
        "--key",
        default=_env("NODE_KEY"),
        help="this node's key (VIDEOFORGE_NODE_KEY keeps it out of the process list)",
    )
    p.add_argument("--name", default=_env("NODE_NAME"), help="its name in this node's log (default: the machine's)")
    p.add_argument(
        "--work-dir",
        type=Path,
        default=_env("NODE_WORK_DIR"),
        help="put work files here, not beside the source (a fast local disk, or a share that's read-only)",
    )
    p.add_argument(
        "--cache-dir",
        type=Path,
        default=_env("NODE_CACHE_DIR"),
        help="where a node without shared storage keeps the files it downloads (default: in the data folder)",
    )
    p.add_argument(
        "--data-dir",
        type=Path,
        default=_env("DATA_DIR"),
        help="VideoForge's data folder on this machine: its plugins and its tools' settings are used",
    )
    p.add_argument(
        "--tray",
        action="store_true",
        help="run from a tray icon, and remember the hub and key for the next time; needs the desktop extra",
    )
    p.set_defaults(func=cmd_node)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
