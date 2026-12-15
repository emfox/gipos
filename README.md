# gipos — Genshin Impact Positioning

把「我在游戏里的位置」从游戏画面里算出来，通过一个**与显示端无关**的通道发布出去，
由各个显示适配器决定画在哪、怎么画。

```
游戏画面 ──▶ 位置源 ──▶ 位置总线 ──▶ 显示适配器 ──▶ 网页地图 / 悬浮层 / 终端 / …
```

本项目**只负责定位和发布**，不做地图客户端、不做自动打点、不读写游戏内存。

## 使用前提

- 在游戏里把 **设置 → 其他 → 小地图锁定** 设为「**固定方向**」；未锁定时本工具会停发并提示（不猜）。
- 分辨率/窗口模式变化后需要重新标定一次（`gipos calibrate`）。

## 设计原则

1. **端口与适配器**：位置源、底图、采集、发布、显示五者互相只认接口，不认实现。
2. **坐标中立**：总线上只有带 `frame` + `region` 标识的平面坐标；换算成 Leaflet latlng、屏幕像素、UE 世界坐标都由适配器自己做。
3. **一切可回放**：每个端口都有回放/假实现，不启动游戏也能开发与回归。
4. **配置与代码分离**：ROI、掩膜、缩放档、门限、region 表、span 参数都在配置与标定文件里，游戏改版时只改数据。
5. **不碰游戏**：只截屏，不注入、不读内存、不 hook 渲染管线、不发键鼠事件。
6. **宁可不更新，也不跳变**：置信度不足就保持上次值并标 `stale`，导航类工具最忌抖动。

## 状态（2026-12-15）

| 阶段 | 内容 | 状态 |
|---|---|---|
| Spec | 需求、架构、接口契约、坐标、算法、采集、测试、实测门 | v0.5 草案，已按真机实测回填（含 §17 bbox 修正、§18 分层地图） |
| M0 | 总线 + 网页地图适配器 | ✅ `kongying-web`（空荧 v3）、`mihoyo-map`（米哈游官方互动地图）两个 userscript 均已真站点回环；`cli` 适配器 |
| M1 | 采集 + ROI 标定 + `dir` 回放 | ✅ `x11`/`dir`/`synthetic` 采集、profile、`calibrate`/`probe`/`status` |
| M2 | 定位（瓦片 NCC）+ 区域处理 | ✅ 冷启动分块搜索 + 跟踪/漂移/换层 + 多图层（11 个 region + `layered_all`）+ span 双档（城内 120 m / 野外 360 m）+ 小地图箭头朝向 `heading` |
| M3 | 总线与适配器通用化、长跑 | 进行中：`/position` `/geo` `/regions` `/health` `/stream`(SSE) 已就绪 |
| M4 | 可用性收尾（悬浮层、自动 ROI、打包） | 未规划 |

## 能力

- **采集**：X11（XGetImage）、目录回放（dir/replay）、synthetic。
- **定位**：ROI 掩膜（UI 图标库 + 指南针）→ 粗层画布/精层窗口两级 NCC；冷启动用离线参考包做分块灰度搜索
  （陆地掩膜过滤 + 窗口网格 + span 候选 + top-k 验证 + 精确认）；跟踪态局部精搜、漂移校验、跟丢转重定位；
  小地图视野随场景变化会自动切 span；发布 `Position.extra.heading`（箭头朝向，0=北、顺时针）；无小地图（大地图）时不发。
- **图层**：`regions.json` 由空荧真实站点生成（`teyvat` + 地下/独立图 10 个子图层）；
  `layered_all` 为空荧「分层地图」overlay chunk（室内/地下/矿井），由 `bench/build_layered.py` 烘焙。
  当前图层由定位自动判断并切换。
- **发布**：本地 HTTP 总线 `127.0.0.1:8765`：`/position`、`/geo`、`/regions`、`/health`、`/stream`(SSE)。
- **适配器**：`adapters/kongying-web/gipos.user.js`（v3.yuanshen.site）、`adapters/mihoyo-map/gipos.user.js`
  （米哈游官方互动地图）。箭头随 `heading` 旋转；stale / 低置信度变灰且不移动地图；拖动地图时按地图坐标定位箭头。
- **诊断与工具**：`diag`（calibrate/probe/status，`probe --locate` 看单帧耗时与结果）；
  `bench/build_layered.py`（分层 chunk → 参考瓦片）、`bench/span_probe.py`（实测某地区 span）、
  `bench/prefetch_ref.py`（下载离线参考包）、`bench/ref_manifest.py`、`bench/walk_record.py` 等。

## 快速开始

```bash
# 依赖：Python ≥ 3.13、numpy、Pillow；OpenCV 可选（加速 NCC）；不需要 root
python3 -m pip install -e .            # 或直接 PYTHONPATH=src

# 1) 标定（游戏窗口在跑时；先把 设置→其他→小地图锁定 设为「固定方向」）
PYTHONPATH=src python3 -m gipos calibrate --rotation fixed

# 2) 诊断：抓 10 帧，看耗时/尺寸/方差；--locate 看定位结果
PYTHONPATH=src python3 -m gipos probe --frames 10
PYTHONPATH=src python3 -m gipos probe --locate

# 3) 起守护进程（总线 127.0.0.1:8765）
PYTHONPATH=src python3 -m gipos --config var/config.toml run --source genshin-x11 --bind 127.0.0.1:8765
#    无网/CI：追加 --tile-pack var/tiles-ref/<epoch>

# 4) 另一个终端：CLI 适配器 / 状态
PYTHONPATH=src python3 -m gipos cli --url http://127.0.0.1:8765
PYTHONPATH=src python3 -m gipos status

# 5) 网页适配器：本地先验证，再装到浏览器
PYTHONPATH=src python3 -m gipos serve              # http://127.0.0.1:8766/testpage.html
#    真站点：Tampermonkey 新建脚本
#      · 贴 adapters/kongying-web/gipos.user.js → v3.yuanshen.site
#      · 贴 adapters/mihoyo-map/gipos.user.js  → 米哈游官方互动地图
```

没有游戏也能跑的部分（回归、CI）：

```bash
make test        # 217 个 Python 用例（3 skip）；X11 用例自动起 Xvfb
make test-js     # 34 个 node 用例（kongying-web + mihoyo-map：数学 + 浏览器路径）
make lint
```

`fixtures/` 里有裁剪过的站点配置与回放样例；`dir` 采集 + `manual`/`replay` 源可在无游戏、无网络下走通
「采集 → 总线 → 适配器」全链路。

## 已知限制

- **span 逐地区实测**：小地图视野随场景档位变化（提瓦特城内 120 m / 野外 360 m；地下分区各异）。
  已记录（`var/geo/span_params.json`）：克什尼克矿区 180、新基捷城 120、古鳞者空窟 180；其余待补。
- **“天空/浮岛”分层图未匹配**：小地图里浮岛半透明叠在天空上（颜色/风格随地图与时间变化），
  与站点实色 chunk 对不上；纯灰度 NCC 与带 alpha 掩膜的 masked NCC 都还没有稳定单峰（见 docs/localization.md §18）。
- **冷启动偏慢**：teyvat 冷启动 ~24 s（两个 span 各 ~12 s）+ 分层兜底 ~13 s，超过 10 s 目标。
- 分层 chunk 436 个里成功下载 402（缺的以枫丹占位项为主）。
- `x11` 采集用 `XGetImage`；Wayland/无合成器场景未验证（见 `docs/capture.md` §4.1）。
- 只支持 `genshin-map` 一个 frame。
- `calibrate` 做几何自检 + 方向锁定（`--rotation fixed`）；“未锁定停发”的真机场景验证待做。
- 真实瓦片验证（`GIPOS_NETWORK=1`）：3 个采样点 → 1 命中（误差 1.1 m）、2 判 ambiguous、**0 次错位**；
  站点空白区靠梯度门拦，重复纹理靠多候选验证 + 同分拒答拦。
- 性能基线：采集 18 ms、粗搜两级 26 ms、精搜带掩膜 36 ms、峰值 RSS ≤ 161 MB（`make bench`）。

## 文档

先读顺序建议：README → requirements → architecture → interfaces → geo → localization → capture → testing。

| 文件 | 内容 |
|---|---|
| [docs/requirements.md](docs/requirements.md) | 目标、非目标、场景、环境矩阵、功能/非功能需求、里程碑、风险、待验证假设 |
| [docs/architecture.md](docs/architecture.md) | 分层、进程与线程模型、解耦规则（R1–R10）、状态机、关闭序列、时间语义、决策（D1–D17）、失败模式 |
| [docs/interfaces.md](docs/interfaces.md) | Position 线上格式（含 `heading`）、Bus/HTTP 契约、端口契约、配置参考、日志事件、版本策略 |
| [docs/geo.md](docs/geo.md) | `genshin-map` 坐标系定义、像素↔米换算、region 全量模型与瓦片探测、锚点校验、误差预算、Leaflet 桥接 |
| [docs/localization.md](docs/localization.md) | 方向锁定检测、双尺度档、三级 FFT-NCC 搜索、置信度与接受规则、region 双判据判别、节流、性能预算、参数表、§16 视野缩放、§17 bbox 修正、§18 分层地图 |
| [docs/capture.md](docs/capture.md) | 窗口发现、x11/wayland/dir/synthetic 采集、标定流程、profile 格式、掩膜规范 |
| [docs/testing.md](docs/testing.md) | 测试分层、夹具（synthetic/replay/瓦片快照）、验收矩阵、指标定义、CI 门禁、手工清单 |
| [docs/open-questions.md](docs/open-questions.md) | 未决问题：默认假设、为什么重要、怎么验证、影响哪些文档 |
| [docs/gates.md](docs/gates.md) | 实测门：判定点、判据、判错时的运行期退化、需回填的章节；运行时自检清单 |

## 关键契约（TL;DR）

一条 Position：

```json
{"schema":"gipos/position/1","frame":"genshin-map","region":"teyvat",
 "x":-1234.5,"y":678.0,"confidence":0.86,"ts":1794320971.5,
 "stale":false,"source":"genshin-x11","origin":"7f3c1a9e","seq":42,"heading":335.8}
```

`/position` 返回最新值，含 `age`；`/geo` 给出该 region 的坐标参照（`k₀`、`center`、bbox、zoom 计划、span_candidates、epoch）；
`/regions` 列出全部图层；`/health` 给状态与底图就绪情况。

一个够用的适配器只需：每 500 ms `GET /position`，用 `/geo` 的 `k₀` 把 `(x,y)` 换成自己的坐标并居中，
`stale=true` 时不居中。其余（SSE、CORS、批量）都是可选优化。

## 目录

```
docs/            规范
src/gipos/
  core/          Position 事件、frame/region 注册、配置、错误码、日志
  capture/       x11 / dir(回放) / synthetic
  sources/       genshin-x11 / manual / replay
  locate/        engine.py（状态机/跟踪/精搜）+ cold.py（冷启动分块搜索）
  maps/          tiles / offline / canvas / geo / regions / match / imageops
  bus/           inproc / http（GET /position /geo /regions /health /stream）
  profile/       标定产物读写、掩膜、适用性校验
  adapters/      cli（Python）
  diag/          calibrate / probe / status
adapters/         kongying-web（空荧）/ mihoyo-map（米哈游）userscript + 测试页 + node 测试
bench/            参考包/分层构建、span 实测、NCC 基准、取证脚本
tests/            回放驱动的回归
fixtures/         synthetic 用例、replay 目录、瓦片快照
```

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

## 风险与合规

- 只读屏幕像素，**不**注入进程、不读内存、不模拟输入；但第三方工具本身仍可能引起争议，
  使用前请自行判断，风险自负。
- 瓦片来自公开的网页地图，只在使用者本机缓存，不随本仓库分发。
- 具体情况与待核实项见 [open-questions.md](docs/open-questions.md) 的 q-10 / q-12。

## 许可

待定（代码拟 MIT；瓦片与地图数据版权归原站点，不在本仓库范围内）。见 q-12。

## 变更记录

| 版本 | 变更 |
|---|---|
| v0.9（2026-12-15） | 真机回环（空荧 v3 / 米哈游官方互动地图两个适配器）、`heading` 箭头朝向、UI 掩膜与图标库、小地图视野双档（120/360）与每地区 span 参数（`bench/span_probe.py`）、空荧分层地图（overlay chunk → `layered_all`，含 bbox 修正）、`leaflet-web`→`kongying-web` 改名、模块边界修复（R9 断 profile↔locate 循环、R10 去硬编码图层名）、`locate/engine` 拆出 `cold.py`；217 Python + 34 JS 测试 |
| v0.8（离线/缓存） | SSE `/stream`、FR-19 缓存治理（上限 + mtime 淘汰 + 只读 + 坏瓦片重下）、`offline-pack` 底图 + `--tile-pack` |
| v0.7（M0 收尾） | `kongying-web` userscript（抓实例/投影校验/居中/暂停/stale 变灰/自禁用）+ fake-leaflet 测试页 + `gipos serve` + node 测试 |
| v0.6（M2 代码） | 瓦片端口、粗层画布/精层窗口、两级 FFT-NCC、`Locate` 引擎、`genshin-x11` 源、`probe --locate`、旋转检测；真实瓦片验证 0 错位 |
| v0.5 | 待测项从「规范前置条件」改为「实现期实测门」：新增 `gates.md`（G1–G13，含判定点/判据/运行期退化/回填位置）；open-questions 每条挂判定点；新增 D19「数值以实测为准、运行时自检优先」；`/health.gates`；测试门未关闭时 `xfail` 单列 |
| v0.1.0（代码） | M1 骨架：`core`（Position/配置/日志/PNG）、`capture`（x11/dir/synthetic）、`profile`（含完整性哈希）、`maps`（geo/regions 全量解析）、`bus`（inproc/http）、`adapters/cli`、`diag`（calibrate/probe/status）+ 107 个测试 |
| v0.4 | q-2 定案「**多地图层最大可能支持**」：站点全部 `tiles`/`plugins` 条目自动入库、瓦片探测决定 `enabled`、重叠区按「分数 + 几何连续性」自动切换、停发降为最后兜底；新增 `/regions`、`RegionInfo`、D18；FR-14 升 P0、FR-23 扩为全量覆盖 |
| v0.3 | 补 geo/localization/capture/testing/open-questions 五份文档；`region` 与 `frame` 分离；`origin` 字段与单源仲裁；`/geo` 端点；profile 完整性校验；按调研结论改写两处核心假设（方向锁定、双尺度档）；数值链统一到 `k₀ = 0.7489 m/px` |
| v0.2 | 需求/架构/接口三份骨架 |
