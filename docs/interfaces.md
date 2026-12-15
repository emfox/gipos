# 接口契约

> 版本 v0.6 · 2026-12-15（按真机实测回填）

五份端口契约 + 一份线上格式，全部可独立替换实现。**伪代码里的类型只是说明，不是要求用 Python。**
凡是「必须 / 应当 / 可」都有明确含义：必须 = 不合规就拒收；应当 = 允许偏离但要记日志；可 = 可选。

## 0. 契约一览

| # | 契约 | 方向 | 参考实现 | 替换动机 |
|---|---|---|---|---|
| 1 | `Position` 线上格式 | 数据 | — | 稳定不可换 |
| 2 | `Bus` | 定位 → 显示 | `http`（另有 `inproc`） | 换传输 |
| 3 | `PositionSource` | 定位内部 | `genshin-x11` | 换算法/换游戏 |
| 4 | `RoiProvider` | 平台 → 定位 | `x11`、`dir` | 换平台 |
| 5 | `MapProvider` | 底图 → 定位 | `yuanshen-tiles` | 换地图 |
| 6 | `DisplayAdapter` | 总线 → 用户 | `kongying-web`、`mihoyo-map`、`cli` | 换显示端 |

## 1. Position（唯一的数据结构）

线上格式，`schema` 固定，新增字段只能**追加**且必须有默认值。消费者必须能处理「字段比它认识的多」。

```jsonc
{
  "schema": "gipos/position/1",
  "frame": "genshin-map",     // 坐标系标识，强校验
  "region": "teyvat",         // 地图层/子区域，缺省 "teyvat"
  "x": -1234.5,               // frame 平面坐标，单位由 frame 定义（genshin-map = 米）
  "y": 678.0,
  "confidence": 0.86,         // 0..1；stale=false 时必填
  "ts": 1794320971.5,         // 产生时刻，unix 秒（墙钟）
  "stale": false,             // true = 未更新，沿用上次观测
  "source": "genshin-x11",    // 生产者标识，便于多源共存
  "origin": "7f3c1a9e",       // 生产者本次启动的实例 id（随机 4 字节 hex）
  "seq": 42                   // 同 source+origin 内自增，用于丢帧判定
}
```

### 1.1 字段表

| 字段 | 类型 | 必填 | 默认 | 约束 | 语义 |
|---|---|---|---|---|---|
| `schema` | string | 是 | — | 必须为 `gipos/position/1` | 格式版本 |
| `frame` | string | 是 | — | `^[a-z0-9][a-z0-9-]{0,31}$` | 坐标系；未知 frame 必须拒收 |
| `region` | string | 否 | `"teyvat"` | `^[a-z0-9][a-z0-9_-]{0,31}$`，且必须在 `regions.json` 注册 | 地图层；适配器不认识时只提示、不居中 |
| `x` | number | 是 | — | 有限值，`\|x\| ≤ 1e6` | frame 的 X，米；东为 +（见 geo.md §1） |
| `y` | number | 是 | — | 有限值，`\|y\| ≤ 1e6` | frame 的 Y，米；北为 + |
| `confidence` | number | 条件 | — | `0 ≤ c ≤ 1` | 峰值 NCC。`stale=false` 时**必填**；`stale=true` 时可省略且不参与接受判定 |
| `ts` | number | 是 | — | `> 0`，unix 秒 | 观测时刻（墙钟），用于跨进程 `age` |
| `stale` | boolean | 否 | `false` | — | 位置未更新，沿用上次 |
| `source` | string | 是 | — | `^[a-z0-9][a-z0-9_-]{0,31}$` | 生产者名，等于 `PositionSource.name` |
| `origin` | string | 是 | — | `^[0-9a-f]{8}$` | 生产者**本次进程启动**的实例 id；重启必须换新值 |
| `seq` | integer | 是 | — | `≥ 1`，同一 `source+origin` 内单调递增 | 丢帧/乱序判定 |
| `heading` | number | 否 | 省略 | `0 ≤ h < 360` | 玩家朝向（度）**0=北/上，顺时针**；小地图方向锁定时由玩家箭头形状推出。可选：无法判定或为 stale 时省略 |

### 1.2 规则

1. **前向兼容**：消费者必须忽略不认识的字段；不得因为多字段而拒收。
2. **frame 强校验**：不认识 `frame` → 拒收并记 `adapter.unknown_frame`。
3. **stale 语义**：`stale=true` 时只允许更新「陈旧」标记，不允许当作新位置去居中（视图可保持、打点变灰）。
   此时 `confidence` 仅供诊断，**不得**参与接受判定；两者并列时 `stale` 优先。
   `stale` 只在**已经有过一次成功观测**之后才允许出现（冷启动无旧值时用空响应表达）。
4. **seq / origin**：同一 `source+origin` 内 `seq` 严格递增；收到 `seq ≤ 已见` 的丢弃（乱序/重放）。
   `origin` 变化即视为新实例，**重置**该 source 的 seq 基线（否则重启后会被永久拒收）。
5. **数值精度**：发布时保留 2 位小数（0.01 m）足够；**不做**取整到 1 m（会掩盖抖动，也让误差预算失效）。
6. **禁止**：`NaN`/`Infinity`（JSON 不允许，服务端必须拒绝）；字符串 `"NaN"` 同样拒绝。
7. 同一 `source` 的 `ts` 必须单调不减；时钟回拨时保持上次 `ts`（宁可不更新也不回退）。
8. 大小：单条 Position 序列化后必须 < 1 KiB。

## 2. Bus

### 2.1 抽象协议

```python
@dataclass(frozen=True)
class Snapshot:
    position: Position | None
    age: float | None            # 秒；无数据时 None
    age_source: str              # "mono" | "wall" | "skew" | "none"

class Bus(Protocol):
    def publish(self, p: Position) -> PublishResult: ...   # 覆盖最新值；不抛，返回 accepted|rejected(reason)
    def latest(self) -> Snapshot: ...
    def subscribe(self, cb: Callable[[Position], None]) -> "Subscription": ...

class Subscription(Protocol):
    def close(self) -> None: ...   # 幂等，≤100 ms 返回；关闭后不再回调
```

- 单值语义：`publish` 只保留最新，不排队、不去重、不合并
- `subscribe` 的回调在总线线程被调用，每订阅者一个**容量 1 的邮箱**：允许丢中间帧，
  但**必须最终收敛到最新值**；`stale=true` 的那一条不得被丢（否则消费者永远等不到"停止"信号）
- 回调在 500 ms 内返回；超时只记 `bus.slow_subscriber` 并跳过该订阅者的本次投递，**不断开、不阻塞发布方**
- 进程内（inproc）与 HTTP 两种绑定返回同一个 `Snapshot` 结构（R4）
- **单源仲裁**：同一时刻只允许一个 `active_source`（配置项 `bus.source_lock`，默认 `genshin-x11`）；
  其它 source 的 `publish` 返回 `rejected("source_locked")`，HTTP 侧对应 `409` + `bus.source_rejected`

### 2.2 HTTP 绑定（参考绑定）

| 方法 | 路径 | 成功 | 说明 |
|---|---|---|---|
| GET | `/position` | 200 | `Snapshot`：Position + `age`/`age_source`；无数据时见 §2.2.1 |
| POST | `/position` | 202 | 发布；body 为 Position（`age` 若出现则忽略） |
| GET | `/stream` | 200 | SSE（已实现），见 §2.4 |
| GET | `/geo?frame=&region=` | 200 | 坐标参照（适配器用）：`k0_m_per_px`、`center`、`bbox_frame`、`zoom` 计划、`epoch` |
| GET | `/regions` | 200 | 全部 region：`id`、`bbox_frame`、`overlaps`、`enabled`、`span_candidates` |
| GET | `/health` | 200 | 见 §2.2.2 |
| GET | `/pos` | 200 | 兼容别名（保留至 M3，M4 删除），等价 `/position` |
| OPTIONS | 任意 | 204 | CORS 预检 |

状态码：

| 码 | 何时 |
|---|---|
| 200 | GET 成功（含「无数据」，用 `empty` 表达） |
| 202 | POST 已接受 |
| 400 | JSON 解析失败 / 缺必填 / 类型错 / 越界 / NaN |
| 404 | 未知路径 / 未知 region 的 `/geo` |
| 405 | 方法不允许 |
| 409 | POST 的 `source` 不是当前 `active_source`（`bus.source_rejected`） |
| 413 | body > 4 KiB |
| 415 | `Content-Type` 不是 `application/json`（允许带 `; charset=utf-8`） |
| 501 | 已知但未实现的端点（**不得返回假数据**；当前没有 501 端点） |
| 503 | 总线正在关闭 |

约定：

- CORS：`Access-Control-Allow-Origin: *`，`Allow-Methods: GET, POST, OPTIONS`，`Allow-Headers: Content-Type`
- 响应统一 `Content-Type: application/json; charset=utf-8`，`Cache-Control: no-store`
- 节流由生产者负责，总线**不做**去重与合并
- 总线保留最近一次值，进程重启即丢失（无持久化）
- 默认只监听 `127.0.0.1`；绑定非回环地址时启动打一条警告日志 `bus.public_bind`

#### 2.2.1 无数据时的响应

```json
{"schema": "gipos/position/1", "empty": true,
 "frame": null, "region": null, "x": null, "y": null,
 "confidence": null, "ts": null, "stale": null, "source": null,
 "origin": null, "seq": null, "age": null, "age_source": "none"}
```

**空响应不是 Position**：它缺必填字段，客户端必须先判 `empty` 再读字段。

#### 2.2.2 `/health`

```json
{"ok": true, "uptime": 12.3, "schema": "gipos/position/1",
 "source_state": "locating", "active_source": "genshin-x11",
 "last_publish_age": 0.4, "last_publish_seq": 42,
 "known_frames": 1, "subscribers": 2,
 "map": {"ready": true, "cached": 183, "total": 195, "zoom": -4, "epoch": "2026-11"},
 "region": {"current": "teyvat", "candidates": ["teyvat", "chasm_underground"], "switches": 3},
 "gates": {"G1": "pending", "G3": "closed", "G7": "closed"},
 "clock_skew_s": 0.0}
```

- `known_frames` = 注册过的 frame 数（不是帧计数）
- `map.ready` = 粗层画布是否齐；`cached/total` 是当前 region 粗层瓦片计数
- `clock_skew_s` = 最近一次外部 POST 的 `ts` 与本机墙钟之差（> 5 s 时 age 置 `skew`）
- `gates` 是实测门状态（`pending`/`closed`/`waived`），见 gates.md；只用于诊断，不影响协议

#### 2.2.3 `/geo`

```json
{"frame": "genshin-map", "region": "teyvat",
 "k0_m_per_px": 0.7489,
 "center": [3568, 6969],
 "bbox_frame": [[-15709.0, -7051.0], [7035.0, 12888.0]],
 "zoom": {"native": [-3, 0], "coarse": -4, "mid": -2, "fine": -1, "min_for_10m": -2},
 "epoch": "2026-11",
 "overlaps": ["chasm_underground"],
 "span_candidates": [360, 120],
 "cave_mask": false}
```

- 未知 `frame`/`region` → `404`
- 这是适配器唯一的坐标参照来源（`k₀`、`center`、bbox、zoom 计划）；适配器不得依赖本地文件
- `overlaps` 让适配器知道"这个位置可能属于另一层"，可据此提示用户

### 2.3 `age` 的定义

`age` 只出现在 **GET 响应**里，不是 Position 的字段。

- 同进程（`inproc`）：`age = monotonic_now - 记录时的 monotonic`，`age_source = "mono"`
- 跨进程：`age = max(0, time.time() - ts)`，`age_source = "wall"`（可能受墙钟跳变影响，客户端应把 > 60 s 视为异常）

### 2.4 SSE 细节

```
retry: 3000
: connected

event: position
id: 42
data: {"schema":"gipos/position/1",...}

: ping            (每 15 s，无数据时保持连接)
```

- `id` = 总线级单调 `event_seq`（与 Position.seq 无关，多源下仍唯一）；**不提供**断线重放（重连即拿最新）
- 每订阅者一个 `queue(maxsize=8)`：满了丢最旧的一条并计入 `dropped`，**绝不阻塞发布方**
- 每条事件 < 1 KiB；`Last-Event-ID` 被忽略，不报错
- 实现：`bus/http.py::_stream`（`Transfer-Encoding: chunked`，`retry: 3000`，每 `sse_ping_s` 一条 `: ping`）
- 订阅在写 `retry:` 之前注册，客户端读到 `retry:` 即表示"之后的发布不会丢"

### 2.5 inproc 绑定

同一 `Bus` 协议的进程内实现：`publish` 直接写 `Latest`，`subscribe` 用一个容量 1 的邮箱投递。

语义必须与 HTTP 一致（「单值 + 可丢帧 + 慢订阅者不影响发布 + Snapshot 结构相同」），
R4 的回归用例两种绑定都要跑。`inproc` **只用于测试与 L2 集成**，不作为面向用户的绑定（L4）。

## 3. PositionSource

```python
class PositionSource(Protocol):
    name: str                 # 如 "genshin-x11"，会写进 Position.source
    frame: str                # 它产出的坐标系
    region: str               # 默认 region
    def start(self, publish: Callable[[Position], None]) -> None: ...
    def stop(self) -> None: ...          # 幂等，必须 2 s 内返回
    def health(self) -> dict: ...        # {"state": "...", "fps": 1.9, "conf_p50": 0.88, ...}
```

约束：

- 只调用 `publish`，**不知道**总线和适配器存在（R1）
- 自己决定置信度与 `stale`，总线不再判断
- 允许完全不产出（游戏没开），不算错误
- `start` 不得阻塞调用者（内部起线程）；`stop` 后不得再 `publish`
- 异常不得逃逸出线程：捕获后转 `health().state` + 日志

## 4. RoiProvider

```python
@dataclass(frozen=True)
class Frame:
    ts_mono: float        # time.monotonic()
    ts_wall: float        # time.time()
    image: np.ndarray     # HxWx3 uint8 RGB
    meta: dict            # 见 capture.md §2

class RoiProvider(Protocol):
    def open(self, profile: Profile) -> None: ...
    def frames(self) -> Iterator[Frame]: ...   # 阻塞产出，0.5–10 fps
    def describe(self) -> dict: ...            # 窗口尺寸、ROI、DPI、前端名
    def close(self) -> None: ...
```

约束：

- **只给像素**，不解释内容；ROI 由 profile 提供，不由 provider 猜测（R5）
- 瞬时错误（窗口消失、抓帧超时）**不中断**生成器：内部退避后继续，记日志
- 不可恢复错误（协议错误、权限被收回）抛 `CaptureFatal`，生成器随即结束
- **生命周期**：`CaptureFatal` 后由 source 执行 `close()` → **新建实例** → `open()`，
  全流程 ≤ 2 s；不允许复用已抛异常的实例（否则"权限丢失一次就永不再采集"）
- `close()` 必须能在 100 ms 内返回，并能中断阻塞在 XShm / PipeWire 读上的 `frames()`
  （实现方式自选：pipe 唤醒 + 关闭 fd，但必须可测）
- 每帧 `meta.index` 严格递增；`close()` 后生成器必须结束
- 实现：`x11`、`wayland`、`dir`、`synthetic`

## 5. MapProvider

```python
class MapProvider(Protocol):
    frame: str                 # 它服务的坐标系
    tile_size: int             # 256
    level_offset: int          # 站点 zoom → 瓦片层级：level = z + level_offset（yuanshen = 13）
    def zoom_range(self) -> tuple[int, int]: ...            # 原生可用 zoom，yuanshen = (-3, 0)
    def regions(self) -> list[RegionInfo]: ...              # 见 §5.1
    def tile_nowait(self, region: str, z: int, x: int, y: int) -> np.ndarray | None: ...
        # 已缓存 → HxWx3 uint8；未缓存 → None，并在后台排入下载
    def prefetch(self, region: str, z: int, tiles: Iterable[tuple[int,int]]) -> None: ...
    def tile_blocking(self, region: str, z: int, x: int, y: int, timeout=5.0) -> np.ndarray:
        ...   # 离线建缓存/标定用
    def meters_per_px(self, z: int) -> float: ...
    def px_to_frame(self, region: str, z: int, X: float, Y: float) -> tuple[float, float]: ...
    def frame_to_px(self, region: str, z: int, x: float, y: float) -> tuple[float, float]: ...
    def epoch(self) -> str: ...        # 底图版本，如 "2026-11"；变化即缓存 key 变化
```

约束：

- `tile_nowait` **绝不阻塞**（L3）；网络与磁盘都在 fetcher 线程池里
- 冷启动必须能靠 `prefetch` 预热（localization.md §5.0）；不得要求定位线程同步等网络
- 瓦片必须是 `tile_size × tile_size` RGB；边缘瓦片允许小于 `tile_size`，调用方按 `bbox` 处理
- `px_to_frame` / `frame_to_px` 必须互逆：`frame_to_px(px_to_frame(p))` 误差 ≤ 0.5 m（FR-7）
- `X, Y` 是**站点 zoom `z` 下的画布像素**（定义见 geo.md §3.1），不是瓦片内像素
- `region` 必须存在于 `regions()`；未知 region 抛 `UnknownRegion`，不静默退回默认
- 缓存不可写时切只读，功能不中断（`map.cache_readonly`）
- `epoch` 变化必须让缓存目录换名，不静默复用旧瓦片

### 5.1 RegionInfo

```python
@dataclass(frozen=True)
class RegionInfo:
    id: str                      # 稳定的 region id（协议的一部分，改名等于改协议）
    site_key: str                # 站点原始键，如 "A:LY:CENGYAN_UG"
    code: str                    # 瓦片目录名
    extend: str | None           # 继承自哪个基座画布
    bbox_frame: tuple[tuple[float, float], tuple[float, float]]
    overlaps: tuple[str, ...]    # 空间重叠的其它 region（双向声明）
    cave_mask: bool              # 该层是否默认开径向遮罩
    span_candidates: tuple[int, ...]   # 该层可能的视野直径（米），首项为默认
    enabled: bool                # 瓦片探测结果
    zoom_range: tuple[int, int]  # 实际可用 zoom
```

- `regions()` 返回**全部**条目（含 `enabled: false`）；调用方不得因为"不认识"就崩
- `id` 必须匹配 `^[a-z0-9][a-z0-9_-]{0,31}$`（站点键里的冒号不能进 id）

实现：`yuanshen-tiles`（在线）与 `offline-pack`（只读本地目录，布局与在线缓存一致）。

第一个实现 `yuanshen-tiles`：

- 配置来自站点 `webapp.json`（`tiles`/`plugins`，含 `extend` 继承），解析成 `regions.json`（FR-23、geo.md §1/§5）
- 换算按 geo.md §3.2，**不做拟合**；`center` 是 per-region 的，必须带 region 参数
- 瓦片 URL：`https://assets.yuanshen.site/tiles_{code}/{z+13}/{x}_{y}.{ext}`
- **格式嗅探**：按 magic bytes 判 PNG/WebP/JPEG，不信扩展名与 `extension` 字段（实测 level 10 是 WebP）
- 只请求 `z ∈ [-3, 0]`（level 10–13）；其它 zoom 由本地降采样/放大合成，不发请求
- 缓存：`~/.cache/gipos/tiles/<epoch>/z{z}/{x}_{y}`（无扩展名），可整目录删除
- 离线包 `offline-pack`：`<root>/<region_id>/z{z}/{x}_{y}`，把缓存目录拷走即是一份离线包
  （`gipos run --source genshin-x11 --tile-pack DIR`）；缺瓦片报 `MapError`，不联网、不写盘
- 坏图（尺寸不符/解码失败/全黑）→ 删除并重下一次；连续 3 次失败标记该瓦片不可用 5 min

## 6. DisplayAdapter

```python
class DisplayAdapter(Protocol):
    frames: set[str]                    # 能处理的坐标系，如 {"genshin-map"}
    regions: set[str]                   # 能处理的地图层；空集合 = 任何 region 都接受
    def attach(self, bus: Bus) -> None: ...
    def on_position(self, p: Position) -> None: ...   # 必须幂等、可丢帧、不阻塞
    def detach(self) -> None: ...
    def state(self) -> str: ...         # 见 architecture.md §6.2
```

约束：

- **换算在适配器内**：`kongying-web` 把 `(x,y)` 线性换成 `latlng` 再 `map.project()`（geo.md §7）；
  `overlay` 用窗口坐标 + 缩放；位置源对这些一无所知（R2）
- 收不到数据、frame 不匹配、被用户暂停 → 由适配器自己表现（面板提示 / 停止居中），不上报给总线
- **未知 frame → 必须拒收**（`adapter.unknown_frame`）；**未知 region → 接受但不居中**（`adapter.unknown_region`，info）
- 不得修改 Position，不得回写总线
- `on_position` 必须在 500 ms 内返回、不得阻塞总线；允许丢中间帧，但必须收敛到最新值，且 `stale=true` 不得丢
  （`kongying-web` 自己再加一条"主线程 16 ms 内完成 `setView`"的性能条款，属于适配器内部实现细节）

`kongying-web` 的参考做法（供新适配器抄）：

1. `document-start` 抢 `window.L`，patch `Map.prototype` 捕获实例
2. `lat = x / k₀`，`lng = -y / k₀`（`k₀ = 0.7489 m/px`，从 geo/regions 表读，不硬编码）
3. **投影校验**：取 3 个 latlng，比对 `map.project()` 与 `(lat+center)·2^z`；残差 > 0.5 px 即自禁用
4. `setView(latlng, 保持当前 zoom)` + 一个 circleMarker 打点
5. 用户拖动/缩放即暂停跟随；`stale=true` 时打点变灰、停止居中

实现位置：`adapters/kongying-web/gipos.user.js`（纯数学可单测：`node --test 'adapters/kongying-web/*.test.js'`），
第二个适配器 `adapters/mihoyo-map/gipos.user.js`（米哈游官方互动地图；`calibration` 按 region 标定，`layered_*` 沿用 teyvat 标定），
本地联调用 `gipos serve` 打开 `http://127.0.0.1:8766/testpage.html`（配 `fake-leaflet.js` 模拟线性 CRS）。

注入方式与边界：

- 以**用户脚本**（Tampermonkey/Violentmonkey，`@run-at document-start`）或浏览器扩展注入；
  **不 fork 站点、不修改站点源码、不改它的构建产物**
- 站点改版（Leaflet 版本、DOM 结构、CRS 变化）导致 patch 失效时，适配器必须**自禁用 + 面板提示**，
  不得静默失效（静默失效会让人以为定位坏了）
- 连接地址默认 `http://127.0.0.1:8765`（CORS 已由总线开放）；站点不在 `https` 与 `http` 混合内容限制范围内时，
  需要用户脚本显式放行（`@connect`/GM 权限），这一点写进适配器 README

**第三方适配器最小实现**（只依赖本文档，不看源码）：

1. 每 500 ms `GET /position`；`empty=true` 就跳过
2. `frame` 不认识 → 记日志后跳过；`stale=true` → 不居中
3. 用自己地图的换算把 `(x, y)` 变成自己的坐标，居中
4. 够了。SSE 与 CORS 都是可选的优化

## 7. 配置参考

`~/.config/gipos/config.toml`，缺省值即下表「默认」列；**未知键必须报错**（FR-18），越界值必须报错并给出区间。

### 7.1 通用

| 键 | 类型 | 默认 | 约束 | 说明 |
|---|---|---|---|---|
| `profile.dir` | path | `~/.config/gipos/profiles` | 必须存在 | profile 目录 |
| `profile.active` | string | `"auto"` | `auto` 或 profile id | `auto` = 按 `applies_to` 自动挑 |
| `log.level` | string | `"info"` | `debug`\|`info`\|`warn`\|`error` | 日志级别 |
| `log.dir` | path | `~/.local/state/gipos/log` | 可写 | 滚动日志目录 |
| `log.format` | string | `"text"` | `text`\|`json` | `json` 供机器处理 |
| `log.rotate_mb` / `log.keep` | int | `20` / `5` | `1..1000` / `1..50` | 滚动策略 |

### 7.2 采集与定位

```toml
[source.genshin-x11]
frame = "genshin-map"
region_lock = ""                          # 空 = 自动判别；非空 = 强制该 region（调试用）
# 注意：fps 只在 [capture.*]，门限只在 [locate]；同名键出现在两段即 E_CONFIG

[capture.x11]
provider = "x11"
window_hint_regex = "(?i)yuan.?shen"     # WM_CLASS
window_title_regex = "原神"
window_id = ""                            # 非空时优先，调试用
roi = [59, 15, 218, 218]                  # x, y, w, h（客户区物理像素，按 profile 覆盖；1080p 初值）
fps = 2.0

[capture.wayland]
provider = "wayland"
restore_token = ""                        # portal 复用授权，空则每次询问
capture_full_output = true

[capture.dir]
provider = "dir"
path = ""
fps = 2.0
loop = false

[map.yuanshen-tiles]
frame = "genshin-map"
cache_dir = "~/.cache/gipos/tiles"
cache_limit_mb = 1024
cache_readonly = false
region_table = ""                         # 空 = 内置 regions.json；仅允许“新增”补丁，不改已有 region
geo_dir = "~/.cache/gipos/geo"
# epoch 不在这里配：唯一来源是 MapProvider.epoch()（由抓到的站点配置 sha256 前 8 位决定）
config_url = "https://assets.yuanshen.site/webapp.json"
tile_url_template = "https://assets.yuanshen.site/tiles_{code}/{level}/{x}_{y}.{ext}"
level_offset = 13                         # level = z + 13
zoom_range = [-3, 0]                      # 原生可用 zoom（level 10..13）
sniff_tile_format = true                  # 按 magic bytes 判格式，不信扩展名

[bus.http]
bind = "127.0.0.1:8765"
max_body_bytes = 4096
sse_ping_s = 15
max_subscribers = 16
source_lock = "genshin-x11"        # 唯一允许写总线的 source；空字符串 = 不仲裁（不推荐）

[locate]
# 见 localization.md §10，键名一致
```

优先级：命令行 > 环境变量（`GIPOS_*`）> 配置文件 > 内置默认。生效值必须能在 `gipos status` 里打印出来。

- 同一个语义只允许有一个键（如 `fps` 只在 `[capture.*]`、门限只在 `[locate]`）；两处出现即 `E_CONFIG`
- **v1 不支持热更新**：改配置需重启；`gipos status` 打印配置文件 mtime，与启动时不同则 warn `config.stale`（热更新列 M4）

### 7.3 命令行

| 命令 | 作用 | 退出码 |
|---|---|---|
| `gipos run` | 起总线 + 采集 + 定位（默认命令，省略 `run` 等价） | 0 / 见 §8 |
| `gipos calibrate` | 交互式标定，产出 profile 与 `geo.json` | 0 / `E_PROFILE` / `E_CAPTURE` |
| `gipos probe [--frames N]` | 抓 N 帧并打印诊断摘要（capture.md §8 的格式） | 0 / `E_CAPTURE` / `E_MAP` |
| `gipos status` | 打印生效配置、profile、geo、采集与定位健康 | 0 |
| `gipos quickstart [kymap\|mihoyo\|cli]` | 一键：profile 检查（缺失则 calibrate）→ 守护进程（总线）→ 消费者（默认 kymap）；`--stop`/`--status`/`--port`/`--serve-port`/`--no-calibrate`。根目录 `quickstart.py` 等价入口（自动用 `var/config.toml`） | 0 / `E_PROFILE` / `E_CAPTURE` |
| `gipos serve [--port N]` | 起本地静态页托管 `adapters/kongying-web`（本地验证用，默认 8766） | 0 |
| `gipos cli [--url URL] [--interval S] [--once]` | 终端（CLI）显示适配器，轮询总线 | 0 |

全局参数：`--config PATH`、`--profile ID`、`--log-level`、`--json`（机器可读输出）。

约定：

- 默认输出给人看（表格/短句），`--json` 时**只输出一个 JSON 对象**到 stdout，日志走 stderr
- profile 选择：`profile.active = auto` 时按 `applies_to` 匹配当前窗口，**恰好一个**匹配才采用；
  多个匹配取最具体（`client_size` 相同者优先，其次 `ui_scale`），零匹配则报 `E_PROFILE` 并列出候选
- 任何命令都不要求 root；`run` 在前台跑，`Ctrl-C` 走优雅关闭（2 s 内退出）
- 没有 `selftest` 子命令：端到端自检就是 `make test`（unittest；testing.md §4.1），避免两套实现


## 8. 错误码与日志事件

日志一行一条，`text` 格式：`2026-12-12T12:00:00.123+08:00 INFO  source  event=locate.hit conf=0.88 x=... dt_ms=203`
`json` 格式：`{"ts":...,"level":"info","mod":"source","event":"locate.hit","conf":0.88,...}`

| 事件 | 级别 | 关键字段 | 含义 |
|---|---|---|---|
| `capture.timeout` | warn | `elapsed_ms`, `streak` | 抓帧超时 |
| `capture.no_window` | warn | `candidates` | 找不到窗口 |
| `capture.mismatch` | error | `expect`, `actual` | 帧尺寸与 profile 不符 |
| `capture.roi_oob` | error | `roi`, `client_size` | ROI 越界（累计 3 次转 `misconfigured`） |
| `capture.blank` | warn | `roi` | 抓到纯色/黑帧（合成器、最小化、独占全屏） |
| `capture.suspended` | info | `reason` | 窗口最小化/不可见，暂停 |
| `capture.recover` | info | `after_s` | 采集恢复 |
| `capture.portal_denied` | error | — | Wayland 授权被拒 |
| `capture.bad_frame` | warn | `path` | 回放坏图 |
| `map.tile_missing` | debug | `z,x,y` | 瓦片未缓存/下载失败 |
| `map.tile_blank` | debug | `z`, `count` | 纯色/占位瓦片，按无效处理（std < 1.0） |
| `map.cache_readonly` | warn | `dir` | 缓存不可写（自动切只读） |
| `map.cache_evicted` | info | `count`, `limit_mb` | 缓存超限，按 mtime 删旧瓦片 |
| `map.warming` | info | `missing`, `total` | 粗层画布缺瓦片，正在预热 |
| `map.ready` | info | `cached` | 粗层画布已齐，可开始定位 |
| `map.unavailable` | error | `epoch` | 启动 10 s 后仍无瓦片 |
| `map.projection_mismatch` | error | `residual_px` | 站点投影与预期不符 |
| `map.epoch_changed` | warn | `from`, `to` | 底图版本变化 |
| `locate.hit` | debug | `conf`, `margin`, `dt_ms` | 命中并接受 |
| `locate.hold` | debug | `reason`, `conf` | 保持上次值 |
| `locate.no_texture` | debug | `std`, `coverage` | 低纹理跳过 |
| `locate.suspect_jump` | warn | `from`, `to`, `conf` | 可疑跳变被拦 |
| `locate.jump_accepted` | info | `from`, `to`, `conf` | 跳变被确认接受（传送/切层） |
| `locate.retry_lower_zoom` | info | `from_z`, `to_z` | 降层重试（不改变发布的 confidence） |
| `locate.relocate` | info | `reason`, `ms` | 转全局重定位 |
| `locate.budget_exceeded` | warn | `stage`, `ms` | 超预算，已降级 |
| `locate.rotation_detected` | error | `best_deg`, `score0`, `score_best` | 小地图未锁定方向，已停发 |
| `locate.rotation_assumed` | warn | `since_s` | 用户显式设了 `assume_fixed`，按已锁定处理 |
| `locate.regime_switch` | info | `from`, `to`, `score` | 缩放档切换（open/city） |
| `locate.regime_unknown` | warn | `scores` | 双档都判不出 |
| `locate.region_ambiguous` | warn | `scores` | 重叠 region 分差不足，停发 |
| `locate.assumption_broken` | error | `conf_p95` | 前提假设疑似不成立 |
| `source.state` | info | `from`, `to` | 状态机迁移（唯一的状态事件名） |
| `source.region_switch` | info | `from`, `to`, `ncc`, `reason`（`strong`\|`continuity`） | 地图层切换 |
| `map.region_probe` | info | `region`, `enabled`, `zoom_range` | 瓦片探测结果（calibrate / epoch 变化时） |
| `source.frame_dropped` | warn | `count` | 因定位慢丢帧 |
| `bus.publish` | debug | `seq`, `delta_m`, `stale` | 实际发布 |
| `bus.public_bind` | warn | `addr` | 监听非回环地址 |
| `bus.slow_subscriber` | warn | `id`, `dropped` | 慢订阅者被跳过投递 |
| `bus.source_rejected` | warn | `source`, `active` | 非 active source 的发布被拒（409） |
| `config.stale` | warn | `mtime` | 配置文件在启动后被改过（需重启） |
| `adapter.unknown_frame` | error | `frame` | 适配器拒收（不认识坐标系） |
| `adapter.unknown_region` | info | `region` | 适配器接受但不居中（不认识地图层） |
| `adapter.degenerate_projection` | error | `residual_px` | 适配器投影探测失败（站点改版） |

> 本表是**唯一**的事件词汇表；其它文档只写「记 `interfaces.md §8` 的某事件」，不得自造名字。

错误码（用于命令行退出码与 HTTP）：

| 码 | 含义 |
|---|---|
| `E_CONFIG` | 配置非法（未知键、越界） |
| `E_PROFILE` | profile 缺失/不适用/自检未过 |
| `E_CAPTURE` | 采集不可用（无窗口、无权限、无显示器） |
| `E_MAP` | 底图不可用（仅 `probe`/`calibrate` 的退出码；运行期改为状态 `map_unavailable`，不退出） |
| `E_BUS` | 端口占用、绑定失败 |
| `E_INTERNAL` | 兜底 |

命令行约定：成功 0，上述错误码对应 2–7，参数错误 2 之前单独用 `E_USAGE = 1`。

## 9. 版本策略

- `schema` 形如 `gipos/position/1`，**破坏性变更才升主版本**；追加可选字段不升版本
- 端口契约以本文档为准；实现可先支持子集，但**不得改变语义**
- 未实现的端点返回 `501`，不返回假数据
- 适配器应当忽略未知字段、未知事件名；总线不得因未知字段拒收
- 弃用流程：先在本文档标「已弃用（从 vX 起）」，保留 ≥ 2 个小版本，再删除
