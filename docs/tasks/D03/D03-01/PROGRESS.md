# D03-01 · 执行引擎：Claude Code、Codex、DeepSeek Harness（本期优先） · 完成情况

## 2026-12-04 · 迁移摘要

- 历史状态为待澄清。首版 Claude Code 与自有 DeepSeek API 通过两轮审核及 59 项回归。其余引擎仍需逐一验收。
- 待必要条件核实后再评估，前置清空不自动开工。
- 没有未完成的直接前置任务。
- 沿用[原始需求与验收标准](PRD.md)，局部验证不改变完整验收条件。

## 2026-12-04 · 最新范围与前置条件

当前状态为**待澄清**。未完成的直接前置任务为无。

- 2026-12-04 决策增补｜用户确认当前按 Claude Code → Codex → DeepSeek Harness 顺序接入；Pi 和其他本地执行方式暂缓，原需求和历史验收保留。

- 当前条件核实｜DeepSeek Harness 对应实际 CLI/版本及 Codex、Harness 的获准真实测试运行条件尚未核实。需求优先级已澄清，保留待澄清直至必要条件就绪，不需用户重复确认顺序。

## 2026-12-04 · 最新范围与前置条件

当前状态为**待开发**。未完成的直接前置任务为无。

- 2026-12-04 状态纠正｜用户已确认本期三种引擎及接入顺序，转待开发；CLI、版本、运行环境、兼容性等由责任工程师在开发中自行核实并解决；真实尝试后仍不能开发且确需外部条件或重新决策，工程师记录证据并退回待澄清。必要授权仍须遵守，不代表已启动或完成验收。


## 2026-12-06 · V2.8 迁移检查点（非生产）

- 原状态：待开发；迁移候选状态：P0 待开发。
- 原 PRD/进展/验收固定来源均保留。
- 当前前置：无。
- 旧 Git 进展保留为证据检查点；新版完成情况迁移为唯一在线文档，生产启用前由控制器完成同步验收。

## 2026-12-06 · P0 开发前环境核实与阻塞

- **状态：P0 待澄清（外部条件阻塞）**。本轮没有开始可交付的真实引擎开发，没有提交 review_candidate。
- **实际核实**：`command -v claude`、`command -v codex`、`command -v dsh` 均为空；`apps/claude-code-bin`、`apps/codex-package-bin`、`apps/pi-bin` 均不存在。`ANTHROPIC_BASE_URL`、`ANTHROPIC_AUTH_TOKEN`、`ANTHROPIC_API_KEY`、`DEEPSEEK_API_KEY`、`DSH_HOME`、`CODEX_HOME` 均未设置。
- **安装尝试**：`registry.npmjs.org` DNS 解析失败；`npm view @deepseek-ai/dsh version` 超时（45 秒）；`node scripts/ensure-agent-binaries.mjs --kinds=claude,codex --platform=linux-x64` 报 upstream `fetch failed`，CDN 无本地镜像，退出码 1。没有创建或保留任何半成品二进制。
- **基线自检**：`preview_agent_contract.py` 18/18、`test_runner_text.py` 8/8、`model_preview_engine.py` 25/25 通过；相关 runner 文件 `py_compile` 通过；工作树在文档修改前干净。
- **已有成果不重做**：Claude Code 首版真实工具调用、同会话恢复和真实模型回执按历史记录保留有效；本轮不重复开发已验成果。
- **未计为通过**：Codex 现有原生创建/续聊证据明确 `toolCalls: 0`，且使用本机模拟 Responses 模型；`text_only_proxy` 会清空工具，不能计作本阶段工具调用。DeepSeek Harness 当前没有实际 CLI/版本/启动方式/ACP 会话证据；Claude Code 调用 DeepSeek 模型不等同于该引擎通过。
- **待决事项**：需要负责人提供或授权安装三个实际 CLI（含版本与路径）、Codex 与 DeepSeek Harness 的获准模型服务/测试配置，并确认 DeepSeek Harness 的实际 CLI 与启动方式。条件齐备后按 Claude Code → Codex → DeepSeek Harness 顺序补齐真实工具调用、同会话恢复、引擎身份、真实 Session、结果和错误反例。
