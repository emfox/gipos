# 测试与验收

> 版本 v0.6 · 2026-12-15（按真机实测回填） · 对应 FR-5 / FR-11 / FR-21 / FR-22 / FR-23 / NFR-9

## 1. 原则

1. **不启动游戏也能测**：所有自动化测试跑在夹具上，CI 无显示器、无网络、无游戏。
2. **有两套真值**：`synthetic` 的坐标是构造出来的（绝对真值）；真实回放的坐标来自锚点人工标注（±10 m 真值）。
3. **可复现**：固定随机种子，同样夹具跑两遍输出必须逐位相同（否则说明有未固定的状态）。
4. **测判据不测实现**：断言「误差 ≤ 10 m / 拒收并记某事件」，不断言内部函数调用。
5. **每条 FR 至少一个自动化测试**，测不了的（真实游戏、Wayland 授权）进手工清单。

## 2. 测试分层

| 层 | 依赖 | 跑什么 | 时长目标 |
|---|---|---|---|
| L1 单元 | 纯 numpy | NCC、仿射、掩膜生成、Position 校验、配置校验、节流/迟滞 | < 10 s |
| L2 端口集成 | 假实现或回放 | `PositionSource` × 假 MapProvider × 假 Bus；`Bus` 两种绑定同用例 | < 30 s |
| L3 端到端 | `dir`/`synthetic` + 瓦片快照 | 采集→定位→总线→`cli` 适配器全链路 | ≤ 180 s（用 `--no-realtime` 按帧跑，不按 2 fps 节拍） |
| L3.5 适配器 JS | node（`make test-js`：`node --test adapters/kongying-web/*.test.js adapters/mihoyo-map/*.test.js`） | 纯数学 + 最小 DOM 跑通抓实例/校验/居中/拒收（含强/弱信号行为与暂停/拖动） | < 1 s |
| L4 手工 | 真游戏 + 真站点 | 见 §7 | 每次发版 |

## 3. 夹具

```
fixtures/
  synthetic/
    cases.json            # 用例清单：真值、参数、断言
    out/                  # 运行时生成（不入库）
  replay/
    <case>/manifest.json
    <case>/0001.png …
  tiles/<epoch>/z{z}/{x}_{y}        # 瓦片快照（无扩展名，只放用例用到的，≤ 20 MB）
  profiles/
    good-1920x1080.json
    good-2560x1080.json
    bad-oob.json          # ROI 越界
    bad-diameter.json     # 直径离谱（128..768 之外）
    stale-selfcheck.json  # 自检未过却被改成 passed
    follow-rotation.json  # rotation_mode = follow
    unknown-region.json
  mapconfig/
    webapp-mini.json      # 裁剪过的站点配置：2 个 region + 1 个 extend 继承
    webapp-weird.json     # 缺字段/怪类型，用于解析健壮性
```

必备用例集（synthetic）：

| 用例 | 参数 | 断言 |
|---|---|---|
| `open-standing` | span=360, rotation=0 | 误差 p95 ≤ 10 m |
| `city-standing` | span=120, rotation=0 | 误差 p95 ≤ 10 m，且 regime 判为 city |
| `regime-switch` | 前 50 帧 360 → 后 50 帧 120 | ≤ 2 帧完成切档，无跳变 |
| `rotated-15` | rotation=15° | 判 `rotation_detected`，零发布 |
| `overlap-region` | 地表/地下瓦片各一半 | 强证据时切换；分差不足时用连续性选对，**不应停发** |
| `region-continuity` | 地表/地下纹理几乎相同（同一座桥） | 选"位移最小"的候选，`region` 保持不变，无跳变 |
| `region-switch-3x` | 地表→地下→渊下宫 | 每次 ≤ 3 s 完成切换，`reason` 字段正确 |
| `low-texture` | 海面/纯色 | `no_texture` 跳过，不产生误报 |
| `noisy-blur` | sigma=6, blur=3 | 误差仍 ≤ 10 m |
| `cross-tile` | 位于瓦片接缝处 | 误差 ≤ 10 m（检查 tilesOffset 折叠是否正确） |

瓦片快照里必须包含 1 块**扩展名与格式不符**的瓦片（实测站点 level 10 是 WebP 却名为 `.png`），
用于验证 magic bytes 嗅探（FR-23）。

### 3.1 `synthetic` 渲染器

签名（实现阶段落地，行为在这里定死）：

```
render(truth=(x, y), region="teyvat", span_m=360, diameter_px=218, *,
       rotation_deg=0.0, noise_sigma=2.0, blur_px=1.0, jpeg_q=0,
       overlay="none"|"arrow"|"quest_ring"|"icons"|"view_cone"|"dark"|"cave",
       seed=0) -> np.ndarray  # HxWx3 uint8
```

- 按 `frame_to_px(region, z=−1)` 裁出「半径 = span/2 米」的区域，缩放到 `diameter_px`，
  再旋转 `rotation_deg`、加噪声/模糊/压缩、叠 overlay
- **必须支持**：两档 span、跨瓦片边界、低纹理区（海面）、高纹理区（城镇）、旋转（模拟跟随视角）、
  重叠 region（换用另一套瓦片渲染同一坐标）
- 真值以 `truth` 为准；断言用 `dist(pred, truth)`；`rotation_deg ≠ 0` 时按 `expect=reject` 断言

### 3.2 `replay` 目录

`manifest.json`：

```jsonc
{
  "fps": 2.0,
  "roi": [59, 15, 218, 218],
  "profile": "good-1920x1080",
  "region": "teyvat",
  "expect": [
    { "frame": 1, "x": 1234.5, "y": -678.0, "tol_m": 10, "note": "standing at anchor" },
    { "frame": 40, "stale": true, "note": "UI dialog covers minimap" }
  ],
  "records": "2026-11-30T21:00:00+08:00",
  "game_version": "5.x",
  "ui_scale": 1.0,
  "resolution": [1920, 1080]
}
```

- 真实帧来自本人账号的正常游戏画面；**不含**聊天、好友、账号信息（小地图区域通常没有，但要人工过一遍）
- 每段回放标注 3–8 个 `expect`（不必每帧都有真值）
- 采集时段、分辨率、UI 缩放必须写进 manifest，否则 profile 复用不可信

## 4. 验收矩阵

### 4.1 端到端用例编号

| 编号 | 链路 | 断言 |
|---|---|---|
| E2E-1 | `dir` 回放 → `genshin-x11`（replay 模式）→ `bus/http` → `cli` 适配器 | 输出位置与 `manifest.expect` 一致（p95 ≤ 10 m）；`seq` 单调 |
| E2E-2 | 同一组用例分别跑 `bus/http` 与 `bus/inproc` | 两次的位置序列逐帧相同（R4） |
| E2E-3 | 注入未知 frame / 未知 region / `stale=true` | 未知 frame 拒收；未知 region 收到但不居中；`stale` 不居中 |
| E2E-4 | 断网 + 已有瓦片缓存；再叠一次"缓存目录只读" | 已缓存区域可用；只读时不写盘、不崩 |

全部用例用 `unittest` 跑（`make test`；X11 用例自动起 Xvfb），`--no-realtime`、无网络、无显示器。
当前规模：`make test` **217** 个 Python 用例（3 skip）、`make test-js` **34** 个 node 用例。


| 需求 | 自动化测试 | 判据 |
|---|---|---|
| FR-1 | `test_bus_http.py`：3 客户端并发、坏 body、未知字段、413/415/400 | 全部状态码符合 interfaces.md §2.2；未知字段被忽略 |
| FR-1 | 同一用例跑 `inproc` 与 `http` | 行为一致（R4） |
| FR-2 | `test_adapter_web.py`（Python）+ JS 用例（`kongying-web`/`mihoyo-map` 的 `geo.test.js` / `browser-path.test.js`）：≥5 点投影校验、残差超限自禁用、回环 | 视野位移 < 1 px；残差 > 0.5 px 时拒用 |
| FR-3 | 真实窗口 100 帧；`kill -STOP` 5 s 恢复；p95 耗时 | 尺寸恒定、p95 < 20 ms、5 s 内恢复 |
| FR-4 | 1080p profile 用在 1440p 窗口 | 必须拒绝并提示重标定 |
| FR-5 | `synthetic` 200 帧（open/city 各半，含遮挡/噪声/跨瓦片） | p95 ≤ 10 m，拒答 ≤ 5%，无 > 50 m |
| FR-5 | `tests/test_locate.py::NoMinimapGateTest`（大地图/无小地图→`no_minimap`）；`tests/test_profile.py::ArrowHeadingTest`（`heading` 0/45/…/340° ±3°） | 不误发、朝向误差 ≤ 3° |
| FR-21 | `synthetic/rotated-15`、`replay/rotation-follow` | 判 `rotation_detected` 且零发布；0° 用例判锁定 |
| FR-22 | `synthetic/regime-switch` | ≤ 2 帧切档，无跳变，regime 字段正确 |
| FR-23 | `mapconfig/webapp-mini.json` 解析；WebP 瓦片解码；`extend` 继承；真实 `webapp.json` 全量解析 | 全部条目（5 基座 + 37 区域）都有 id/bbox/overlaps/span，几何正确 |
| FR-14 | `synthetic/region-continuity`、`replay/region-switch-3x`；真机：至冬分层地图自动切到 `layered_all` | 连续性判定不误切；切层 0 错位 |
| FR-26 | `tests/test_cold_pipeline.py::LocalColdSearchTest`（分层参考包索引/搜索）；`bench/span_probe.py` 实测 span | 分层图层命中；span 记入 `span_params.json` |
| FR-5 | `replay/standing-30s` | p95 ≤ 10 m，无跳变 |
| FR-6 | 断网模式跑已缓存区域；缓存打满；坏瓦片重下 | 已缓存可用、不崩、重下成功 |
| FR-7 | `frame↔px` 往返 10k 随机点（各 region） | 误差 ≤ 0.5 m；两处锚点坐标差 ≤ 10 m |
| q-4 | 留出锚点验证 `k₀`（V1） | `k₀` 与 0.7489 偏差 ≤ 0.5% |
| FR-8 | 静止 10 min 回放 | 发布次数 ≤ 600，位移全 ≤ 2.5 m |
| FR-9 | 同段密集图标回放，掩膜开/关 | 误匹配帧数 ↓ ≥ 80% |
| FR-10 | 30 min 回放 + 插入 60 s 全黑 | 无跳变；`stale` 只出现一次 |
| FR-11 | E2E-1..4（§4.1） | 全绿 |
| FR-12 | CI 断言 `sources/` 的 import 图不指向 `adapters/` | 违反即失败 |
| FR-13 | `test_adapter_reject.py`：未知 frame、未知 region | 未知 frame 拒收（`adapter.unknown_frame`）；未知 region 接受但不居中（`adapter.unknown_region`） |
| FR-15 | 加载 4 个 `bad-*.json` | 全部拒绝，报错指出键名与区间 |
| FR-16 | `probe` 在 3 种故障注入下的输出 | 能区分「没截到/没匹配上/没送达」 |
| FR-17 | 日志解析：事件名可聚合；`status` 含 5 项指标 | 通过 |
| FR-18 | 配置拼错键 | 启动失败，打印键名 |
| FR-19 | 缓存打满 + 只读模式 | 不写盘、不重复下载 |
| FR-20 | 两次启动同一端口 | 第二次明确报错，退出码 `E_BUS` |
| NFR-1 | 500 帧回放 + CPU 采样（30 min） | 稳态 < 15% 单核均值 |
| NFR-2 | RSS 采样 + 瓦片 LRU 上限断言 | RSS < 200 MB；进程内瓦片 ≤ 64 MB |
| NFR-3 | 夹具帧注入时间戳 → 适配器回传时间戳 | 移动中 p95 ≤ 1.5 s；静止位置年龄 ≤ 1.5 s |
| NFR-4 | 阶段 span 统计 | 采集 ≤50 ms、跟踪 ≤120 ms、重定位 ≤400 ms、发布 ≤5 ms |
| NFR-6 | 8 h 回放长跑（CI 夜间，可选） | 无崩溃、fd/RSS 不增长 |
| NFR-5 | 冷/热启动计时；冷启动看 `map.warming` 进度 | 可服务 < 2 s；有缓存首帧 < 5 s；无缓存 ≤ 60 s |
| NFR-7 | unittest 内 monkeypatch socket，断言零出站 | 除瓦片 fetcher 外无连接 |
| NFR-8 | 以普通用户跑全量 E2E；断言不写游戏目录、不要 root | 通过 |
| NFR-10 | 只改一个 profile/配置项，跑同一批夹具 | 全绿（证明配置驱动成立） |
| NFR-11 | CI matrix：3.13（+ 可选 3.14） | 全绿 |
| NFR-12 | 稳态 24 h 日志体积统计 | < 20 MB/天 |
| FR-24 | 把 profile 的 `game_version_hint` 改成旧值 + ROI 直径偏移 5% | `E_PROFILE` 并提示重新标定 |
| FR-25 | 同时起 `replay` 与实机源 | 后者被拒（409 + `bus.source_rejected`），导航不跳变 |

## 5. 指标定义

| 指标 | 定义 | 门槛 |
|---|---|---|
| 定位误差 e | 与真值的欧氏距离（米） | p50 ≤ 4 m，p95 ≤ 10 m |
| 误报率 | 被接受且 e > 50 m 的帧 / 被接受的帧 | **必须为 0**（合成夹具）；真实回放 ≤ 0.5% |
| 拒答率 | `Hold` 帧 / 总帧（排除无纹理帧） | ≤ 5%（合成正常场景） |
| 抖动 | 静止段相邻两次发布的位移 | p95 ≤ 2 m，max ≤ 10 m（节流门 2.5 m，故静止时不应触发立即发布） |
| 恢复时延 | 从遮挡结束到再次接受 | ≤ 2 s |
| 假 stale 率 | 真实静止/无遮挡却标 `stale` 的比例 | ≤ 1% |

## 6. CI 门禁

```bash
make test                                 # 必须全绿（217 个 Python 用例，3 skip）
make test-js                              # 34 个 node 用例（两个适配器）
make lint                                 # compileall 语法检查
```

架构规则的落地检查（R1/R2/R6/R8、D7/D9/D10/D13）：

| 规则 | 检查 |
|---|---|
| R1 | `import-linter`：`sources` 不得 import `bus`/`adapters`；`core` 不得 import 任何内部模块 |
| R2 | 新增假适配器的 PR 用 `git diff --name-only` 断言只碰 `adapters/` |
| R6 | 只改 profile 数值的 PR：同一批夹具仍全绿 |
| R8 | `core/errors.py`、`core/events.py` 的 import 图必须为空（除标准库） |
| D7 | 断言没有 `importlib` 动态加载配置里的模块 |
| D9 | 运行时断言线程数 ≤ 21 且线程名都在 5 类里 |

实测门相关：

- 门未关闭时，依赖该门数值的用例用 `unittest.skipIf(not GATE_CLOSED["G1"], ...)` 显式跳过
  （或 `expectedFailure`），CI 报告单列「未关闭门的用例」，**不得**改阈值让它变绿
- 门关闭后（gates.md 记录 + 规范回填）同一批用例自动转通过，此时应去掉 skip 标记

合并门槛：

1. 上述命令全绿，覆盖率 ≥ 80%（`sources/`、`maps/`、`bus/` 单列 ≥ 85%）
2. 性能基准不比基线慢 20% 以上（基线文件入库，`bench/baseline.json`）
3. 新增 FR 必须有对应测试；没有则需在 PR 里写明「为什么测不了 + 进手工清单」

## 7. 手工测试清单（每次发版）

| # | 场景 | 期望 |
|---|---|---|
| 1 | 1080p / 1440p / 4K 各一次，无边框窗口 | 自动选中正确 profile；首帧 < 5 s |
| 2 | 窗口化 + 拖窗口 + 最小化/还原 | 不崩；还原后自动恢复 |
| 3 | UI 缩放 1.0/1.25/1.5 | 只有匹配的 profile 可用 |
| 4 | 跑图 30 min（含传送、进地下、进渊下宫、进活动图） | 无错位；切层有明确表现 |
| 5 | 同时开 `kongying-web` 与 `cli`，拖走其中一个 | 另一个不受影响 |
| 6 | 断网 10 min 后恢复 | 已缓存区域可用，恢复后无异常 |
| 7 | Wayland 会话（portal 授权/拒绝） | 明确提示，不黑屏不崩 |
| 8 | 游戏退出 / 重开 | 状态机正确回到 `waiting_window` 再恢复 |

## 8. 数据与隐私

- 夹具入库前人工检查：无账号名、无聊天、无好友列表；只保留小地图 ROI 与必要上下文
- `calib_full.png` 只在本地 `~/.config/gipos/profiles/`，**不入库**、不上传
- 测试不得访问真实网络：瓦片一律来自 `fixtures/tiles/`；违规需在 fixture 里加 `allow_network` 显式标注（默认禁止）
