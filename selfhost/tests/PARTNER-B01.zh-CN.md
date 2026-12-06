# 伙伴创建、资料、头像、角色、目录导入与归档恢复（B01）

基线：正式 selfhost `e411f7aefc9d5f4860a86d52513a494f954f388c`，在分支上用正常 Git 合并（merge `9ed6478b`，父 `7f00058b`/`e411f7ae`），保留已有 S03 控制和侧栏。当前代码/测试候选 `4517e3f8`；历史实测代码 `9189a33c`、`9f485734` 及合并 `9ed6478b` 的时长和适用范围在下方分别列明。测试只用 data3 隔离 profile/端口/邮箱/合成目录和测试头像。

## 原版浏览器实测

`s03` 之外的独立入口 `selfhost/tests/harness/b01_partner_web_run.py`（同一个隔离 original-web Host/renderer、fresh profile、唯一端口、隔离 SMTP/邮箱、唯一 `CINDY_HOST_*` 目录）：

1. 通过原版侧栏「新建 → 新建伙伴」打开创建弹窗，原版模型选择器选择 operator 模型，生成伙伴；创建时渲染器提交的头像被 Host 保存为有界 image data URL，刷新后仍显示。
2. 进入伙伴资料页（资料页标签），改名并失焦保存；从原版头像选择器「上传图片」上传测试 PNG，完成裁切后保存；刷新后名称、头像和 actor id 不变。
3. 原版「从其他 Agent 导入」入口读取隔离合成目录 `source.json`，导入后得到 `B01 synthetic directory` 伙伴，身份来自目录 external id，头像来自目录；第二次通过同一 `companionImport` 适配器导入同一目录返回同一 actor，不新建第二份。
4. 通过 Host 伙伴动作归档种子伙伴，侧栏出现「需要处理的伙伴」；恢复后 actor id、名称和头像保持；恢复结果同一 actor。角色变更通过原版群账号的 `manage` 伙伴动作设置为 `admin`，重新读取成员角色为 `admin`。
5. 第二个隔离合成账号「Other Owner」正常邮箱登录后看不到第一个账号的伙伴，直接 `updatePartner` 返回 `NOT_FOUND`，未拥有该 actor；保留拒绝截图。

截图：`01-signed-in`、`02-partner-created`、`04-imported`、`05-import-duplicate`、`05-partner-archived`、`06-partner-restored`、`07-other-account-rejected`、`08-after-restart`。头像刷新界面复用历史 `t37-b01-final2` 的 `03-profile-avatar-refresh.png` 及其同目录 `b01.json`（代码 `d816a142`，身份 B01 Partner 892187），不把它混入本轮身份；当前轮 b01.json 提供同名账号的 created/profileAfterReload 摘要。

## 服务端与 Host 回归

- `test_runtime_partner_convergence`：8/8（59.042s，EXIT 0），含身份、名称、预设头像、群角色、退休停止工作、同一 external 重导入同 actor、另一账号 403、恢复复用 actor/历史。
- Host `web-shim.test.mjs`：26/26（1.540s，EXIT 0），确认新 shim 路由没有破坏既有 preload 路径。
- 原有 `task_preview_browser.mjs`：1/1（120.165s，EXIT 0），原版配对/登录/伙伴/群/任务状态流程保留。
- 收敛 21/21（104.206s）和队列/计划/runner 76/76（393.814s）EXIT 0。
- 渲染器构建：`apps/desktop: vite build --config vite.renderer.config.ts` EXIT 0。

## 代码与边界

- Host `createPartner/updatePartner` 接收 creation/portrait 的 image bytes，转换为有界 `data:image/(png|jpeg|webp);base64`；server `profiles` 接受最多 300 KB，HTTP `client_max_size` 从 128 KiB 提升到 512 KiB；renderer `BotAvatar` 支持 data-image。
- Host `ownedBots` 暴露 enabled/status；shim 列表不再把所有伙伴硬编码为 active，归档伙伴进入原版「需要处理的伙伴」。
- shim 提供原版 `localDb.bots.chooseAvatarSource/chooseAvatar` 和 `companionImport.*` 适配；Host 只读取 operator 配置的 `CINDY_SELFHOST_IMPORT_DIR/source.json`，不向页面暴露任意路径。
- 原版 UI 的创建/资料/导入流程是真实 Chromium 点击；角色与归档/恢复由同一登录页调用 Host 的既有伙伴/群动作完成，截图记录列表状态。未用专用测试页面代替创建/资料/导入入口。
- 边界：没有真实模型调用、真实凭据、外部网络、改表、发布、两小时耐久或物理双机；D04/M08 及并行接口未改。

## 034 退修复核

- **头像 MIME**：Host `dataAvatar` 按 base64 字节嗅探 PNG/JPEG/WebP，修复原先把 JPEG 字节硬编码成 `image/png` 的缺陷；服务端伙伴 profile 路径允许 300 KB data-image，其他路由由 `body_limits` 中间件保持 128 KiB；群头像 `accepts_avatar` 默认不允许 data URL。
- **导入完成**：shim 为导入伙伴建立 canonical session 映射，`companionImport.start` 返回 `canonicalSessionId`；原版 `BotImportForm` 的「打开伙伴」可用并导航到导入伙伴，导入后路由刷新使侧栏显示新身份。重复导入仍返回同一 actor。
- **拒绝画面**：第二账号对第一账号伙伴调用 `localDb.bots.get`/`updatePartner` 返回 NOT_FOUND，原版页面显示「无权访问这个伙伴（NOT_FOUND）」提示，截图保留。
- **重启**：B01 harness 在创建/导入/恢复后停/启 original-web Host（同一隔离 profile、新 pair 登录），重新读取 created 的 actor id/name/`data:image/jpeg` 头像、imported actor id 和 restored seeded active 状态；`restart.json` 记录 stop/start 退出码与 signal。
- **证据**：候选 `2b13c0de` 的 browser、restart、server 8/8、Host shim 26/26、原版 1/1、21/21、76/76 和构建日志；截图补全 01/02/03/04/05/06/07/08 共 10 张（含 duplicate/archive/restore/restart）。

## 035 退修复核

- **body 预算**：`body_limits` 现按路径区分：伙伴 profile 512 KiB（实际 avatar 校验 300 KiB），已有 `/v1/conversations/{room}/import` 保留 256 KiB，其余路由 128 KiB；`content_length` 缺失的 POST/PATCH 先读取实际 body 再按上限拒绝，避免 chunked 绕过。TestClient 实测 profile 300k/import 200k 不被 413 拦截，普通 200k 为 413、普通 100k 不被拦截。
- **任务列表隔离**：canonical partner session 不再注入 `localDb.sessions.list`（任务收件箱），只由 `localDb.sessions.get/getMany` 在打开伙伴时按 id 解析；原版伙伴打开/侧栏刷新保持，任务列表不被伙伴对话行污染。
- **证据绑定**：候选 `9189a33c`；browser、restart、server 8/8（36.425s）、Host shim 26/26（1.602s）、原版 1/1（120.678s）、收敛 21/21（91.545s）、队列 76/76（408.922s）、body-limit 实验和构建日志均记录同一候选；10 张原版截图含创建/重复/归档/恢复/重启。

## 036 在正式 e411 上重跑

- 正式基线 `e411f7aefc9d5f4860a86d52513a494f954f388c` 以正常 merge `9ed6478b` 同步；历史代码候选 `9189a33c` 的报告修改已保留，本轮新代码/测试候选为 `9f485734`。报告不尝试写入最终 docs 提交自身哈希。
- 重新构建 renderer；B01 browser 在原版创建/资料/导入/归档/恢复/第二账号/重启流程全部通过；重复导入返回同一 actor 并显示“该目录已导入过，复用已有伙伴”，05/04/06 截图字节已区分（duplicate 与 restored 不再相同）。`taskInbox` 回归为 0 个 partner synthetic 行。
- 复核：server 8/8（71.946s）、Host shim 30/30（6.396s，d816a142）、原版 browser 1/1（120.093s）、收敛 21/21（180.005s）、queue 76/76（566.155s）、body-limit 探测、merge `FORMAL_ANCESTOR=0`、renderer build EXIT 0。
- 证据原件与报告副本由本席 jobs 目录保全，检查 SHA256SUMS；工作树交付前保持干净，生成物不提交为测试产物。

## 037/038 最终复核

- **截图时序**：创建阶段 `created.avatar` 为默认狗 PNG，上传/刷新后为 JPEG；报告不再把两者混写。旧 `t37-b01-final2` 的 `03-profile-avatar-refresh.png`（代码 d816a142，身份 B01 Partner 892187）在资料面板和头像渲染完成后拍摄，单独作为历史头像界面证据；当前 4517e3f8 轮 b01.json 独立提供 created/profileAfterReload 摘要，不混合身份。02-model-open（QA Owner 侧栏和已登录模型选择器，替代启动画面 01）、02-created、04-imported、05-duplicate、05-archived、06-restored、07-denied、08-restart 均按当前身份分别列入 checks。
- **重启/拒绝/去重**：restart.json（stop/start 退出码/signal/stdout/stderr）和 08 截图单独列出；start 的 hostRuntime.state=error/HOST_START_FAILED 是宿主钥匙串诊断，ok=true 且原版 Web 通道登录/渲染正常，不影响 B01；第二账号 NOT_FOUND 红条；重复导入显示“该目录已导入过，复用已有伙伴”，05/04/06 截图 SHA 不同。
- **容量**：content-length 与 chunked 双矩阵均实测：profile 300k/import 200k 不 413，其他 200k 413，其他 100k 不；chunked import 200k 非 413、300k 413，profile 300k/600k 分别非 413/413。import 的 256 KiB clone 在中间件读取前设置，handler 复用同请求 JSON。
- **真实历史导入**：`test_partner_history` 在真实隔离账号/房间上以 40 条约 200KB 分块消息导入，新增 40；同一 operationId 重放新增 0；标准库 aiohttp + SQLite，不新增包。
- **绑定**：host shim 30/30 日志在 4517e3f8 上重跑（4.095s）；d816a142 历史为 30/30（6.396s）；partner/history 9/9（48.170s，另有单独 1/1 4.424s）、原版 1/1（121.381s）、收敛 21/21（69.027s）、队列 76/76（375.961s）、server 测试树 22918224、merge 9ed6478b/e411f7ae、构建 9ed6478b；报告按实际 SHA 标注。测试产物在 jobs turn038-b01-final，SHA256SUMS 校验，Git 交付时干净。
