# D03-01 · Claude Code、Codex、Pi、本地与无头执行 · 验收记录

## 2026-12-04 · 历史验收摘要

**仅阶段性结果，整项验收尚未完成。** 本节根据原验收记录整理，未新增测试。完整原始证据按任务编号留档。

### 判据

每种引擎独立完成一次工具调用，恢复原会话并汇报

### 已有结果与边界

首版 Claude Code 与自有 DeepSeek API 通过两轮审核及 59 项回归。其余引擎仍需逐一验收。

待必要条件核实后再评估，前置清空不自动开工。

## 2026-12-06 · P0 开发前环境核实（未通过，待外部条件）

**结论：P0-01 未达成，本轮没有产生新的真实引擎验收结果。** 本轮只做了环境核实和可直接运行的基线回归，没有把模拟结果、历史局部结果或文本回执计为 P0 通过。

### 实际检查

| 检查项 | 实际结果 |
| --- | --- |
| 实际 CLI 路径 | `command -v claude`、`command -v codex`、`command -v dsh`、`command -v deepseek-harness` 均为空 |
| 仓库二进制目录 | `apps/claude-code-bin`、`apps/codex-package-bin`、`apps/pi-bin` 均不存在 |
| 模型测试环境 | `ANTHROPIC_BASE_URL`、`ANTHROPIC_AUTH_TOKEN`、`ANTHROPIC_API_KEY`、`DEEPSEEK_API_KEY`、`DSH_HOME`、`CODEX_HOME` 均未设置 |
| 外网/安装 | `registry.npmjs.org` DNS 解析失败；`npm view @deepseek-ai/dsh version` 45 秒超时；`node scripts/ensure-agent-binaries.mjs --kinds=claude,codex --platform=linux-x64` 报 upstream `fetch failed` 且 `No operator binary mirror configured`，退出码 1 |
| 基线回归 | `selfhost/tests/harness/preview_agent_contract.py` 18/18、`selfhost/runner/test_runner_text.py` 8/8、`selfhost/tests/model_preview_engine.py` 25/25 全部通过；`model_adapters.py`、`text_runner.py`、`preview_agent.py`、`text_only_proxy.py` 的 `py_compile` 通过 |

### 已有证据边界

- **Claude Code**：历史首版证据（真实工具调用、同会话恢复、真实模型回执）保持有效，本轮不重复开发；但当前环境没有原生 CLI，无法执行必要的低阶段真实回归。
- **Codex**：仓库已有 `selfhost/tests/model_preview_codex_loopback_20261202.json` 的原生 Codex 创建/续聊证据，但该证据明确记录 `toolCalls: 0`，且使用本机模拟 Responses 模型；`team-real.json` 等记录也只证明群任务与原生会话，不证明本次要求的真实工具调用。现有 `text_only_proxy` 会主动清空工具，因此不能把该路径计为 Codex 工具调用通过。
- **DeepSeek Harness**：当前仓库没有可用的 DeepSeek Harness 实际 CLI、版本、启动方式或 ACP 会话控制证据，不能把 Claude Code 调用 DeepSeek 模型当作该引擎通过。

### 待决事项

需要负责人提供或授权安装三个实际 CLI（含版本与路径）、Codex 与 DeepSeek Harness 的获准模型服务/测试配置，并确认 DeepSeek Harness 的实际 CLI 与启动方式；同时提供可执行真实工具调用与会话恢复的获准测试环境。条件齐备后按 Claude Code → Codex → DeepSeek Harness 顺序补齐真实证据和错误反例。
