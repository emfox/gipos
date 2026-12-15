# 架构

> 版本 v0.6 · 2026-12-15（按真机实测回填）

## 1. 分层

```mermaid
flowchart LR
  subgraph 平台
    X[X11 / Wayland / 目录回放 / 合成]
  end
  subgraph 定位
    C[capture<br/>RoiProvider] --> S[source<br/>PositionSource]
    M[map provider<br/>MapProvider] --> S
    P[(profile<br/>ROI+掩膜+比例)] --> C
    P --> S
  end
  subgraph 交付
    S --> B[(bus<br/>PositionBus)]
  end
  subgraph 显示
    B --> A1[adapter: kongying-web]
    B --> A4[adapter: mihoyo-map]
    B --> A2[adapter: cli]
    B --> A3[adapter: overlay<br/>M4]
  end
  X --> C
```

四个箭头方向固定：**采集 → 定位 → 总线 → 显示**。反向依赖一个都不允许。
`profile` 是数据不是模块：谁读都行，但只有标定工具写。

## 2. 进程与线程模型

单进程 `giposd`（可执行入口 `gipos`），线程分 5 类、每类有硬上限，**不引入 asyncio 到图像路径**：

| 线程 | 职责 | 上限 | 阻塞点 | 共享状态 |
|---|---|---|---|---|
| capture | 抓帧 → 投入深度 1 的槽位（新帧覆盖旧帧） | 1 | XShm / PipeWire / 文件 IO | `FrameSlot`（互斥量 + 条件变量） |
| locate | 取帧 → 预处理 → 粗搜 → 精搜 → 构造 Position | 1 | CPU（numpy） | 只读配置；写 `Latest` |
| http | 总线端点，读 `Latest`、接收 POST、推送 SSE | `max_subscribers + 1` | socket | `Latest`、订阅者表 |
| tile-fetcher | 下载/解码瓦片，写磁盘缓存 | 2 | 网络 / 磁盘 | 瓦片缓存、in-flight 表 |
| main | 生命周期、信号、日志刷新、健康汇总 | 1 | 事件等待 | 全部（只读） |

总线程上限 = `1 + 1 + (max_subscribers + 1) + 2 + 1`（默认 21）。任何新增线程都必须进这张表（D9）。

规则：

- **L1** 图像对象只在线程间传递一次（capture → locate），之后不再共享；禁止缓存 `Frame`。
- **L2** 只允许两处可变共享状态：`FrameSlot`（覆盖写）与 `Latest`（单值发布 + 订阅者表），都由普通互斥量保护。
- **L3** locate 线程绝不阻塞在 IO 上（瓦片缺失时的下载走独立的 **tile fetcher** 小线程池，locate 只拿「已有/缺失」的结果）。
- **L4** 适配器永远在别的进程：总线是唯一通道，进程内不做「直接调用适配器」的快捷路径（否则 R2 会被绕过）。

```mermaid
flowchart LR
  cap[capture<br/>thread] -- FrameSlot<br/>depth=1 --> loc[locate<br/>thread]
  loc -- Latest --> http[http<br/>threads]
  loc -- 缺失瓦片 --> tf[tile-fetcher<br/>pool=2]
  tf -- 瓦片 --> cache[(磁盘缓存)]
  http -- SSE/GET --> ad[适配器进程]
```

### 2.1 关闭顺序（SIGTERM / Ctrl-C）

固定顺序，每步都有超时，总预算 2 s：

```mermaid
flowchart LR
  A[SIGTERM] --> B[source.stop ≤2s]
  B --> C[bus 置 closing：新请求 503，SSE 发 event: close]
  C --> D[tile-fetcher join ≤1s，未完成下载丢弃]
  D --> E[捕获线程 join ≤500ms]
  E --> F[日志 flush]
  F --> G[exit 0]
```

- `source.stop()` 必须先于总线关闭，避免"关了一半还在发布"
- SSE 订阅者收到 `event: close` 后自行断开；不等客户端确认
- 关闭期间收到的 POST 返回 `503`，不写 `Latest`

## 3. 模块与职责

| 模块 | 职责 | 明确不做 |
|---|---|---|
| `capture/*` | 拿到 ROI 像素 + 时间戳 | 不认游戏、不认坐标、不做窗口管理策略 |
| `maps/*` | 瓦片、缓存与「像素 ↔ frame」换算；`maps/imageops.py` 是中立图像工具（灰度/缩放，供 locate、profile、maps 共用） | 不知道位置怎么算出来的 |
| `sources/*` | 组合 capture + maps + 匹配算法，产出 Position | 不知道谁在消费 |
| `locate/*` | `engine.py`：状态机/跟踪/漂移检测/精搜/换层；`cold.py`：冷启动搜索（分块 NCC、离线参考包、陆地掩膜、span 候选、`template_px`），以 Mixin 供 Locator 继承 | 不碰 adapters/总线；不按图层 id 写特例（R10） |
| `bus/*` | 存/转最新 Position，支持多订阅；`/geo?frame=&region=` 向适配器提供标注参数（k0/center/bbox/span_candidates 等原值，不做换算） | 不做坐标换算、不做业务判断 |
| `adapters/*` | 把 Position 变成某种呈现 | 不产生坐标、不修正坐标 |
| `profile/*` | 标定产物的读写、适用性校验 | 不决定用哪个 profile（由配置/命令行决定） |
| `core/*` | Position 结构、frame/region 注册表、配置模型、错误码、日志 | 不含任何具体实现 |
| `diag/*` | `probe`/`calibrate`/`status` 子命令 | 不参与定位主路径 |

错误码与日志事件名放在 `core/`，是**共享词汇表**，不构成模块耦合（R8）。

## 4. 解耦规则（评审重点）

| # | 规则 | 检验方式 |
|---|---|---|
| R1 | 位置源不 import 任何 `adapters/` `bus/` 具体实现，只依赖 `core` 的事件结构 | 静态检查依赖方向（import 图 + CI 断言） |
| R2 | 坐标换算只发生在边界：位置源产出**它声明的 frame/region**，适配器换算到自己的坐标 | 新增适配器不需改位置源（FR-12） |
| R3 | 定位只依赖 `MapProvider` 接口，换底图（在线瓦片 → 离线包 → 另一张地图）不改算法 | 用假 MapProvider 跑单元测试 |
| R4 | 传输可替换：`inproc` 与 `http` 是同一协议的两个绑定，事件结构完全一致 | 同一份回归用例跑两种绑定 |
| R5 | 采集只给像素：不含「这是小地图」之类语义，ROI 由 `profile` 提供 | 换成回放目录仍能工作 |
| R6 | 配置与代码分离：ROI、掩膜、门限、比例、region 参数全在配置/profile 文件 | 改配置不改代码能适配一次游戏改版 |
| R7 | 每个端口都有回放/假实现 | M3 的端到端回归全程不启动游戏 |
| R8 | 错误码/事件名是共享词汇表，任何模块可以引用常量，但不得引用对方的实现 | `core/errors.py` 无 import 内部模块 |
| R9 | 数据层不反向依赖算法层：`profile` 不得 import `locate`（图像工具在 `maps/imageops.py`） | import 图断言：`profile → {core, maps}` |
| R10 | 图层差异走 `regions.json` 的 `cold.*`（steps / layered / span_candidates / conf_min …），`locate` 里不得按图层 id 写特例（主图层以构造时传入的 region 为准） | 检索 `locate/**` 无 `"teyvat"` 分支；`level_offset` 取 `LocateCfg`（由 cli 从 `map.level_offset` 同步） |

> R2 是「以后想换地图」的关键：**frame + region 是唯一契约**。网页地图适配器把 `(x,y)` 线性换成 `latlng`
> 再走 `map.project()`（站点是线性 CRS，换算是确定的，见 geo.md §7，探测只用于校验）；
> 换成 OBS 悬浮层就变成「画面坐标 + 缩放」；换成 3D 应用则是另一套换算。三者互不知道对方存在。

## 5. 数据流（含时间与失败分支）

1. `capture` 按 profile 的 ROI 截帧 → `Frame(ts_mono, ts_wall, image, meta)`
2. `locate` 取帧，校验尺寸/方差/掩膜覆盖率；再校验「方向已锁定」（未锁定直接停发）
3. 已知位置 → 跟踪态局部搜索（z=−1，±16 px）；否则/每 2 s → 粗层全域（z=−4）+ 中精层细化
   命中且 `confidence ≥ 门限` 且通过迟滞/速度约束，且 regime（360/120）判别明确
4. 构造 `Position`（frame、region、x、y、confidence、ts、stale、source、seq）
5. `bus` 存最新值；节流由 locate 侧做（位移 > 1 m 或超时 1 s）
6. `adapter` 收到后自行换算与呈现；不认识 frame/region 就拒收并记日志

失败分支：

| 分支 | 处理 | 用户可见结果 |
|---|---|---|
| 抓不到帧 | 累计 3 次超时后 capture 子状态置 `backoff`（不迁移 source 状态），source 保持 `capturing` 并继续发布 `stale=true` | 适配器显示「服务在线但无新数据」 |
| 帧尺寸与 profile 不符 | 拒绝该帧，累计 3 次后置 capture 为 `misconfigured` | 提示重新标定 |
| 低纹理/被 UI 全遮 | 跳过匹配，保持上次值 | 位置冻结，`stale=true` |
| 匹配置信度不足 | 同上 | 同上 |
| 候选位置突变且置信度不高 | 丢弃（迟滞拦下） | 无变化 |
| 瓦片缺失且下载失败 | 粗搜降级到已有 zoom 层，记 `map.tile_missing` | 精度暂时下降，不报错 |
| 总线写失败 | 记日志、不重试（单值语义） | 下一个 Position 会覆盖 |

## 6. 状态机

### 6.1 位置源

```mermaid
stateDiagram-v2
  [*] --> waiting_window
  waiting_window --> capturing: 找到窗口
  capturing --> checking: 首帧可用
  checking --> locating: 方向已锁定
  checking --> blocked_rotation: 检测到跟随视角
  blocked_rotation --> checking: 用户改成固定方向
  locating --> degraded: 连续 N 次置信度不足
  degraded --> locating: 一次命中
  capturing --> waiting_window: 窗口消失
  degraded --> waiting_window: 窗口消失
  locating --> waiting_window: 窗口消失
  blocked_rotation --> waiting_window: 窗口消失
  capturing --> misconfigured: ROI/尺寸不符
  misconfigured --> waiting_window: 配置修正
```

状态迁移**只用**一个事件名 `source.state`（字段 `from` / `to`，枚举见上图节点），
不再为每个状态各起一个事件名（避免两套词汇表，见 interfaces.md §8）。

`blocked_rotation` 是**显式状态**，不是 `degraded`：它要给出可操作的提示（设置路径），
而且必须完全不发布（连 `stale` 都不推），否则显示端会以为定位器在工作。
`degraded` 期间**照常发布** `stale=true` 的旧值（FR-10），不是静默。

### 6.2 显示适配器

| 状态 | 触发 | 表现 |
|---|---|---|
| `attached` | 连上总线 | 面板显示「已连接」 |
| `following` | 收到可接受 Position 且用户未手动操作 | 视图居中跟随 |
| `paused_user` | 用户拖动/缩放/关跟随 | 停止居中，保留打点 |
| `stale` | `stale=true` 或 `age > 5 s` | 打点变灰 + 面板提示「信号滞后」 |
| `rejected_frame` | frame 不认识 | 拒收 + 面板提示不兼容（`adapter.unknown_frame`） |
| `degraded_region` | region 不认识 | 接受但不居中，提示「当前地图层不支持」（`adapter.unknown_region`） |

## 7. 并发与背压

- 采集速率（默认 2 fps）> 定位能力时，`FrameSlot` 覆盖旧帧，记 `source.frame_dropped`（含被丢帧的序号）。
- 定位慢于发布节流时，节流不叠加延迟：迟滞判断用**最近一次成功匹配**的时间，不用排队时间。
- HTTP 侧不排队业务逻辑：GET 只读快照；POST 只做校验 + 覆盖；SSE 只写订阅者各自的缓冲，慢订阅者直接断开（记 `bus.slow_subscriber`）。
- 内存上限：任何队列长度都有硬上限，超限丢最旧。

## 8. 时间语义

| 时间 | 来源 | 用途 |
|---|---|---|
| `ts_mono` | `time.monotonic()` | 所有内部节流、超时、耗时统计 |
| `ts_wall` | `time.time()` | Position 的 `ts`（跨进程语义）、日志时间 |
| `age` | 接收端 `monotonic - 记录时的 mono` | 总线返回给客户端的「数据多旧」，抗墙钟跳变 |

- 跨进程只传 `ts_wall`；同机客户端算 `age` 时优先用本地记录的单调时刻。
- 墙钟回拨不影响定位与节流（内部只用单调钟）。

## 9. 扩展点

| 想做什么 | 只需实现 | 不必碰 |
|---|---|---|
| 换一张网页地图 | 一个 `DisplayAdapter` | 采集、定位、总线 |
| 加桌面悬浮层 / OBS 源 | 一个 `DisplayAdapter` | 同上 |
| 换游戏或换区域 | 一个 `Source` + 一个 `MapProvider`（+ region 配置） | 总线、适配器 |
| 加一个地图层（地下/活动图） | region 配置 + 仿射 + 对应瓦片源 | 定位算法、适配器（若已支持该 region） |
| 换平台（Wayland / Windows） | 一个 `RoiProvider` | 定位与显示 |
| 换传输（Unix socket / SSE） | 一个 `Bus` 绑定（M4 再评估） | 其余全部 |
| 离线调试 | `dir` 采集 + `replay` 源（或 `--tile-pack` 离线底图） | 其余全部 |

## 10. 关键决策

| # | 决策 | 理由 / 代价 |
|---|---|---|
| D1 | 只做定位与发布，不做客户端整合 | 显示端是可替换的适配器；避免和地图前端一起演进 |
| D2 | 用网页地图自己的瓦片做底图 | 坐标与点位天然同源；代价是首次下载 |
| D3 | 不做**逐帧**旋转搜索，改为**要求用户把「小地图锁定」设为固定方向 + 每 30 s 一次角度检测（25 个角度，60 ms）** | 逐帧角度维要多 25 倍相关运算；而改一个设置即可避免。检测不通过就停发（FR-21），逐帧角度搜索留 M4 |
| D4 | 先粗后精的两级搜索 | 避免全图高 zoom 匹配，CPU 可控 |
| D5 | 置信度门限 + 迟滞 + 速度约束，宁可不更新也不跳变 | 导航类工具最忌抖动 |
| D6 | 能用 numpy 就不引 OpenCV | 少一个重依赖；实测不够快再换（预算见 localization.md，验证项 q-9） |
| D7 | 端口只定 5 个，不做插件系统/动态加载 | 抽象过度会拖慢 M1–M2；扩展点用目录约定 |
| D8 | frame + region 显式声明并强制校验 | 多显示端/多地图层场景下，静默错位比报错更糟 |
| D15 | 双尺度档（野外 360 m / 城区 120 m）搜索，模板尺寸由 `span·2^z/k₀` 算出 | 游戏会自动切档，单尺度必然失效；双档成本只多一次相关，且带 2 帧迟滞 |
| D16 | 坐标换算**不拟合**：直接由站点 `webapp.json` 的 `center/size/tilesOffset` + `k₀` 推导，探测只做校验 | 线性 CRS 下拟合只会掩盖"站点改版"这类真问题；锚点用于验证而非求解（geo.md §2/§7） |
| D17 | 匹配层用 `z = −5`（全域粗搜）+ `z = −1`（局部精搜）两级，统一用 FFT NCC（`maps/match.py`） | 实测单层 z=−4 要 262 ms；z=−5 双尺度档 92.6 ms、精层带掩膜 26 ms；FFT 让成本与模板大小基本无关 |
| D18 | 重叠 region 用「分数 + 几何连续性」双判据，停发只作最后兜底；region 表全量入库、按需探测 | 单看纹理在相似地形会摇摆；连续性几乎免费且稳。代价是候选各跑一次精层（+25 ms/候选）与惰性画布（LRU 3 张 ≈10 MB） |
| D19 | 数值以实测为准，且优先运行时自检降级（gates.md §2） | 世界会变（改版/换分辨率/换地图层），硬编码的标定必然过期；自检能把「错了」变成「看得见」 |
| D9 | 单进程 + 定数线程，不引入 async 到图像路径 | 图像是 CPU 密集，线程 + 队列足够；避免两种并发模型混用 |
| D10 | 总线服务用标准库实现（`http.server` 级别） | 零额外依赖；吞吐需求极低（≤ 2 req/s 写入） |
| D11 | 图像统一 `RGB uint8`（H×W×3），不透明 | 消除 BGR/RGBA 之争；X11 的 BGRX 在采集层就地转换 |
| D12 | 内部一律单调钟，对外只暴露墙钟 `ts` | 墙钟跳变不影响节流与超时 |
| D13 | 标定产物（profile）与配置分离 | 配置是人写的策略，profile 是机器写的测量值；两者生命周期不同 |
| D14 | `region` 与 `frame` 分离 | 同一平面坐标系下允许多个地图层各自仿射，避免每加一层就改 frame 语义 |

## 11. 失败模式

| 现象 | 判定位置 | 检测信号 | 处理 | 日志事件 |
|---|---|---|---|---|
| 抓不到画面 | capture | 连续 3 次超时（> 1× 帧间隔） | 退避 0.2→2 s，capture 进 `backoff`；窗口消失才迁移状态 | `capture.timeout` |
| 抓到但不是游戏画面 | capture/profile | ROI 尺寸不符或方差异常 | 拒绝并提示重新标定 | `capture.mismatch` |
| 抓到但没有地图纹理 | source | 帧方差 < 阈值或掩膜覆盖 > 80% | 跳过，保持上次值 | `locate.no_texture` |
| 匹配到错误位置 | source | 置信度低 + 位置突变 | 迟滞丢弃；连续可疑记警告 | `locate.suspect_jump` |
| 切到另一地图层 | source | 候选分数与连续性判定（localization §7.3） | 强证据切换 / 连续性保持 / 30 s 后才提示不支持 | `source.region_switch` |
| 瓦片取不到 | maps | HTTP 失败/超时/坏图 | 用已缓存层降级，后台重试 | `map.tile_missing` |
| 瓦片缓存不可写 | maps | 创建/写入失败 | 切只读模式，功能不中断 | `map.cache_readonly` |
| 总线没送达 | bus/adapter | 适配器侧 `age` 增长 | 适配器显示「服务离线/滞后」 | `bus.slow_subscriber` |
| frame/region 不认识 | adapter | 校验失败 | 拒收 + 面板提示 | `adapter.unknown_frame` |
| 小地图未锁方向 | source | 角度检测（localization.md §3.2） | 转 `blocked_rotation`，停发并提示设置路径 | `locate.rotation_detected` |
| 缩放档判不出 | source | 双档分数都 < 0.45 且持续 10 s | 保持上次位置、标 `stale`，提示核对 span 表 | `locate.regime_unknown` |
| 站点改版（CRS/字段） | maps/adapter | 投影探测残差 > 0.5 px | 拒绝发布，提示更新 `epoch` 与 region 表 | `map.projection_mismatch` |
