# AI Vocal Tuning Engine —— 从"按规则画线"到"分析 → 决策 → 写入 → 渲染 → 复验"

> **2026-12-24 真机验证已补**：见 `真实环境验证记录.md`。真实 SV2 2.3.1 上跑通读状态→备份→写入→回读→渲染→重提 F0 的闭环（note5 响应 99.94%）；真实人声暴露内建 YIN 高音段离群，初版全量计划未通过自检故未写入；其后经稳健化优化 natural_pop 真实切片 plannedPass=true、五风格全 PASS（仍 planned_only）；并发现修复了 restore 误重建 pitch point 的 bug。下文 §1 的"尚未执行"是初版状态，以该记录为准。

> 版本 1.0.0。主入口：`tools/vocal_tune.py`（Python 分析/决策/曲线/评估）+
> 桥的 `sv_pitch_state` / `sv_tune_apply` / `sv_pitch_restore` / `sv_pitch_backups`。
> 旧的 `auto_pitch` 保留为**基础规则模块**，不再是主调音引擎。

---

## 1. 先说实话：哪些验证做了，哪些没做

| 项目 | 状态 | 证据 / 边界 |
|---|---|---|
| F0 提取、置信度、无声/气声门限、孤立八度修复 | ✅ 离线测试 | `tools/test_vocal_tune.py` 用**合成谐波/噪声信号**验证数值性质（不是真唱歌手录音） |
| 颤音 / 滑音 / 漂移 / 抖动 / 异常点特征 | ✅ 离线测试 | 合成包络的速率/深度/单调性断言 |
| 参考模式：偏移对齐、逐音分类、部分修正、保留颤音与滑入 | ✅ 离线测试 | 合成"演唱"WAV（已知故意唱偏 -55c / -82c、scoop、vibrato、气声音符）端到端 |
| 无原唱模式：五套风格、上下文自适应参数、连续曲线 | ✅ 离线测试 | 合成 MIDI 布局；逐音参数来自风格**区间**与上下文哈希，不是固定模板 |
| 桥写入 / 确认门 / 备份 / 回读 / 恢复 | ✅ 离线假宿主 | `harness.mjs` 测试 48/49，共 72 条断言；**不是 SV2 真机** |
| 渲染闭环控制器 | ✅ 仅测试替身 | `closed_loop` 用模拟渲染器证明"误差→修正→收敛"；结果明确标 `simulated_render`，`renderVerified=false` |
| **真实 SV2 渲染验证** | ⛔ 尚未执行 | 当前开发环境没有运行中的 SV2 桥、没有用户授权音频与工程、没有导出渲染；**不得声称已通过真机听感/渲染验证** |
| 可选神经 F0 后端（RMVPE/CREPE/Parselmouth/librosa） | ⚠️ 仅适配器 | 本机未安装这些依赖；只有内置 YIN 被测试覆盖 |

`verify-render` 只有喂入**真实渲染导出的 WAV** 才会把 `verificationMode` 写成 `real_render`；计划阶段的指标永远是 `planned_only`。

---

## 2. 架构

```
原唱 WAV ─┐                         ┌─ 参考模式：对齐 → 逐音分析 → 保留/修正决策 ─┐
          ├─ audio.py → f0.py ─────┤                                                ├─ curves.py → TunePlan
SV2 音符 ─┤   (内置 YIN 或可选后端) └─ 独立模式：MIDI/节奏/间隔 → 逐音表现参数设计 ─┘   (同一决策/曲线核心)
          │                                                                              │
          └─ analysis.py（偏移/逐音起止、稳定段、偏差、颤音、滑音、漂移、异常）          ├─ pitchControl：绝对 MIDI 曲线
                                                                                         └─ pitchDelta：相对音分覆盖
TunePlan JSON ──► sv_tune_apply(dryRun 默认 true) ──► SV2 桥写前备份 → 写入 → 逐点回读
                                                               │
SV2 渲染导出 WAV ──► verify-render（重新提 F0）──► 前后指标 + 迭代修正建议/反馈计划
```

| 文件 | 职责 |
|---|---|
| `tools/vocal_tune/audio.py` | WAV 读取（16/24/32 PCM、32/64 float、多声道混单）、带限重采样、高通、RMS 包络 |
| `f0.py` | 内置 YIN（CMNDF 定窗相关 + 抛物线细化 + 置信度 + 孤立八度修复）；可选后端惰性适配器 |
| `features.py` | 有声段、平滑、去尖峰、线性漂移、最小二乘正弦颤音拟合、滑音单调性、抖动 RMS、轨迹摘要 |
| `analysis.py` | 全局偏移/速度比例搜索；逐音窗口、实际起止、稳定段、偏差、音头/音尾滑音、气声/低置信处理 |
| `decision.py` | 共享决策层：分类（in_tune / detune / unvoiced_uncertain / octave_uncertain…）与修正强度；独立模式的逐音自适应参数设计 |
| `curves.py` | 连续轮廓合成/参考映射、边界平滑桥、RDP + 最大间隔约束的控制点简化 |
| `styles.py` | 五套风格**参数区间**与决策倾向 |
| `policy.py` | AI 高层策略 JSON 白名单校验；禁止任何原始音高/曲线字段 |
| `evaluation.py` | 前后音准、连续性、颤音/滑音保留、抖动、渲染对比 |
| `report.py` | 无依赖 SVG 轮廓图 + HTML 报告 |
| `engine.py` | 两种模式编排、`verify_render`、`apply_render_feedback`、`closed_loop` |
| `plugin/sv/DSHBridge.lua` | 新增 `get_pitch_state` / `apply_tuning_plan` / `restore_pitch_backup` / `list_pitch_backups` |
| `plugin/index.js` | 新增 `sv_pitch_state` / `sv_tune_apply` / `sv_pitch_restore` / `sv_pitch_backups` 工具与提示词纪律 |

---

## 3. F0 后端选型

| 方案 | 准确性/抗伴奏 | 速度/资源 | 依赖/部署 | 许可证 | 本项目的取舍 |
|---|---|---|---|---|---|
| 内置 YIN（numpy） | 干净人声干声好；全混伴奏易受干扰 | 快、CPU 轻、无模型 | 仅 numpy/scipy | 本项目 MIT 代码 | **默认**：离线可测、零大依赖；只承诺干声/较干净输入 |
| RMVPE | 论文面向复音/复杂伴奏，实践中对人声 F0 鲁棒；适合全混 | 神经推理，CPU 可跑但比 YIN 慢；需权重 | torch + 模型权重，体积大 | Apache-2.0（仓库元数据已核） | **推荐的选装生产后端**：有伴奏/全混时用；适配器在，本机未装未真测 |
| CREPE / torchcrepe | 单音高精度好，对噪声稳健；复音/伴奏不如 RMVPE | 更重、更慢（尤其 CPU） | torch + 首次下载权重 | CREPE MIT / torchcrepe MIT（PyPI 元数据） | 选装备选/交叉验证，不默认安装 |
| Parselmouth (Praat) | 经典语音 F0，稳健、适合辅助验证 | 快、轻 | praat-parselmouth | **GPLv3+**（PyPI 元数据） | 只作为可选对照；GPL 传染性需在分发前评估，不随包捆绑 |
| librosa.pyin | HMM 平滑，较准但慢；可作独立复核 | 中慢 | librosa + numba/scipy 等 | ISC（仓库元数据） | 选装对照；不默认安装 |

结论：**默认内置 YIN**（可控、可离线验证）；**遇到完整伴奏/复杂混音时优先选装 RMVPE**，CREPE 作备选，Parselmouth/librosa 作辅助验证。不无条件安装任何大模型。

> 参考：RMVPE https://github.com/Dream-High/RMVPE · 论文 https://arxiv.org/abs/2306.15412 · CREPE https://github.com/marl/crepe

---

## 4. 分析模块输出与边界处理

`analyze` 输出：帧级时间戳、F0(Hz)、置信度、有声标记、MIDI cents；`analysis.json` 另含有声段趋势、颤音(速率/深度/周期数/R²/置信度)、音头/音尾滑音、抖动与异常点。逐音分析还给出实际起止、稳定段、偏差、分类与依据。

- **无声/静音**：RMS 自适应门限 → 不发声，F0 记 0，置信度低。
- **呼吸/气声/清辅音**：CMNDF 周期度差 → 置信度低 → 不作有效音高；逐音落入 `unvoiced_uncertain`，参考模式该音回退到独立模式的表达设计。
- **八度错误**：孤立帧（邻居一致而本帧差整数八度）修复；真正的持续八度变化保留。逐音偏差接近 ±1200/±2400c 标 `octave_uncertain`，**不修正**，提示先查对齐/提取。
- **F0 突变/尖峰**：中值残差阈值找孤立尖峰，从轮廓中剔除并记异常；真正的持续跳进不删。
- **颤音 vs 抖动**：4–8.5Hz 正弦最小二乘拟合 + 周期数 + R²/谱集中度；抖动是去趋势后高频残差 RMS。颤音不会被当成跑调抹平。
- **伴奏干扰**：内置 YIN 不宣称解决复音；请用 RMVPE 后端或人声干声。

---

## 5. 参考模式：对齐、逐音决策与保留

1. **全局对齐**：对有声高置信帧，按候选偏移/速度比例映射到工程时间，落在目标音上且音高接近的音符按置信度加权投票；粗扫后细化。错误偏移会让帧落到别的音上，得分骤降。逐音再把原唱**实际起止**线性映射到目标音符时间窗。
2. **逐音测量**：稳定段用鲁棒中位数；音头/音尾滑音用单调性与幅度检测；颤音在稳定段拟合；漂移用线性斜率/R²；慢速中段来回偏移可标 `expressive_bend`。
3. **分类**：`in_tune`（在风格容差内，仅极小中心化或不动）· `detune`（超出容差，按置信度与风格只修正一部分）· `octave_uncertain`（不修）· `unvoiced_uncertain`（回退独立表达）。
4. **保留机制**：修正量是**每音一个平滑中心偏移**（跨音边界高斯过渡），叠加在去噪后的原唱轮廓上。因此：
   - 颤音、scoop/fall、滑入、漂移的**形状与相对起伏**保留，只移动中心；
   - 不是把原唱 F0 原样复制：去尖峰/轻度平滑，跑调音只按比例拉回，气声/低置信音改用独立表达；
   - 相邻音边界若出现瞬时音高台阶，用约 ±12ms 的平滑过渡桥接，避免不连续。
5. **两种输出**：
   - `pitch_control`：完整绝对目标轮廓（MIDI），供 `PitchControlCurve` 使用（替代式）；
   - `pitch_delta`：参考模式下只是**修正包络**（相对音分），供 `pitchDelta` 叠加在 SV2 自己的演唱上，保守、非破坏音符。

每个音/修改点可追溯：`classification`、`deviationCents`、`correctionStrength`、`correctionCents`、`reason`、`decisionConfidence`、`flags`（vibrato/glide_*/natural_drift/portamento/expressive_bend/jitter/anomaly_spikes/octave_uncertain…），独立模式每条 modification 都有 `reason/basis/confidence`。

---

## 6. 独立模式：参数区间 + 上下文，不是固定模板

风格：`natural_pop` 自然流行 · `jpop` 日系流行 · `anime` 动漫歌曲 · `ballad` 抒情 · `electropop` 电子流行。

每个音的颤音深度/速率/进入时机/渐入渐出、scoop 或 portamento 的幅度与时长、长音漂移、句尾 release fall、慢速 humanize 都从**风格区间**内抽取，抽取键包含模式/音序号/音高/起始/时值，因此同一首歌不同音不同；并受上下文调制：

- 只有够长的音才可能有颤音（各风格最短 0.48–0.80s），颤音延迟进入、渐入渐出，不是全曲统一幅度；
- 连奏且有音程 → 从上一音方向滑入的 portamento（上行从下方、下行从上方），大跳更明显；休止后重新起音 → 向上 scoop；
- 句尾/休止前 → 小 release fall；长音 → 小幅慢漂移（随旋律方向/哈希），低频 humanize（<1.5Hz，幅度小），不制造高频抖动；
- 每个音的修改列表含 `type/startSec/endSec/参数/reason/basis/confidence`。

`pitch_control` 是完整绝对轮廓；`pitch_delta` 是该模式下相对 MIDI 的表达偏移（因为默认 SV2 基础是平直音高）。

---

## 7. AI 策略层（LLM 不产生音高数据）

AI 的输入是算法输出的逐音分析/评估指标，输出只能是**受校验的决策 JSON**（示例 `docs/ai-policy.example.json`）：

```json
{
  "style": "ballad",
  "global": { "correctionStrengthScale": 0.9, "expressionScale": 1.05 },
  "notes": [
    { "index": 3, "action": "preserve", "reason": "句尾哭腔式下滑是有意表达，不修" },
    { "index": 7, "action": "gentler", "correctionScale": 0.7, "reason": "长音稳定但置信度一般" }
  ],
  "renderReview": { "decision": "refine", "focusNoteIndices": [7], "correctionScale": 0.8, "reason": "渲染后该音仍偏低" }
}
```

白名单字段：`style`、`global.{correctionStrengthScale 0.25–1.25, expressionScale 0–1.5, maxCorrectionCents 10–250}`、`notes[].{index, action: auto|preserve|correct|gentler|stronger, correctionScale 0–1.5, expressionScale 0–1.5, confidence 0–1, reason≤500}`、`renderReview.{decision: accept|refine, focusNoteIndices, correctionScale, expressionScale, reason}`。

**任何** `pitch/hz/f0/cents/pitchDelta/pitchControl/points/curve/values/…` 字段、未知字段、越界数值、不存在的音序号、重复音序号都会使整个策略被拒（`PolicyError`），不会静默忽略。AI 只能缩放/保留/选择风格，最终每个音高采样仍由 DSP 核心计算。

用法：`vocal_tune.py tune ... --ai-policy policy.json`。`renderReview` 记录 AI 对渲染结果的复查决定；确定性残差反馈由 `apply_render_feedback` 计算。

---

## 8. 桥端写入安全协议

旧 `write_pit` 保留兼容（默认清空已有曲线），**AI 计划不要直接走它**。新 `apply_tuning_plan`：

1. **默认 dry-run**：`dryRun` 缺省/true 时只校验并返回计划/点数，不写宿主、不占备份。
2. **已有曲线确认门**：若 `pitchControl` 要写而本组已有 `PitchControlCurve`：dry-run 返回 `blocked:true, requiresConfirmation:true`；真实写入直接拒绝 `EXISTING_PITCH_CURVE`，除非显式 `allowReplaceExisting:true`（必须来自用户明确授权）。
3. **先校验后碰宿主**：数组/有限数/时间非负/不重复/音分 ±1200/MIDI 0–127/点数上限 30000 全在写入前验完。
4. **写前备份**：`svdsh-pitch-backups-sv.json`（最近 8 份）保存原全部 PitchControlCurve 的锚点/音高/点，以及 pitchDelta 在所有将写入位置（含首尾外沿基线）的当前值。备份写失败 ⇒ 拒绝写。
5. **写入**：`newUndoRecord`；经授权先删旧控制曲线再建一条新曲线（锚点=首点，点值=相对锚点 blick/半音）；pitchDelta 先写外沿基线闭合，再逐点 `add`。
6. **逐点回读**：PitchControlCurve 比较条数、点数、绝对时间/音高误差；pitchDelta 在每个写入位置与基线读回比较。`verified:true` 仅表示回读一致。
7. **恢复**：`restore_pitch_backup {id?}` 按备份组 UUID 全局找组。PitchControlCurve 可精确重建。**pitchDelta 没有删点 API**：恢复是把记录位置写回原值（逐点值一致），新增控制点结构无法删除；要结构级完全撤销请让用户在 SV2 按 Ctrl+Z。返回里明确写出这一限制。

---

## 9. 渲染验证闭环

```
分析 → 决策/曲线 → dry-run → 授权写入 SV2 → 回读 verified → 用户在 SV2 渲染导出 WAV
   → vocal_tune.py verify-render 重新提 F0 → 与计划目标逐帧/逐音比较
   → 残差超阈值：生成 refined plan（apply_render_feedback）→ 用户确认后再写 → 再渲染
```

- `tune` 输出永远 `renderVerified:false, verificationMode:"planned_only"`；评估计划轮廓的音准、连续性(相邻 10ms 步进/跳变数)、粗糙度、颤音/滑音保留、修正改善/误伤计数。
- `verify-render --plan plan.json --wav rendered.wav` 用真实导出 WAV 提取 F0，对比计划目标，输出中位/P90/最大绝对误差、±容差内比例、逐音残差；`renderVerified` 由阈值判定。可选 `--refined-plan next.json` 把逐音残差折回计划。
- 库函数 `closed_loop(plan, render_fn, …)` 做多轮迭代；**真实 SV2 渲染不在 Python 进程内**（脚本 API 无音频 I/O），必须由用户导出 WAV。测试里的模拟渲染器结果标 `simulated_render`，永不当作真机证据。

---

## 10. 安装与命令

依赖：Python 3.10+、`numpy`、`scipy`（轻量，必需）；可选后端见 §3，不默认安装。

```powershell
python -m pip install -r tools/requirements-vocal-tune.txt
```

SV2 工程侧：让助手调用 `get_layout {scope:"group"}`（或 `get_notes`），把返回 JSON 原样保存为 `layout.json`；BPM 用 `--bpm`（或 layout 里的 `bpm`，默认 120）。

```powershell
# 只分析原唱人声
python tools/vocal_tune.py analyze --wav vocal.wav --out-dir out/analysis

# 模式 B：无原唱独立调音（只产出计划与报告，不改工程）
python tools/vocal_tune.py tune --mode solo --layout layout.json --bpm 96 --style ballad --out-dir out/solo

# 模式 A：有原唱参考（干声优先；完整伴奏建议 --backend rmvpe）
python tools/vocal_tune.py tune --mode reference --layout layout.json --bpm 96 --wav vocal.wav --style natural_pop --out-dir out/ref
# 可选：--ai-policy policy.json / --backend ... / --offset 秒 / --tempo-scales 0.99,1.0,1.01

# 真实渲染后复验（只有这一步成功才可对外说"渲染验证通过"）
python tools/vocal_tune.py verify-render --plan out/ref/tuning-plan.json --wav rendered.wav --out-dir out/ref --refined-plan out/ref/refined-plan.json

python tools/vocal_tune.py styles
python tools/vocal_tune.py backends
```

输出目录：`tuning-plan.json`（含 `pitch_control` / `pitch_delta` / 逐音决策/指标/元数据）、`metrics.json`、`report.svg`、`report.html`。

写入：把计划里的 `pitch_control` → 工具参数 `pitchControl`（字段 `atQuarter,pitch` 同名）；`pitch_delta` → `pitchDelta`（`atQuarter,cents` 同名）。先 `sv_pitch_state`，再 `sv_tune_apply` 默认 dry-run；用户同意后 `dryRun:false`。有已有曲线时未经明确授权不要传 `allowReplaceExisting`。

---

## 11. 测试与已知限制

```powershell
python tools/test_vocal_tune.py            # 42 项 Python 测试（合成信号，明确非真机）
cd tools; node harness.mjs                 # 50 项桥测试（假宿主），含新增 48/49
node check-lua.mjs ../plugin/sv/DSHBridge.lua ../plugin/sv/DSHPanel.js
node check-plugin.mjs
node plugin-tests.mjs
```

已知限制（如实记录）：

- **没有真实 SV2 渲染/听感验证**：本仓库当前只证明了算法在合成夹具上的数值性质、桥在假宿主上的 API 语义；真实宿主上的 `getPoints/setPoints` 大规模点数上限、渲染后曲线插值形态、听感是否自然，必须用真实工程验证。SV1→SV2 转换坏曲线（窄尖峰+振铃）应先用 `sv_pitch_state` 发现，不要把它当参考。
- 内置 YIN 不适合强伴奏；完整混音请装 RMVPE（未随包测试）。
- 自动化恢复非结构级（见 §8.7）。
- 离线 harness 的 fengari 整数是 32 位：超过约 3 拍的 blick 乘积在测试里会回绕，新桥测试只覆盖短位置；真机 Lua 是 64 位。
- `get_computed {kind:"pitch"}` 不反映自动化曲线；渲染验证只能靠导出 WAV 重新提取。
- AI 策略校验保证"不编造音高"，但不替代用户对风格/听感的最终判断。
