"""一键启动：标定检查 → 守护进程（总线）→ 指定消费者（默认 kymap）。

跨平台（纯 Python：subprocess / urllib / pathlib），Linux / macOS / Windows 通用。

- kymap  空荧 v3 网页地图：多起一个本地静态页（8766）+ 提示 Tampermonkey 脚本
- mihoyo 米哈游官方互动地图：提示 Tampermonkey 脚本
- cli    终端适配器（前台轮询总线；Ctrl-C 退出，守护进程留着）

用法见 `gipos quickstart --help` 或根目录 `quickstart.py --help`。
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

CONSUMERS = ("kymap", "mihoyo", "cli")
CONFIG_ENV = "GIPOS_CONFIG"


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _child_env() -> dict[str, str]:
    """给子进程（`python -m gipos`）补 PYTHONPATH，源码树里不装包也能跑。"""
    env = os.environ.copy()
    root = _repo_root()
    parts = [str(root / "src"), str(root)]
    old = env.get("PYTHONPATH")
    if old:
        parts.append(old)
    env["PYTHONPATH"] = os.pathsep.join(parts)
    return env


def _popen_detached(cmd: list[str], log_path: Path) -> subprocess.Popen:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    out = open(log_path, "ab", buffering=0)
    kwargs: dict = dict(stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=_child_env())
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(cmd, **kwargs)


def _http_get(url: str, timeout: float = 1.0) -> bytes | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.read()
    except (urllib.error.URLError, OSError, ValueError):
        return None


def _is_up(url: str) -> bool:
    return _http_get(url) is not None


def _wait_up(url: str, secs: float) -> bool:
    end = time.time() + secs
    while time.time() < end:
        if _is_up(url):
            return True
        time.sleep(0.5)
    return _is_up(url)


def _pidfile(kind: str, port: int) -> Path:
    return Path("var") / f"quickstart-{kind}-{port}.pid"


def _read_pid(f: Path) -> int | None:
    try:
        return int(f.read_text(encoding="utf-8").strip())
    except Exception:
        return None


def _alive(pid: int) -> bool:
    try:
        if os.name == "nt":
            # Windows 下 os.kill(pid, 0) 不可靠，用 tasklist 探活
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                capture_output=True, text=True, timeout=5,
            )
            return str(pid) in (out.stdout or "")
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def _stop_pidfile(f: Path, label: str) -> None:
    if not f.exists():
        return
    pid = _read_pid(f)
    if pid is not None and _alive(pid):
        try:
            os.kill(pid, signal.SIGTERM)
        except Exception:
            pass
        for _ in range(10):
            if not _alive(pid):
                break
            time.sleep(0.2)
        if _alive(pid):
            try:
                os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
            except Exception:
                pass
        print(f"已停止 {label}（pid {pid}）")
    f.unlink(missing_ok=True)


def _port_of(cfg, override: int | None) -> int:
    if override:
        return int(override)
    bind = str(getattr(getattr(cfg, "http", None), "bind", "127.0.0.1:8765") or "127.0.0.1:8765")
    try:
        return int(bind.rsplit(":", 1)[1])
    except Exception:
        return 8765


def _profile_dir(cfg) -> Path:
    return Path(os.path.expanduser(getattr(cfg.profile, "dir", "~/.config/gipos/profiles")))


def _status(cfg, port: int, serve_port: int) -> int:
    print(f"== 配置 ==")
    print(f"  profile dir : {_profile_dir(cfg)}")
    print(f"== 守护进程（127.0.0.1:{port}） ==")
    dpid = _read_pid(_pidfile("daemon", port))
    print(f"  pid: {dpid}" if dpid else "  （无 quickstart pid 记录）")
    health = _http_get(f"http://127.0.0.1:{port}/health", 2.0)
    if health:
        print(f"  /health: {health.decode(errors='replace')[:400]}")
        pos = _http_get(f"http://127.0.0.1:{port}/position", 2.0)
        print(f"  /position: {(pos or b'').decode(errors='replace')[:300]}")
    else:
        print(f"  /health 连不上")
    spid = _read_pid(_pidfile("serve", serve_port))
    if spid:
        print(f"== 静态页（:{serve_port}） pid {spid}: http://127.0.0.1:{serve_port}/testpage.html")
    return 0


def _gipos_cmd(args, config: str | None, *rest: str) -> list[str]:
    cmd = [sys.executable, "-m", "gipos"]
    if config:
        cmd += ["--config", config]
    cmd += list(rest)
    return cmd


def run_quickstart(cfg, args) -> int:
    """由 `gipos quickstart` 调用。返回进程退出码。"""
    consumer = getattr(args, "consumer", None) or "kymap"
    port = _port_of(cfg, getattr(args, "port", None))
    serve_port = int(getattr(args, "serve_port", None) or 8766)
    config = getattr(args, "config", None)

    if getattr(args, "stop", False):
        _stop_pidfile(_pidfile("serve", serve_port), "静态页")
        _stop_pidfile(_pidfile("daemon", port), "守护进程")
        return 0

    if getattr(args, "status", False):
        return _status(cfg, port, serve_port)

    health = f"http://127.0.0.1:{port}/health"
    pos = f"http://127.0.0.1:{port}/position"

    # 1) 没有 profile 就先标定（需要游戏窗口在跑）
    if not getattr(args, "no_calibrate", False):
        pdir = _profile_dir(cfg)
        if not any(pdir.glob("*.json")) if pdir.is_dir() else True:
            print("未找到 profile，先跑标定（需要游戏窗口在跑）…")
            rc = subprocess.call(
                _gipos_cmd(args, config, "calibrate", "--rotation", "fixed"), env=_child_env()
            )
            if rc != 0:
                print("标定失败：先把游戏开起来、小地图锁定设为「固定方向」，或手动 gipos calibrate", file=sys.stderr)
                return rc or 1

    # 2) 守护进程（端口上已在跑就复用）
    if _is_up(health):
        print(f"守护进程已在 127.0.0.1:{port} 运行，复用")
    else:
        print(f"启动守护进程 → 127.0.0.1:{port} …")
        log = Path("var") / f"quickstart-{port}.log"
        err = Path("var") / f"quickstart-{port}.err"
        proc = _popen_detached(
            _gipos_cmd(args, config, "run", "--source", "genshin-x11", "--bind", f"127.0.0.1:{port}"),
            err,
        )
        _pidfile("daemon", port).parent.mkdir(parents=True, exist_ok=True)
        _pidfile("daemon", port).write_text(str(proc.pid), encoding="utf-8")
        if not _wait_up(health, 30):
            print(f"守护进程 30 s 内没有就绪，看日志: {err}", file=sys.stderr)
            try:
                tail = err.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
                print("\n".join(tail), file=sys.stderr)
            except OSError:
                pass
            return 1
        print(f"已就绪（pid {proc.pid}，日志 {log} / {err}）")

    # 3) 消费者
    if consumer == "kymap":
        serve_url = f"http://127.0.0.1:{serve_port}/"
        if not _is_up(serve_url):
            slog = Path("var") / f"quickstart-serve-{serve_port}.log"
            proc = _popen_detached(
                _gipos_cmd(args, config, "serve", "--port", str(serve_port)), slog
            )
            _pidfile("serve", serve_port).write_text(str(proc.pid), encoding="utf-8")
            _wait_up(serve_url, 5)
        print(
            "\n空荧 v3 网页地图（kymap）\n"
            f"  本地测试页 : http://127.0.0.1:{serve_port}/testpage.html\n"
            "  真站点     : Tampermonkey 新建脚本，粘贴 adapters/kongying-web/gipos.user.js，\n"
            "               然后打开 https://v3.yuanshen.site\n"
            f"  总线       : {pos}   （健康检查 {health}）\n"
            "\n停止: gipos quickstart --stop      状态: gipos quickstart --status\n"
        )
        return 0

    if consumer == "mihoyo":
        print(
            "\n米哈游官方互动地图（mihoyo）\n"
            "  真站点: Tampermonkey 新建脚本，粘贴 adapters/mihoyo-map/gipos.user.js，\n"
            "          然后打开米哈游官方互动地图\n"
            f"  总线  : {pos}   （健康检查 {health}）\n"
            "\n停止: gipos quickstart --stop      状态: gipos quickstart --status\n"
        )
        return 0

    # cli：前台运行（守护进程留在后台）
    print("启动终端适配器（Ctrl-C 退出；守护进程继续在后台跑）")
    return subprocess.call(_gipos_cmd(args, config, "cli", "--url", f"http://127.0.0.1:{port}"), env=_child_env())
