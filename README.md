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
4. **配置与代码分离**：ROI、掩膜、缩放档、门限、region 表都在配置与标定文件里，游戏改版时只改数据。
5. **不碰游戏**：只截屏，不注入、不读内存、不 hook 渲染管线、不发键鼠事件。
6. **宁可不更新，也不跳变**：置信度不足就保持上次值并标 `stale`，导航类工具最忌抖动。

## 状态

| 阶段 | 内容 | 状态 |
|---|---|---|
| Spec | 需求、架构、接口契约、坐标、算法、采集、测试、实测门 | **v0.5 草案，待评审** |
| M0 | 总线 + `kongying-web` 适配器 | 总线已实现；`kongying-web` userscript + 本地测试页已写（真站点注入待你验） |
| M1 | 采集 + ROI 标定 + `dir` 回放 | **进行中**：`x11`/`dir`/`synthetic` 采集、profile、标定、`probe`/`status` 已可用 |
| M2 | 定位（瓦片 NCC）+ 区域处理 | **进行中**：瓦片端口、两级 FFT-NCC、`locate`、`genshin-x11` 源、`probe --locate` 已可跑；多层判别与真机验收待做 |
| M3 | 总线与适配器通用化、长跑 | 未开始 |
| M4 | 可用性收尾（悬浮层、自动 ROI、打包） | 未规划 |

规范里凡是未用真实数据确认的假设，都登记在 [open-questions.md](docs/open-questions.md)，
并在 [gates.md](docs/gates.md) 里挂一个实测门：**实现期现场判定、判完回填规范**，不阻塞开工。

## 快速开始（M1 现状）

```bash
# 依赖：Python ≥ 3.13 + numpy；不需要 root
python3 -m pip install -e .            # 或直接 PYTHONPATH=src

# 1) 标定（游戏窗口在跑时；先把 设置→其他→小地图锁定 设为「固定方向」）
PYTHONPATH=src python3 -m gipos calibrate --rotation fixed

# 2) 诊断：抓 10 帧，看耗时/尺寸/方差
PYTHONPATH=src python3 -m gipos probe --frames 10

# 3) 起总线 + 手动源（定位未接入前的联调路径）
PYTHONPATH=src python3 -m gipos run --source manual

# 4) 另一个终端：CLI 适配器
PYTHONPATH=src python3 -m gipos cli --url http://127.0.0.1:8765

# 5) 只有一份离线瓦片包时（无网/CI）
PYTHONPATH=src python3 -m gipos run --source genshin-x11 --tile-pack var/tiles/<epoch>

# 6) 网页地图适配器（本地先验证，再装到浏览器）
make serve        # http://127.0.0.1:8766/testpage.html
# 真站点：Tampermonkey 新建脚本，粘 adapters/kongying-web/gipos.user.js，打开 v3.yuanshen.site

# 5) 状态
PYTHONPATH=src python3 -m gipos status
```

没有游戏也能跑的部分（回归、CI）：

```bash
make test        # 107 个用例；X11 用例自动起 Xvfb
```

`fixtures/` 里有裁剪过的站点配置与回放样例；`dir` 采集 + `manual`/`replay` 源可在无游戏、无网络下走通
「采集 → 总线 → 适配器」全链路。

## 已知限制（M1）

- `x11` 采集用 `XGetImage`；XShm 优化与无合成器场景留到 M2（见 `docs/capture.md` §4.1）
- 定位算法未接入：`--source genshin-x11` 会明确报错；`/stream` 返回 501
- `calibrate` 目前只做几何自检（ROI/掩膜/非纯色）；方向检测与锚点残差落 M2（gate G2/G1）
- 只支持 `genshin-map` 一个 frame；region 表由真实站点生成（11 个图层）
- 离线底图包已实现（`--tile-pack DIR`，布局同缓存目录），但没有打包/校验工具
- `/stream`（SSE）已实现：`retry: 3000`、总线级 `id`、15 s 心跳；慢客户端丢旧事件不阻塞发布
- 瓦片缓存治理已做：上限 + 按 mtime 淘汰（`map.cache_evicted`）、只读模式、坏缓存重下
- 定位已接入：`run --source genshin-x11` 会先拼 z=−5 粗层画布（约 195 块瓦片，其中约 1/4 有内容），
  再按需取精层窗口；`probe --locate` 可看每帧 conf/耗时
- 真实瓦片验证（`GIPOS_NETWORK=1`）：3 个采样点 → 1 命中（误差 1.1 m）、2 判 ambiguous、**0 次错位**
- 站点空白区是「平滑渐变占位图」，靠梯度门（`tex_min_grad`）拦；重复纹理靠「多候选验证 + 同分拒答」拦
- 跟踪态已接：有历史位置时只跑精层（实测 66 ms），每 2 s 单档漂移校验，跟丢 3 帧转重定位
- 多层判别已接：同位置比对各图层贴图（实测同层 0.99 / 异层 −0.12）；冷启动、弱跳变、跟丢三条路径都会尝试换层；
  **真机切层验收仍待做**
- 方向锁定检测已实现但**还没在真机上验证过**（需要游戏窗口）
- `kongying-web` 适配器的纯数学与"浏览器路径"（最小 DOM + 假 fetch）有 node 测试；
  真实 Tampermonkey 注入与站点 Leaflet 实例抓取需要你在浏览器里点一次
- 性能基线：采集 18 ms（真实窗口）、粗搜两级 26 ms、精搜带掩膜 36 ms、峰值 RSS ≤ 161 MB（`make bench`）

## 文档

先读顺序建议：README → requirements → architecture → interfaces → geo → localization → capture → testing。

| 文件 | 内容 |
|---|---|
| [docs/requirements.md](docs/requirements.md) | 目标、非目标、场景、环境矩阵、功能/非功能需求、里程碑、风险、待验证假设 |
| [docs/architecture.md](docs/architecture.md) | 分层、进程与线程模型、解耦规则（R1–R8）、状态机、关闭序列、时间语义、决策（D1–D17）、失败模式 |
| [docs/interfaces.md](docs/interfaces.md) | Position 线上格式、Bus/HTTP 契约、五个端口契约、配置参考、日志事件、版本策略 |
| [docs/geo.md](docs/geo.md) | `genshin-map` 坐标系定义、像素↔米换算、region 全量模型与瓦片探测、锚点校验、误差预算、Leaflet 桥接 |
| [docs/localization.md](docs/localization.md) | 方向锁定检测、双尺度档、三级 FFT-NCC 搜索、置信度与接受规则、region 双判据判别、节流、性能预算、参数表 |
| [docs/capture.md](docs/capture.md) | 窗口发现、x11/wayland/dir/synthetic 采集、标定流程、profile 格式、掩膜规范 |
| [docs/testing.md](docs/testing.md) | 测试分层、夹具（synthetic/replay/瓦片快照）、验收矩阵、指标定义、CI 门禁、手工清单 |
| [docs/open-questions.md](docs/open-questions.md) | 15 个未决问题：默认假设、为什么重要、怎么验证、影响哪些文档 |
| [docs/gates.md](docs/gates.md) | 13 个实测门：判定点、判据、判错时的运行期退化、需回填的章节；运行时自检清单 |

## 关键契约（TL;DR）

一条 Position：

```json
{"schema":"gipos/position/1","frame":"genshin-map","region":"teyvat",
 "x":-1234.5,"y":678.0,"confidence":0.86,"ts":1794320971.5,
 "stale":false,"source":"genshin-x11","origin":"7f3c1a9e","seq":42}
```

`/position` 返回最新值，含 `age`；`/geo` 给出该 region 的坐标参照（`k₀`、`center`、bbox、zoom 计划、epoch）；
`/health` 给状态与底图就绪情况。

一个够用的适配器只需：每 500 ms `GET /position`，用 `/geo` 的 `k₀` 把 `(x,y)` 换成自己的坐标并居中，
`stale=true` 时不居中。其余（SSE、CORS、批量）都是可选优化。

## 规划中的目录

```
docs/            规范（当前只有这些）
src/gipos/
  core/          Position 事件、frame/region 注册、配置、错误码、日志
  capture/       x11 / wayland-portal / dir(回放) / synthetic
  sources/       genshin-x11 / manual / replay
  maps/          yuanshen-tiles / offline-pack
  adapters/      kongying-web（userscript + 测试页）/ cli（overlay 见 M4）
  bus/           inproc / http
  profile/       标定产物读写与适用性校验
  diag/          calibrate / probe / status
tests/           回放驱动的回归
fixtures/        synthetic 用例、replay 目录、瓦片快照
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
| v0.8（离线/缓存） | SSE `/stream`、FR-19 缓存治理（上限 + mtime 淘汰 + 只读 + 坏瓦片重下）、`offline-pack` 底图 + `--tile-pack` |
| v0.7（M0 收尾） | `kongying-web` userscript（抓实例/投影校验/居中/暂停/stale 变灰/自禁用）+ fake-leaflet 测试页 + `gipos serve` + 11 个 node 测试 |
| v0.6（M2 代码） | 瓦片端口、粗层画布/精层窗口、两级 FFT-NCC、`Locate` 引擎、`genshin-x11` 源、`probe --locate`、旋转检测；真实瓦片验证 0 错位 |
| v0.5 | 待测项从「规范前置条件」改为「实现期实测门」：新增 `gates.md`（G1–G13，含判定点/判据/运行期退化/回填位置）；open-questions 每条挂判定点；新增 D19「数值以实测为准、运行时自检优先」；`/health.gates`；测试门未关闭时 `xfail` 单列 |
| v0.1.0（代码） | M1 骨架：`core`（Position/配置/日志/PNG）、`capture`（x11/dir/synthetic）、`profile`（含完整性哈希）、`maps`（geo/regions 全量解析）、`bus`（inproc/http）、`adapters/cli`、`diag`（calibrate/probe/status）+ 107 个测试 |
| v0.4 | q-2 定案「**多地图层最大可能支持**」：站点全部 `tiles`/`plugins` 条目自动入库、瓦片探测决定 `enabled`、重叠区按「分数 + 几何连续性」自动切换、停发降为最后兜底；新增 `/regions`、`RegionInfo`、D18；FR-14 升 P0、FR-23 扩为全量覆盖 |
| v0.3 | 补 geo/localization/capture/testing/open-questions 五份文档；`region` 与 `frame` 分离；`origin` 字段与单源仲裁；`/geo` 端点；profile 完整性校验；按调研结论改写两处核心假设（方向锁定、双尺度档）；数值链统一到 `k₀ = 0.7489 m/px` |
| v0.2 | 需求/架构/接口三份骨架 |
