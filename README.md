# sv2-dsh-bridge · AI Vocal Tuning Engine

**把 Synthesizer V Studio 2 接进 DeepSeek Harness —— 让 AI 助手直接读写工程、调参、审歌词；1.0.0 起升级为能分析演唱、判断音准、设计表现并通过渲染回读验证的 AI 调音系统。**

[![CI](https://github.com/valing1837/sv2-dsh-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/valing1837/sv2-dsh-bridge/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Ops](https://img.shields.io/badge/ops-51-blue.svg)](plugin/sv/DSHBridge.lua)
[![Tests](https://img.shields.io/badge/tests-50%2F50-brightgreen.svg)](tools/harness.mjs)
[![Mutants](https://img.shields.io/badge/mutants-73%2F73%20caught-brightgreen.svg)](tools/check-mutants.mjs)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](tools/requirements-vocal-tune.txt)
[![Node](https://img.shields.io/badge/Node.js-20%2B-5FA04E?logo=node.js&logoColor=white)](tools/package.json)

> **English TL;DR** — sv2-dsh-bridge connects Synthesizer V Studio 2 to DeepSeek Harness (or any file-channel client) and ships the **AI Vocal Tuning Engine**: reference / solo pitch analysis, style- and policy-driven contour planning, dry-run + backup + read-back writes, and render-verified tuning. MIT licensed. Documentation is mainly in Chinese — start with the map below.

## 文档导航

| 想做什么 | 看哪里 |
|---|---|
| 第一次用 / 安装部署 | 本文「快速开始」 |
| 给一首歌调音（标准作业程序） | [docs/全参流程.md](docs/全参流程.md) |
| 了解 AI Vocal Tuning Engine 架构、F0 选型、策略契约 | [docs/AI调音引擎.md](docs/AI调音引擎.md) |
| 真机调音经验、参数速查、踩坑 | [docs/调音经验.md](docs/调音经验.md) |
| 真实环境验证与三首歌的调音实录 | [docs/真实环境验证记录.md](docs/真实环境验证记录.md) · [梦回还](docs/梦回还-真实调音记录-2026-12-24.md) · [太委屈](docs/太委屈-真实调音记录-2026-12-24.md) · [君へとRefrain](docs/君へとRefrain-真实调音记录-2026-12-24.md) |
| 全部文档索引 | [docs/README.md](docs/README.md) |
| 参与贡献 | [CONTRIBUTING.md](CONTRIBUTING.md) · [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) |


---

## AI Vocal Tuning Engine（1.0.0 核心升级）

旧版 `auto_pitch` 只是固定模板的规则式微表情，历史上两次听感失败（固定幅度/时机的句尾下滑、大跳滑入，以及把原唱采成稀疏控制点交给三次插值产生振铃）。1.0.0 不再把它当主引擎，而是新增一套**分析 → 决策 → 曲线计划 → 安全写入 → 回读 → 真实渲染复验**的系统：

| 模式 | 输入 | 做什么 |
|---|---|---|
| **A 参考模式** `--mode reference` | SV2 工程音符 + 原唱 WAV（干声最佳；完整伴奏建议可选 RMVPE 后端） | 定窗 YIN 提 F0/置信度 → 全局偏移/速度对齐 → 逐音测实际起止/稳定段/偏差/颤音/滑音/漂移 → 区分真跑调与有意表现 → 只对中心做比例修正，保留颤音/滑入/音尾形状；气声/低置信音回退到独立表达 |
| **B 独立模式** `--mode solo` | SV2 工程音符（MIDI/节奏/间隔） | 共享同一决策/曲线核心，按五套风格（自然流行/日系流行/动漫/抒情/电子流行）的**参数区间** + 音符时长/音程/连奏/句尾/旋律方向上下文，逐音设计颤音（延迟进入+渐入渐出）、scoop/portamento、慢漂移、句尾落、低频 humanize |

- **Python 核心** `tools/vocal_tune/`：`audio.py` · `f0.py` · `features.py` · `analysis.py` · `decision.py` · `curves.py` · `styles.py` · `policy.py` · `evaluation.py` · `report.py` · `engine.py`；CLI `tools/vocal_tune.py`。
- **两种输出不混淆**：`pitch_control` 是绝对 MIDI 轮廓 → `PitchControlCurve`（替代式）；`pitch_delta` 是相对音分 → `pitchDelta` 自动化（参考模式下只是修正包络，独立模式下是表达偏移）。
- **AI 只做高层决策**：策略 JSON 只能选风格/保留/缩放修正或表达/复查渲染；任何 `pitch/hz/f0/cents/points/curve` 字段一律拒绝，音高采样全部由 DSP 核心计算。
- **桥端安全写入**：新增 `get_pitch_state` · `apply_tuning_plan` · `restore_pitch_backup` · `list_pitch_backups`（插件工具 `sv_pitch_state` · `sv_tune_apply` · `sv_pitch_restore` · `sv_pitch_backups`）。**默认 dry-run**；已有 `PitchControlCurve` 默认拒绝覆盖，必须用户明确授权 `allowReplaceExisting:true`；写前把原曲线与 `pitchDelta` 基线备份到 `svdsh-pitch-backups-sv.json`；写后逐点回读；`restore_pitch_backup` 恢复（自动化无删点 API，只能恢复逐点值，结构级撤销靠宿主 Ctrl+Z）。
- **渲染闭环**：`tune` 只产出计划，`renderVerified` 永远 false；真实 SV2 渲染导出 WAV 后运行 `vocal_tune.py verify-render` 重新提 F0 对比目标，超阈值可用 `--refined-plan` 把残差折回下一轮计划。**没有真实渲染音频就不宣称渲染/听感通过**。
- **验证现状**：`python tools/test_vocal_tune.py` 42 项（合成信号夹具）通过；桥 `harness.mjs` 50/50（新增 48/49 共 72 条断言）；桥变异 73/73；JS 变异 26/26。**2026-12-24 已补真机验证**（SV2 2.3.1 + 用户工程副本）：参考模式真实人声分析暴露内建 YIN 高音离群/时域伸缩问题（全量计划未写入）；高置信 note5 pitchDelta 试点真机写入 verified、渲染后 F0 响应 +63.854c / 命令 +63.894c = 99.94%；发现并修复 restore 误重建 pitch point 的 bug；随后针对真实人声做稳健化优化（离群清洗/可信门控/slew-limit/映射评估），natural_pop 真实切片 plannedPass 由 false→true（median9.365→3.643c，±28c内100%），五风格全 PASS；仍为 planned_only。详见 [docs/真实环境验证记录.md](docs/真实环境验证记录.md)。

```powershell
python -m pip install -r tools/requirements-vocal-tune.txt
python tools/vocal_tune.py tune --mode solo --layout layout.json --bpm 96 --style ballad --out-dir out/solo
python tools/vocal_tune.py tune --mode reference --layout layout.json --bpm 96 --wav vocal.wav --out-dir out/ref
python tools/vocal_tune.py verify-render --plan out/ref/tuning-plan.json --wav rendered.wav --out-dir out/ref
```

完整用法、F0 后端（RMVPE/CREPE/Parselmouth/librosa）比较与许可证、AI 策略契约、渲染指标见 **[docs/AI调音引擎.md](docs/AI调音引擎.md)**。 真机调出来的**调音经验与参数速查**见 **[docs/调音经验.md](docs/调音经验.md)**。

---

## 这是什么

Synthesizer V Studio 2 的脚本 API 只给了 `SV` 一个全局对象。能做的事情很多,
但**没有一个安全的作业层**:批量编辑没有事务,参数越界会静默失败,
一个错误的索引会改到相邻的轨。

这个项目就是那层作业层。它由两半组成:

```
┌──────────────────────────┐        文件通道          ┌──────────────────────────┐
│  Synthesizer V Studio 2  │  %USERPROFILE%\.dsh\     │   DeepSeek Harness       │
│                          │  └─ sv-bridge\           │                          │
│  DSHBridge.lua  ─────────┼──►  chat-in.jsonl  ──────┼──►  plugin/index.js      │
│  (51 个 op)              │  ◄── chat-out.jsonl ◄────┼───  (15 个 sv_* 工具)     │
│                          │                          │                          │
│  DSHPanel.js             │  panel.out / panel.in    │   侧栏聊天面板            │
│  (侧栏面板)              │                          │                          │
└──────────────────────────┘                          └──────────────────────────┘
```

- **`plugin/sv/`** —— 跑在 SV2 里的 Lua(桥,51 个 op)和 JS(侧栏面板)
- **`plugin/`** —— 跑在 DSH 里的宿主插件(15 个工具 + 常驻提示词 + 输入框下的状态卡)
  15 个 `sv_*` 工具：`sv_status` · `sv_context` · `sv_notes` · `sv_transpose` · `sv_lyrics` · `sv_note_attrs` · `sv_bind` · `sv_say` · `sv_call` · `sv_undo` · `sv_doctor` · `sv_pitch_state` · `sv_tune_apply` · `sv_pitch_restore` · `sv_pitch_backups`

没有网络通信:两边靠**固定文件名的轮询**交换 JSONL。
这绕开了 SV2 沙箱不给 socket 的限制。

---

## 能做什么

51 个 op,按用途分组:

| 类别 | op |
|---|---|
| **工程** | `get_context` · `get_summary` · `track_ops` · `group_ops` · `get_tempo` · `set_tempo` · `set_meter` |
| **音符** | `get_notes` · `get_selected_notes` · `get_layout` · `write_notes` · `set_note_attrs` · `get_note_attrs` · `split_notes` · `delete_notes` · `transpose_selected` · `select_notes` |
| **歌词** | `set_lyrics` · `apply_lyrics` · `align_lyrics` · `check_lyrics` |
| **布局** | `quantize` · `get_pit` · `write_pit` · `clear_pit` |
| **AI 调音** | `get_pitch_state` · `apply_tuning_plan` · `restore_pitch_backup` · `list_pitch_backups`（安全写入/备份/恢复；`auto_pitch` 旧规则模块保留兼容） |
| **调参** | `auto_tone_shift` · `auto_expression` · `get_automation` · `set_automation` · `get_voice` · `set_voice` · `apply_ornaments` |
| **声库** | `list_voices` · `list_voice_presets` · `get_group_voice` |
| **音频** | `get_audio_tracks` · `align_audio` |
| **安全网** | `snapshot` · `restore` · `selftest` |
| **宿主** | `get_computed` · `transport` · `panel_ask` · `chat_send` · `ping` · `stop` |

五个 op 值得一提:

- **`snapshot` / `restore`** —— **写错了能回去**。每个改音符的写操作之前,插件会自动留一份
  组状态;写出来的东西"合法但不对"时,一句 `sv_undo` 回到写之前,不用手工反向改。
  覆盖两层:
  - **音符层**:起始 / 时值 / 音高 / 歌词;
  - **编排布局**:哪条轨挂了哪些组、顺序、时间范围与时间/音高偏移 ⇒ **新建的组会被摘掉、
    删掉的组会被挂回来、挪到别的轨的组会被挪回来**。

  **不含**:属性层(音素 / detune / attributes)、组库里的孤儿数据、自动化曲线、声音属性、
  速度与拍号标记 —— 这些在返回里逐条写明,免得以为它能救一切。目标组按快照里的
  **UUID 全局找**,所以你中途切到别的组了也能回滚对。主组与外部音频引用**一律不碰**。
- **`selftest`** —— 全链路自检:目录可写 · 原子替换 · 读回 · 删除 · 心跳 · 日志 ·
  计时链 · 宿主与工程可读 · 快照存储 · **组库可读**(撤销"删组"要靠它),逐项给 ok/detail。
  「桥不在线」有七八种原因(没跑 / 被关 / 两端目录不一致 / 心跳过期 / 被模态框冻住…),
  用户在聊天里描述不出来 —— 让桥自己验一遍,DSH 侧的 `sv_doctor` 就能给一句能照做的结论。
- **`get_summary`** —— 只回统计量。500 个音符的明细有 20~50 KB,会把调用方的上下文冲垮;
  这个 op 回音符数、音高范围、**重叠数**、间隙数、音节数,一行搞定。
- **`auto_tone_shift`** —— 按音高把超出声库音域的**两端往中间拉**,而不是整曲移调。
  旋律走向和调性都保留。
- **`auto_expression`** —— 按**旋律走向逐音符**生成气声 / 张力 / 颤音曲线:
  上行加气声、下行加大张力、长音加颤音、句尾收。这才叫"参数随歌曲进行"。

---

## 快速开始

### 1. 部署 SV2 侧脚本

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install-sv-scripts.ps1
```

会复制到 `%APPDATA%\Dreamtonics\Synthesizer V Studio 2\scripts\DSH\`。

### 2. 在 SV2 里启动

```
[脚本] > [重新扫描]  →  [脚本] > [DSH] > [DSH Bridge]
侧栏面板:            [脚本] > [DSH] > [DSH Panel]
```

### 3. 装进 DeepSeek Harness（可选 —— 不装也能直接用）

> **2026-12-24 起实际用法：只装 SV2 侧的 `DSHBridge.lua`，不装 DSH 插件。**
> 桥是纯文件通道：往 `%USERPROFILE%\.dsh\sv-bridge\svdsh-req-sv.json` 写一条请求
> `{"v":1,"id":"…","op":"get_context","args":{}}`，桥处理后把结果写进 `svdsh-res-sv.json`
> （`{"ok":true,"result":…,"id":"…"}`）；心跳在 `svdsh-hb-sv.json`（`ts` 距今 <15s 算在线）。
> 请求文件用「写完改名」的原子方式放进去最稳（临时名 → 目标名）；桥消费后会删掉它。
> 这就是不装插件时「直接这么用」的方式。下面才是**可选**的 DSH 插件（15 个 `sv_*` 工具 + 提示词段 + 状态卡）。


把 `plugin/` 作为本地插件加入 profile —— **两处都要写**:

```jsonc
// ~/.dsh/profiles/<name>/package.json
{
  "dependencies": {
    "dsh-sv-bridge": "link:C:/path/to/sv2-dsh-bridge/plugin"
  },
  "dsh": {
    "profile": {
      // ⚠️ 只写 dependencies 不够:bundle 的 patch 只有在它被列进 dsh.profile.bundles
      //    时才会被应用(profile 的 cordis.yml 第一行就写着这条规则)。
      //    少了这一行 = 包装上了,但插件没挂载、预设也不会出现。
      "bundles": ["dsh-sv-bridge"]
    }
  }
}
```

> ⚠️ `plugin/index.js` 改动需要**重启 DSH**(ESM 模块缓存);SV2 侧脚本只需重跑。
>
> **把 `plugin/` 拷进 profile 再 link**(例如 `~/.dsh/profiles/<name>/plugins/sv2-dsh-bridge`),
> 不要直接 link 到你的开发目录:开发目录随时可能被清空或搬走,而插件是**运行时**要用的东西。
> 拷过去之后,清空开发目录**不影响已装好的插件** —— 它的所有文件、link、以及 prompt 里
> 点名的文档(`plugin/docs/`,随包发出、路径运行时算)都在 profile 里。

### 4. 自检

```bash
cd tools
npm install
node harness.mjs           # 50 条行为测试
node check-mutants.mjs     # 73 个变异,漏一个就红
node check-mutants-js.mjs  # 另外三半:26 个变异,漏一个就红
node check-lua.mjs ../plugin/sv/DSHBridge.lua
node check-plugin.mjs
node check-client.mjs      # 浏览器半边:主题 token / 字形 / DOM 纪律
node plugin-tests.mjs      # 插件半边行为(模拟的桥状态,62 条断言)
node panel-tests.mjs       # 面板半边:布局 / 最窄侧栏 / 刷新纪律 / 版面顺序(46 条断言)
```

---

## 安全设计

这个项目的重点不是"能改",而是"**改不坏**"。

**① 写入前校验,写入后回读**

每个写 op 都先做完整校验(索引是整数吗?越界吗?键名在白名单里吗?),
校验通过才碰宿主。写完把值读回来比对,不一致就如实报错。

**② 批量操作 fail-closed**

`quantize` 如果会造出重叠,**整批不写**,并报出前几处冲突:

```
量化会造成 13 处音符重叠,已整批不写:
(50→55 重叠 0.250 拍) (58→57 重叠 0.250 拍) …
```

写一半再报错,比不写更糟。

**③ 破坏性操作默认 dry-run**

`auto_tone_shift` / `auto_expression` 默认只出计划,要显式 `dryRun: false` 才写。

**④ 宿主回调里绝不做 IO**

> 这是真机上付过代价的一条。

桥的 op 跑在**宿主的定时器回调**里。`io.popen` 起子进程会**阻塞 UI 线程** ——
实测把 SV2 整个冻住。所有 `io.popen` 调用点已替换成立刻报错的桩。
需要文件信息就 `io.open` 读已知路径,或者直接问用户。

**⑤ 不猜**

`getVoice()` 只能读到**显式设过**的唱法,继承来的读不出来 —— 这是官方 API 的硬限制。
遇到这种就 `panel_ask` 让用户点一下,**不猜**。

---

## 测试

**50 条行为测试**,跑在一个离线装置上:
[fengari](https://github.com/fengari-lua/fengari)(纯 JS 的 Lua 5.4)执行真的桥代码,
配一个假宿主(`tools/fake-sv.lua`),不需要开 SV2。

**73 个变异,每个都必须让测试变红。**

一个从没红过的测试套件不是证据。`tools/make-mutants.mjs` 把**真实发生过的 bug**
打进桥的副本,`check-mutants.mjs` 逐个跑,要求全部被抓到:

```
caught   group-move-wrong-index.lua
caught   split-notes-ascending.lua
caught   restore-remove-ascending.lua
caught   dir-candidates-windows-only.lua
...
73/73 个变异被抓到
✓ 测试套件确实会失败(不是永远绿的摆设)
```

这套纪律已经抓到过自己的失效两次:两个变异的替换串在加了新代码后
**匹配到两处**,等于什么都没改 —— 现在生成器要求每条替换**恰好命中一次**。

**另外三半也上同一套门禁**(`make-mutants-js.mjs` / `check-mutants-js.mjs`,26 个变异):
插件 / 面板 / 浏览器那三半的测试以前**从没被证明过**会不会失败。现在每个变异都指定
"由哪个测试抓",逐条要求它变红:

```
caught   plugin-frozen-ignores-missing-heartbeat   (plugin-tests.mjs)
caught   panel-ask-refreshes-immediately           (panel-tests.mjs)
caught   client-hardcoded-color                    (check-client.mjs)
...
26/26 个变异被抓到
✓ 插件 / 面板 / 浏览器三半的测试确实会失败(不是永远绿的摆设)
```

> ⚠️ 两条门禁的子进程**一律不走管道**(`stdio: ignore/inherit`):管道在受限环境里会
> EPERM,而"环境坏了也要能跑"恰恰是门禁的本分。改成不看子进程 stdout 之后,
> **在本机沙箱里也能跑完**(以前只能靠 CI)。变异体的失败报告又长又没用 ——
> 每个变异都**应该**失败,全打出来只会淹掉真正的信息;stderr 留着,真出错时看得见。

**五道守卫**:

| 守卫 | 拦什么 |
|---|---|
| `check-lua.mjs` · 元数据 | `SidePanelSection` 的脚本名含中文会被宿主拒绝加载 |
| `check-lua.mjs` · **ES5 兼容** | `f(a,b,)` 尾逗号是 ES2017 —— `node --check` 放行,但 Duktape 拒绝 |
| `check-lua.mjs` · **emoji** | SV2 侧栏字体不渲染 emoji,会显示成乱码 |
| `check-file.mjs` · 编码 | BOM / 编码损坏(仓库里有大量中文) |
| `check-client.mjs` · 浏览器半边 | **写死的色值**(暗色下会瞎眼)· 非 `--dsw-*` 变量 · emoji · 碰组件外的 DOM · 槽位注册缺件 |

最后那道是给"界面好看"立的规矩:client.js 是手写的、没有构建步骤也没有类型检查,
它错了没人会告诉你 —— 只会在 DSH 里安静地难看。所以把要求写成判据,
连**"状态卡必须显示能不能回滚 / 卡在哪个 op / 快照失败过没有"**都一起钉住。

**插件半边也有行为测试**(`plugin-tests.mjs`,62 条断言):在 `.harness-run/` 里造一份
假的 home 与通道目录,把心跳 / 面包屑 / 快照栈写成**精心构造的那几种状态**,
再真的去调 `sv_status` / `sv_doctor` / `sv_transpose`,断言输出。
`check-plugin.mjs` 只验"工具定义合法",不跑业务逻辑 —— 而插件侧最容易错的就是
**状态判断**(桥算不算在线?面包屑算不算"冻住"?自动快照失败了有没有说出来?)。
这道测试第一次跑就抓到一个:桥**没在跑**时,盘上残留的 `stage=running` 面包屑
会被误判成"宿主被模态框冻住了" —— 而这两件事的处置完全不同。
现在"没有心跳就**不下这个结论**"也成了断言。
它还管**发给面板的那份文本**:面板的 TextArea 不渲染 markdown,
所以 `**粗体**` / 反引号 / `##` 要先变回纯文本(在两百多像素宽的框里,
那些字符既占宽度又是噪音);上限 **500 字**(用户 2026-10-07:"我难道还要两个程序来回切换吗?")—— 超了会**自述**截断并指路到 DSH。

**面板半边同样有离线测试**(`panel-tests.mjs`,46 条断言):用一个假 SV 把
`DSHPanel.js` 真的加载起来,调它自己的 `getSidePanelSectionState()` 看交出来的 rows。
它守的是面板**看不见**的三件事:

- **文字会不会被截断** —— SV2 的侧栏很窄,按钮文案放不下就是被切掉,而"切掉"不报错。
  测试按最窄的侧栏算每个按钮的可用宽度,并算出**让所有按钮都不被截断所需的最小宽度**
  (现在 ≈ **122px**,远小于真实侧栏)。
- **刷新时机** —— `refreshSidePanel()` 会重建面板、冲掉输入框焦点和没发出去的字
  (用户抱怨过"不要一直刷新,我没法打字")。这类 bug 只有"你正在打字时题目来了"才现形。
  现在这是断言:题目到达时**只挂待刷新标记**,等输入框干净了再由轮询那一拍去刷。
- **版面顺序** —— 用户 2026-10-07 要求"选项下面加个小输入框":现在这是三条断言
  (回复区 → 选项 → 小输入框;选项下面必须有"不满意就自己写"那行提示;选项在底部按钮之前)。
  顺序这种东西**看一眼代码觉得对**,改别处时最容易悄悄错位 —— 所以钉住。

它还钉住了面板的**自适应**:有选项时回复区从 9 行收到 4 行、小输入框从 56 收到 44,
把地方让给最多 6 个竖排选项 —— 整块从 ≈408px 变成 ≈362px,在小侧栏里**不用滚**就能看全。
(2026-10-07 大改:快捷动作与一键调参都删了,面板只剩 状态行 · 回复区 · 选项 · 小输入框 ·
三个按钮;用户原话"那些快捷方式可有可无了"。)

**面板与桥之间那条通路**(project scriptData 两个键)也有测试(harness 的「面板中继」,
20 条断言)。它守的是一个**安全设计**:面板**不能**调任意 op,只有一张白名单
(只读 + 改本组声音属性),其余一律拒 —— 现在连"拒了之后音符一个没少"都是断言。

> 顺带:0.8.5 把面板里那条**已经死掉的调参链路**删了(1012 → 721 行)。用户裁定
> "不要滑条、不要预设"之后,那些控件再没被渲染过,回调永远不会触发 —— 死代码既没测试
> 也没真机路径,留着只会让人以为"面板能直接调参"。**桥那边的白名单能力保留**,
> 而且现在有测试守着,将来要加回控件直接 `emit({kind:'op', ...})` 即可。

---

## 调参标准流程

见 **[`docs/全参流程.md`](docs/全参流程.md)** —— 八步流程 + 六条纪律。

> **想把这套经验给别的 agent 用?** 见 **[`docs/AGENT-PROMPT.md`](docs/AGENT-PROMPT.md)** ——
> 一份**不绑定任何工具名**的通用提示词,直接复制进系统提示词即可。
> 它讲的是 SV2 的**语义事实**(唱法互斥、API 读不到继承值、脚本切不了当前组)
> 和**作业纪律**(一次一样、fail-closed、不在宿主回调里做 IO)。

核心判据:**"全参"不是"把所有参数都用上",而是"每个参数都跟着歌曲走"。**
分段常量不算;逐音符变化才算。

里面每条纪律都是真机上踩过的坑:

- 只看"当前组"就开工 ⇒ 漏掉 76% 的音符(多轨工程)
- 同时给多个唱法高值(总和 300+)⇒ 参数打架,出来是"大烟嗓"
- `io.popen` 列目录 ⇒ 把 SV2 冻住

---

## 已知限制

| 限制 | 说明 |
|---|---|
| 没有 `setCurrentGroup` | 官方 API 只有 getter ⇒ 脚本切不了当前组,只能用 `trackIndex`/`groupIndex` 定位 |
| `getVoice()` 只读显式值 | 继承来的唱法读不出来 ⇒ 请用户在面板点一下 |
| **没有保存接口** | 26 个类全查过 ⇒ 助手**没法**替你保存工程 |
| `io.popen` 已封锁 | 它冻过宿主 ⇒ 声库名只能问用户 |
| 音高曲线 | `pitchDelta`（相对音分自动化）与 `PitchControlCurve`（绝对手画线）不是一回事；AI 计划走 `apply_tuning_plan`，默认 dry-run、写前备份、回读；`write_pit` 保留兼容但默认清空已有曲线，不要直接用它写 AI 计划 |
| `mouthOpening` 本机不支持 | 文档列了但宿主没有 —— **文档 ≠ 本机能力** |
| **macOS 未经真机验证** | 桥已经不再依赖 Windows 专有的环境变量与分隔符(会挑 `~/.dsh/sv-bridge`),判据由离线测试台在**两个平台**上守着;但真机只有 Windows 跑过 |
| 快照的边界 | `sv_undo` 覆盖**音符层 + 属性层 + 编排布局**(组的新建/删除/移动/几何都能回滚);组库里的孤儿数据、自动化曲线、声音属性、速度与拍号标记还没有回滚点 —— 返回里逐条写明 |
| 撤销"删组"依赖组库 API | 靠 `getNumNoteGroups` / `getNoteGroup` 找回孤儿组 —— 这两个**本机没验证过**;拿不到会如实报"找不到那个组",`selftest` 里的 `group-library` 一条专门验它 |

---

## 仓库结构

```
plugin/              DSH 宿主侧 + SV2 侧脚本
  index.js             15 个 sv_* 工具 + 常驻提示词
  client.js            输入框下的状态卡(浏览器半边)
  sv/DSHBridge.lua     桥本体(51 个 op)
  sv/DSHPanel.js       侧栏面板
tools/               离线测试与工具
  harness.mjs          50 条行为测试
  make-mutants.mjs     生成"故意改坏"的副本(桥)
  check-mutants.mjs    要求每个变异都被抓到(桥,73 个)
  make-mutants-js.mjs  生成"故意改坏"的副本(插件 / 面板 / 浏览器)
  check-mutants-js.mjs 要求每个变异都被抓到(另外三半,26 个)
  check-lua.mjs        语法 + 元数据 + ES5 + emoji 守卫
  check-file.mjs       编码守卫
  check-client.mjs     浏览器半边守卫(主题 token / 字形 / DOM)
  plugin-tests.mjs     插件半边行为测试(模拟的桥状态)
  panel-tests.mjs      面板半边离线测试(假 SV:布局 / 最窄宽度 / 刷新纪律)
  vocal_tune.py       AI 调音 CLI(分析/计划/渲染复验)
  vocal_tune/          AI Vocal Tuning Engine Python 核心
  test_vocal_tune.py  42 项 Python 测试(合成信号)
  requirements-vocal-tune.txt  numpy/scipy 依赖
  analyze-audio.py     BPM / 首拍分析
  analyze-chords.py    和弦分析
  import-musicxml.py   乐谱导入(9 道护栏 + 77 条自测)
  make-package.ps1     一键出包 + 自检
docs/                文档
  PACKAGE-README.md    分发包说明(打包模板)
  全参流程.md           调参标准作业程序(写给本仓库的使用者)
  AGENT-PROMPT.md      **通用 agent 提示词** —— 不绑工具名,可给任何 agent 用
  AI调音引擎.md         AI 调音引擎架构/F0 选型/策略/写入协议/渲染闭环/已知限制
  调音经验.md           放开手脚的调音经验与参数速查(2026-12-24 真机)
  音频转音符.md         音频转音符的管线笔记
probe/               真机探针脚本
```

---

## 贡献

欢迎提 issue 和 PR。开始之前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)（开发环境、测试门禁、提交规范）与 [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)。发现安全漏洞请不要公开开 issue，按 [SECURITY.md](SECURITY.md) 私下报告。

## License

[MIT](LICENSE) © 2026 valing1837
