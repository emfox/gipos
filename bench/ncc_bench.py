"""NCC 内核基准：给出 docs/localization.md §9 预算表所依据的数字。

用法：PYTHONPATH=src python3 bench/ncc_bench.py [--json]
机器不同数字会变，结论以量级为准（单层 z=-4 是唯一超标的路径）。
"""

from __future__ import annotations

import json
import sys
import time

try:  # POSIX；Windows 没有 resource 模块
    import resource
except ImportError:  # pragma: no cover
    resource = None

import numpy as np

from gipos.maps.match import ncc_map, opencv_available, resolve_backend

Z_COARSE = -4
MT = 256.0
K0 = 0.7489


def make_canvas(h: int = 1664, w: int = 1898, seed: int = 3) -> np.ndarray:
    rng = np.random.default_rng(seed)
    base = rng.normal(120, 35, (h // 8, w // 8)).astype(np.float32)
    return np.repeat(np.repeat(base, 8, axis=0), 8, axis=1)[:h, :w].copy()


def timeit(fn, n: int = 5) -> float:
    fn()
    t0 = time.perf_counter()
    for _ in range(n):
        fn()
    return (time.perf_counter() - t0) / n * 1000.0


def main() -> None:
    import sys

    canvas = make_canvas()
    # 模板按 docs/geo.md §3.3：360 m 视野在 z 下 tpl = 360·2^z/k0
    def tpl_px(z: int, span: float = 360.0) -> int:
        return max(8, int(round(span * 2.0**z / K0)))

    rows = {}
    # 1) 单层全域（z=-4）：唯一超标路径
    tpl4 = canvas[800 : 800 + tpl_px(Z_COARSE), 900 : 900 + tpl_px(Z_COARSE)].copy()
    rows["coarse_z-4_single"] = timeit(lambda: ncc_map(canvas, tpl4, backend="numpy")[0], 3)

    # 2) z=-6 全域（4× 降采样画布）
    sweep = canvas[::4, ::4].copy()
    tpl6 = sweep[200 : 200 + tpl_px(-6), 220 : 220 + tpl_px(-6)].copy()
    rows["coarse_z-6_sweep"] = timeit(lambda: ncc_map(sweep, tpl6, backend="numpy")[0], 5)

    # 3) 两级粗搜：z=-6 全域 + top20 在 z=-4 局部验证
    def two_stage() -> float:
        score, _ = ncc_map(sweep, tpl6, backend="numpy")
        idx = np.argpartition(score.ravel(), -20)[-20:]
        best = -1.0
        for flat in idx:
            y, x = np.unravel_index(int(flat), score.shape)
            Y, X = int(y * 4), int(x * 4)
            win = canvas[max(0, Y - 12) : Y + 12 + tpl_px(Z_COARSE), max(0, X - 12) : X + 12 + tpl_px(Z_COARSE)]
            h, w = tpl_px(Z_COARSE), tpl_px(Z_COARSE)
            if win.shape[0] < h or win.shape[1] < w:
                continue
            local, _ = ncc_map(win, tpl4, backend="numpy")
            best = max(best, float(local.max()))
        return best

    rows["coarse_two_stage"] = timeit(two_stage, 3)

    # 4) 精层：240 px 模板在 272² 窗口
    win = canvas[0:272, 0:272].copy()
    tpl_fine = canvas[16 : 16 + 240, 16 : 16 + 240].copy()
    rows["fine_272_tpl240"] = timeit(lambda: ncc_map(win, tpl_fine, backend="numpy")[0], 10)

    # 5) 带掩膜的精层（掩膜会多两次 FFT）
    mask = np.zeros((240, 240), dtype=np.uint8)
    yy, xx = np.mgrid[0:240, 0:240]
    mask[(yy - 120) ** 2 + (xx - 120) ** 2 <= 100**2] = 255
    rows["fine_272_tpl240_masked"] = timeit(lambda: ncc_map(win, tpl_fine, mask=mask, backend="numpy")[0], 10)

    if opencv_available():
        rows["coarse_z-4_opencv"] = timeit(lambda: ncc_map(canvas, tpl4, backend="opencv")[0], 3)

    peak_mb = None
    if resource is not None:
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # Linux: KB；macOS: bytes
        peak_mb = rss / (1024 * 1024) if sys.platform == "darwin" else rss / 1024
    result = {
        "backend_auto": resolve_backend("auto"),
        "opencv": opencv_available(),
        "ms": {k: round(v, 1) for k, v in rows.items()},
        "peak_rss_mb": round(peak_mb, 1) if peak_mb is not None else None,
    }
    if "--json" in sys.argv:
        print(json.dumps(result, indent=2))
        return
    print(f"backend: auto -> {result['backend_auto']} (opencv installed: {result['opencv']})")
    for name, ms in result["ms"].items():
        print(f"  {name:26s} {ms:8.1f} ms")
    print(f"  {'peak RSS':26s} {result['peak_rss_mb']:8.1f} MB")


if __name__ == "__main__":
    main()
