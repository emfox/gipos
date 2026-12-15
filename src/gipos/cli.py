"""命令行入口。命令与退出码见 docs/interfaces.md §7.3 / §8。"""

from __future__ import annotations

import argparse
import os
import signal
import sys
import threading
from pathlib import Path
from typing import Any

from .adapters.cli import CliAdapter
from .bus.http import HttpBus
from .bus.inproc import InprocBus
from .core.config import Config, load_config
from .core.errors import EXIT_OK, EXIT_USAGE, GiposError, UsageError
from .core.events import EventLog
from .profile.store import ProfileError, check_against, load_profile
from .sources.manual import ManualSource
from .sources.replay import ReplaySource

VERSION = "0.1.0"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gipos", description="Genshin Impact Positioning")
    parser.add_argument("--version", action="version", version=f"gipos {VERSION}")
    parser.add_argument("--config", default=None, help="config.toml path")
    parser.add_argument("--log-level", default=None, choices=("debug", "info", "warn", "error"))
    parser.add_argument("--json", action="store_true", help="machine readable output")

    sub = parser.add_subparsers(dest="command")

    run = sub.add_parser("run", help="run bus + source (default)")
    run.add_argument("--source", default="manual", choices=("manual", "replay", "genshin-x11"))
    run.add_argument("--replay-dir", default=None)
    run.add_argument("--bind", default=None, help="override bus.http.bind")
    run.add_argument("--tile-pack", default=None, help="offline tile pack dir (no network)")

    cal = sub.add_parser("calibrate", help="produce a profile (ROI + mask + self-check)")
    cal.add_argument("--out", default=None, help="profile output directory")
    cal.add_argument("--provider", default="x11", choices=("x11", "dir"))
    cal.add_argument("--rotation", default="unknown", choices=("fixed", "follow", "unknown"))
    cal.add_argument("--window-mode", default="borderless", choices=("borderless", "windowed"))
    cal.add_argument("--game-version", default="")
    cal.add_argument("--roi", default=None, help="x,y,w,h override")
    cal.add_argument("--geo", action="store_true", help="only build regions.json/geo.json (needs network)")
    cal.add_argument("--no-probe", action="store_true", help="skip tile probing when building geo")

    probe = sub.add_parser("probe", help="capture N frames and print a diagnosis")
    probe.add_argument("--frames", type=int, default=10)
    probe.add_argument("--provider", default="x11", choices=("x11", "dir", "synthetic"))
    probe.add_argument("--profile", default=None, help="profile id or path")
    probe.add_argument("--locate", action="store_true", help="run the locator on captured frames")
    probe.add_argument("--tile-pack", default=None, help="offline tile pack dir (no network)")

    status = sub.add_parser("status", help="print effective config and health")
    status.add_argument("--regions", default=None, help="path to regions.json")

    serve = sub.add_parser("serve", help="serve the kongying-web test page")
    serve.add_argument("--port", type=int, default=8766)
    serve.add_argument("--dir", default=None)

    cli = sub.add_parser("cli", help="CLI display adapter (polls the bus)")
    cli.add_argument("--url", default=None)
    cli.add_argument("--interval", type=float, default=0.5)
    cli.add_argument("--once", action="store_true")


    qs = sub.add_parser("quickstart", help="one-shot: profile check -> daemon -> consumer (kymap default)")
    qs.add_argument("consumer", nargs="?", default="kymap", choices=("kymap", "mihoyo", "cli"))
    qs.add_argument("--port", type=int, default=None, help="bus port (default: from config bind)")
    qs.add_argument("--serve-port", type=int, default=8766, help="local static page port (kymap)")
    qs.add_argument("--config", default=argparse.SUPPRESS, help="config.toml path")
    qs.add_argument("--no-calibrate", action="store_true", help="skip the profile/calibrate check")
    qs.add_argument("--stop", action="store_true", help="stop the daemon/static page started by quickstart")
    qs.add_argument("--status", action="store_true", help="show daemon health/position and pids")

    return parser


def _log_for(cfg: Config, args: argparse.Namespace) -> EventLog:
    level = args.log_level or cfg.log.level
    return EventLog(level=level, fmt="text")


def _pick_profile(cfg: Config, profile_id: str | None, log: EventLog) -> Any:
    base = Path(os.path.expanduser(cfg.profile.dir))
    if profile_id:
        path = Path(profile_id)
        if not path.exists():
            candidate = base / f"{profile_id}.json"
            if not candidate.exists():
                raise ProfileError(f"profile not found: {profile_id}")
            path = candidate
        return load_profile(path, log=log)
    candidates = sorted(base.glob("*.json")) if base.is_dir() else []
    if not candidates:
        raise ProfileError(f"no profile in {base}; run `gipos calibrate` first")
    if cfg.profile.active != "auto":
        target = base / f"{cfg.profile.active}.json"
        if not target.exists():
            raise ProfileError(f"active profile not found: {target}")
        return load_profile(target, log=log)
    loaded = [load_profile(p, log=log) for p in candidates]
    usable = [p for p in loaded if p.rotation_mode == "fixed" or p.self_check.get("passed")]
    return (usable or loaded)[0]


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        args.command = "run"
        args.source = "manual"  # type: ignore[attr-defined]
        args.replay_dir = None  # type: ignore[attr-defined]
        args.bind = None  # type: ignore[attr-defined]
    try:
        cfg = load_config(args.config)
        log = _log_for(cfg, args)
        for warning in cfg.warnings:
            log.emit("config.stale", mtime=warning)
        return _dispatch(args, cfg, log)
    except GiposError as exc:
        print(f"gipos: {exc.code}: {exc.message}", file=sys.stderr)
        for key, value in exc.detail.items():
            print(f"  {key}: {value}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        return EXIT_OK


def _dispatch(args: argparse.Namespace, cfg: Config, log: EventLog) -> int:
    if args.command == "calibrate":
        if args.geo:
            from .diag.geo_cmd import run_geo_build

            run_geo_build(cfg, log=log, probe=not args.no_probe, as_json=args.json)
            return EXIT_OK
        from .diag.calibrate import format_summary, run_calibrate

        roi = None
        if args.roi:
            try:
                parts = [int(v) for v in args.roi.split(",")]
            except ValueError as exc:
                raise UsageError(f"--roi must be x,y,w,h: {exc}") from exc
            if len(parts) != 4:
                raise UsageError("--roi must be x,y,w,h")
            roi = tuple(parts)  # type: ignore[assignment]
        profile, path = run_calibrate(
            cfg,
            out_dir=args.out,
            rotation=args.rotation,
            game_version=args.game_version,
            window_mode=args.window_mode,
            log=log,
            provider_name=args.provider,
            roi_override=roi,
        )
        print(format_summary(profile, path, args.json))
        if not profile.self_check.get("passed"):
            return 3
        return EXIT_OK

    if args.command == "probe":
        from .diag.probe import run_probe

        profile = _pick_profile(cfg, args.profile, log)
        summary = run_probe(
            cfg, profile, frames=args.frames, kind=args.provider, log=log,
            as_json=args.json, locate=args.locate, tile_pack=args.tile_pack,
        )
        return EXIT_OK if summary["verdict"].startswith("capture OK") else 4

    if args.command == "status":
        from .diag.status import collect_status, print_status

        status = collect_status(cfg, region_table=args.regions)
        print_status(status, args.json)
        return EXIT_OK

    if args.command == "serve":
        return _serve(args)

    if args.command == "quickstart":
        from .diag.quickstart import run_quickstart

        return run_quickstart(cfg, args)

    if args.command == "cli":
        url = args.url or f"http://{cfg.http.bind}"
        adapter = CliAdapter(url=url, interval=args.interval)
        stop = threading.Event()
        signal.signal(signal.SIGINT, lambda *_: stop.set())
        return adapter.run(stop=stop, once=args.once)

    if args.command == "run":
        return _run(args, cfg, log)

    raise UsageError(f"unknown command: {args.command}")


def _geo_providers(cfg, log=None):
    """给总线 /geo、/regions 的数据源（消费端适配器做投影校验用，与定位层同源）。"""
    import os
    from pathlib import Path

    from .maps.regions import load_regions_json

    geo_dir = Path(os.path.expanduser(cfg.map.geo_dir))
    table_path = Path(cfg.map.region_table) if cfg.map.region_table else geo_dir / "regions.json"
    if not table_path.exists():
        return None, None
    try:
        table, regions = load_regions_json(table_path)
    except Exception:
        if log is not None:
            log.emit("bus.geo_unavailable", path=str(table_path))
        return None, None
    frame = "genshin-map"
    k0 = float(table.get("k0_m_per_px") or 0.7489)
    epoch = table.get("epoch") or ""
    by_id = {r.id: r for r in regions}

    def geo_provider(fr: str, region: str):
        if fr != frame or region not in by_id:
            return None
        r = by_id[region]
        return {
            "frame": frame,
            "region": r.id,
            "k0_m_per_px": k0,
            "center": [float(r.center[0]), float(r.center[1])],
            "bbox_frame": [[float(r.bbox[0][0]), float(r.bbox[0][1])],
                           [float(r.bbox[1][0]), float(r.bbox[1][1])]],
            "span_candidates": [float(v) for v in r.span_candidates],
            "zoom": [int(v) for v in r.zoom_range],
            "epoch": epoch,
        }

    def regions_provider():
        return [{
            "id": r.id,
            "enabled": bool(r.enabled),
            "bbox_frame": [[float(r.bbox[0][0]), float(r.bbox[0][1])],
                           [float(r.bbox[1][0]), float(r.bbox[1][1])]],
            "span_candidates": [float(v) for v in r.span_candidates],
            "overlaps": list(r.overlaps),
        } for r in regions]

    return geo_provider, regions_provider


def _run(args: argparse.Namespace, cfg: Config, log: EventLog) -> int:
    bind = args.bind or cfg.http.bind
    source_lock = cfg.http.source_lock
    if args.source == "replay":
        source_lock = "replay"
    elif args.source == "manual":
        source_lock = "manual"

    bus = InprocBus(source_lock=source_lock, max_subscribers=cfg.http.max_subscribers)
    status_state: dict[str, Any] = {"source_state": "starting"}

    def status_provider() -> dict[str, Any]:
        health = status_state.get("health") or {}
        payload: dict[str, Any] = {
            "source_state": health.get("state") or status_state["source_state"],
            "source": status_state.get("source"),
            "known_frames": 1,
            "map": {"ready": bool(health.get("coarse_ready")), "cached": 0, "total": 0,
                    "zoom": cfg.locate.z_sweep, "epoch": None},
            "region": {"current": health.get("region") or cfg.source.region_lock or "teyvat",
                       "candidates": [], "switches": 0},
            "gates": {"G1": "pending", "G3": "pending", "G7": "closed"},
        }
        for key in ("frames", "hits", "holds", "last", "last_error", "frames_captured"):
            if key in health:
                payload[key] = health[key]
        return payload

    geo_provider, regions_provider = _geo_providers(cfg, log)
    http = HttpBus(bus, bind=bind, max_body_bytes=cfg.http.max_body_bytes,
                   status_provider=status_provider,
                   geo_provider=geo_provider, regions_provider=regions_provider)
    http.start()
    print(f"gipos: bus listening on http://{bind}  (source={args.source})", file=sys.stderr, flush=True)
    log.emit("source.state", **{"from": "init", "to": "starting"})

    try:
        source: Any = _make_source(args, cfg, log)
    except GiposError:
        http.stop()
        raise

    def publish(pos: Any) -> None:
        result = bus.publish(pos)
        if not result.accepted:
            log.emit("bus.source_rejected", source=pos.source, active=bus.source_lock)
        else:
            log.emit("bus.publish", seq=pos.seq, delta_m=0.0, stale=pos.stale)

    source.start(publish)
    status_state.update({"source_state": "publishing", "source": source.name})

    stop = threading.Event()

    def _stop(*_: Any) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    try:
        while not stop.is_set():
            stop.wait(0.2)
            try:
                status_state["health"] = source.health()
                status_state["source_state"] = status_state["health"].get("state", status_state["source_state"])
            except Exception:
                pass
    finally:
        log.emit("source.state", **{"from": status_state["source_state"], "to": "stopping"})
        source.stop()
        http.stop()
        log.emit("source.state", **{"from": "stopping", "to": "stopped"})
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())


def _build_genshin_source(cfg: Config, log: EventLog, tile_pack: str | None = None):
    """实机源：profile + regions.json + x11 provider → GenshinSource。"""
    import os
    from pathlib import Path

    from .capture.x11 import X11Provider
    from .core.errors import ConfigError
    from .maps.regions import load_regions_json
    from .maps.tiles import TileProvider
    from .profile.mask import geometric_mask, load_mask
    from .sources.genshin import GenshinSource

    profile = _pick_profile(cfg, None, log)
    geo_dir = Path(os.path.expanduser(cfg.map.geo_dir))
    table_path = Path(cfg.map.region_table) if cfg.map.region_table else geo_dir / "regions.json"
    if not table_path.exists():
        raise ConfigError(
            f"region table not found: {table_path} — run `gipos calibrate --geo` first"
        )
    table, regions = load_regions_json(table_path)
    # 上次成功定位的图层记忆（省掉每次启动先试错图层的时间）
    memo = geo_dir / "last_region.txt"
    memo_id = memo.read_text(encoding="utf-8").strip() if memo.exists() else ""
    wanted = cfg.source.region_lock or memo_id or profile.region_default
    by_id = {r.id: r for r in regions}
    region = by_id.get(wanted)
    if region is None and memo_id:
        # 记忆文件可能残留无效 id（例如测试写入的）→ 回退到 profile 默认
        wanted = profile.region_default
        region = by_id.get(wanted)
    if region is None:
        usable = [r.id for r in regions if r.enabled]
        raise ConfigError(f"region {wanted!r} not in table; available: {usable}")
    if not region.enabled:
        wanted = profile.region_default
        region = by_id.get(wanted)
        if region is None or not region.enabled:
            raise ConfigError(f"region {wanted!r} is disabled (no tiles); pick another or re-run calibrate --geo")

    mask_path = Path(profile.dir or ".") / profile.mask_path
    if mask_path.exists():
        mask = load_mask(mask_path)
    else:
        mask = geometric_mask(profile.roi.w, profile.roi.h)

    provider = X11Provider(
        window_hint_regex=cfg.x11.window_hint_regex,
        window_title_regex=cfg.x11.window_title_regex,
        window_id=cfg.x11.window_id,
        fps=cfg.x11.fps,
    )
    provider.log = log
    if tile_pack:
        from .maps.offline import OfflineTileProvider

        tiles = OfflineTileProvider(
            regions={r.id: r for r in regions},
            root=tile_pack,
            level_offset=cfg.map.level_offset,
            log=log,
        )
    else:
        tiles = TileProvider(
            regions={r.id: r for r in regions},
            tile_url_template=cfg.map.tile_url_template,
            level_offset=cfg.map.level_offset,
            cache_dir=cfg.map.cache_dir,
            epoch=str(table.get("epoch") or "unknown"),
            sniff=cfg.map.sniff_tile_format,
            cache_limit_mb=cfg.map.cache_limit_mb,
            cache_readonly=cfg.map.cache_readonly,
            log=log,
        )
    cfg.locate.level_offset = cfg.map.level_offset    # 定位/离线参考包用同一 offset
    return GenshinSource(
        profile=profile,
        region=region,
        provider=provider,
        cfg=cfg.locate,
        log=log,
        mask=mask,
        backend=cfg.locate.match_backend,
        frame=cfg.source.frame,
        map_provider=tiles,
        regions=regions,   # 全部图层：换层（地表↔地下等）必须有完整列表
    )


def _serve(args: argparse.Namespace) -> int:
    """起一个静态服务器，托管 adapters/kongying-web（本地验证适配器用）。"""
    import functools
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
    from pathlib import Path

    root = Path(args.dir) if args.dir else Path(__file__).resolve().parents[2] / "adapters" / "kongying-web"
    if not root.is_dir():
        raise UsageError(f"serve dir not found: {root}")
    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(root))
    server = ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    print(f"gipos: serving {root} at http://127.0.0.1:{args.port}/testpage.html", file=sys.stderr, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return EXIT_OK


def _make_source(args: argparse.Namespace, cfg: Config, log: EventLog):
    if args.source == "replay":
        if not args.replay_dir:
            raise UsageError("--source replay needs --replay-dir")
        return ReplaySource(args.replay_dir, fps=cfg.dir.fps)
    if args.source == "genshin-x11":
        return _build_genshin_source(cfg, log, tile_pack=getattr(args, "tile_pack", None))
    if args.source == "manual":
        return ManualSource(
            x=cfg.manual.x,
            y=cfg.manual.y,
            frame=cfg.manual.frame,
            region=cfg.manual.region,
            fps=cfg.manual.fps,
        )
    raise UsageError(f"unknown source: {args.source}")
