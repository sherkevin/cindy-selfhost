# 设备文件 Web 入口（Host/Web 适配层）

`file-web.mjs` 是 N06 的**认证 Host 任务入口**：`/tasks` 是最小 Host 桥接（明确不是原版 renderer），
用合成账号令牌登录后只列出该账号拥有的任务；从任务进入 `/?task=...` 的只读文件浏览器。它复用已经
验证的 `preview.mjs file ...`（`file-cli.mjs`）授权链，不重写 Device Link、账号授权、路径包含或原版
v0.1.150 file RPC，也不修改 task-ui 的 S09/S10、历史附件、主人认证或任务控制。

## 启动

```bash
node selfhost/device/preview.mjs file-web \
  --work "$WORK" \
  --config operator-a="$WORK/workers/operator-a.json" \
  --config operator-b="$WORK/workers/operator-b.json" \
  --task-context "$WORK/task-context.json" \
  --port 0
```

`task-context.json` 是任务/设备上下文交给本入口的**绑定凭据**，不是终态展示数据：

```json
{"tasks": [
  {"taskId": "task-n06-phone", "room": "room-n06",
   "controller": "operator-a", "deviceId": "phone", "dir": "notes"}
]}
```

`/tasks` 登录页接受合成账号令牌（不显示、不记录令牌），登录成功后只显示该账号的任务卡片；点击
“打开设备文件浏览器”进入 `/?task=task-n06-phone`。服务端在页面和每次 API 调用时重新核对：会话必须
存在，会话 controller 必须拥有任务，目标设备必须是该账号已批准且在线的设备，浏览/预览/下载路径必须
位于 `dir` 内。请求不能传 `controller`/`to` 来切换身份；缺少登录、缺少任务、错误任务、错误设备或
任务目录外路径分别返回 `AUTHENTICATION_REQUIRED`/`TASK_REQUIRED`/`TASK_CONTEXT_MISMATCH`/
`TARGET_NOT_AUTHORIZED`。POST 必须同源；Cookie 为 HttpOnly + SameSite=Strict，回环本身不被当作
身份认证。页面明确标注“独立只读入口（非原版 Web）”，不冒充原版任务 UI，也不修改 task-ui 的历史/
附件逻辑。

启动后 stdout 打印一行 JSON（含 `url`、`controllers`、`loopbackOnly`、`readOnly`）。浏览器打开该
`url` 即可看到“设备文件”页面：选择操作员身份、选择已批准目标、浏览隔离 workdir、预览文本、下载到
该操作员配置的 `fileService.receiveDir` 并显示 SHA-256。

`--config` 的值必须是 `<controller-id>=<worker-config-path>`；配置路径只由启动者提供，浏览器请求不能
传入任意配置路径、令牌或命令。`--port 0` 由内核分配回环端口。生产/预览环境也可先 `preview.mjs build`
再直接运行 `dist/file-web.mjs`。

## 只读边界

- 仅 `listDir`、`stat`、`readFile`、`readFileChunk`；没有上传、删除、重命名、搜索、watch 或远程命令路由。
- 页面只显示账号目录中 `active` 且 relay 在线的目标；`pending`/`revoked`/仅 relay 成员不能替代账号授权。
- 目标 workdir 的 `../`、绝对路径、workdir 内符号链接逃逸由原版 `file-browser-core`/file-service 拒绝。
- 下载目的路径必须留在操作员 `receiveDir` 内；接收目录的父/最终符号链接由接收端安全写入器拒绝。
- 页面、API 与 WebSocket 全部回环；不开放公网，也不把回环双进程说成物理跨机。

## HTTP 接口（task-ui 可链接或嵌入）

| 方法 | 路由 | 说明 |
| --- | --- | --- |
| GET | `/tasks` | 最小 Host 任务入口（登录、任务卡片；非原版 renderer） |
| GET | `/` | 任务绑定文件页（需登录；无任务时失败关闭） |
| GET | `/api/health` | 适配器版本、`authenticationRequired`、`loopbackOnly`/`readOnly`；不泄露账号/任务 |
| POST | `/api/login` | `{token}` 合成账号令牌；成功后设置 HttpOnly 会话 Cookie |
| POST | `/api/logout` | 清除会话 |
| GET | `/api/session` | 当前会话 controller 及其拥有的任务 |
| GET | `/api/tasks` | 当前会话 controller 拥有的任务 |
| GET | `/api/task?task=ID` | 校验会话/任务/设备绑定并返回目标授权状态 |
| GET | `/api/targets?task=ID` | 只返回任务绑定目标 |
| GET | `/api/list?task=ID&path=REL` | 任务目录内列表 |
| GET | `/api/preview?task=ID&path=REL` | 任务目录内文本预览 |
| POST | `/api/download` | `{task,path,dest,expectSha256?,transferId?}` |
| POST | `/api/verify` | `{task,dest,expectSha256?}`，`dest` 相对会话 controller 的 `receiveDir` |
| GET | `/api/info?task=ID` | 原版 file-service 握手（schema v4） |
| GET | `/api/transfers?task=ID` | 当前会话 controller 的传输 journal |
| POST | `/api/cancel` | `{task,transferId}` |

错误响应为 `{ok:false,code,message,guidance?}`，并按错误类别返回 400/401/403/404/409/413/422/502/503。
POST 必须带同源回环 `Origin`；不返回令牌、配置内容或文件正文以外的私密数据。task-ui 只需链接或
iframe `/tasks` 这个最小 Host 入口；若要在自己的导航中展示入口，使用上面的只读接口即可，不需要
改动设备服务或 task-ui 的媒体/历史/任务控制代码。

## 与 N06 验收的对应

- G1：真实 Chromium 在最小 Host `/tasks` 用两个合成账号登录，只看到各自任务；从任务进入文件页后
  操作者/设备/任务目录被锁定并显示，两个隔离 workdir 实际列出各自目录、预览各自文本，显示
  `target`/`sourceDevice` 归属；错误任务/身份、无登录、无任务均不能读取对方目录。
- G2：真实 Chromium 用户操作下载合成文件并核对 SHA-256；在页面输入 `../`、绝对路径、符号链接逃逸和
  接收目录符号链接均被拒绝；请求不能切换 controller/target；撤销目标后旧任务页面返回
  `TARGET_NOT_AUTHORIZED`，另一账号/任务仍可在 Chromium 中浏览和下载。
- G3：可见页面 + 已验证 CLI 链（`file-cli.mjs`）的授权衔接、定向回归与运行依赖清单；仅两个同机隔离
  目录，不声明物理双机。

## 运行依赖

Node 20+ ESM；浏览器页面只用平台 `fetch`/DOM，不加载 CDN。真实浏览器验收使用现有
`playwright-core` 与 data3 上的 `chrome-headless-shell`（测试工具，不是生产依赖）。复用固定上游
`49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815` 的 `remote-file-service`、`file-browser-core`、
`device-link`、`device-link-protocol`、`device-link-relay`（Apache-2.0）以及 `ws` 8.21.1、`jose` 6.2.3、
`ignore` 7.0.5（MIT）。本次未新增 npm 依赖。完整清单由验收测试写入
`web-runtime-dependencies.json`。
