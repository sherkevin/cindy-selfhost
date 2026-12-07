# D06-02 · 桌面回调与手机扫码 · 完成情况

## 2026-12-04 · 迁移摘要

- 历史状态为待澄清。已有扫码协议证据。
- 待必要条件核实后再评估，前置清空不自动开工。
- 没有未完成的直接前置任务。
- 沿用[原始需求与验收标准](PRD.md)，局部验证不改变完整验收条件。


## 2026-12-04 · 批量需求澄清

- 确认网页扫码优先、不强制 APP；原生移动端接入保留后续。已有扫码协议证据保留，仍需真实设备及超时/取消/重复领取反例验收，状态转待开发。
- 后续功能仍须实施，优先级不是需求取消；阶段验收不等于整项完成。原验收标准及历史保留。
- 当前状态：待开发，未宣称开发已经启动或验收通过。


## 2026-12-06 · V2.8 迁移检查点（非生产）

- 原状态：待开发；迁移候选状态：P0 待开发。
- 原 PRD/进展/验收固定来源均保留。
- 当前前置：无。
- 旧 Git 进展保留为证据检查点；新版完成情况迁移为唯一在线文档，生产启用前由控制器完成同步验收。

## 2026-12-07 · P0 网页扫码开发与自测

- 状态：P0 代码已实现，待真实验收环境复验；未宣称完整验收或正式合入。
- 服务端：新增 `/api/auth/desktop-qr/handoffs` 建码、inspect、claim、decision、poll、cancel；扫码凭据与轮询凭据只保存摘要，默认 120 秒、一次使用。仅接受 Web 会话领取和确认；超时、取消、重复领取、错误扫码/轮询凭据、未登录/非 Web 会话及跨账号确认均返回失败。
- 官方手机网页：新增 `/device-sign-in/` 页面、同源脚本与样式。二维码凭据放在 URL fragment，页面读取后从地址栏移除；手机可用个人邮箱验证码登录 Web 会话，核对电脑名称后明确允许或拒绝。旧的原生 App 出码方向仍由同一路径接收并显示兼容说明。
- 桌面：登录页在自建端点且邮箱登录可用时显示「手机扫码登录」圆钮；新增二维码状态、2 秒轮询、取消、过期刷新，以及 `pollSecret` 仅保存在 main 的 IPC 动作。桌面拿到一次性会话后走既有 `completeLogin` 持久化路径。
- 协议层：新增独立 `DesktopQrLoginClient` 与二维码 fragment 编解码，不修改固定的上游 `CindyAuthClient`/`types.ts`，保持原版 wire 快照可核对。
- 自测证据：
  - `cd selfhost/chat && python3 -m unittest test_desktop_qr_login -v`：6/6 PASS。覆盖真实邮箱验证码发放/校验后的 Web 会话领取、成功换取桌面会话且可刷新、重复领取、超时、取消、错误扫码/轮询凭据、未登录、非 Web 会话、跨账号确认、批准后撤销原 Web 会话、页面资产不含凭据。
  - `node --test selfhost/tests/device_sign_in_core.test.mjs`：6/6 PASS。覆盖 fragment 编解码、非 Cindy/旧二维码区分、双语状态与错误文案、API 请求只把 token 放在 Authorization 头、页面静态资源无凭据。
  - 原方向回归：`test_qr_login` 3/3 PASS（当前轻量环境以 aiohttp 测试桩运行状态机）；`python3 -m py_compile` 与 `node --check` 覆盖本轮修改的 Python/JS 文件；`prepare-edge.mjs` 生成临时 Caddy 目录并核对移动页和四个静态文件。
  - HTTPS/真实设备边界：本工作区没有 aiohttp/Caddy/Playwright/Electron 运行依赖和真实手机，未在本轮声称真实桌面/手机浏览器或 HTTPS 端到端通过。已扩展 `selfhost/tests/edge.py` 与 `upstream_auth.mjs`，在具备原规定获准环境的下一轮中覆盖新方向的真实 HTTPS 客户端链路；届时仍需补真实桌面/手机证据并执行合入审批。

## 2026-12-07 · P0 独立验收第 1 轮（未通过，待澄清/外部协助）

- 验收对象：固定开发候选/集成候选 `13d0dd7432d12bc2bdf79833e9483ea5a8306d71`；目标基础 `bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`；目标主干 `selfhost`；工作分支 `sop/aindy-v28-d06-20261206`。
- 实测通过（协议/适配器级）：`test_desktop_qr_login` 6/6；`device_sign_in_core.test.mjs` 6/6；`test_qr_login` 3/3（最小 aiohttp import 桩）；`test_auth.ExpiryAndTransport` 3/3；`test_signup.PersonalSignup` 4/4；临时适配器检查 18 项全 PASS（建码、领取、允许/拒绝、超时、取消、重复领取、错误凭据、跨账号、限流建码）；`prepare-edge.mjs` 生成检查通过；语法/静态检查通过。
- 未通过：P0-01 要求的真实桌面/手机成功领取没有可复核证据。本工作区无 aiohttp/aiosmtpd/Caddy/esbuild/zod/Electron/Playwright 和真实手机，`selfhost/tests/edge.py`、原版 SDK over HTTPS、桌面 Electron 登录页、真实手机浏览器均未执行；开发候选自述也把真实 HTTPS/设备证据留待下一轮。
- 未发现 P0 必需反例范围内的 S0/S1 代码缺陷；发现 1 项非阻塞 S2：桌面二维码路由把限流计数与状态机放在同一事务，失败请求回滚后不计数（代码注释与实际行为不符；300 次错误扫码请求未触发 429），建议修正注释或将限流放到独立事务。
- 合入：未合入；远端 `selfhost` 仍为 `bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`。
- 阻塞：需要原规定获准测试环境（aiohttp 3.14.5、aiosmtpd、Caddy、esbuild、zod@4.3.6、Electron/Playwright 或等价真实浏览器，以及真实桌面/手机或明确批准的等价设备/浏览器环境）；或请明确 P0 的等价验证范围。
- 验收报告：`docs/tasks/D06/D06-02/ACCEPTANCE.md`。
- 本轮结果建议：`clarification_candidate`；待外部协助补齐真实设备/HTTPS 验收后再评估合入。
