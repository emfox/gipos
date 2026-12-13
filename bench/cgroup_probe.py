"""宿主机 CPU 归因：遍历 cgroup v2，按 cgroup（≈ systemd scope/app）统计 CPU 增量。

沙箱里看不到宿主 ps，但 /sys/fs/cgroup 是全机的，所以能定位"谁在吃 CPU"。
只读、每 3 秒采一次、极轻。日志：var/cgroup-probe.log
"""

from __future__ import annotations

import time
from pathlib import Path

ROOT = Path("/sys/fs/cgroup")
LOG = Path("var/cgroup-probe.log")
INTERVAL = 3.0
MAX_DEPTH = 7


def walk() -> list[Path]:
    out: list[Path] = []
    stack = [(ROOT, 0)]
    while stack:
        path, depth = stack.pop()
        out.append(path)
        if depth >= MAX_DEPTH:
            continue
        try:
            children = [p for p in path.iterdir() if p.is_dir()]
        except OSError:
            continue
        for child in children:
            if (child / "cpu.stat").exists():
                stack.append((child, depth + 1))
    return out


def usage(path: Path) -> int | None:
    try:
        for line in (path / "cpu.stat").read_text().splitlines():
            if line.startswith("usage_usec"):
                return int(line.split()[1])
    except OSError:
        return None
    return None


def pressure(path: Path) -> str:
    try:
        for line in (path / "cpu.pressure").read_text().splitlines():
            if line.startswith("some"):
                parts = dict(p.split("=") for p in line.split()[1:])
                return f"psi10={float(parts['avg10']):4.1f}"
    except (OSError, KeyError, ValueError):
        pass
    return "psi10=  ?."


def label(path: Path) -> str:
    rel = str(path.relative_to(ROOT)) or "/"
    return rel.replace("user.slice/user-1000.slice/", "")[:70]


def main() -> None:
    groups = walk()
    prev = {p: usage(p) for p in groups}
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", buffering=1) as log:
        log.write(f"\n# cgroup probe {time.strftime('%F %T')} groups={len(groups)}\n")
        while True:
            time.sleep(INTERVAL)
            load = Path("/proc/loadavg").read_text().split()[:3]
            rows = []
            for p in groups:
                now = usage(p)
                before = prev.get(p)
                prev[p] = now
                if now is None or before is None:
                    continue
                pct = (now - before) / (INTERVAL * 1e6) * 100.0
                if pct >= 5.0:
                    rows.append((pct, label(p), pressure(p)))
            rows.sort(reverse=True)
            stamp = time.strftime("%H:%M:%S")
            hot = " HOT" if float(load[0]) > 12 else ""
            log.write(f"{stamp} load={','.join(load)}{hot}\n")
            for pct, name, psi in rows[:6]:
                log.write(f"    {pct:6.1f}%cpu {psi} {name}\n")
            if not rows:
                log.write("    (no cgroup above 5%)\n")


if __name__ == "__main__":
    main()
