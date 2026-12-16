# bench/ — 开发与取证工具

本目录不参与 gipos 运行路径。脚本分两类：

- **构建/标定数据**：`prefetch_ref.py`（下载离线参考包）、`ref_manifest.py`、`build_layered.py`（空荧分层
  chunk → 参考瓦片）、`span_probe.py`（逐地区实测小地图 span）、`build_icon_library.py`、`walk_record.py`、
  `ncc_bench.py`（NCC 基线，`make bench`）等
- **真机环境取证（Linux 专用）**：`live_probe.py`、`cgroup_probe.py`、`host_diag.sh`、`freeze_probe.sh`、
  `cpu_cap.sh`、`pin_browser.sh`（依赖 `/proc`、`/sys/fs/cgroup`、`taskset`、`sensors`、`dmesg`）
- `dxvk.conf` 示例：`var/dxvk.conf`（`dxvk.numCompilerThreads = 2`），`DXVK_CONFIG_FILE=<repo>/var/dxvk.conf`
