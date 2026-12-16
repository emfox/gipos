# bench/ — 开发与取证工具

本目录不参与 gipos 运行路径。脚本分两类：

- **构建/标定数据**：`prefetch_ref.py`（下载离线参考包）、`ref_manifest.py`、`build_layered.py`（空荧分层
  chunk → 参考瓦片）、`span_probe.py`（逐地区实测小地图 span）、`build_icon_library.py`、`walk_record.py`、
  `ncc_bench.py`（NCC 基线，`make bench`）等
- **真机环境取证（Linux 专用）**：`live_probe.py`、`cgroup_probe.py`、`host_diag.sh`、`freeze_probe.sh`、
  `cpu_cap.sh`、`pin_browser.sh`（依赖 `/proc`、`/sys/fs/cgroup`、`taskset`、`sensors`、`dmesg`）
- `dxvk.conf` 示例：`var/dxvk.conf`（`dxvk.numCompilerThreads = 2`），`DXVK_CONFIG_FILE=<repo>/var/dxvk.conf`

---

## 真机卡顿排查（游戏与桌面抢 CPU）

Proton 下原神常驻 ~500 线程、13–14 GB 内存，DXVK 默认用「逻辑核数 − 2」个着色器编译线程；
8 核机器上编译爆发会把 KWin 的输入/合成唤醒挤掉（表现为「风扇狂转几十秒、桌面点不动」）。
`/sys/fs/cgroup` 全机可见，所以用 cgroup 归因而不用 root：

```bash
PYTHONPATH=src python3 bench/live_probe.py    # 3 s 一次：load/PSI/游戏 scope CPU/线程数 → var/live-probe.csv
bash bench/host_diag.sh                        # 90 s 取证：top/温度/IO/dmesg → var/host-diag-*.log
```

缓解（按收益排序，都在游戏侧）：

| 措施 | 做法 | 代价 |
|---|---|---|
| 给桌面留核 | Steam 启动选项 `taskset -c 0-5 %command%` | 游戏少 2 核 |
| 限帧 | 游戏内 设置→图像→帧率 60 | 帧率上限 |
| 限编译线程 | `DXVK_CONFIG_FILE=<repo>/var/dxvk.conf`（内含 `dxvk.numCompilerThreads = 2`） | 新特效首次出现卡顿略长 |
| 关 Steam 预缓存 | Steam→设置→下载 | 对**非 Steam 游戏**基本无影响，仅排除法 |

观测：`DXVK_HUD=compiler` 看编译活动。**不要删** Proton prefix 里的 `*.dxvk-cache`（本地缓存与 Steam 预缓存是两回事）。
gipos 自己跑真机时用 `nice -n 15 taskset -c 6-7`，避免变成干扰源。
