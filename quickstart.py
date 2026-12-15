#!/usr/bin/env python3
"""gipos 一键启动（跨平台）：标定检查 → 守护进程（总线）→ 消费者。

用法：
    python3 quickstart.py [kymap|mihoyo|cli] [选项]

等于 `python3 -m gipos quickstart ...`；没给 --config 且仓库里有 var/config.toml 时自动用它。

消费者：
    kymap   （默认）空荧 v3 网页地图：本地测试页 8766 + 提示 Tampermonkey 脚本
    mihoyo  米哈游官方互动地图：提示 Tampermonkey 脚本
    cli     终端适配器（前台轮询总线）

选项：--port N  --serve-port N  --config PATH  --no-calibrate  --stop  --status  -h
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

from gipos.cli import main  # noqa: E402


def cli() -> int:
    argv = sys.argv[1:]
    has_cfg = any(a == "--config" or a.startswith("--config=") for a in argv)
    local_cfg = ROOT / "var" / "config.toml"
    if not has_cfg and local_cfg.exists():
        argv = ["--config", str(local_cfg), "quickstart", *argv]
    else:
        argv = ["quickstart", *argv]
    return main(argv)


if __name__ == "__main__":
    raise SystemExit(cli())
