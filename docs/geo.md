# 坐标与地理参照

> 版本 v0.6 · 2026-12-15（按真机实测回填） · 对应 FR-7 / FR-14 / FR-23 · 依赖 q-1 / q-2 / q-4 / q-5 / q-6
> 上游事实来源：`https://assets.yuanshen.site/webapp.json`、`kongying-tavern/genshin-web-v3`、
> Genshin-Helper 与 BetterGI 的公开换算常数（详见 §1.5 的证据表）

本文档定义两件事：

1. `genshin-map` 这个 frame **到底是什么**（原点、轴向、单位、region）
2. 底图像素与 frame 坐标之间那条**换算**怎么来、怎么校验、误差多大

关键结论先说：**换算不需要"标定一个未知原点"**。底图站点的坐标空间是线性的，比例常数有
两个独立实现互证（差 0.15%），所以 frame 可以完全由配置推导；标定只需要**验证**（锚点残差），
不需要**拟合**。

## 1. 上游事实：空荧酒馆 v3 的配置模型

### 1.1 配置来源

| 项 | 值 |
|---|---|
| 运行时配置 | `https://assets.yuanshen.site/webapp.json`（约 120 KB，顶层 `webMap` / `tiles` / `plugins`） |
| 前端仓库 | `kongying-tavern/genshin-web-v3`（原 `map_front_v3`） |
| CRS | `L.CRS.Simple` 扩展：`transformation = new L.Transformation(1, 0, 1, 0)`，`project(p) = Point(p.lat + center[0], p.lng + center[1])` |
| 瓦片 URL | `https://assets.yuanshen.site/tiles_{code}/{z+13}/{x}_{y}.{extension}` |
| 瓦片尺寸 | 256×256 |
| 站点 zoom | `minZoom=-4, maxZoom=2, zoomSnap=0.5`；瓦片层 `minNativeZoom=-3, maxNativeZoom=0` |

**层级映射（容易搞错的第一件事）**：站点 zoom `z` 与瓦片目录 `L` 的关系是 `L = z + 13`。
因此原生可用层级只有 **10–13**，等价站点 zoom **−3 … 0**；再往外只能靠放大/缩小。

**扩展名不可信（第二件事）**：实测 level 10 返回 `image/webp` 但文件名是 `.png`，
level 11–13 才是真 PNG。取瓦片必须**嗅探 magic bytes**，不能信扩展名，也不能信 `extension` 字段。

### 1.2 `tiles` 条目字段

以提瓦特为例（原文摘录）：

```jsonc
"提瓦特-base0": {
  "code": "twt702", "name": "提瓦特",
  "settings": { "center": [0, 1742] },
  "center": [3568, 6969],
  "size": [30370, 26624],
  "tilesOffset": [-17408, -10240]
}
```

| 字段 | 含义 | 备注 |
|---|---|---|
| `code` | 瓦片目录名 | URL 里的 `{code}` |
| `size` | 画布在 **zoom 0** 下的像素尺寸 | 不是米；`26624 = 104×256` 是整瓦片 |
| `center` | 画布投影平移量 | `project` 用它：`画布像素 = latlng + center` |
| `tilesOffset` | 图层摆放偏移 | **实测（G5）：不参与画布↔瓦片换算**；`tile = floor(canvas/256)`，网格锚在 latlng=(0,0)。该字段保留给站点自己的图层定位 |
| `extension` | 图片格式 | 不可信，见 §1.1 |
| `extend` | **继承自哪个基座画布**（注意没有 `sion`） | 与 `extension` 是两个字段，容易看错 |
| `settings.center` / `settings.zoom` | 该区域的默认视点与默认缩放 | 仅界面用，与换算无关 |

合并顺序：区域条目 > `extend` 指向的基座 > 内置兜底
（兜底默认值：`center=[3568,6286], size=[12288,15360], tilesOffset=[0,0], extension="png"`）。

### 1.3 已验证的区域条目（节选）

| 站点键 | `code` | `size` (z0) | 中文名（按站点） | 建议 region id |
|---|---|---|---|---|
| `提瓦特-base0` | `twt702` | 30370×26624 | 提瓦特 | `teyvat` |
| `提瓦特-base1` | — | 12288×12288 | 提瓦特（另一画布，用途待查明） | `teyvat-base1`（暂不启用） |
| `A:LY:CENGYAN_UG` | `cyjy` | `extend: 提瓦特-base0` | 层岩巨渊·地下矿区 | `chasm_underground` |
| `A:NDKL:SY` | `moon2` | 17408×9216 | 渊下宫 | `enkanomiya` |
| `A:APPLE:…` | — | 8192×8192, `settings.center=[600,-2190]` | 金苹果群岛（活动） | `event_golden_apple` |

站点 `tiles` 共 5 个基座画布，`plugins` 共 37 个区域条目（其中 28 个带 overlay）。
**区域 id 由我们定义、在 `regions.json` 里映射到站点键**——站点键是 `A:XXX:YYY` 这种形式，
不能直接进 Position（可读性差、带冒号不符合 §1.1 的 frame/region 正则）。

### 1.4 轴向（第三件容易搞错的事）

站点 `project` 把 `lat` 映到画布 **x**，`lng` 映到画布 **y**：

```
画布x = lat + center[0]       画布y = lng + center[1]
```

即 **`lat` = 东向、`lng` = 南向**。它不是地理纬度经度，只是复用了 Leaflet 的字段名。
Genshin-Helper 的换算表注释也独立印证了这点：`lat = +X East, lng = +Y South, swap_lat_lng = true`。

### 1.5 比例常数

| 来源 | 表述 | 换算 |
|---|---|---|
| Genshin-Helper（kongying 种子仿射） | `ax=1.335301544` | 1 米 = 1.3353 画布单位 |
| BetterGI | `gameX = 396.125 - webX*3/4` | `webX = (4/3) m ≈ 1.3333 画布单位/米` |

两者差 0.15%。取 **`k₀ = 0.7489 m/画布像素`（zoom 0）**，即 `1 m = 1.3353 px`。
据此：提瓦特 `30370 px × 0.7489 = 22744 m`（22.7 km），`26624 px → 19939 m`（19.9 km），
与 BetterGI 的 22528×19456 游戏单位图幅相差 1%–2.6%，交叉验证通过。

**这不是通过标定得到的，是从两个独立实现读出来的**——所以它的可信度高于我们自己的任何拟合结果；
但它仍然必须用真实距离验证一次（§6.2）。误差 1% 对应的绝对误差在 10 km 尺度上是 100 m，
足以毁掉 10 m 判据的推导，因此验证不可省。

## 2. frame 定义

### 2.1 `genshin-map`

| 项 | 定义 |
|---|---|
| 类型 | 平面直角坐标系，正交投影，无旋转 |
| 单位 | 米 |
| X 轴 | 向东为正（= 站点 `lat` 增加方向） |
| Y 轴 | **向北为正**（= 站点 `lng` 减小方向；Leaflet 是 y 向下，必然取反一次） |
| 原点 | 站点 latlng `(0, 0)`，即 `x=0, y=0` 处 |
| 换算 | `x = k₀ · lat`，`y = −k₀ · lng`，`k₀ = 0.7489` |
| 范围 | `\|x\| ≤ 1e6`（超出即数据错误） |
| 旋转 | 0（小地图必须锁定方向，见 localization.md §3） |

原点选 latlng(0,0) 而不是"游戏里某个地标"，是因为它**不需要任何标定**就能确定、且全 region 共享。

### 2.2 region

`region` 是同一 frame 内的**地图层**。它们**共享同一 latlng 空间**（因此坐标可直接比较），
但各自有不同的画布几何、瓦片集、以及**同一块地面上不同的贴图**。

**策略：最大可能支持**（q-2 的定案）。但**实测修正（2026-12-12）**：
- 图层只来自 `tiles`（40 条，每条一套瓦片）；`plugins`（37 条）是**地下层级/标记的 UI 元数据**
  （`extra`/`extraConfig`/`overlay`/`overlayConfig`），**不是画布**，不能当 region
- 同 `code` + 同几何的条目是同一图层的“子区域视图”（如 `a_dq_1`），**按瓦片集去重**，
  被合并的 id 记进 `aliases`
- 实测结果：40 条 `tiles` → 无 code 的跳过 → 去重后 **11 个真实图层**（`teyvat` 吸收 27 个子区域别名）

| region id | 站点键 | 性质 | 说明 |
|---|---|---|---|
| `teyvat` | `提瓦特-base0`（`twt702`） | 基座 | 地表大世界（默认）；`aliases` 里有 27 个子区域视图 |
| `teyvat_detail` | `提瓦特-base1` | 基座 | 另一套画布，用途待查明（q-13）；`enabled: false` 直到验证 |
| `chasm_underground` | `A:LY:CENGYAN_UG`（`cyjy`，extend base0） | 重叠 | 层岩巨渊地下；与地表**空间重叠**，靠纹理 + 连续性判别 |
| `enkanomiya` | `A:NDKL:SY`（`moon2`） | 独立 | 渊下宫 |
| `event_golden_apple` | `A:APPLE:…` | 活动 | 金苹果群岛；一次性，过期即删 |
| …（其余 `plugins` 条目） | `A:*` | 按条目 | 由脚本按同一规则生成，**不手工维护** |
| `manual` | — | 调试 | 手工指定坐标（probe/回放） |

### 2.3 命名与生成规则

站点键是 `A:XXX:YYY` 这种带冒号的形式，不能直接进 Position（§1.1 的 region 正则是
`^[a-z0-9][a-z0-9_-]{0,31}$`）。映射规则，按优先级：

1. 有明确含义的内置映射（上表前几行），写在 `regions.json` 的 `aliases` 里，人工确认一次
2. 否则用 `code`（如 `cyjy`、`moon2`）作为 id；`code` 重复时后缀 `_2`、`_3`
3. id 一旦发布**不再改**（改 id 等于改协议）；站点键变化只更新 `site_key`

所有条目都必须带：`bbox_frame`（派生）、`bbox_source`（bounds/size）、`overlaps`（声明重叠）、
`cave_mask`、`span_candidates`、`enabled`、`zooms_ok`、`aliases`。

规则：

- region 只影响「用哪套瓦片 + 哪块 bbox 合法」，**不改变** frame 的轴向与比例
- 重叠 region 的判别靠图像 + 几何连续性；**判不出来时先保持已确认 region，停发是最后手段**（FR-14）
- `enabled: false` 的 region 不参与匹配，只在命中它的 bbox 时给一条「该地图层暂不支持」的提示
- 不做跨 region 的空间换算（不做"地下 → 地表投影"，那需要体积模型，明确非目标）

### 2.4 瓦片探测（决定 enabled）

对每个 region 的 `code`，各请求 `z = -3..0` 的一块中心瓦片：

| 探测结果 | 处置 |
|---|---|
| 全部 2xx 且能解码 | `enabled: true`，`zoom_range` 按实际可用层收紧 |
| 部分可用 | `enabled: true`，`zoom_range` 取连续可用区间 |
| 全 404 | `enabled: false`（活动图过期就是这样被自动发现的） |

探测在 `calibrate --geo` 与 `epoch` 变化时各跑一次，结果写进 `regions.json`；
**不在运行期每帧探测**（那是网络抖动放大器）。

补充（实现期发现）：站点里有些条目只有几何、没有 `code`（如 `提瓦特-base1`），无法取瓦片——
这类条目**跳过不入表**并记一条 `map.region_probe skipped=<site_key>`，不报错、不阻断解析（q-13 继续跟踪）。

## 3. 画布像素与 frame 的换算

### 3.1 站点像素坐标

站点 zoom `z` 下的画布像素（`z` 可为负）：

```
cx(z) = (lat + center[0]) · 2^z
cy(z) = (lng + center[1]) · 2^z
```

瓦片像素与画布像素（任意 zoom）：

```
canvas_x = 256·tx + px        px ∈ [0,256)
canvas_y = 256·ty + py        py ∈ [0,256)
```

**实测修正（G5，2026-12-12）**：`tilesOffset` 不参与上式（`tile = floor(canvas_px / 256)`）。验证方式：对 twt702 的 level 10–13
请求 `tiles_twt702/{level}/{x}_{y}.png`，latlng(0,0) 附近的瓦片 (13,27) 为 200，
而按 `tilesOffset+size/2` 推算的 (59,52) 与 (127,92) 都是 404；按 `canvas/256` 推算的点全部落在 200 的范围内。

校验（必须成立，启动时断言）：bbox 即 `tilesOffset` 到 `tilesOffset+size` 的矩形（`geo.canvas_bbox_frame`，见 localization §17）——
**不是** `[0, size]`：旧 bbox 偏东 13.8 km，须弥等西侧区域定不到。
提瓦特修正后 bbox：`x ∈ [-15709, 7035]`、`y ∈ [-7051, 12888]`。

### 3.2 换算式（唯一权威版本）

```
k(z)   = k₀ / 2^z                 # 米/画布像素，z ≤ 0 时 k 变大（更粗）
x      = k₀ · ( cx(z)/2^z − center[0] )
y      = −k₀ · ( cy(z)/2^z − center[1] )
```

逆：

```
cx(z) = ( x/k₀ + center[0] ) · 2^z
cy(z) = ( −y/k₀ + center[1] ) · 2^z
```

瓦片坐标反查（给瓦片缓存与 prefetch 用）：

```
tx = floor( cx(0) / 256 )
ty = floor( cy(0) / 256 )
```

### 3.3 `m/px` 表（提瓦特，z 为站点 zoom）

| z | 瓦片层级 | 米/画布像素 | 整幅宽度 | 256 px 瓦片边长 |
|---|---|---|---|---|
| −4 | 9（不可用，靠降采样合成） | 11.98 | 1898 px | 3067 m |
| −3 | 10 | 5.99 | 3796 px | 1534 m |
| −2 | 11 | 3.00 | 7592 px | 767 m |
| −1 | 12 | 1.50 | 15185 px | 383 m |
| 0 | 13 | 0.75 | 30370 px | 192 m |

注：`z=-4` 没有原生瓦片（level 9 → 404），由 level 10 瓦片 2× 降采样合成；
`z=0` 以上（1、2）由 level 13 放大，**不增加信息**，只用于显示。

### 3.4 为什么要区分「站点 zoom」和「匹配层」

- 站点 zoom 是**地理参照**（leaflet 语义，与适配器共用）
- 匹配层是我们自己选的**计算分辨率**：粗搜用 `z=-4`（画布 1898×1664，省内存省时间），
  精搜用 `z=-1`（1.5 m/px，够 10 m 精度）。细节在 `localization.md` §4

两者都写进 `geo.json`，避免实现时混用。

## 4. 10 m 精度需要什么

匹配精度受三个量限制：

| 限制 | 表达式 | 提瓦特数值 |
|---|---|---|
| 精搜层量化 | `k(z_fine)` | z=-1：1.5 m/px；z=0：0.75 m/px |
| 小地图采样 | `span_m / 小地图直径` | 野外 360/218 ≈ 1.65 m/px；城区 120/218 ≈ 0.55 m/px |
| 比例常数误差 | `ε·\|位置\|` | 1% × 10 km = 100 m（**必须验证**，§6.2） |

结论：**只要比例常数验证到 0.2% 以内，10 m 判据在局部（≤ 2 km 范围）自动成立**；
大范围绝对误差主要由比例常数决定。

因此 `k₀` 的实测是 **G1 实现期判定门**（gates.md §1），不是开工前置条件：
默认值 0.7489 先跑；M2 首次在已知锚点静止 30 s 时判定，偏差 > 0.5% 就按 region 记 `k_scale` 修正，
并把 `verified.v1` 置 false（此时 10 m 判据只作「局部有效」）。

## 5. region 表文件

`regions.json`（内置，随 `map.epoch` 版本化；`map.region_table` 只能新增补丁，不能改已有条目。
下面只列 2 条作示例，实际由脚本按 §2.3/§2.4 全量生成）：

```jsonc
{
  "table_version": 1,
  "epoch": "2026-11",
  "site": {
    "config_url": "https://assets.yuanshen.site/webapp.json",
    "tile_url": "https://assets.yuanshen.site/tiles_{code}/{level}/{x}_{y}.{ext}",
    "level_offset": 13,
    "zoom_range": [-3, 0]
  },
  "k0_m_per_px": 0.7489,
  "aliases": { "提瓦特-base0": "teyvat", "A:LY:CENGYAN_UG": "chasm_underground" },
  "regions": [
    {
      "id": "teyvat",
      "site_key": "提瓦特-base0",
      "code": "twt702",
      "extend": null,
      "center": [3568, 6969],
      "size": [30370, 26624],
      "tiles_offset": [-17408, -10240],
      "bbox_frame": [[-15709.0, -7051.0], [7035.0, 12888.0]],
      "overlaps": [],
      "cave_mask": false,
      "span_candidates": [360, 120],
      "enabled": true,
      "zoom_range": [-3, 0],
      "default": true
    },
    {
      "id": "chasm_underground",
      "site_key": "A:LY:CENGYAN_UG",
      "code": "cyjy",
      "extend": "提瓦特-base0",
      "center": [3568, 6969],
      "size": [30370, 26624],
      "tiles_offset": [-17408, -10240],
      "bbox_frame": [[-11150.0, -3900.0], [-9800.0, -2600.0]],
      "overlaps": ["teyvat"],
      "cave_mask": true,
      "span_candidates": [360, 120, 180],
      "enabled": true,
      "zoom_range": [-3, 0],
      "default": false
    }
  ]
}
```

- `bbox_frame` 由 `bounds`（站点给的 latlng 矩形，**优先**）或 `size`/`center`/`k₀`（兜底）算出，
  是**派生值**（脚本生成，不手写）；`bbox_source` 记录用了哪一种
- `overlaps` 显式声明重叠（双向都要写）；`cave_mask` 决定该层是否默认开径向遮罩
- `span_candidates` 是该层可能的视野直径候选，第一项为默认；标定/实测后可收紧
- `enabled` 来自 §2.4 的瓦片探测；`zoom_range` 同样由探测结果收紧
- 配置里的 region id 必须能在这里查到，查不到即 `E_CONFIG`；`enabled: false` 的 region 不参与匹配

## 6. 校验流程

### 6.1 流程

```mermaid
flowchart LR
  A[拉 webapp.json] --> B[解析 tiles/plugins + extend 继承]
  B --> C[算 bbox 与 k 表]
  C --> D[3–6 个锚点实测]
  D -->|留出残差 > 10 m| E[报错：字段理解或 k₀ 有问题]
  D -->|残差 ≤ 10 m| F[写 geo.json + regions.json]
```

### 6.2 必须做的两项验证

| 验证 | 做法 | 门槛 |
|---|---|---|
| V1 局部一致性（**只验证，不拟合**） | 用固定的 `k₀ = 0.7489` 直接换算 3 个锚点，留出 2 个锚点验证 | 留出误差 ≤ 10 m；若系统性偏差 > 0.5%，才允许整体微调并记录新值 |
| V2 尺度一致性 | 两处相距 ≥ 5 km 的位置，比较 frame 距离与游戏内实测距离（跑图/标记） | 相对误差 ≤ 2% |
| V3 region 隔离 | 地表锚点用地下 region 的瓦片匹配 | 必须**匹配失败或置信度显著低**（否则 `needs_texture_disambiguation` 要重审） |
| V4 层级一致性 | 同一锚点在 z=-4/-2/-1 的换算结果 | 互差 ≤ 1 m |
| V5 重叠可分性 | 地表/地下各 20 帧、同一屏幕位置，两套瓦片各跑一次 | 同层 NCC 与异层 NCC 的差 ≥ 0.10（否则 `span_candidates` 与掩膜要重审） |

V2 是唯一不能用底图自身完成的验证，必须有一次真实游戏测量。

### 6.3 锚点表

锚点**内嵌在 `geo.json`**（不单独建文件，避免"几何在 A、锚点在 B"的同步问题）。
由 `gipos calibrate --geo` 生成：

```jsonc
{
  "frame": "genshin-map",
  "epoch": "2026-11",
  "anchors": [
    {
      "name": "mondstadt_city_gate",
      "region": "teyvat",
      "frame": [0.0, 0.0],            // 派生：由 latlng 与 k₀ 算出
      "site_latlng": [1234.5, -678.0],
      "how": "teleport_anchor_click",
      "residual_m": 0.4
    }
  ]
}
```

要求：≥ 4 个、覆盖四角、跨瓦片边界、每个 region 至少 1 个、包含至少 1 个重叠区锚点。

## 7. 与 Leaflet 的桥接（适配器侧）

站点 CRS 是**线性**的（`L.Transformation(1,0,1,0)`），所以换算不需要探测仿射：

```
lat =  x / k₀
lng = -y / k₀
point = map.project(L.latLng(lat, lng), map.getZoom())
map.setView(L.latLng(lat, lng), map.getZoom())   // 保持当前 zoom
```

必须做的两件事：

1. **探测校验**：取视野内 ≥ 5 个已知 latlng，比较 `map.project()` 与 `(lat+center)·2^z`。
   - 残差 ≤ 0.5 px → 用线性式
   - 残差 > 0.5 px → 站点可能改了投影（如换成非线性的 Mercator 之类）；**自禁用并提示**
     （`adapter.degenerate_projection`），不要硬套仿射——非线性投影下三点解仿射必然留残差，
     而"拟合到能过"只会把错位藏起来
2. **`k₀` 与 `center` 的来源**：来自 `GET /geo?frame=genshin-map&region=teyvat`（见 interfaces.md §2.2），
   由总线从 `geo.json`/`regions.json` 读出后下发。用户脚本**没有本地文件权限**，不许自己再标定一次。
   `center` 属于**当前画布**，不是全局常数。

为什么不做三点解仿射：线性投影下三点只是验算；解仿射会掩盖"站点改了 CRS"这种真问题。

## 8. `geo.json`

`~/.cache/gipos/geo/<epoch>.json`（可丢弃重建；`epoch` 由 MapProvider 的站点配置哈希决定）：

```jsonc
{
  "geo_version": 1,
  "frame": "genshin-map",
  "epoch": "2026-11",
  "k0_m_per_px": 0.7489,
  "verified": { "v1": true, "v2": false, "v3": true, "v4": true, "at": "2026-12-12T20:00:00+08:00" },
  "zoom": { "zone_site_zoom": -3, "z_coarse": -4, "z_mid": -2, "z_fine": -1, "z_min_for_10m": -2 },
  "regions_ref": "regions.json",          // 几何唯一来源；geo 只放派生量与验证结果
  "anchors": [
    { "name": "mondstadt_city_gate", "region": "teyvat",
      "site_latlng": [1234.5, -678.0], "frame": [-1123.4, 507.8],
      "how": "teleport_anchor_click", "residual_m": 0.4 }
  ]
}
```

- 数据来源只有两处：**`regions.json`（几何，由站点配置生成）** + **`geo.json`（派生量、验证结果、锚点）**；
  没有第三份 `anchors.json`，也不在 profile 里重复几何
- `verified.v2 == false` 时允许运行，但状态栏标「比例未实测」，FR-5 的 10 m 判据只在本机局部有效
- 数值精度：坐标 3 位小数；`k₀` 6 位有效数字
- `epoch` 与 `MapProvider.epoch()` 不一致 → **运行期**状态转 `map_unavailable`、`/position` 返回 `empty`；
  `E_MAP` 只作为 `probe`/`calibrate` 的退出码
- `/geo` 端点把 `k₀`、`center`、`bbox_frame`、`zoom` 计划、`epoch` 一起下发给适配器

## 9. 误差预算

| 误差源 | 量级 | 压法 |
|---|---|---|
| 精搜量化 | 0.75–1.5 m | 用 z=-1 精搜；需要时抛物线插值到 0.5 px |
| 小地图采样 | 1.65 m/px（野外） | 无法压，属信息上限；靠多帧平均降低随机误差 |
| `k₀` 误差 | 1% × 距离 | V2 实测；必要时按 region 微调，但**不得**用随机拟合掩盖问题 |
| 地图/游戏版本差异 | 可能整体偏移 | `epoch` 变更即重跑 V1/V2 |
| 遮挡/叠层 | 偶发大偏差 | 掩膜 + 迟滞（不进线性预算） |

## 10. 待验证

1. `提瓦特-base1` 是什么（另一套画布？分块高清？）—— 决定是否需要第二个 teyvat 画布（q-13）
2. `tilesOffset` 语义（由代码反推，无官方说明）—— 用 3 个瓦片边界位置实测（q-6）
3. `k₀ = 0.7489` 的真实误差（q-4）—— V2 实测
4. 各 region 是否共用同一 `k₀`（地下/渊下宫很可能不同，q-4）
5. `settings.zoom` 与实际小地图缩放档的关系（q-3）
