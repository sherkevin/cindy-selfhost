# D03-03 · 本地模型发现、选择与健康检查 · 验收记录

## 2026-12-04 · 历史验收摘要

**无历史验收文档。** PROGRESS 所述“受控模型发现与重选测试通过”在仓库内对应 `selfhost/tests/model_preview_local_models.py`；该测试全部使用合成 loopback 服务，只证明发现/选择/探针契约，不代表真实本地模型已发现、调用或验收。本轮不把该结果计为 P0 通过。

## 2026-12-06 · P0 开发前环境核实（未通过，待外部条件）

**结论：P0-01 未达成，本轮没有产生真实本地模型发现、选择、调用或不可用模型重选的验收证据。**

### 实际检查

| 检查项 | 实际结果 |
| --- | --- |
| Magpie 实际 CLI | `command -v magpie` 为空；文件系统未找到 magpie 可执行文件或 Python 模块；`MAGPIE_URL`、`MAGPIE_TOKEN`、`MAGPIE_HOME` 均未设置 |
| 本地模型运行时 | `ollama`、`vllm`、`llama-server`、`lm-studio` 均未安装 |
| 本地模型端点 | `127.0.0.1:11434`、`127.0.0.1:1234`、`127.0.0.1:3425` 的 `/v1/models` 均连接被拒（`curl` 退出码 7）；`OLLAMA_HOST`、`OLLAMA_BASE_URL`、`VLLM_API_BASE`、`LOCAL_MODEL_URL` 均未设置 |
| 外网/安装 | `github.com` DNS 解析失败，无法下载 Magpie、运行时或模型 |
| 正常产品入口 | `apps/host/src/selfhost-web*.mjs`、`selfhost/deploy` 未发现本地模型发现/选择页面或路由；现有 `selfhost/models/local_models.py` 是只读契约，不是已接通的正常产品入口 |
| 基线回归 | `selfhost/tests/model_preview_local_models.py` 38/38 通过；全部为合成 loopback，覆盖发现、精确选择、重选和探针错误分类，不包含真实本地模型推理 |

### 已有证据边界

- 受控发现/重选测试通过仅代表契约与错误分类；`LOCAL-MODELS.zh-CN.md` 第 8 节已明确“当前机器没有 ollama、llama-server、LM Studio 或 vLLM 可执行文件；没有执行真实本地模型推理”。
- 现有 `local_models.py` 使用 Aindy 自己的 loopback `GET /v1/models` 与 OpenAI chat-completions 契约，未调用 Magpie 的供应商配置、模型目录或健康检查接口，不能据此证明 2026-12-04 的 Magpie 接入决策已实现。
- 没有真实可用模型端点、不可用端点/模型，也没有可作为重选入口的产品页面，因此无法按原判据实际验证“发现并调用可用模型；不可用模型给出具体错误和重选入口”。

### 待决事项

1. 提供或授权可执行的 Magpie 版本/路径（PRD 记为 0.1.2035）及其实际供应商、模型目录、健康检查接口；如需 Aindy 调用 CLI 或 HTTP，请给出可用的测试部署和授权边界。
2. 提供真实可用的本地模型端点（Ollama、vLLM 等已部署服务及模型 ID）和不可用端点/模型各一，并确认获准测试环境。
3. 确认本轮“正常产品入口/本地模型选择器”的具体产品面（preview Web、原版 Web Host 或其他授权入口），以及 `ACCEPTANCE.md` 缺失前历史受控测试的证据引用。
4. 条件齐备后按原判据重新执行：正常入口发现、选择并实际调用可用模型，核对选择与结果；不可用模型展示具体错误和重选入口；留存正反例、必要回归、凭据保护与正式合入记录。
