# D03-02 · 自带 API、订阅池、登录验证与配额 · 验收记录

## 2026-12-04 · 历史验收摘要

**仅阶段性结果，整项验收尚未完成。** 本节根据原验收记录整理，未新增测试。完整原始证据按任务编号留档。

### 判据

添加、刷新、单独禁用账号并查看限额，避免重复使用已禁账号

### 已有结果与边界

首版自有 API 的切换、失败恢复及重启验证通过，125 项回归通过。订阅池和轮换仍需独立验收。

待必要条件核实后再评估，前置清空不自动开工。

## 2026-12-06 · P0 开发前环境核实（未通过，待外部条件和范围确认）

**结论：P0-01 未达成，本轮没有产生新的真实 Magpie 接入或自有 API 调用证据。** 首版自有 API 的历史证据保留，本轮不重做；没有把模拟结果、历史局部结果或 CLI 帮助输出计为 P0 通过。

### 实际检查

| 检查项 | 实际结果 |
| --- | --- |
| Magpie 实际 CLI | `command -v magpie` 为空；`magpie --version` 无法执行；文件系统未找到 magpie 可执行文件或 Python 模块 |
| Magpie 环境 | `MAGPIE_URL`、`MAGPIE_TOKEN`、`MAGPIE_HOME`、`MAGPIE_BIN` 均未设置 |
| 自有 API 测试路由 | `ANTHROPIC_BASE_URL`、`ANTHROPIC_AUTH_TOKEN`、`ANTHROPIC_API_KEY`、`DEEPSEEK_API_KEY` 均未设置 |
| 外网/安装 | `github.com`、`registry.npmjs.org` 均 DNS 解析失败；无外网安装或下载条件 |
| 浏览器验收依赖 | 历史 `provider_settings_browser.mjs` 依赖的 verify venv、Chrome headless shell、Playwright 在当前隔离环境均不存在，无法重跑浏览器证据 |
| 基线回归 | `model_preview_release_model_ui.py` 2/2、`model_preview_config.py` 34/34、`model_preview_operator.py` 18/18、`model_preview_engine.py` 25/25 全部通过；Node 供应商页保存/切换/测试适配冒烟通过（使用临时假 model CLI，验证 2 个配置、active 切换、密钥不落盘、`PROVIDER_OK` 结果） |

### 已有证据边界

- 首版自有 API 的产品页、保存/切换/失败恢复/重启验证和 125 项回归按历史验收摘要保留有效；对应代码在 `selfhost/deploy/provider-settings-page.mjs`、`provider-settings.html` 和 `selfhost/models`。
- 历史 `provider_settings_browser.mjs` 的浏览器回执不在当前仓库内，且当前环境缺少其运行依赖，本轮不能把历史摘要重新表述为已复跑。
- 现有首版页使用本地供应商配置文件和原生 Claude Code 调用已批准的 loopback 网关；它没有调用 Magpie 的 `provider add/test`、`models` 或网关管理接口，不能据此证明“统一复用 Magpie 供应商、模型目录与网关接口”。
- P0 验收中的“禁用不误显示为可用”在首版页没有对应的停用控件；需要确认这是指供应商/模型停用状态，还是 P2 的账号独立禁用，避免把 P2 范围提前计入 P0。

### 待决事项

1. 提供或授权可执行的 Magpie 版本/路径（PRD 记为 0.1.2035）及其实际接口方式；如需 Aindy 调用 CLI 或 HTTP，请给出可用的测试部署和授权边界。
2. 提供获准的自有 API 测试配置（base URL、模型 ID、凭据引用），并确认测试环境只使用已批准供应商。
3. 确认 P0 的“禁用不误显示为可用”是否要求供应商/模型停用控件，还是仅要求状态展示正确。

条件齐备后按 P0 验收标准重新执行：正常产品入口新增、连接测试、选择并实际调用获准自有 API，保存/重开/当前选择一致，连接失败/停用状态不误报，留存真实证据、必要回归和正式合入记录。
