# 登录：注册前确认与扫码登录（2026-11-26）

> 通用规则与 Review 清单见[跨端协议兼容](../protocol-compatibility.md)；本文件只记录这一项能力的协议约定。

- **事实来源**：客户端 `packages/auth-client`（`types.ts` 的 `signupRequiredOutcomeSchema`、QR 各响应
  schema 与 `AuthFlowState`，`qrLoginPayload.ts` 的二维码编解码，`client.ts` 的请求）；服务端仓
  `auth-server` 的 `services/{loginCapabilities,signupTicket,signup,qrLogin}.ts`、`routes/qrLogin.ts`
  与 `docs/auth-server/auth-server-api.md` A3 / I 节。两仓各自维护实现，不共享代码。
- **能力声明（opt-in）**：客户端在邮箱 / 手机 `verify-code`、`/api/auth/token`、原生三方登录的请求体
  里带 `capabilities: ["signup_confirmation_v1"]`；浏览器三方 / SSO 的 `authorize` 用逗号分隔的
  `capabilities` query，服务端冻结进事务与绑定票据，回调换码时沿用。**只有声明了的请求**，服务端在
  账号不存在时才返回 `{ status: "signup_required", signupTicket, channel, targetMasked? }`；未声明的调用方
  （旧 Desktop / Mobile、Console、cindy-host CLI）保持「验证即注册」。旧客户端的 `loginOutcomeSchema`
  是严格判别联合，收到新 status 会解析失败，所以这个 status 不能对未声明的调用方下发。
- **注册票据**：`POST /api/auth/signup { signupTicket }`，返回与其他登录相同的 `LoginOutcome`（可能继续
  `select_account` / `binding_required` 等）。票据 10 分钟、单次使用、绑定发起时的 deviceId；确认期间
  同一联系方式已被别处注册时合并进该账号，不重复建号。放弃确认不留下任何账号。
- **扫码登录有三条明确边界**：D06-02 P0 是未登录的电脑出码、手机网页确认；P1 是同一桌面登录方向
  的原生 App 确认入口（后续接入）；已登录电脑出码、手机 App 登录是保留的独立方向。三条流不共用
  会话表、凭据或审批逻辑，避免把一个方向的授权误用到另一个方向。
- **P0 桌面扫码、手机网页确认**（`/api/auth/desktop-qr/handoffs`）：未登录的电脑 `create` 出码，
  手机打开官方 `/device-sign-in/` 页面，以个人 Web 会话 `claim`，核对设备后 `decision`；电脑用只留在
  本进程的轮询凭据 `poll` 领取一次桌面会话。扫码凭据放在 URL fragment，默认 120 秒、一次使用；
  未登录、非 Web 会话、错误扫码/轮询凭据、重复领取、超时、取消和跨账号确认均被拒绝。P0 不要求安装
  独立 App；P1 再接原生 App 确认入口。
- **已登录电脑出码、原生手机 App 扫码登录**（`/api/auth/qr-login/handoffs`，2026-11-27 定）：
  已登录的电脑（「远程控制 Cindy」弹窗）出码；未登录的手机扫码 `claim`；电脑 `state` 看到认领者后
  `decision`（允许 / 拒绝）；手机 `poll` 领取令牌。该方向仍不允许手机确认电脑登录。
  - 领取凭据：手机认领时自己生成 `pollSecret`，请求与服务端只出现
    `pollSecretHash = base64url(sha256(pollSecret))`；二维码里的 `scanToken` 证明扫码方确实看到了码。
    出码的电脑必须是个人（非 SSO）会话；签发给手机的令牌 `amr=["qr"]`、不带账号对。
- **跨版本**：二维码里带电脑的 `region`。与手机安装的版本不同时，手机先询问是否切换，同意后直接向
  电脑所在区域 `claim` / `poll`，登录态区域随之切换；两区之间只传随机 id、摘要与区域标识，不传
  邮箱、手机号或令牌。用户同意切换前不向另一区域发请求。
- **二维码内容（P1 旧方向）**：`<官网下载页>?cindy_login=<base64url(JSON)>`（`v/k/r/i/t/n/p` 短字段，
  `k` 固定为 `"h"`，见 `qrLoginPayload.ts`）。系统相机扫码直接打开下载页；Cindy App 内扫码只认带该参数的链接。
  新增字段只能追加且可选，解码端对未知字段忽略、对缺失必填字段或未知 `k` 返回 `null`。
- **二维码内容（P0 桌面登录）**：`<auth origin>/device-sign-in/#cindy_desktop=<base64url(JSON)>`
  （同一短字段约定，`k` 固定为 `"d"`，见 `desktopQrLoginPayload.ts`）。token 在 fragment 中，
  不进入服务器访问日志；页面读取后从地址栏移除，并只通过 JSON 请求体/Authorization 头与服务器交互。
- **发布顺序**：服务端（[xindong/cindy-server#1690](https://github.com/xindong/cindy-server/pull/1690)）
  先上线。服务端还不支持时客户端声明的 `capabilities` 被忽略，行为回到「验证即注册」，不报错；
  没有 `/api/auth/qr-login` 时「远程控制 Cindy」弹窗回落为普通下载二维码，其他登录方式不受影响。
- **轮询预算**：电脑弹窗只在打开时每 2 秒 `state` 一次，手机 `qr-waiting` 每 2 秒 `poll` 一次，均到期即停、
  不自动续期；单张码每端最多约 60 次请求。P0 桌面登录页同样只在二维码面板可见时每 2 秒 `poll` 一次，
  120 秒到期即停；重新出码必须由用户明确刷新。
- **本地 IPC**：Desktop 在既有 `auth:dispatch-login-action` 上新增 `confirm-signup` 动作，另增
  `auth:qr-handoff:{create,state,decide}` channel；只在本机 renderer ↔ main 之间使用，不进 device-link
  allowlist，也不经远程控制转发。
- **实现与回归**：`packages/auth-client/src/__tests__/client.test.ts`（signup / QR 请求与 payload
  编解码）、Desktop `LoginPage.pr2a.harness.test.tsx`「signup confirmation」、`authIpc.test.ts`、
  `useQrLoginHandoff.test.ts`、Mobile `browserAuthSession.test.tsx`
  「asks before creating an account…」「asks before switching editions…」；服务端
  `signupConfirmation.test.ts` 与 `qrLogin.test.ts`。
