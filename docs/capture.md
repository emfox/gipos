# 采集与标定

> 版本 v0.6 · 2026-12-15（按真机实测回填） · 对应 FR-3 / FR-4 / FR-15 / FR-18 / FR-21

## 1. 职责与边界

采集端口只回答两个问题：**「现在有哪些像素」**和**「这些像素对应屏幕哪里」**。
它不知道这是小地图，不知道坐标，不知道谁在消费。

| 做 | 不做 |
|---|---|
| 找窗口、抓 ROI、打时间戳 | 判断画面是不是游戏、是不是小地图 |
| 按 profile 裁剪与格式转换 | 检测小地图缩放、自动改 ROI |
| 检查「小地图锁定 = 固定方向」并上报状态 | 修改游戏设置（只提示，不代劳） |
| 窗口尺寸变化时上报 | 调整窗口（置顶、移动、缩放） |
| 采集失败时退避与重试 | 弹窗、发通知（只写日志 + 暴露状态） |

## 2. Frame

```python
@dataclass(frozen=True)
class Frame:
    ts_mono: float      # time.monotonic()，内部用
    ts_wall: float      # time.time()，对外用
    image: np.ndarray   # HxWx3, uint8, RGB，行优先
    meta: dict          # 见下表，禁止放整帧级别的大对象
```

`meta` 固定键（多余键可忽略，缺失键表示未知）：

| 键 | 类型 | 含义 |
|---|---|---|
| `provider` | str | `x11` / `wayland` / `dir` / `synthetic` |
| `client_size` | [w, h] | 被抓窗口客户区物理像素尺寸 |
| `roi` | [x, y, w, h] | ROI 在客户区内的位置（左上原点，物理像素） |
| `window` | str | 窗口标识（标题或类名，脱敏后） |
| `index` | int | 该 provider 内的递增帧号（用于丢帧判定） |
| `scale_hint` | float? | 平台上报的像素缩放系数（DPI），未知为 `null` |
| `source_path` | str? | `dir` 模式下的源文件名 |

不变量：`image.shape == (roi.h, roi.w, 3)`；ROI 越界即视为采集错误，不裁剪、不补边。

## 3. 窗口发现（X11）

按优先级尝试，全部可配置：

1. `window_hint_regex` 匹配 `WM_CLASS`（类名，忽略大小写）
2. `window_title_regex` 匹配 `_NET_WM_NAME`
3. `window_id` 直接指定（调试用，最可靠）

匹配到多个时，取**面积最大且 `_NET_WM_STATE` 不含 `HIDDEN`/`MINIMIZED`** 的那个；仍不唯一则列候选并报错，不猜。

必须处理的窗口属性：

| 属性 | 用途 |
|---|---|
| `_NET_CLIENT_LIST` | 枚举顶层窗口 |
| `WM_CLASS` / `_NET_WM_NAME` | 匹配（候选正则见 q-7）；**实测**：Proton 下 `WM_CLASS=steam_app_<appid>`、标题为空 |
| `_NET_WM_STATE` | 最小化、全屏、置顶 |
| `_NET_WM_PID` | 仅用于日志（不打开进程） |
| `WM_NORMAL_HINTS` | 判断是否可缩放 |
| Composite 重定向状态 | 判断「被遮挡时能否抓到内容」 |

窗口变化检测（每 500 ms 查一次，事件驱动作为优化）：

- 客户区尺寸变化 → 重算 ROI 有效性；与 profile 不匹配则 `misconfigured`
- 窗口消失/销毁 → `waiting_window`
- 窗口移动/跨屏 → 更新 `describe()`；ROI 按窗口所在输出头的 `scale_hint` 校验，拿不到则标 `unknown`，失配即 `misconfigured`（q-15）
- 最小化 → 暂停，记 `capture.suspended`

> 遮挡：有合成管理器时窗口像素被重定向到离屏 pixmap，被遮挡也能抓到正确内容；
> 无合成器（纯 X11 + 无 compositor）时只能抓到可见部分，必须在文档与日志里说清「请让游戏窗口在最前」。

## 4. 平台实现

### 4.1 `capture/x11`

- `XShmGetImage` 抓 ROI 矩形（回落到 `XGetImage`）
  - 实现现状（M1）：用 `XGetImage`；1080p 的 218×218 ROI 实测远低于 5 ms 预算，XShm 推迟到 M2 再评估
- 像素格式 `BGRX`/`BGRA` → 就地转 `RGB`（硬编码两种常见格式 + 启动时自检）
- 帧间隔由 `fps` 控制，用单调钟 sleep 到下一个节拍；不累积漂移
- 单帧预算：1080p ROI（218×218）p95 < 5 ms；1440p（291×291）实测 p95 ≈ 18 ms；
  4K（≈436×436）会超 20 ms → **XShm 在 4K 上是必需的**（M2 做，见 gates.md G9 邻近项）
- 错误：BadMatch/BadDrawable（窗口刚销毁）→ 重新找窗口，不视为致命

### 4.2 `capture/wayland`

- 经 `xdg-desktop-portal` 的 ScreenCast 建立 PipeWire 流，由 `pywayland`/`gst` 之类的既定路径取帧（具体库在实现阶段定）
- 限制（必须在文档中写明）：
  - 需要用户每次/每会话授权
  - 多数实现只能共享**整个输出**或用户选定的窗口，不能按任意矩形抓
  - 因此 `roi` 变成「在整屏截图里裁」；`client_size` 记录输出尺寸
- 无法授权时：明确失败并提示 `capture.portal_denied`，不静默降级到黑屏（支持深度见 q-8）

### 4.3 `capture/dir`

用于离线测试与回归：

```
fixtures/<case>/
  manifest.json        # {"fps": 2.0, "roi": [x,y,w,h], "expect": [...]}
  0001.png 0002.png …  # RGB，尺寸必须与 roi 一致
```

- 按文件名排序、按 `fps` 节拍产出；可选 `--loop`
- `meta.source_path` 指向文件名，便于把「哪一帧导致误判」写进日志
- 遇到坏图：跳过并记 `capture.bad_frame`，不中断整个回放

### 4.4 `capture/synthetic`

按给定 frame 坐标从瓦片渲染一块「假小地图」（加噪声、模糊、可选叠一个箭头/任务环），
用于单测与 CI：**已知真值**是它的唯一卖点。参数见 `docs/testing.md`。

## 5. 标定流程（`gipos calibrate`）

目标：把「屏幕上的小地图」变成一份可复现的 profile。步骤固定为五步，每步都能中断再续：

1. **选窗口**：列出候选窗口（类名/标题/尺寸），用户选一个或按规则自动选
2. **抓参考帧**：抓整窗一帧（RGB），落盘到 `profile/<id>/calib_full.png`（仅本地，不入库）
3. **定 ROI**：交互式框选或接受候选（见 §5.2）；校验正方形性、最小边长 ≥ 128 px、完全在客户区内
4. **生成掩膜**：默认几何规则（§6）+ 可选手绘修正，落盘 `mask.png`（灰度，255 = 参与匹配）
5. **自检**：跑一次完整定位，记录 `self_check`（含方向锁定结论）

> **v0.2 的"定比例"一步已删除**：比例不再由标定拟合。
> 小地图像素与底图像素的换算由「视野直径 span（360/120 m）」与「ROI 直径」直接决定，
> 而 span 与 `k₀` 都在 `geo.md` 里定义。标定只负责 ROI 与掩膜、负责验证（自检），不负责求解几何。

### 5.1 profile 文件

`~/.config/gipos/profiles/<id>.json`：

```jsonc
{
  "profile_version": 1,
  "id": "1920x1080-borderless",
  "created_at": "2026-12-12T12:00:00+08:00",
  "applies_to": {
    "client_size": [1920, 1080],
    "window_mode": "borderless",
    "region_default": "teyvat",
    "ui_scale": 1.0              // 若游戏/桌面存在 UI 缩放则记录；未知为 null
  },
  "capture": { "provider": "x11", "roi": { "x": 59, "y": 15, "w": 218, "h": 218 } },
  "minimap": {
    "diameter_px": 218,          // 圆形外径（默认 = roi.w，允许略小）
    "usable_ring": [0.20, 0.85], // 可用环带（相对半径），见 §6
    "rotation_mode": "fixed",    // fixed | follow | unknown
    "rotation_checked_at": "2026-12-12T12:01:03+08:00"
  },
  "mask": { "path": "mask.png", "coverage": 0.22 },
  "provenance": {
    "game_version_hint": "5.3",     // 用户填或从界面读取；用于 FR-24 的改版诊断
    "window_hint": "yuanshen",      // 匹配到的 WM_CLASS 片段
    "epoch_at_creation": "2026-11"  // 与当前 MapProvider.epoch() 不同即 E_PROFILE
  },
  "self_check": {
    "at": "2026-12-12T12:01:03+08:00",
    "anchor": "mondstadt_city_gate",
    "ncc": 0.91,
    "residual_m": 0.8,
    "region": "teyvat",
    "regime": "open",
    "passed": true
  },
  "map": { "provider": "yuanshen-tiles", "geo_version": 1 },
  "integrity": { "algo": "sha256", "value": "…" }   // 覆盖除本条外的规范化 JSON
}
```

规则：

- `applies_to` 不匹配当前窗口时就**拒绝加载**，提示「重新标定」而不是硬套（FR-4）
- `rotation_mode != "fixed"` 时**不允许发布**（FR-21），只能 probe 与提示用户改设置
- `self_check.passed == false` 时同样只允许 probe
- profile 是机器写的，人不该手改；手改导致的非法值在加载时报错（FR-15）
- `integrity.value` 覆盖除 `integrity` 之外的规范化 JSON（键排序、无空格）；不匹配即 `E_PROFILE`，
  提示「profile 被修改，请重新标定」——这是 FR-15「篡改被拒」唯一可实现的判据
- `provenance.epoch_at_creation != MapProvider.epoch()` → `E_PROFILE`（底图换版后必须重标定）
- `provenance.game_version_hint` 与实测不符（如 ROI 直径偏差 > 3%）→ `E_PROFILE`（FR-24 改版诊断）

### 5.2 ROI 候选与校验

- 候选来源（按优先级）：
  1. 已存在的同类 profile（分辨率最接近者）按高度等比缩放
  2. 内置几何外推：小地图尺寸随分辨率线性缩放（Unity CanvasScaler，基准 1920×1080：
     桌面 HUD 外接方形约 `(59,15,218,218)`；手柄 HUD `(117,45,182,182)`，约 0.835×）。
     **实测校验**：2560×1440 下外推得 `(79,20,291,291)`，与圆检测结果（圆心 (224,166)、r≈141）误差 ≤ 1 px ✔
  3. 用户手选
- 校验项：矩形为正方形（允许 ±2 px）、边长 ∈ [128, 768]、完全在客户区内、四角像素不是纯黑/纯白（排除抓错窗口）
- 小地图是圆形，但 ROI 取**外接正方形**；圆形之外的角落像素由掩膜排除
- 超宽屏（如 2560×1080）实测圆心 `(241,124)`、r ≈ 106.5 —— 与 1080p 尺寸相同但**横向内缩**，
  说明锚点不是简单左对齐；这类情况一律靠候选 1 或手选，不外推（q-14）
- 游戏窗口 2560×1440 实测：`WM_CLASS=steam_app_4064397919`、无标题；ROI `(79,20,291,291)`，
  圆直径约 282；`x11` 抓 291×291 单帧 p95 ≈ 18 ms（XGetImage，未用 XShm）

### 5.3 自检与残差

自检 = 用该 profile 在参考帧上跑一次完整定位，要求：

| 检查 | 判据 | 不过时的提示 |
|---|---|---|
| 匹配成功 | `confidence ≥ 0.7` | 检查 ROI 是否框住小地图、掩膜是否盖过头 |
| 残差 | 与锚点 frame 坐标距离 ≤ 10 m | 检查 `epoch`、比例常数（geo.md §6.2） |
| 方向锁定 | `rotation_mode == fixed` | "请到 设置→其他→小地图锁定 选『固定方向』" |
| 掩膜覆盖 | `coverage ∈ [0.05, 0.65]` | ROI 太大/太小，或掩膜规则不对（默认掩膜含任务环，约 0.57） |
| 直径合理性 | `diameter_px ∈ [128, 768]` | 不是小地图的尺寸，可能框错区域 |

任何一项不过 → `self_check.passed = false`，并打印**具体是哪一项、期望区间、实测值**。

## 6. 掩膜规范

格式：与 ROI 同尺寸的灰度 PNG，`255` = 参与匹配，`0` = 排除；也接受 numpy `.npy`（调试用）。
默认掩膜由几何规则生成，全部参数可配置；`R = diameter_px / 2`：

| 区域 | 形状 | 默认参数 | 理由 |
|---|---|---|---|
| 玩家箭头 + 视野扇形 | 中心圆 | `r ≤ 0.20 R` | 箭头与视野锥随视角旋转，是最强干扰源（实测箭头旋转轴心 (168.0,124.7) @1080p） |
| 边缘渐隐/暗角 + 罗盘 | 外环 | `r ≥ 0.85 R` | 实测可用环带只有 0.20–0.85 R；边缘有渐隐与方位刻度 |
| 任务追踪环 | 环形 | 内径 0.62 R，外径 0.72 R | 琥珀色任务环会覆盖地图纹理 |
| 图标层（含 halo） | 颜色阈值 + 形态学 | 高饱和（S > 0.6）且连通面积 20–400 px² | 传送锚点/神瞳图标不属于地形 |
| 洞穴/地下径向遮罩 | 中心径向渐变 | 由 `RegionInfo.cave_mask` 决定（`chasm_underground` 默认开） | 洞内视野被径向压暗，纹理不可比 |
| 迷雾/雪雾（如至冬） | 低方差区域 | 局部 8×8 标准差 < 3 | 没有可用纹理 |

注意事项：

- 掩膜**只在匹配时生效**，不修改原始帧（诊断要能看未掩膜图）
- **0.20–0.85 R 的环带是硬约束**：中心 20% 与外侧 15% 永久排除，这两块的像素价值低于其风险
- 图标层/迷雾检测逐帧做是开销大户：默认只做几何掩膜（开关是 `[locate] mask_adaptive`，默认 `false`，见 localization.md §10），
  自适应掩膜的收益在 FR-9 验收里单独测（开/关对比，q-11）
- 掩膜覆盖率 > 80% 视为「画面被 UI 覆盖」，直接跳过本帧（应触发重新标定提示）

## 7. 时间、节流与背压

| 参数 | 默认 | 说明 |
|---|---|---|
| `capture.fps` | 2.0 | 采集节拍；上限 10，超过无意义（游戏画面变化没这么快且 CPU 不划算） |
| `capture.timeout` | 1 × 帧间隔（0.5 s @2fps） | 超时记 `capture.timeout`（带 `streak`）；连续 3 次进 `backoff`，不迁移 source 状态 |
| `capture.backoff` | 0.2 → 2.0 s 指数（封顶 2 s，保证 FR-3 的 5 s 恢复） | 恢复后重置并记 `capture.recover` |
| `capture.window_poll` | 0.5 s | 无窗口时的轮询间隔 |

- 抓帧超时不影响下一拍：节拍表按绝对时间推进，不做「补帧」
- 定位慢于采集时丢帧在 `FrameSlot` 处发生，采集侧只记 `source.frame_dropped`（每秒最多一条，带计数）

## 8. 失败与诊断

| 症状 | 判定 | 处置 |
|---|---|---|
| 找不到窗口 | `capture.no_window` | 列候选窗口（类名/尺寸），提示改 `window_hint_regex` |
| 窗口找到但抓不到内容 | `capture.blank` | 检查合成管理器 / 是否最小化 / 是否独占全屏 |
| 帧尺寸不符 | `capture.mismatch` | 提示重新标定，打印期望 vs 实测 |
| ROI 越界 | `capture.roi_oob` | 拒绝该帧，累计 3 次转 `misconfigured` |
| 回放目录缺文件 | `capture.bad_frame` | 跳过，计数 |

`gipos probe --frames 10` 输出（供人看，也供 issue 附）：

```
window      : Yuanshen [0x0x1a00007] 1920x1080 client
profile     : 1920x1080-ui100-borderless (self_check passed, residual 0.8 m)
capture     : 10 frames, 2.0 fps, p95 4.1 ms, size 232x232
stage.var   : mean 612.4  min 588.1
locate      : 9/10 hit, conf p50 0.88, track p95 71 ms, relocate 1×/312 ms
sample      : frame 0007 dropped (conf 0.41 < 0.55)
```

## 9. 验收测法

| 需求 | 测法 |
|---|---|
| FR-3 | 固定窗口连续抓 100 帧：尺寸恒定、p95 耗时达标；`kill -STOP` 游戏窗口进程 5 s 后能恢复 |
| FR-4 | 用 1080p profile 在 1440p 窗口上加载 → 必须拒绝；重新标定后通过 |
| FR-15 | 把 profile 里的 `roi.w` 改成越界值、把 `self_check.passed` 改成 true 后加载 → 必须报错并指出键名 |
| FR-21 | 游戏内把小地图切成「跟随视角」→ 必须转 `blocked_rotation`、不发布、提示设置路径；改回后自动恢复 |
| FR-18 | 配置里写 `confidence_mni`（拼错）→ 启动失败并提示未知键 |
