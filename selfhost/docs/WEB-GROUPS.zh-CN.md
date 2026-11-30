# 原版 Web 群聊自建验证

本扩展让浏览器使用 Cindy 原有的邮箱登录页、群列表、聊天记录和消息编辑器。登录凭据留在 Host 进程。浏览器只获得该 Host 的限时、HttpOnly 配对 Cookie。每个配对浏览器独立登录，关闭 Host 进程后需要重新登录。

## 启动与验收

1. 使用独立目录安装 `pnpm@11.28.9`，按锁文件安装 Desktop、Host 及其工作区依赖。上游的 `better-sqlite3` 需要与当前 Node ABI 匹配的原生绑定。本次使用 Windows、Node 24.13.0、Chrome、aiohttp 3.14.5 和 PyJWT 2.15.1。
2. 按本仓库的个人登录与聊天说明配置自己的 HTTPS 服务，预先登记邮箱、群与成员。用自有 SMTP 接收验证码。准备仅指向该服务的区域配置文件，保持 TLS 证书校验。如果使用实验室 CA，通过 `NODE_EXTRA_CA_CERTS` 只在该测试进程信任它。
3. 准备自己的干净 Host 配置目录和浏览器个人资料。将 `CINDY_HOST_DATA_DIR` 和 `XDT_USER_DATA_DIR` 指向同一个独立目录，设置 `CINDY_HOST_APP_DATA_DIR`、`CINDY_HOST_ENDPOINT_DIR` 和 `CINDY_HOST_REGION`。本扩展需要显式指定 `CINDY_SELFHOST_WEB_ORIGIN`，值是自建 HTTPS 服务的源地址。没有配置时使用原有 Host 行为。已有原生登录用户的 Host 会拒绝自建 Web 接口。
4. 在源码根目录执行 `pnpm --filter desktop exec vite build --config vite.renderer.config.ts` 生成原版界面。在隔离环境实际准备 stock Host 开屏需要的 Agent 可执行文件。本次只放入真实 Codex 程序供检测，所有浏览器测试均未调用模型。
5. 运行 `pnpm start-host serve`。用相同的配置环境运行 `pnpm host:open` 完成原版一次性配对。选择邮箱登录，用收到的验证码进入群列表。另一个独立浏览器需单独配对和登录。
6. 用第一个浏览器打开群并发送唯一文本，在第二个浏览器核对，无需刷新即可接收。让第二个浏览器断网后再发一条，恢复网络后应能读到。第二个浏览器退出后，旧群地址应回到登录页，其他浏览器仍能工作。
7. 运行 `pnpm --filter @cindy/host exec node --import ./src/loaders/test-region.mjs --import tsx --import ./src/loaders/register-raw.mjs --test src/web-shim.test.mjs src/server.test.mjs src/auth/login.test.mjs src/selfhost-web.test.mjs` 复查 Host 及本扩展的合同。

Host 保留上游的回环绑定、配对和同源检查。本次没有给用户的公网服务器开放入口。浏览器只能通过配对后的固定动作查询群、发送文本和读取更新，不能指定上游地址。服务端使用真实个人身份检查群权限，并通过自己的 WSS 订阅接收授权群的变更。Host 将更新通知发送给同一配对浏览器，浏览器再重新读取该群。首次登录、换令牌、登出和断线重连不会把模型或项目文件上传到 Cindy。

## 已实测的范围

| 场景 | Windows 上的实际操作与结果 |
| --- | --- |
| 原版对照 | 官方 renderer 与 Host 构建并成功配对，原版群侧栏调用返回空数组。自建后台的测试群已有一条消息。上游原始浏览器适配、Host 服务及登录测试 58/58 通过。 |
| 邮箱登录与查看 | 在原版邮箱输入框填写已登记测试地址，输入测试邮箱收到的一次性验证码，进入原版群列表。自建日志记下发现、请求、验证码和群快照的 HTTP 200。 |
| 发送和同步 | 在真实网页群输入框发消息。第二个独立 Chrome 资料目录中，群页面无需刷新即可收到。一次复跑记录 407 毫秒，服务端相同文本有 1 行。另一轮为 375 毫秒。这是单机回环观测值。 |
| 断网、返回、退出 | 第二个浏览器断网期间看不到消息。恢复网络后补到消息。退出后复用原配对 Cookie 读群返回 401，旧群链接回登录页。数据库减少 1 个登录会话，第一个浏览器继续读群。 |
| 浏览器出口 | 两浏览器共同限制非回环地址。同一轮按页面请求记录，第二个浏览器登录 238 次、两端收发 453 次、离线重连与退出 439 次，均只访问本机 Host。 |
| Host 出口 | 测试进程的 Node TCP、DNS 与 fetch 守卫没有报告外部目的地。自建服务记录了本机 HTTPS 请求与 WebSocket 升级。这里没有操作系统级全进程抓包。 |
| 认证边界测试 | 上游与扩展共 61 项测试通过，包括不同配对不能共用登录凭据、访问令牌到期、刷新失败及退出后不能访问群。 |

本轮实现文本消息、指定成员、历史分页和当前打开群的实时更新。只建立了两个独立浏览器的链路。Windows 原生壳、Android 真机、移动网络入口、模型生成的回复、完整附件或话题界面、原生本机任务执行仍须分别验收。仅有群页面连接时，原版桌面界面的本机任务服务可能显示“正在连接 Cindy 后台服务”。这个提示保留了本机运行状态。

上游实现可参见 [浏览器适配](https://github.com/makecindy/cindy/blob/v0.1.150/apps/web/shim.js)、[Host 原登录流程](https://github.com/makecindy/cindy/blob/v0.1.150/apps/host/src/auth/login.mjs) 与 [原生群编辑器](https://github.com/makecindy/cindy/blob/v0.1.150/apps/desktop/src/renderer/features/bots/BotGroupComposer.tsx)。

[两端同步记录](../tests/web-evidence/two-browser-evidence.json) · [断网和退出记录](../tests/web-evidence/reconnect-logout.json) · [服务请求与构建记录](../tests/web-evidence/network-and-build.json) · [实际浏览器截图](../tests/web-evidence/second-client-received.png)
