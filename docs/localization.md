# 定位算法

> 版本 v0.6 · 2026-12-15（按真机实测回填） · 对应 FR-5 / FR-9 / FR-10 / FR-21 / FR-22
> 参数默认值可在配置覆盖；几何常数与层级定义见 `geo.md`

## 0. 与 v0.2 的差异（重要）

v0.2 假设「小地图固定北向上、缩放固定」。调研后这两个假设**都不成立**：

| 事实 | 证据 | 影响 |
|---|---|---|
| 小地图方向可在 `设置→其他→小地图锁定` 里选「跟随视角 / 固定方向」，默认推断为**跟随** | 官方设置项 + cvAutoTrack/BetterGI 都把"设为固定方向"写进前置条件 | 必须**要求用户锁定**并在运行时检测（FR-21）；不锁定就停发 |
| 缩放不可由玩家手调，但**游戏会按场景自动切换**：野外视野直径 ≈ 360 m，城区 ≈ 120 m（3×） | 两个独立项目的实测常数 | 必须**双尺度搜索**（FR-22），单尺度会直接失效 |

因此本版本的核心改动是：**方向锁定检测**（q-1）+ **双尺度（regime）搜索**（q-2/q-3）。

## 1. 输入输出

| 项 | 说明 |
|---|---|
| 输入 | `Frame`（ROI RGB）+ `profile`（ROI/掩膜/适用性）+ `[locate]` 配置（span 表、门限）+ `MapProvider`（瓦片、换算）+ `regions.json` |
| 输出 | 零或一个 `Position`：`x, y, confidence, region, stale, seq` |
| 不输出 | 旋转角、速度、朝向（当前版本不做） |
| 内部状态 | `mode`（cold/tracking/relocating）、`regime`（open/city）、`region`、`last_pos` |

## 2. 前提与失效检测

| # | 假设 | 不成立时 |
|---|---|---|
| A1 | 用户已把「小地图锁定」设为**固定方向** | **检测**：见 §3；不通过 → 停发 + 明确提示（不是混过去） |
| A2 | 每层的小地图视野直径在该 region 的 `span_candidates` 内（默认 360/120，地下可含 180） | 候选都不匹配 → `degraded`；并提示核对 span（q-3） |
| A3 | 小地图是局部正射（无透视、无倾斜） | 成立（2D 平铺） |
| A4 | 底图与游戏画面同源、同版本 | `epoch` 变化 → 置信度整体退化，报 `map.epoch_changed` |

失效信号（都要能被观测到，不能静默）：

| 信号 | 判据 | 事件 |
|---|---|---|
| 方向未锁定 | 见 §3.2 | `locate.rotation_detected` |
| 缩放档不匹配 | 双档置信度都 < 0.45 且持续 10 s | `locate.regime_unknown` |
| 底图整体退化 | 置信度 p95 < 0.6 持续 10 min | `locate.assumption_broken` |

## 3. 方向锁定（FR-21）

### 3.1 要求

文档与 CLI 首启提示必须写：**设置 → 其他 → 小地图锁定 → 固定方向**。
不满足时：不发布任何新位置。已有历史值 → 保持最后值并标 `stale=true`；无历史值 → 什么都不发（总线 `empty=true`）。
面板/CLI 必须明说怎么改，`source.state` 停在 `blocked_rotation`。

为什么不做「跟随视角也能用」：跟随模式下小地图随视角旋转，纯平移搜索必然失败；
要支持就得加角度维（`±180°/2°` = 180 个角度 × 每帧成本），相当于把 M2 的工作量翻倍，
而用户改一个设置就能避免——**先要求设置，把角度搜索留到 M4**（q-1）。

### 3.2 检测方法

启动后与运行中每 30 s 做一次（成本可控）：

1. 取两帧间隔 ≈ 1 s 的 ROI（要求期间画面**没有大幅平移**：用上一帧的局部匹配位移估计，> 30 m 则重取）
2. 对第 2 帧，分别用 0°、±5°、±10°…±60°（步长 5°，共 25 个角度）旋转后与当前最佳匹配位置做 NCC
3. 判定：
   - `score(0°) ≥ 0.6` 且 `score(0°) ≥ score(θ) + 0.05`（∀θ≠0）→ **方向已锁定** ✅
   - 存在 `|θ| ≥ 5°` 使 `score(θ) ≥ score(0°) + 0.05` → **跟随视角** ❌
   - 两者都不满足（都很低）→ 判不了，记为 `unknown`，维持上次结论；`unknown` 连续 3 次当作未锁定

检测成本 ≈ 25 次小区域 NCC ≈ 60 ms，30 s 一次可忽略。
**首帧不确定时按「未锁定」处理**（宁可不发，也不发错的）。

逃生阀：`locate.rotation_check = "auto" | "assume_fixed"`。设为 `assume_fixed` 时跳过检测、
按已锁定处理，但启动与每 10 min 打一条 `locate.rotation_assumed`（warn）——
给"检测在这个场景下判不出来"的用户一个明确、有声明的出口，而不是逼他们改代码或永远不发布。

## 4. 双尺度（zoom regime）

### 4.1 模板尺寸公式

```
tpl_px(z, span_m) = span_m · 2^z / k₀        # k₀ = 0.7489 m/px（z=0）
```

> span 的候选来自**当前 region 的 `span_candidates`**（geo.md §5），配置文件 `span_table_m` 只是全局兜底。

| regime | span（直径） | z=−5（粗 A） | z=−1（精） |
|---|---|---|---|
| `open` 野外 | 360 m | 15 px | 240 px |
| `city` 城区 | 120 m | 5 px | 80 px |

`city` 在粗层的 5 px 模板偏小（可用像素只有约 3–4 个），但城区纹理强，且**判定权在精层**：
粗层只负责给候选，regime 由精层分数决定（§4.2）。粗层提高分辨率（z=−4）实测 262 ms，不划算。

### 4.2 regime 判定

- 已知 regime（上一帧命中过）→ 粗层只跑该 regime 的一个模板（1 次相关）
- 未知/切换可疑 → 粗层按该 region 的 `span_candidates` 各跑一个模板（最多 3 个，2–3 次相关），取峰值高者
- 切换迟滞：`score(new) ≥ score(cur) + 0.05` 且**连续 2 帧**成立才切换，记 `locate.regime_switch`
- 切换后 `region` 不变，仅缩放档变化，不发 `stale` 抖动（位置本身是连续的）
- **切 region 时 regime 重新判定**：新 region 的 `span_candidates` 可能不同（如地下多一档 180 m），
  按新表重建模板缓存（缓存 key = `(region, span, z)`）

## 5. 三级搜索

### 5.0 冷启动与底图就绪

瓦片是异步下载的（MapProvider 非阻塞），所以第一次运行时粗层画布可能**完全不齐**：

| 场景 | 行为 |
|---|---|
| 粗层缺瓦片 | `Hold(reason="map_warming")`，零发布；同时 prefetch 缺口；`map.warming` 每 5 s 一条（带 `missing/total`） |
| 粗层齐 | 记一次 `map.ready`，`/health.map.ready = true`，开始正常定位 |
| 10 s 后仍 0 块 | `map.unavailable`（error），状态 `map_unavailable`，`/position` 返回 `empty=true`；**不是** `stale`（没有旧值可标） |

规模（提瓦特，`z=−5` 画布 949×832，由 level 10 的 15×13 = **195 块**瓦片 4× 降采样合成，
磁盘约 10 MB，内存 0.8 M 像素 × 4 B ≈ 3 MB）。这是**每个 region 各一份**，但画布惰性构建（§7.2），
实际只给「当前 region + 候选 region」建，LRU 保留 3 张：

| 场景 | 首启下载量 |
|---|---|
| 只在地表跑 | 195 块（≈10 MB） |
| 地表 + 地下来回切 | 390 块（≈20 MB），之后常驻缓存 |
| 进入渊下宫/活动图 | 各自一份（数量取决于该层图幅） |

因此 NFR-5 分两档：有缓存首帧 < 5 s；无缓存 ≤ 60 s 且每 5 s 打进度。
活动图这类"进一次就不再去"的层，允许不预热（只在下一次进入时按需解锁）。

局部优先：只要**候选附近**的粗层子画布齐（如上一位置周围 3×3 块），就先在子画布上匹配，
其余瓦片后台继续补——避免"为了第一帧等整幅图"。

所有层级都用 **FFT 归一化互相关**（Lewis 的 masked FCNCC）：
相关项用 `rfft2`，局部平方和用积分图，掩膜通过"掩膜后的模板归一化"实现。
复杂度 `O(A log A)`，与模板大小基本无关——这是能在 3 个层级都便宜的关键。

| 层 | z | 画布/窗口 | 何时跑 | 实测（numpy，`make bench`） |
|---|---|---|---|---|
| 粗 A | −5 | 全域 949×832（由 level 10 4× 降采样） | 每次重定位/漂移校验 | **92.6 ms**（双尺度档，图像 FFT 复用） |
| 粗 B | −5 | 对 top-3 候选补算局部窗口（tile 级，±12 px） | 粗 A 给出候选后 | ≈1 ms/候选 |
| 精 | −1 | 候选附近 ±16 px 窗口（272²） | 粗 B 结果后 | **13.7 ms**（带掩膜 36.4 ms） |

> **为什么不是单层 z=−4 全域**：实测单层 1898×1664 的 FFCNCC 要 **262 ms**（掩膜版 148 ms），
> 超预算；z=−5 双尺度档（图像 FFT 复用）实测 **92.6 ms**，模板分别 15 px / 5 px，够用。
> 更低的 z=−6（475×416，9.6 ms）模板只有 7.5 px，实测在平坦地形漏匹配，仅作降级备份。

精层搜索半径不是拍脑袋的：粗层在 z=−5 的量化是 **24 m/px**，取候选误差 ±2 粗像素 = ±48 m，
换算到 z=−1（1.5 m/px）就是 ±32 px，再加 4 px 余量。窗口 = 搜索半径 + 半个模板，
所以 teyvat 的 360 m 档窗口约 2×(−32−32)+240 ≈ 368²（实测 26 ms 带掩膜）。

### 5.1 跟踪模式（TRACKING）

已知上一位置时**不跑粗层**，直接在 z=−1 上开窗：窗口半径 = `min(v_max·dt, jump_max)/m_per_px + 4`，
`dt = clamp(now − last_accept, 0.5, 1.0)`，最大 ≈ ±34 px（±51 m），窗口 ≈ 305²。

- 命中门比重定位更严：`track_confidence_min = 0.65`（已知自己在哪，真匹配应该更强）
- 累计 3 次不命中 → 转 RELOCATING（同时保持 `stale=true`）
- 每 `drift_check_s = 2 s` 用**单档**粗层校验一次：粗层最佳位置与跟踪位置差 > `drift_threshold_m = 50 m`
  且粗层分数 ≥ 当前 conf + 0.02 → 转 RELOCATING（防止「卡在错误位置还自我确认」）
- 跟丢时把 `_drift_at` 清零，下一帧立刻做漂移校验，不必等满 2 s（传送 ~2–3 帧就能重新捕获）

实测（合成画布 8000 m，瓦片预热）：跟踪态 **p50 61.5 ms / p95 66.3 ms**（305² 窗口、带掩膜），
重定位态预热后 65 ms（粗层 5 ms 因为该校验画布只有 334²）；真实 teyvat 的粗层是 93 ms，
所以真机重定位约 160–250 ms、跟踪约 60–70 ms。

### 5.2 全局模式（COLD / RELOCATING）

粗层全域（z=−5，双尺度档各一次，图像 FFT 复用）→ top-K（K=5，非极大抑制）→ 对前 3 个候选
在 z=−1 拼局部窗口做带掩膜精搜 → 取最高。粗层分数 < 0.30 的候选直接剪枝。
第一个候选就达到 `confidence_min` 即停止（省掉后两个窗口的拼图与 NCC）。

### 5.3 峰值抑制

直接取 `argmax` 在平坦地形会到处是峰。做法（GIA 用过的经验）：

```
S2 = gaussian_blur(score, sigma = tpl_px / 8)
candidates = local_maxima(score - S2), 按 score 排序
margin = score[0] - score[1]     # 取 S2 抑制后的前两名
```

`margin` 是接受判据的一部分（§6），不是置信度的一部分。
**margin 必须在不同位置之间算**：取第二峰时非极大抑制间距至少要半个模板边长，
否则相邻平移仍算同一个峰，margin 会恒等于 0（实测踩过）。

## 6. 置信度与接受规则

`confidence` 字段**就是峰值 NCC**（掩膜版、零均值归一化），范围 [0,1]，不做混合。

| 门 | 默认 | 作用 |
|---|---|---|
| `confidence_min` | 0.55 | 低于即视为未命中 |
| `margin_min` | 0.08 | 抑制多峰误匹配 |
| `agree_m` | 5.0 | 二次确认的一致性半径 |
| `v_max_mps` | 45.0 | 隐含最大移动速度 |
| `jump_max_m` | 45.0 | 距离门上限：`dt = clamp(now − last_accept_ts, 0.5, 1.0)`，门 = `min(v_max·dt, jump_max_m)` |
| `jump_confirm_frames` | 2 | 跳变需要的连续确认帧数 |

判定顺序（实现见 `src/gipos/locate/engine.py`）：

```
if not rotation_locked:                  → Hold(stale, "rotation")
hit = ncc >= 0.55 and margin >= 0.08
if not hit:                              → Hold(stale)
elif |pos − last| <= min(v_max·dt, jump_max_m):  → Accept
else:  # 传送 / 切层 / 误匹配
    if 连续 2 帧落在 agree_m 内且 ncc ≥ 0.7 → Accept(jump，记 locate.jump_accepted)
    else                                    → Hold(stale)，记 locate.suspect_jump
```

迟滞：`last_pos` 与 `last_accept_ts` 只在 Accept 时更新；Hold 只推 `stale` 与 `age`。

**唯一性（实测补充，2026-12-12）**：真实站点有大量「平滑渐变占位瓦片」和重复水面纹理，
同一模板能在多个相距数公里的位置得到 ≈1.0 的分数。因此精层**必须验证多个候选**（默认 6 个、
不提前 break），验证后若存在另一个位置与最佳几乎同分（差 < `margin_min`）且相距 > `agree_m`，
判 `ambiguous` 并**拒答**——宁可停发，也不发错位置。实测：真实瓦片上 3 个采样点中 1 个命中
（误差 1.1 m）、2 个判 ambiguous，**0 次错位**。

**为什么 `dt` 要夹住**：若 `dt` 取"距上次 Accept"，Hold 60 s 后 `45 m/s × 60 s = 2700 m`
的误匹配会被当成正常移动接受。夹到 [0.5, 1.0] s 后，距离门最大 45 m，与传送/切层的豁免路径分开处理。

## 7. region 判定（FR-14，策略：**最大可能支持**）

实现见 `src/gipos/locate/engine.py::_maybe_switch_region`。核心观察（实测）：

> 重叠图层（地下矿区 `extend` 提瓦特）**共享同一画布几何与 latlng 空间**，所以同一 `(x,y)` 上
> 两套贴图指向同一地点，只是纹理不同。于是「在同一位置上各跑一次精层 NCC」就是最直接的判别，
> 不需要额外的粗搜。实测分离度：同层 0.992 / 异层 −0.124（合成变体），真实数据同理。

### 7.1 三条路径

1. **冷启动**（还没有历史位置）：先在本图层重定位；若 `conf < cold_confidence_min(0.80)`，
   依次在其它 enabled 图层上各重定位一次（临时清空历史，避免被跳变门挡住），取最好的那个。
2. **跳变但不够强**（位移超速度门且 `conf < jump_confidence_min(0.75)`）：先怀疑"换了图层"
   而不是"真传送"——在**上一位置**上比一次各图层贴图；谁明显更像就切过去。
3. **跟踪丢失**：连续 `track_fail_to_relocate(3)` 帧没命中 → 重定位；重定位若在本图层找不到候选，
   同样以「上一位置 + 各图层贴图比对」兜底。

### 7.2 切换条件与迟滞

- 候选集合：`find_candidates(regions, x, y, confirmed=…)`，上限 `region_candidates_max(4)`
- 切换需要**强证据**：另一图层 `conf ≥ 当前 conf + region_strong_margin(0.10)` 且 `conf ≥ confidence_min`
- 连续 `region_switch_frames(2)` 帧成立才真正切换；等待期间强制 `mode=relocating`，不在错图层上继续跟踪
- 切换后 `source.region_switch` 记 `from/to/ncc/reason(cold|strong)`，并按需重建该图层粗层画布（LRU 3 张）
- 切层本身会跳变：切换成功后豁免一次速度门（位置由新图层的精搜给出，不做二次跳变确认）

### 7.3 独立测试（`tests/test_locate.py::RegionSwitchTest`）

用「同几何 + 不同纹理变体」的两个 region 模拟地表/地下：

| 场景 | 期望 | 实测 |
|---|---|---|
| 一开始就在另一层 | 2 帧内切过去并命中 | ✅ |
| 一直在地表 | 不切换 | ✅ |
| 走进地下（纹理突变） | 跟踪丢失→重定位→切层→命中，期间不发错位置 | ✅ |

## 8. 节流发布

| 条件 | 行为 |
|---|---|
| 位移 > `publish_delta_m = 2.5` | 立即发布 |
| 距上次发布 > `publish_interval_s = 1.0` | 发布（表达"还活着"） |
| `stale` 变化 | 立即发布一次（只各发一次） |
| 命中但被节流 | 不发布，只更新 `last_accepted` |

`seq` 只在实际发布时 +1。

## 9. 性能预算

| 阶段 | 跟踪态 | 重定位帧 | 备注 |
|---|---|---|---|
| 预处理（灰度/降采样/掩膜） | 8 ms | 8 ms | ≈218×218（以 profile 为准） |
| 粗层（z=−5，949×832，双档） | 0（不跑） | 93 ms | 图像 FFT 复用；单档 ≈55 ms |
| 粗 A（z=−5 全域，双档） | 93 ms | 93 ms | 实测 92.6 ms |
| 粗 B（top-K 局部验证） | 16 ms | 30 ms | K=20，每候选 ≈1 ms |
| 精（z=−1 局部，带掩膜） | 36 ms | 40 ms | 实测 36.4 ms |
| region 判别 / 后处理 | 5 ms | 30 ms | 重叠区多跑一路 |
| **合计 p95** | **≤ 120 ms**（跟踪：只跑精层，实测 66.3 ms） | **≤ 330 ms**（重定位：粗 A + 多候选精搜，真机估 160–250 ms） | 与 NFR-4 对齐 |

- 稳态（TRACKING）远低于 NFR-4 的 120 ms p95；重定位每 2 s 最多一次，不影响 p95
- 超预算处置顺序：降 `drift_check_s` → 降 `coarse_topk` → 降 `fps`，每步记 `locate.budget_exceeded`
- 内存：z=−5 画布 ≈3 MB（另加 valid 掩膜 1 MB）+ 精层窗口 ≈0.5 MB + FFT 工作区（complex64）；
  benchmark 峰值 161 MB（含多份画布）；守护进程稳态目标 ≤ 150 MB（NFR-2 上限 200 MB）
- 掩膜会让 FFCNCC 多两次 FFT（实测 13.7 → 36.4 ms）。优化方向：**缓存掩膜与模板的频谱**
  （每次标定/换档只需算一次），预计再省 30–40%；当前预算内不阻塞
- **后端**：`match_backend = auto|numpy|opencv`。OpenCV 走 `TM_CCOEFF_NORMED`（快 3–5×，但不支持掩膜，
  带掩膜时自动回落 numpy）；OpenCV 只是可选依赖
- **低纹理门有两道**：方差 `tex_min_std` + 梯度 `tex_min_grad`。真实站点的空白区是「平滑渐变占位图」
  （std 可到 85，但梯度只有 0.97；真实地物 8.37）——只用方差会把占位图当成有效画面

## 10. 参数表

> 下面的数值是**初始猜测**（来自同类项目与几何推导），不是契约：
> q-9（性能）关闭后用实测回填，届时同步改 §9 预算表。

```toml
[locate]
# 尺度档
span_table_m         = [360, 120]    # 野外 / 城区，顺序即 regime id: open / city
regime_switch_margin = 0.05
regime_switch_frames = 2

# 层级
z_sweep  = -5            # 粗 A：全域扫描层（949×832，双尺度档复用图像 FFT）
z_coarse = -4            # 粗 B：候选验证层
coarse_verify_topk = 20
match_backend = "auto"   # auto | numpy | opencv
z_mid    = -2
z_fine   = -1
coarse_topk          = 5
coarse_verify_topk   = 6      # 精层最多验证几个粗候选（同一峰只验证一次）
track_window_px      = 16            # z_fine 上的跟踪窗口（±24 m）
mid_window_px        = 24
drift_check_s        = 2.0
drift_threshold_m    = 50.0
track_fail_to_relocate = 3

# 判据
confidence_min       = 0.55
cold_confidence_min   = 0.80   # 冷启动/换图层：太低就别信
track_confidence_min  = 0.65   # 跟踪态更严
margin_min           = 0.08
agree_m              = 5.0
v_max_mps            = 45.0
jump_max_m           = 45.0
jump_confirm_frames  = 2
jump_confidence_min  = 0.75   # 低于它先怀疑"换图层"
region_candidates_max   = 4
region_switch_frames    = 2
region_strong_margin    = 0.10   # 强证据：切换阈值
region_weak_margin      = 0.10   # 弱证据：低于即走连续性判据
region_canvas_lru       = 3      # 粗层画布缓存张数
region_ambiguous_max_s  = 30     # 持续判不出的提示阈值

# 方向
rotation_check       = "auto"        # auto | assume_fixed
rotation_check_s     = 30
rotation_angles_deg  = 60            # ±60°，步长 5°
rotation_margin      = 0.05

# 预处理
tex_min_std          = 3.0
tex_min_grad         = 2.0     # 均值梯度门：站点空白区是平滑渐变占位图（std 高、grad≈1）
publish_delta_m      = 2.5
publish_interval_s   = 1.0
mask_adaptive        = false
```

## 11. 失败模式与诊断

| 现象 | 信号 | `gipos probe` 输出 |
|---|---|---|
| 方向没锁 | `rotation_detected` | 最佳角度、0° 分数、判定依据 |
| 缩放档不对 | 双档分数都低 | 两档各自的峰值分数与位置 |
| 卡在错误位置 | 漂移校验发现粗层更优 | 跟踪位置 vs 粗层位置的差与分数 |
| 全黑/纯 UI | `no_texture` | std、掩膜覆盖率 |
| 重叠 region 判不了 | 分差 < 0.10 且连续性也不满足 | 各 region 的分数、位置、位移（`locate.region_ambiguous`） |
| 抖动 | 相邻发布位移 1–10 m 反复 | top-2 分数与两点坐标差 |

## 12. 验收测法

| 需求 | 测法 | 判据 |
|---|---|---|
| FR-5 | `synthetic` 200 帧（open/city 各半，含噪声/模糊/遮挡/跨瓦片） | p95 ≤ 10 m，拒答 ≤ 5%，误报 0（G1 未关闭时标 `xfail` 并单列） |
| FR-5 | `replay/standing-30s` | p95 ≤ 10 m，无跳变 |
| FR-21 | 夹具：把 8 帧纹理旋转 5°/15°/30° 后混入 | 必须判 `rotation_detected` 且不发布；0° 夹具必须判锁定 |
| FR-22 | 同一位置分别用 360/120 档渲染 | 两档都命中；错档模板注入时能切档（≤ 2 帧） |
| FR-9 | 密集图标区域开关掩膜 | 误匹配 ↓ ≥ 80%，置信度中位数 ≥ 关闭时的 95% |
| FR-10 | 30 min 回放 + 插入 60 s 全黑 | 无跳变；`stale` 只在有过成功观测后出现（首启无值走 `empty`）；恢复 ≤ 2 s |
| FR-14 | `replay/region-switch`（地表↔地下↔渊下宫↔活动图，各 10 次） | 3 s 内自动切换并继续发布；正确率 ≥ 9/10；**错位 0 次**；判不了时 `locate.region_ambiguous` |
| FR-23 | `webapp-mini.json`/真实 `webapp.json` 全量解析 | `tiles` + `plugins` 全部条目入库，`enabled` 由瓦片探测决定 |
| 抖动 | 静止 10 min | 相邻发布位移 p95 ≤ 2 m、max ≤ 10 m；发布次数 ≤ 600 |
| 性能 | 500 帧跟踪态回放 | p95 ≤ 120 ms；重定位帧 ≤ 400 ms |
| FR-11 | `make test`（unittest，含 E2E-1..4，见 testing.md §4.1） | 全绿 |

## 13. 冷启动流程：按图层配置的步骤模块

不同图层的**视野（span）、缩放层级（z）、渲染风格**都不同，所以冷启动不是一套固定流程，
而是"步骤组合 + 参数"，由 `var/geo/regions.json` 的 `cold` 字段逐图层指定。

### 13.1 配置格式

```json
"cold": {
  "steps": ["canvas_gray", "canvas_locnorm", "canvas_chroma"],
  "span": 1090.0,
  "search_z": -3,
  "confirm_z": 0,
  "conf_min": 0.70,
  "ratio_min": 1.8
}
```

| 字段 | 含义 |
|---|---|
| `steps` | 依次执行的搜索步骤（见下表），候选合并后取最高分 |
| `span` | 该图层小地图的视野（米）——**逐图层不同**：地表 120、层岩地下 1090 |
| `search_z` | 冷启动搜索层级（模板落在 110–280 px 最好） |
| `confirm_z` | 可选，命中后在更细层级做一次精确认 |
| `conf_min` | 绝对置信度门槛 |
| `ratio_min` | **峰/次峰比值**门槛（比绝对分数更稳，地下靠它拒掉近似区域） |

### 13.2 可用步骤

| 步骤 | 做什么 | 适用 |
|---|---|---|
| `tiled_gray` | z=-4 陆地过滤 → z=-1 分块滑窗 → top-k → 精确认 | 地表（视野小、模板 80 px，必须分块才快） |
| `canvas_gray` | 按 `span` 选层级建整图画布，一次 FFT | 通用 |
| `canvas_locnorm` | 同上去掉局部明暗（σ=8 局部对比度归一化） | 3D 渲染 vs 平面插画差异大的图层 |
| `canvas_chroma` | 色度 `r/(r+g+b), g/(r+g+b)` 的 NCC | 色彩构成稳定、亮度不一致的图层 |

### 13.3 实测（真机，2026-12）

| 图层 | steps | span | 命中 | conf | 耗时 |
|---|---|---|---|---|---|
| teyvat（蒙德城） | `tiled_gray` | 120 m | ✔ | 0.817 | 5–8 s |
| chasm_underground（新位置） | `canvas_gray/locnorm/chroma` | 1090 m | ✔ | 0.772 | 4.8 s |
| chasm_underground（地下水泽） | 同上 | 1090 m | ✔ | 0.903 | 4.6 s |

> 地下小地图是**拉远 9 倍**的视野（1090 m ≈ 120 m × 9），按 120 m 找必然失败——
> 这是早期"地下怎么都匹配不上"的根因。

### 13.4 参考包与清单

- 参考包：`var/tiles-ref/<epoch>/<region_id>/z{level}/{x}_{y}`（离线，冷启动不再联网）
- 清单入库：`assets/ref/<region>.MANIFEST.json`（逐文件 sha256 + 整体 digest）
- 生成/校验：`python3 bench/ref_manifest.py --pack <dir> [--verify]`，
  也可 `sha256sum -c <dir>/checksums.sha256`
- 重建后比对清单即可确认参考包未漂移（站点瓦片可能更新）

## 14. 真机验收记录（2026-12，i7-1185G7 + RTX 5070 Ti eGPU）

### 14.1 验收矩阵

| 场景 | 判据 | 实测 | 结论 |
|---|---|---|---|
| 冷启动·地表（蒙德城） | <10 s、conf ≥0.6 | **0.817 / 5–8 s** | ✅ |
| 冷启动·地下（层岩，两处） | 同上 | **0.772 / 4.8 s**、**0.903 / 4.6 s**、**0.918 / 3.9 s** | ✅ |
| 跟踪·地表 | conf ≥0.65、无跳变 | 0.90–0.95，~160 ms/帧，20/20 命中 | ✅ |
| 跟踪·地下 | 同上 | 0.72–0.90，160–330 ms/帧，69/69、33/33 命中 | ✅ |
| 行走 30 s | 单步位移连续、0 跳变 | 中位 3 m、最大 8 m，总长 260 m | ✅ |
| 传送（地下↔地表往返） | 不得发出错误位置 | `stale` 停发 91 个采样，**0 次错位置**；到达后 5–7 s 恢复、conf 0.88 | ✅ |
| 窗口最小化 5 s | 不崩、不报错位置 | 197 采样 0 次 stale，位置不变（内容冻结且玩家未移动） | ✅ |
| 跟随视角（小地图旋转） | 必须拒答 | 游戏有此开关，但用户**决定不启用** | N/A（按配置不使用；若启用必须重测，存在报错位置风险） |

### 14.2 关键结论（供后续参考）

1. **地下小地图视野是地表的 9 倍**：1090 m（3.74 m/px）vs 地表 120 m（0.41 m/px）。
   拿 120 m 去搜地下必然失败——这是早期"地下怎么都匹配不上"的根因。
2. **灰度对地下不够**：同一位置灰度 NCC 0.63–0.77、色度 0.63–0.90，
   按区域不同取大者最好（所以 `steps` 里同时配 `canvas_gray/locnorm/chroma`）。
   调色/伽马/暗角都不是主因（实测均无改善），差异来自 3D 渲染与平面插画的**局部明暗**。
3. **站点地图边缘有空白占位瓦片**：z=-3 的窗口可能只有 2/4 有效，
   需要回退到 z=-1 精确认（已实现自适应）。
4. **换层必须清 `_last`**：否则重定位按"跟踪态"处理，不会尝试其它图层，
   传送回地表后会一直 degraded。
5. **采集 1 fps 足够**：跟踪态 1 帧 160–330 ms，2 fps 对结果没有提升，只增加功耗。

### 14.3 机器环境（过热防护）

`power-profiles-daemon` 被 mask，`auto-cpufreq`（EPP=performance、上限 3.4 GHz）
与 `cpu-guard`（开机重设 EPP/上限）负责频率策略——重启后若 ppd 被拉起会退回
`balanced + balance_performance`，表现为持续负载下降频甚至死机。

## 15. 运行环境排障记录（2026-12-14 晚，核显 Iris Xe + KWin Wayland）

当晚定位功能本身正常（见 §14），但游戏在本机反复卡死/崩溃。逐项排查结论如下，
供以后遇到同类症状时直接对照，不必重跑一遍。

### 15.1 症状与根因对照

| 症状 | 现场证据 | 根因 | 处理 |
|---|---|---|---|
| 登录/加载页卡死，CPU 空转 | 61 个线程 `WCHAN=ntsync_schedule` | Proton/CachyOS 的 **ntsync** 在 CEF（游戏内浏览器）初始化时死锁 | `blacklist ntsync`（已写入 `/etc/modprobe.d/`），全局回退 fsync |
| 画面冻结数秒后崩溃 | `dmesg`: `i915: GPU HANG: ecode 12:1:849...` | Intel 核显电源特性（PSR/FBC/DC/SAGV）唤醒时挂死 | GRUB 加 `i915.enable_psr=0 i915.enable_fbc=0 i915.enable_dc=0 i915.enable_sagv=0` |
| 游戏内反复 `EnetPingTimeout` → 重连 | `ss`：路径 MTU 1492（PPPoE），接口却是 1500；UDP 大包被静默丢弃 | **MTU 不匹配** | `nmcli c modify zzz 802-11-wireless.mtu 1492`（已持久化） |
| 仍在运行约 1 分钟后崩溃 | `output_log.txt` 栈全部落在 `mhypbase`（HoYoProtect 反作弊） | **未解决**：反作弊在 Wine 下的崩溃 | 见 15.3 |

### 15.2 已排除项（都有实测依据）

- **不是显卡性能/驱动版本**：Mesa 26.3.2 / Vulkan 1.4 已含原神相关 ANV 修复；关掉 i915 电源特性后 GPU hang 归零
- **不是 Proton 版本**：CachyOS-11.0、Valve Proton 11.0、GE-Proton11-17 **三者都崩**，栈相同
- **不是 ntsync**：模块彻底卸载（`/dev/ntsync` 不存在）后仍崩
- **不是焦点**：不切窗口、不失焦，照样 ~1 分钟崩（此前"切窗口必崩"是同一崩溃路径被更早触发）
- **不是网络代理**：mihomo-party 仅系统代理（7890/7891/7892），无 TUN 设备，游戏 UDP 不经过代理
- **不是无线省电**：`iwlwifi power_save=N`（已关闭）
- **不是 Windows 版本**：前缀为 Windows 10 Pro 19045

### 15.2b GPU hang 复现（2026-12-14 22:40）

加完 `psr/fbc/dc/sagv=0` 后仍复现**同一个 ecode**：

```
i915: Resetting rcs0 for preemption time out
i915: YuanShen.exe[...] context reset due to GPU hang
i915: GPU HANG: ecode 12:1:849fb6f1
```

结论：这四个是外围电源参数，**没打到根因**。根因按上游报告是 **RC6 → GuC 唤醒失败**，
而本内核已移除 `i915.enable_rc6`（`/sys/module/i915/parameters/` 里没有该项）。
待试（按顺序）：

1. **`i915.enable_guc=0`**（关 GuC submission，回退 execlists，绕开 GuC 路径）
2. **改用 Debian 稳定内核 `7.3.8`**（本机已装，开机菜单可选），排除自定义 RC 内核回归
3. 插 eGPU（NVIDIA）——单位环境从未复现

### 15.3 未解决：`mhypbase` 崩溃

现象：进入世界后约 60 秒，`output_log.txt` 只有一段 `mhypbase` 的栈，无 Unity 异常信息。
**社区定性**：与《绝区零》同源问题——`MHYPBase.dll` 的**竞态**，崩溃栈逐字相同
（`(mhypbase) ... SymGetSymFromAddr64 ...`）。CachyOS 论坛有人把 Proton 10/11.0-2/
Experimental/Hotfix/GE 11-7/DW 11.0-13/CachyOS 全试过，同样崩。
社区方案：① 用 strace 拖慢初始化（**在 Steam Runtime 容器下不可用**，实测游戏起不来，
且对运行中进程 ptrace 有被反作弊判定为调试器的风险）② 换旧版 `mhypbase.dll`
（有账号风险，不建议）。部分案例由服务端修复。
反作弊是黑盒，下一步可试（未验证）：

1. `PROTON_NO_NTSYNC=1` + GE-Proton11-17（CachyOS 补丁 + fsync 的组合尚未单独测过）
2. 换 `Proton - Experimental`（跟随 Valve 最新 bleeding-edge）
3. 用 eGPU（单位环境从未复现，说明与渲染路径相关）
4. 反馈给 GE-Proton / CachyOS issue 区，附 `output_log.txt` 的 `mhypbase` 栈

### 15.4 环境备忘

- 桌面：KWin **Wayland**（游戏经 XWayland）；X11 会话可用（`/usr/share/xsessions/plasmax11.desktop`）
- 核显：Iris Xe (TGL GT2, 0x9a49)，i915；无独显时 eGPU 不加载
- 电源：`auto-cpufreq`（EPP=performance，上限 3.4 GHz）+ `cpu-guard` 兜底，`power-profiles-daemon` 已 mask
- 网络：WiFi + PPPoE，路径 MTU **1492**

## 16. 小地图视野会随场景缩放（2026-12-15 实测，1920×1200）

办公室 eGPU + 1920×1200 窗口化下重新标定（profile `1920x1200-windowed`，ROI 59,15 218×218）。
在蒙德城外发现冷启动失败（conf 0.3–0.5），定位到**小地图的视野不是常量**：

| 场景 | 像素直径 | 实测 span | 依据 |
|---|---|---|---|
| 蒙德城内 | 218 px | **120 m** | span 扫描：120→0.805 @正确城内坐标；150/180/240/360 全 <0.46 |
| 蒙德城外（城东/低语森林） | 218 px | **360 m** | 120→0.575；360→0.703 @(1515,2807)；用户目视确认"出城门时地图自动缩小" |

（2560×1440 时小地图 291 px，城内也是 120 m。）

**引擎改动**：

- `_cold_tiles(gray, timings, span=120)` 接受 span；`_step_tiled_gray` 遍历
  `region.span_candidates` 全部 span，取最优；`_cold_start` 记录实际命中的 span
  （修掉被 `conf["span"]` 覆盖的 bug），accept 用命中的 span 作为跟踪起始 `_last_span`
- `_track`：当前 span 跟丢（conf < track_confidence_min）时，就近用其它 span 候选再试，
  命中即切换（`timings["track_span_switch"]`）→ 出城缩放时不必等整图重定位
- 模拟远距视野错配（把 `_last_span` 设 360 后在城内跟踪）→ 自切回 120，0.796 @ 760 ms

实测：城内冷启动 0.796 / 11.6 s（span 120）、跟踪 ~200 ms；野外冷启动 0.703 / 11.4 s（span 360）、
跟踪 181–373 ms。（上下班 eGPU/核显两套环境：核显昨晚有 i915 GPU hang 与反作弊崩，eGPU 稳定。）

**跟丢后的局部粗搜（2026-12-15）**

- 触发：跟踪连续失败达到 `track_fail_to_relocate`（3）→ `_on_hold` 清 `_last` 前记下
  `_last_hint`（上一位置）
- `_relocate_in_region` 在 tiles 冷启动前：若 `_last_hint` 在 → `_local_cold`（围绕 hint
  ±250 m，按 `span_candidates` 逐个在 z=-1 精搜，必须 ≥ `cold_conf_min` 才接受）
- 命中 → 直接恢复（实测 200 m 偏移场景：0.805 @ 268 ms），并自动记录命中 span；
  未命中 → 清 hint 回落全图冷启动（10–11 s）
- 因此：**走着走着小地图缩放**（位置变化在 ±250 m 内）走局部快路径；
  **传送到远方**（超出半径）自动走全图。实测偏 500 m：局部失败 → 全图 0.796 @ 11.1 s
- 单元测试：`tests/test_cold_pipeline.py::LocalColdSearchTest`（3 个）

### 16.1 往返方向验证（2026-12-15）

- 出城 120→360：3 帧 low_conf 后（span 切到 120 被拒 0.225）→ 局部粗搜接续 / span 切换；
  实测一次大步 169 m 后恢复
- 回城 360→120：5 帧 low_conf（两段 3+2），t=13.3 局部粗搜 0.823（span 360）接续，
  t=15.1 跟踪态自动切 span → 120，全程连续、无跳变、conf 中位 0.848
- 真站点（v3.yuanshen.site）回环：面板「跟随中」、绿点随走动移动、拖动暂停正常；
  偶发一次回城 23 s 降级（日志 track_fail×2 → degraded，未复现；用户接受该偶发）

## 17. 只在蒙德/璃月能定位 → teyvat bbox 漏了 tilesOffset（2026-12-15 修）

**现象**：换到须弥/枫丹/纳塔等区域冷启动失败（`ambiguous`），只有蒙德、璃月、层岩地下能定位。

**根因**：`canvas_bbox_frame` 把画布当成 px `0..size`，但站点瓦片层实际覆盖
**px ∈ [tilesOffset, tilesOffset+size]**（v3 源码 bounds 用 `-o+h-1e4 .. c-o+h+1e4`）。
teyvat 的 `tilesOffset=(-17408,-10240)`，于是 bbox 整体**偏东 13.8 km / 偏北**：

| | 旧 bbox（错） | 新 bbox |
|---|---|---|
| x | -2672 .. 20072 | **-15709 .. 7035** |
| y | -14719 .. 5219 | **-7051 .. 12888** |

**实测佐证**（twt702 瓦片 200 范围）：L12 x -36..21、y -18..30；L13 x -72..45、y -39..63。
旧 bbox 只覆盖到正象限的一部分（蒙德/璃月恰好在里面），西侧须弥等完全不在搜索范围。
先前的 G5 结论「tilesOffset 不参与换算」是错的（当时只测了 offset=0 的图层）。

**修复**：
- `geo.canvas_bbox_frame` 改为从 `tiles_offset` 起算；`tests/test_geo.py` 断言更新
- 重算 `var/geo/regions.json` 的 bbox（只有 teyvat 变了；其余 tiles_offset=0）
- 重下参考包：z=-1 **610 → 2359** 张，z=0 **2386 → 9411** 张（覆盖须弥/枫丹/纳塔等新区域）
- 陆地过滤画布 `var/ref/land_z-4.npz` 旧缓存按旧 bbox 生成，已删除；冷启动时按新 bbox 自动重建
  （重建那次冷启动会慢约 70 s，之后回到 5 s 左右）
- 217 Python 测试通过

## 18. 分层地图（空荧 overlay chunk）与每地区 span 参数（2026-12-15）

空荧 v3 的「分层地图」（室内/地下/天空）不在 `tiles_<code>` 里，而是 `webapp.json`
`plugins[*].overlayConfig` 的 **chunk 单图**：

- `urlTemplate`: `https://tiles.yuanshen.site/d/underground/<ver>/{{chunkValue}}.png`（302 到 minio）
- `overlays[].children[].chunks[] = {value, bounds: [[lat,lng],[lat,lng]]}`
  - bounds 与站点 `lat=x/k0, lng=-y/k0` 同套；图片左上角 = (min lat, min lng)
  - 图片敞口：有的 1 m/px（矿区 3101 520×452），有的 1.5 m/px（远古圣山 Volcano_01 1292×1564）
- 共 **436 chunk / 26 插件**；下载失败的 34 个以枫丹占位项为主
- 图片为 **RGBA，alpha=0 是透明背景**（Volcano 65%、矿区 36%）——站点/游戏里这片“背景”
  是天空或云，**颜色/风格随时间与地图都不同，不能用来匹配**，只能比 alpha>0 的岛/建筑

### 构建与接入

- `bench/build_layered.py`：解析 webapp.json → 下载 chunk（缓存在 `var/tmp/layered/`）→
  按 bounds 换算 frame 并栅格化为 z=-1 / z=0 的 256 px 参考瓦片 → 写进
  `var/tiles-ref/<epoch>/<rid>/` → 追加 `var/geo/regions.json`
  （`layered_<插件>`，`cold.layered=true`；最终合并成 **`layered_all`**，其余个体层 enabled=false）
- `engine._cold_tiles`：按图层取参考包（`_ref_for`）；`layered` 图层跳过陆地过滤、窗口允许只有 1 张瓦片
- `engine._try_other_region`：layered 图层优先排序；逐 span 候选跑 `_cold_tiles`；
  达到阈值（`cold.conf_min`）早停；命中后 break 并回写命中 span
- `_accept` 把 span 按图层记到 `var/geo/last_span.txt`（跨重启；无 `_last_span` 时优先生效）

### 实测命中的区域（`bench/span_probe.py` → `var/geo/span_params.json`）

| 地区 | span | conf |
|---|---|---|
| 克什尼克矿区（chunk 3101） | 180 | 0.851 |
| 新基捷城（chunk 2901/2904） | 120 | 0.852 |
| 古鳞者空窟（chunk 4001） | 180 | 0.603（视野部分在 chunk 外，偏低） |
| 远古圣山地上（Volcano_01） | — | 未匹配上 |

**span 是地区参数，逐区实测**；目前 `span_params.json` 只是记账，引擎还用
`layered_all.span_candidates=[180,150,200,120,360,30]` 逐档试。以后表填完整后按表查。

### 已知问题

- **远古圣山（天空/浮岛）不匹配**：该处小地图是半透明浮岛叠在天空上（发白/发淡），
  与站点 chunk 实色图不同；纯灰度 NCC 0.53，带 alpha 窗口掩膜的 masked NCC 最高 ~0.71 仍无单峰。
  以后可试 locnorm / 边缘匹配（都要带 alpha 掩膜）；且须排除掩膜像素过少导致的 1.0 假峰
- 端到端冷启动仍偏慢：teyvat 冷启动 ~24 s（两个 span 各 ~12 s）+ `_try_other_region` ~13 s
  （已做：内存瓦片缓存 2048、span 早停、`other_regions_budget_s=25s`）
- `span_probe.py` 在 layered_all（bbox 大）上扫 14 档需 ~4 分钟
