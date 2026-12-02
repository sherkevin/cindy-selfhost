# 原版 Web 任务收件箱（自托管）

登录原版 Web 后，左侧任务列表的每一行对应你在这个自托管项目里可见的一条群任务（群计划）。
打开侧边栏顶部的「切换到收件箱模式」即可进入收件箱；再点同一按钮返回任务列表。

## 收件箱里能做什么

- **待处理 / 进行中 / 稍后处理 / 已处理** 四个分区。任务默认进入「待处理」；「稍后处理」按
  唤回时间排列；「已处理」按完成（归档）时间倒序。
- 行尾悬停显示「稍后处理」和「完成」；右键菜单可「置顶/取消置顶」。
  - **完成**：归档这条任务，并从待处理移除。
  - **稍后处理**：选择 1 小时后、3 小时后、今晚、明天、下周一或自定义时间；到期只影响列表
    展示，不会启动 Agent。
  - **置顶**：保持在置顶区，同时仍按状态出现在对应分区。
- 收件箱按账号保存。同一账号换一个浏览器窗口或重新登录，看到的是同一份置顶/稍后/完成状态。

## 离线和恢复

- 断网时仍可点「稍后处理」或「完成」：操作带着唯一 operation id 进入本浏览器的待同步队列，
  行立即移动；恢复联网后会逐项提交，服务端按 operation id 去重，不会多
  完成一次或丢消息。
- 离线时任务列表用本浏览器最后缓存的快照；恢复后会重新读取服务端的最新任务和状态。
- 服务端把收件箱状态保存在操作员 profile 的 `original-web/inbox.json`（0600，按账号分区），
  重启 Host/入口后仍在。

## 账号隔离与边界

- 任务来自你已加入的群；另一个自托管账号看不到你的任务，也读不到你的稍后/置顶/完成状态。
- 这里管理的是**收件箱状态**（置顶、稍后、归档），不会改变任务本身的执行状态；任务是否在
  运行仍由群计划和 runner 决定。
- 网页只能修改自己的收件箱状态，不能创建 runner 授权或读取任何令牌。伙伴关联仍走
  `original-web.py link-partner` 的操作员显式授权流程。

## 从任务回到来源群与详情

- 点击收件箱里的任务行（标题等非按钮区域）会在原版群页打开该任务：地址是
  `#/bots/groups/<room>?messageId=<来源消息>`，群时间线定位到来源消息，安排卡显示实际请求、
  步骤/当前阶段，后续群消息就是可读进展与补充。
- 返回用浏览器返回或继续使用侧栏；收件箱模式与筛选条件保持不变。刷新、重新登录和重启入口后，
  任务与来源仍可再次打开。
- 两个同名任务用群 + 计划区分；行 id 为 `web-plan:<room>:<plan>`，点击各自进入自己的来源群，
  不会串群。
- 单任务群的最新消息显示在该任务行预览（例如新增的进展消息）；多任务群保持计划预览，避免把
  群聊误记到每条任务。
- 只有仍能读取来源群的登录账号能看到详情和来源。非成员、已退群或来源消息不在当前加载范围时，
  原版群页显示稳定的“无法加载这个群聊”提示，或按群打开而不伪造 `messageId`；本机缓存和待同步
  操作按账号分开。
- 打开/返回/发送普通进展消息不会启动 Agent，也不会改变计划的执行状态或下发新任务。

## 复用与许可

本功能复用 Cindy v0.1.150 的原版 renderer 与组件（仓库根 `LICENSE`，Apache-2.0）：任务列表/
收件箱 `apps/desktop/src/renderer/features/cc-agent/sidebar/TaskInbox.tsx`、任务行
`SessionCard.tsx`/`SessionItem.tsx`、任务菜单 `SessionTaskMenu.tsx`、群聊与来源定位
`apps/desktop/src/renderer/features/bots/BotGroupChatView.tsx`（其 `?messageId=` 跳转）、计划卡
`apps/host/src/selfhost-web-groups.mjs` 投影的 `cindy.plan`。Host/自托管桥在
`apps/host/src/selfhost-web-inbox.mjs`、`selfhost-web-groups.mjs` 和 `apps/web/shim.js` 中做
最小适配；没有新增依赖，也没有分发闭源二进制或凭据。

## 验证

```sh
node selfhost/tests/task_preview_inbox.mjs
```

纯模型用例覆盖两条任务的置顶/稍后/完成、归档任务在计划消失后仍保留、第二账号状态隔离和
operation 去重。浏览器用例使用隔离 profile、合成任务和测试 SMTP，不调用模型。

同一账号的浏览器队列按操作独立保存。重连时，服务端会比较断网时看到的计划版本和收件箱状态。期间出现新进展、另一窗口已改变分区、唤回时间已过，都会保留当前服务端状态；运行中的计划不会被旧的离线完成操作归档。退群后该群归档同步隐藏，退出账号时会清除该账号在本机的快照和待同步操作。

原版浏览器用例可按以下方式复跑。

```sh
REAL_E2E_ROOT=... CINDY_WORKTREE=... HOST_ORIGIN=... PROFILE_DIR=... ROOM_ID=... \
ACCOUNT_EMAIL=... SECOND_EMAIL=... MAIL_FILE=... CHROME_BIN=... BOT_ID=... \
node selfhost/tests/task_inbox_browser.mjs
```

S09 浏览器用例（两个群、两个同名任务、来源/返回、进展、第二窗口与第二账号）：

```sh
REAL_E2E_ROOT=... CINDY_WORKTREE=... HOST_ORIGIN=... PROFILE_DIR=... ACCOUNT_EMAIL=... \
SECOND_EMAIL=... MAIL_FILE=... CHROME_BIN=... BOT_ID=... \
node selfhost/tests/task_inbox_source_browser.mjs
```

本机实测：两个同名任务分别在 `Detail room A/B`，点击后地址分别指向
`?messageId=<各自来源>`，群页显示“同名步骤”安排卡；在 A 群插入 `PROGRESS-A-...` 后刷新，
只有 A 的任务行预览包含该进展，B 不受影响；重启入口并重新登录后，A 的新进展仍在预览中，
点击仍回到 A 的来源消息；第二账号直接打开该群得到“无法加载这个群聊”的稳定提示。证据：
`task-ui-build/real-e2e/evidence/inbox-detail-journey.json`、`inbox-detail-final.json` 及
`s09-*.png`。
