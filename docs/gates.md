# 实测门（Implementation Gates）

> 版本 v0.5 草案 · 2026-12-12
>
> 本文件把「需要真实数据才能定的数」从规范的**前置条件**改成**实现期的判定门**：
> 规范给出结构、默认值与判据；数值以现场实测为准，判定结果回填规范（并升小版本）。
> 这样 M1/M2 不会被"先测出某个数"卡住，也不会让实现者按猜测悄悄改行为。

## 0. 规则

1. 每个门有唯一编号 `G*`，对应一个或一组 `q-*`（open-questions.md）。
2. 门有三个属性：**判定点**（在哪个里程碑、哪条命令/哪段代码处判）、**判据**（怎么算通过）、
   **现场处置**（判定不通过时运行期怎么退化，不需要改代码）。
3. **门不阻塞开发**：默认值先跑起来，到判定点再收紧；只有"阻塞级"标记的门会挡住对应里程碑的验收。
4. 判定完成后必须做三件事，缺一不算关闭：
   - 更新 `open-questions.md` 的结论与状态
   - 回填本表「回填位置」列出的章节（**只改数值/阈值，不改结构**）
   - 提交信息带 `spec: gate G3` 这样的标签，并升规范小版本
5. 判定结果与默认值冲突时，**先改运行期默认值（配置/profile/表），再改文档**；
   不允许只改文档不改默认值（那会让文档与行为脱节）。
6. 一个门若长期判不出来（> 2 个里程碑），降级为"已知限制"，写进 README 的「已知限制」段。

## 1. 门清单

| 门 | 问题 | 判定点 | 判据 | 现场处置（不通过时） | 回填位置 | 阻塞 |
|---|---|---|---|---|---|---|
| **G1** | q-4 `k₀` 尺度 | M2，首次在已知锚点静止 30 s 后 | 留出锚点误差 ≤ 10 m；与 0.7489 偏差 ≤ 0.5% | 按 region 记修正系数 `k_scale`（写进 `regions.json`，不硬编码）；`verified.v1=false` 时 10 m 判据只作"局部" | geo.md §1.5 / §6.2；regions.json | 阻塞 M2 验收 |
| **G2** | q-1 方向检测阈值 | M1：`calibrate` 只记录 `rotation_mode`；M2：定位接入后用角度扫描判定 | 0° 分数 ≥ 0.6 且领先其它角度 ≥ 0.05 | 调 `rotation_margin`/角度步长；仍不可靠则默认 `rotation_check = assume_fixed` + 每 10 min 警告 | localization.md §3.2 / §10 | 否 |
| **G3** | q-3 span 实测 | M2，每个场景（野外/城区/地下/渊下宫/活动图）各 20 帧 | 该场景最优 span 的 NCC 显著高于其它候选（≥ 0.05） | 回填该 region 的 `span_candidates`（允许 180/240/480 等未列值） | localization.md §4.1；regions.json | 阻塞 M2 的"两档都命中"判据 |
| **G4** | q-2 重叠可分性（V5） | M2 末，地表/地下各 20 帧 | 同层 NCC − 异层 NCC ≥ 0.10 | 收紧 `region_strong_margin`，主判据退化为几何连续性（§7.3 第 2 级）；仍不行则该区标记"仅连续性可用" | localization.md §7.3；geo.md §6.2 V5 | 否（有兜底） |
| **G5** | q-6 `tilesOffset` 语义 | M1，`calibrate --geo` 首次运行 | 3 个瓦片边界地标误差 ≤ 1 px | 修正 geo.md §3.1 的瓦片→画布公式与生成器（**这是唯一允许改结构的门**，改完需重跑 G1） | geo.md §1.2 / §3.1 | 阻塞 M2 的坐标正确性 |
| **G6** | q-5 层级范围 | M1/M2，瓦片探测（geo.md §2.4） | 每 region 的 `zoom_range` 与探测结果一致 | 更新 `zoom_range`；`z_coarse/z_mid/z_fine` 若越界则整体平移 | geo.md §3.3；regions.json | 否 |
| **G7** | q-7 窗口类名 | ✅ 2026-12-12（M1，真实游戏窗口） | 默认正则能命中 | 实测 `WM_CLASS=steam_app_4064397919`、标题为空 → 默认正则改为 `(?i)(yuan.?shen\|genshin\|steam_app_)` | capture.md §3；interfaces.md §7.2 | ~~阻塞 M1~~ 已关闭 |
| **G8** | q-8 Wayland 深度 | M1（尝试）/ M4（承诺） | 能取到整屏帧并裁 ROI | 支持矩阵降级为"仅整屏共享"；不做窗口级承诺 | requirements.md §5.1；capture.md §4.2 | 否 |
| **G9** | q-9 numpy FFT 性能 | M2，500 帧回放基准 | 跟踪态 p95 ≤ 120 ms、重定位 ≤ 330 ms | 依次：降 `drift_check_s` → 降 `coarse_topk` → 降 fps → 引 OpenCV（D6 改） | localization.md §9 / D6 | 阻塞 NFR-1/NFR-4 |
| **G10** | q-14/q-15 ROI 外推 | 🟡 2026-12-12：1440p 已实测（偏差 ≤1 px）；1080p/4K/21:9 待测 | 候选 ROI 与实测偏差 ≤ 4 px | 只改候选生成公式（默认仍要用户确认）；多屏混合 DPI 降级为"必须手选" | capture.md §5.2；requirements.md §5.2 | 否 |
| **G11** | q-13 `base1` 用途 | M2，瓦片探测 + 内容比对 | base1 与 base0 同位置内容/偏移一致（则纯冗余）或明确差异 | 纯冗余 → 保持 `enabled:false`；有差异 → 启用并按 region 拆分，重跑 G1 | geo.md §2.2；regions.json | 否 |
| **G12** | q-10 合规表述 | 发布前（非技术门） | README 有免责声明与"不做自动化"边界；引用协议原文 | 补文档，不动代码 | README「风险与合规」 | 阻塞发布 |
| **G13** | q-11 自适应掩膜收益 | M2 末，密集图标回放 | 开/关对比：误匹配 ↓ ≥ 80% 且耗时增幅 ≤ 30% | 不达标就保持默认关闭，写进「已知限制」 | capture.md §6；localization.md §10 | 否 |

## 2. 运行时自检优先于离线标定

凡是"能自己测出来"的量，实现要**优先在运行期自检并降级**，而不是等人去标定：

| 量 | 运行时自检 | 自检失败时 |
|---|---|---|
| 方向锁定 | 每 30 s 25 角度扫描（localization.md §3.2） | 停发 + 提示设置路径（或 `assume_fixed`） |
| 缩放档 | 候选 span 各跑一次，取峰值（§4.2） | 记 `locate.regime_unknown`，保持旧值 |
| 地图层 | 候选 region 分数 + 连续性（§7.3） | 保持已确认 region，30 s 后提示 |
| 投影/CRS | 适配器 ≥5 点校验（geo.md §7） | 自禁用 + `adapter.degenerate_projection` |
| 瓦片可用性 | `tile_nowait` 未命中计数 + 探测（geo.md §2.4） | `enabled:false` / 降级到已有层 |
| 帧尺寸/ROI | 每帧与 profile 比对（capture.md §5.3） | `capture.mismatch` → `misconfigured` |
| 比例偏差 | 已知锚点残差（G1） | 标 `verified.v1=false`，10 m 判据降级为局部 |

这条原则也是 D19 的一部分：**规范不假设"世界是对的"，而是假设"世界会变，自己能看出来"**。

## 3. 判定记录模板

判定完成后在 `open-questions.md` 对应条目下追加：

```md
- **判定（G3，2026-12-20，M2）**：野外 360 m、城区 120 m、地下 180 m；
  证据：`fixtures/replay/standing-*` 的 NCC 表（附 `bench/ncc_span.csv`）；
  回填：localization.md §4.1 表、regions.json 的 `span_candidates`；
  影响：无结构变更，仅数值。
```

## 4. 与里程碑的关系

| 里程碑 | 必须先关闭的门 | 可以带进下一里程碑的门 |
|---|---|---|
| M1 | G7、G10（G5 若已跑 `calibrate --geo`） | G2、G8 |
| M2 | G1、G3、G5、G6、G9 | G4、G11、G13 |
| M3 | G12 | G4（若仍未定，转"已知限制"） |

门未关闭时，对应判据在测试里标记 `xfail(strict=False)` 并在报告中单列，**不得**悄悄放宽阈值。
