# D12-01 · 图片、视频生成与视觉输入 · 完成情况

## 2026-12-04 · 迁移摘要

- 历史状态为待澄清。尚无完整验收记录。
- 待必要条件核实后再评估，前置清空不自动开工。
- 没有未完成的直接前置任务。
- 沿用[原始需求与验收标准](PRD.md)，局部验证不改变完整验收条件。


## 2026-12-05 · 第五批需求澄清

- 确认图片理解 P0、图片生成 P1、视频生成 P2，优先复用 Magpie 媒体能力，三类完整验收均保留。
- 保留后续需求与完整原始验收；阶段完成不等于整项完成。
- 当前状态：待开发；本次仅更新需求/优先级，不代表开发已启动或验收通过。


## 2026-12-06 · V2.8 迁移检查点（非生产）

- 原状态：待开发；迁移候选状态：P0 待开发。
- 原 PRD/进展/验收固定来源均保留。
- 当前前置：无。
- 旧 Git 进展保留为证据检查点；新版完成情况迁移为唯一在线文档，生产启用前由控制器完成同步验收。

## 2026-12-07 · P0 图片理解开发候选

- 实际成果：完成 Aindy 文本 runner 的图片理解路径。群服务只对触发消息上已关联的图片签发短时、房间范围的 grant；runner 下载 PNG/JPEG/GIF/WebP 后调用操作员显式配置的 OpenAI 兼容媒体接口，把返回描述作为不可信数据注入文本 prompt，再按普通群消息提交回复。图片字节和签名 URL 不进入原生 prompt、回执或日志；成员移除、跨群、超时、未关联、非图片、超限、接口 401/5xx/空回复均有稳定失败码，`group_work` 执行视图可查询 `failure`。
- 实际成果：纯文本消息不解析媒体配置、不调用媒体接口，保持原文本 runner 行为；媒体接口未配置时带图任务失败关闭，不静默丢附件。`preview-release` 把四个 `OPEN_CINDY_MEDIA_UNDERSTANDING_*` 环境变量原样交给 runner，不写入 profile。
- 测试证据：
  - `selfhost/tests/test_media_understanding.py` 10/10 通过：配置/回环边界、图片签名、下载大小与重定向、接口错误分类、描述注入。
  - `selfhost/tests/test_runner_image_understanding.py` 4/4 通过：图片描述进入原生 prompt、无媒体配置失败关闭、权限错误失败关闭、纯文本不触发媒体。
  - `selfhost/runner/test_runner_text.py` 8/8 通过；`selfhost/tests/harness/preview_agent_contract.py` 18/18 通过。
  - `selfhost/chat/test_runner_media.py` 4/4 通过（真实媒体/消息/runner 数据模型与路由处理器；本沙箱无 aiohttp 包，使用本地 aiohttp 兼容测试客户端执行）。覆盖图片 grant 读取、成员移除后失效、篡改/过期/跨群拒绝、非图片与不支持图片、存储不可用。
  - 真实视觉接口自测 `selfhost/tests/media_understanding_live.py` 2/2 通过：本机受保护回环视觉模型对固定合成 PNG 逐字识别出 `AINDY-D12-01` 和 `VISION OK 742`，并确认 runner prompt 含该描述、不含媒体 URL。夹具 SHA-256 `9b99be548588f77d2de2fa39cad5cfdc04d14c17b96dfa287bca3e0714bb3387`，机器结果见 [`media-understanding-20261206.json`](../../../../selfhost/tests/media-understanding-20261206.json)。
- 未完成/边界：本沙箱没有 aiohttp/botocore 和完整产品浏览器运行环境，未在真实 aiohttp 服务与浏览器中跑完整附件入口旅程；独立验收需在获准环境复跑 `test_runner_media.py` 与真实产品附件入口。图片生成 P1、视频生成 P2 未启动；本候选不声明 P0 已独立验收，也不声明整项 D12-01 完成。未使用真实付款、未上传未经许可媒体。
- 关键决策：不训练或内嵌多模态模型；媒体接口通过 OpenAI 兼容 `/v1/chat/completions` 的 data URI 复用操作员获批能力；群服务仅发短时 grant，runner 不持有用户 bearer 令牌；图片描述明确标记为不可信数据，防止图片内指令注入。
- 阻塞：无。
- 候选完整代码 SHA：`4e0d78c7a8d382a9b4fa23d4d6886462ebde7f88`
- 可复核证据：上述测试与 [附件配置/证据说明](../../../../selfhost/chat/MEDIA.zh-CN.md#2026-12-06-图片理解p0)、[runner 说明](../../../../selfhost/runner/TEXT-RUNNER.zh-CN.md#图片理解p0)。

## 2026-12-07 · P0 独立验收（第 1 轮）

- 固定候选：`4e0d78c7a8d382a9b4fa23d4d6886462ebde7f88`；目标基础：`bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`。
- 结论：**退回开发（development_candidate），P0 未通过**。本轮不合入，远端 `selfhost` 仍为 `bcf3f8d3`。
- S1-1：`preview-release` 把四个 `OPEN_CINDY_MEDIA_UNDERSTANDING_*` 加到了 `admin_env()`，真实 runner 使用的 `runner_env()` 不含这些变量；按文档启动预览时带图任务会以 `media_understanding_unavailable` 失败，媒体接口在真实产品路径不可用。
- S1-2：缺少真实产品附件入口到最终群消息的端到端独立证据；开发完成情况与 README 均明确未跑完整附件入口旅程，现有 live 测试只到 runner prompt。
- 已独立复跑：媒体边界 10/10、runner 图片注入 4/4、文本 runner 8/8、预览代理契约 18/18 通过。
- 未能独立复跑：`test_runner_media.py` 因本环境缺 `aiohttp` 无法执行；真实视觉 live 测试因缺 `OPEN_CINDY_MEDIA_UNDERSTANDING_*` 被 skip。
- S2：`MEDIA.zh-CN.md` 的 `test_media_understanding.py` 命令缺少 `PYTHONPATH=selfhost/runner`；live 测试未断言最终群回复。
- 详见[独立验收报告](ACCEPTANCE.md)。修复后由 QA 以新的固定候选复审。
