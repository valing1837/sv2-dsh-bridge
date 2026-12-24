# Contributing to sv2-dsh-bridge

感谢你愿意参与！无论是 bug 报告、文档改进、测试补充还是新功能，都欢迎。

## 先读这些

- [README.md](README.md) —— 项目是什么、怎么安装
- [docs/全参流程.md](docs/全参流程.md) —— 真机调参的标准作业程序
- [docs/AI调音引擎.md](docs/AI调音引擎.md) —— 引擎架构、契约与已知限制
- [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) —— 社区行为准则

## 开发环境

- **Node.js 20+**（离线测试 harness）
- **Python 3.10+**（AI Vocal Tuning Engine；依赖 `numpy` / `scipy`）
- 可选：Synthesizer V Studio 2（真机行为验证；没有也能跑全部离线测试）

```powershell
# JS 侧
cd tools
npm install --no-audit --no-fund

# Python 侧（建议用虚拟环境）
python -m pip install -r tools/requirements-vocal-tune.txt
```

## 测试门禁

提交前请在 `tools/` 下跑：

```powershell
node harness.mjs              # 50 条离线行为测试
node check-mutants.mjs        # 73 个桥变异，必须全部被抓住
node check-mutants-js.mjs     # 插件/面板/浏览器 26 个变异
node check-lua.mjs ../plugin/sv/DSHBridge.lua ../plugin/sv/DSHPanel.js
node check-file.mjs ../plugin/sv/DSHBridge.lua ../plugin/sv/DSHPanel.js ../plugin/index.js ../plugin/client.js ../README.md
node check-plugin.mjs
node check-client.mjs
node plugin-tests.mjs
node panel-tests.mjs
python test_vocal_tune.py     # 42 项 Python 测试
```

CI（[.github/workflows/ci.yml](.github/workflows/ci.yml)）在 Ubuntu / Windows × Node 20 / 22 上跑同一套门禁。

## 代码约定

- JS 工具是 ESM（`.mjs`），不引入打包步骤；改动后保持 `node --check` 通过。
- 桥脚本 `plugin/sv/DSHBridge.lua` 跑在 SV2 的 Lua 5.4 里：**不要在宿主回调里做 IO / 起子进程**（会冻住 UI）。任何新 op 都要先全量校验参数，再碰宿主，并在成功后回读。
- 写盘、编码、emoji、ES5 兼容性等守卫见 `tools/check-*.mjs`，提交前确保它们通过。
- 文档改动：`docs/` 是主副本；`plugin/docs/` 是随包发出的副本，两者需保持一致（`tools/check-file.mjs` 会检查）。
- 面向用户的文字以中文为主；代码标识符、commit message 用英文。

## 提交与 Pull Request

1. 从 `main` 切出分支：`feat/<topic>`、`fix/<topic>` 或 `docs/<topic>`。
2. commit message 建议用 Conventional Commits 风格：`feat:` / `fix:` / `docs:` / `test:` / `chore:`。
3. 一个 PR 只做一件事；说明动机、改动点、**实际跑过的测试**（贴结果），以及任何未验证的部分。
4. 涉及真实 SV2 工程的改动，请说明宿主版本（如 SV2 2.3.1）与是否写入过工程副本；**不要**在 PR 里附带未授权的第三方工程或音频。
5. 维护者会在合并前复查 diff 与测试结果。

## 发布流程（维护者）

1. 更新 [CHANGELOG.md](CHANGELOG.md) 与 README 中的版本信息。
2. 打 tag：`git tag -a vX.Y.Z -m "vX.Y.Z" && git push origin vX.Y.Z`。
3. 在 GitHub Releases 基于该 tag 创建 release，附上变更摘要。
