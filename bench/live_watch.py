"""真机操作期间的旁路观测器：每 N 秒看一次窗口 + ROI，记录统计并存快照。

只读：XGetImage 抓帧，不发送任何事件、不点击、不注入。
用法：python3 bench/live_watch.py --minutes 45 --interval 5
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import datetime
from pathlib import Path

import numpy as np

from gipos.capture.x11 import X11Provider
from gipos.core.png import write_png
from gipos.profile.store import load_profile


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", default="var/profiles/2560x1440-borderless.json")
    ap.add_argument("--out", default="var/livewatch")
    ap.add_argument("--log", default="var/live_watch.log")
    ap.add_argument("--minutes", type=float, default=45.0)
    ap.add_argument("--interval", type=float, default=5.0)
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    log = open(args.log, "a", buffering=1, encoding="utf-8")
    profile = load_profile(args.profile)
    roi = profile.roi
    provider = X11Provider(
        window_hint_regex="(?i)(yuan.?shen|genshin|steam_app_)",
        window_title_regex="",
        fps=0.1,
    )

    deadline = time.time() + args.minutes * 60
    prev_std = -1.0
    snapshots = 0
    log.write(f"# watch start {datetime.now().isoformat(timespec='seconds')} roi={roi.to_json()} interval={args.interval}s\n")
    print(f"watching for {args.minutes:.0f} min -> {args.log}", flush=True)

    while time.time() < deadline:
        stamp = datetime.now().strftime("%H:%M:%S")
        try:
            win = provider.find_window()
            full = provider.grab_full(win)
            crop = full[roi.y : roi.y + roi.h, roi.x : roi.x + roi.w]
            gray = crop[:, :, 0] * 0.299 + crop[:, :, 1] * 0.587 + crop[:, :, 2] * 0.114
            std = float(gray.std())
            mean = float(gray.mean())
            grad = float(np.abs(np.diff(gray, axis=1)).mean() + np.abs(np.diff(gray, axis=0)).mean())
            log.write(f"{stamp}\twin={win.width}x{win.height}\tstd={std:.1f}\tmean={mean:.1f}\tgrad={grad:.2f}\n")
            # 画面显著变化就留一张 ROI 快照
            changed = prev_std < 0 or abs(std - prev_std) > 8.0
            if changed and snapshots < 120:
                write_png(out / f"roi_{stamp.replace(':', '')}.png", crop)
                snapshots += 1
            prev_std = std
        except Exception as exc:
            log.write(f"{stamp}\tERROR\t{type(exc).__name__}\t{exc}\n")
            try:
                provider.close()
            except Exception:
                pass
        time.sleep(args.interval)

    try:
        provider.close()
    finally:
        log.write(f"# watch stop {datetime.now().isoformat(timespec='seconds')}\n")
        log.close()


if __name__ == "__main__":
    main()
