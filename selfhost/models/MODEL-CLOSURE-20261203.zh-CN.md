# 模型功能收口（M01/M02/M03/M04/M05/M08/S08，2026-12-03）

固定基线 preview.6 `97a48358`；正式 `44b81b5b` 已按正常 Git merge（`e03005a7`），本席 M08 收口提交另见 release receipt；本表按 `selfhost/parity/features.tsv` 的
`requires`/`entry`/`acceptance` 逐项给出**本席可验证范围**的结论。标记“仍缺”的项目
不是通过；没有用 mock 冒充真实推理。

| 项 | requires / entry / acceptance（原行摘要） | 本席实际结果 | 状态/仍缺 |
| --- | --- | --- | --- |
| M01 | 三引擎、本地或 BYOK；选择引擎发起任务；每种引擎独立完成工具调用、恢复原会话并汇报 | 第一版正常产品链：`preview-release init --real --workspace-tools` + 原版 Web Host，用户配置可见 Claude Code/DeepSeek 模型，实际任务通过任务本地 MCP `write_file` 写出 `artifact.md`（`t26-m01-product/real-runner.json`），runner 重启后同 room 第二轮恢复同一 native session；原版页面刷新显示真实回复。另有既有 Claude health/Write/resume `tests/model_preview_live.py` 6/6 和 `model_cli launch/restart` 证据。`codex` 登录 ChatGPT 但未获准执行；`pi` 不存在；本地无 runtime。 | Claude 第一版产品链通过；Codex/Pi/本地真实工具/会话仍缺，不能计三引擎全通过。 |
| M02 | 两个测试供应商、可控余量；第一来源耗尽后切换，原任务续跑，计费/强度可核对 | `model_preview_model_groups.py` 50/50：显式两组/来源、配额耗尽切换、关闭自动切换待确认、重启、拒绝组外回退；另在合成 discovery 上 src-a→src-b 配额切换后用真实 Claude `launch/restart` 同 session 完成 T21_SWITCH_OK→T21_SWITCH_RESTART_OK（`t21-m02-route-task.json`）。 | 组路由/配额/强度/真实任务续跑通过（同一批准供应商）；第二真实供应商和原生 session 迁移仍未验。 |
| M03 | 自配 API、订阅池、登录验证与配额；添加/刷新/单独禁用/限额/避免禁用账号 | 实际 BYOK profile `list/show/resolve/launch/restart` 通过；新增正常 preview Web“供应商 · 自有 API”页面，保存两类已批准模型 ID、重开当前选择、连接测试真实请求、切换后模型一致、坏端点错误提示和恢复；密钥只在进程内存，未落盘/页面/日志。`model_preview_config.py` 34/34、`operator` 18/18。没有授权订阅池或账户池。 | 首版自有 API 用户旅程通过；订阅池、账户刷新、独立禁用/限额界面仍缺外部订阅，不能计完整 M03。 |
| M04 | 本地模型发现/选择/健康；可用与不可用各一；调用并具体重选 | `model_preview_local_models.py` 38/38：合成 loopback 发现、精确选择、stale/partial refresh、错误分类、不可用重选；没有真实本地 model runtime。 | 受控 discovery/错误重选通过；真实本地模型推理仍缺。 |
| M05 | 两台设备、可控网关；授权远端调用、归属计量、撤销断开并阻止新请求 | 实际 Chat 登录成员 + execution ticket + owner-local DeepSeek 短任务通过（`t19-evidence.json`）；原子 claim、重复/并发/撤权/迟到回执、transport-free remote frame tests 5/5；`provider_sharing.py` 36/36（含 RemoteFrameTests 5/5）；`provider_sharing_remote.py` transport-free 帧校验/撤权/任务模型绑定通过。物理双机由总控验证。 | 本地 owner 执行/撤权/计量/远端帧契约通过；物理双机、device-link/WebRTC、正式外部账号仍缺。 |
| M08 | 同名模型、两个规格来源；覆盖优先级、上下文限制、辅助失败回退/适配 | `model_preview_metadata.py` 38/38：目录/用户覆盖优先级、同名身份、context/maxOutput/price 来源、健康分类、停用/retired；`model_preview_auxiliary.py` 10/10：provider:model 精确区分、schema/effort 反例、上下文/档位投影、显式候选失败回退、最低强度 `low`/`medium`、全不可用不调用默认模型、CLI 非法输入退出码 2；`model_preview_engine.py` 25/25 覆盖公共服务/引擎 effort 列表结构化失败；真实 one-shot 在批准回环 DeepSeek 网关先返回 `MODEL_UNAVAILABLE`，下一显式候选成功 `T22_AUX_OK`（effort low，cost USD 0.00576）；真实 Chromium 经正常 `preview-release init/start` 点击原 Web 可见入口进入 `/models`，验证同名规格、价格单位/币种/来源优先级、上下文、健康、授权、显式链失败回退、最低强度和默认无配置引导（`t25-browser-receipt.json`）；打包 contract 5 包含页/辅助模型文件，contract 4 旧集合保留。 | M08 本任务 CLI、真实 one-shot、Web `/models` 可见页/回退/适配通过；Desktop 其他设置页、插件提示/冷却和 billing/账号 UI 仍未验。 |
| S08 | 固定用量模型；逐轮跨设备/多引擎归属、币种、重复回调 | `model_preview_usage_ledger.py` 20/20；新增正常 preview Web“用量与价格”面板，页面导入 device-a/claude 与 device-b/codex 固定用量回执、USD/CNY 分行汇总、价格快照、重复导入 duplicates=1，并显示已有真实 Claude 回执；重开页面仍读同一账本。 | 固定用量逐轮/多引擎归属/币种/去重产品路径通过；设备是隔离实例（partnerId），未验证物理双机或真实多引擎推理。 |
| N09 | 成员预算管理员；不同成员累积、阈值拒绝、记录 | 已由总控独立验收；本席保留 `provider_sharing.py` 预算/撤权回归，不重复宣称原始 N09 通过。 | 总控已通过，本席不重开。 |

## 真实与合成分类

- 真实：M01 Claude tool/resume、M02 配额切换后同 session 真实续跑（仍走同一批准
  供应商）、M03 BYOK launch/restart、M05 Chat-login owner-local DeepSeek 短任务、
  S08 的真实 Claude usage 回执。
- 合成（仅供原验收允许部分）：M02 组路由/配额、M04 loopback discovery、
  M08 元数据/健康、S08 固定用量跨引擎/跨用户归属、M05 原子 claim 竞争中的 fake
  model / 缺失凭据 profile。
- 证据在 data3：
  `tmp-models/t20-m01-live.log`、`t20-m03-operator-live.log`、
  `.../oss-full-modules-94NL0A9N/models/t19-evidence.json`、
  `t19-real-run-output.json`、`t19-dependencies.json`、`t20-closure-evidence.json`、
  `t21-m02-route-task.json`、`t21-dependencies.json`、`t21-codex-login-status.log`、
  `t17-admission-evidence.json`、`t17-process-concurrency.json`，以及最终测试日志。
- 候选 SHA 以最终 release receipt 为准；不发布、不推送。
