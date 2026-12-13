"""真机卡顿取证 v2：负载 + PSI + 游戏 scope 的 CPU/线程数/内存，CSV 可直接对齐时间点。

沙箱里看不到宿主 ps，但 /sys/fs/cgroup 全机可见，所以按 scope 统计。
输出：
  var/live-probe.csv    time,load1,psi_cpu10,game_cpu_pct,game_threads,game_mem_gb,spike
  var/cgroup-probe.log  每 30 秒的 leaf cgroup 明细（谁在吃）
"""

from __future__ import annotations

import re
import time
from pathlib import Path

ROOT = Path("/sys/fs/cgroup")
APP_SLICE = ROOT / "user.slice/user-1000.slice/user@1000.service/app.slice"
CSV = Path("var/live-probe.csv")
DETAIL = Path("var/cgroup-probe.log")
INTERVAL = 3.0
GAME_RE = re.compile(r"app-.*(?:steam|4064397919).*\.(?:scope|slice)$")


def find_game_scope() -> Path | None:
    """游戏 cgroup 可能是 app.slice 下 1–3 层（.slice 内再套 .scope），递归找线程最多的那个。"""
    best, best_threads = None, 0
    stack = [(APP_SLICE, 0)]
    while stack:
        path, depth = stack.pop()
        try:
            kids = [c for c in path.iterdir() if c.is_dir()]
        except OSError:
            continue
        for child in kids:
            if GAME_RE.search(child.name):
                try:
                    n = len((child / "cgroup.threads").read_text().split())
                except OSError:
                    n = 0
                if n > best_threads:
                    best, best_threads = child, n
            if depth < 3 and (child / "cpu.stat").exists():
                stack.append((child, depth + 1))
    return best


def cpu_usec(path: Path) -> int:
    try:
        for line in (path / "cpu.stat").read_text().splitlines():
            if line.startswith("usage_usec"):
                return int(line.split()[1])
    except OSError:
        pass
    return 0


def threads(path: Path) -> int:
    try:
        return len((path / "cgroup.threads").read_text().split())
    except OSError:
        return 0


def mem_gb(path: Path) -> float:
    try:
        return int((path / "memory.current").read_text()) / (1024**3)
    except (OSError, ValueError):
        return 0.0


def psi_cpu10() -> float:
    try:
        for line in Path("/proc/pressure/cpu").read_text().splitlines():
            if line.startswith("some"):
                return float(dict(p.split("=") for p in line.split()[1:])["avg10"])
    except (OSError, KeyError, ValueError):
        pass
    return 0.0


def load1() -> float:
    try:
        return float(Path("/proc/loadavg").read_text().split()[0])
    except (OSError, ValueError):
        return 0.0


def leaves() -> list[Path]:
    out, stack = [], [ROOT]
    while stack:
        p = stack.pop()
        try:
            kids = [c for c in p.iterdir() if c.is_dir() and (c / "cpu.stat").exists()]
        except OSError:
            kids = []
        if kids:
            stack.extend(kids)
        else:
            out.append(p)
    return out


def main() -> None:
    CSV.parent.mkdir(parents=True, exist_ok=True)
    if not CSV.exists():
        CSV.write_text("time,load1,psi_cpu10,game_cpu_pct,game_threads,game_mem_gb,spike\n")
    detail = DETAIL.open("a", buffering=1)
    detail.write(f"\n# live probe v2 {time.strftime('%F %T')}\n")
    scope = find_game_scope()
    detail.write(f"# game scope: {scope.name if scope else 'NOT FOUND'}\n")
    prev = cpu_usec(scope) if scope else 0
    prev_t = time.time()
    last_detail = 0.0
    spike = False
    all_groups = leaves()
    prev_groups = {g: cpu_usec(g) for g in all_groups}
    while True:
        time.sleep(INTERVAL)
        now = time.time()
        dt = max(1e-3, now - prev_t)
        cur = cpu_usec(scope) if scope else 0
        game_pct = (cur - prev) / (dt * 1e6) * 100.0
        prev, prev_t = cur, now
        l1, psi = load1(), psi_cpu10()
        th = threads(scope) if scope else 0
        mem = mem_gb(scope) if scope else 0.0
        hot = l1 > 15.0 or psi > 40.0
        mark = ""
        if hot and not spike:
            spike = True
            mark = "SPIKE_START"
            detail.write(f"### SPIKE_START {time.strftime('%T')} load={l1:.1f} psi={psi:.1f}\n")
        elif hot:
            mark = "spike"
        elif spike:
            spike = False
            mark = "SPIKE_END"
            detail.write(f"### SPIKE_END   {time.strftime('%T')} load={l1:.1f} psi={psi:.1f}\n")
        with CSV.open("a", buffering=1) as fh:
            fh.write(
                f"{time.strftime('%H:%M:%S')},{l1:.2f},{psi:.1f},{game_pct:.0f},{th},{mem:.2f},{mark}\n"
            )
        if now - last_detail >= 30.0:
            last_detail = now
            rows = []
            for g in all_groups:
                u = cpu_usec(g)
                pct = (u - prev_groups.get(g, u)) / (30.0 * 1e6) * 100.0
                prev_groups[g] = u
                if pct >= 10.0:
                    rows.append((pct, str(g.relative_to(ROOT)).replace("user.slice/user-1000.slice/", "")[:90]))
            rows.sort(reverse=True)
            detail.write(f"-- {time.strftime('%T')} load={l1:.1f} psi={psi:.1f} game={game_pct:.0f}% threads={th}\n")
            for pct, name in rows[:5]:
                detail.write(f"     {pct:6.0f}%  {name}\n")
            if not rows:
                detail.write("     (no leaf above 10%)\n")
            # 游戏重启后 scope 名会变（带 PID 后缀）：定期重新定位
            fresh = find_game_scope()
            if fresh is not None and (scope is None or fresh.name != scope.name):
                scope = fresh
                prev = cpu_usec(scope)
                prev_t = time.time()
                detail.write(f"# scope changed -> {scope.name}\n")


if __name__ == "__main__":
    main()
