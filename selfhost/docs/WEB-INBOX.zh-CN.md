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
  步骤/当前阶段；真实计划补充来自 `plans.comment` 的 `note_message_ids`，无关群公告不会成为
  任何任务的进展。群内消息可在详情中阅读，但列表的进展只取计划请求/步骤/真实计划补充。
- 返回用浏览器返回或继续使用侧栏；收件箱模式与筛选条件保持不变。刷新、重新登录和重启入口后，
  任务与来源仍可再次打开。
- 两个同名任务用群 + 计划区分；行 id 为 `web-plan:<room>:<plan>`，点击各自进入自己的来源群，
  不会串群。
- 任务行预览只显示计划自身的状态/步骤和真实计划补充（例如 `补充：…`）；即使群里只有一个计划，
  普通群消息或公告也不会被当成该任务的进展。
- 只有仍能读取来源群的登录账号能看到详情和来源。非成员或已退群时原版群页显示稳定的
  “无法加载这个群聊”提示；来源消息较旧或不可用时，浏览器给出可见提示“只能打开来源群”，并按群
  打开而不伪造 `messageId`。本机缓存和待同步操作按账号分开。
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

S02/S09 完整浏览器用例（同群两个同名任务、真实计划补充、无关公告、较旧来源、置顶/稍后/归档、
第二窗口、同一浏览器换号与整套重启）：

```sh
REAL_E2E_ROOT=... CINDY_WORKTREE=... HOST_ORIGIN=... PROFILE_DIR=... ACCOUNT_EMAIL=... \
SECOND_EMAIL=... MAIL_FILE=... CHROME_BIN=... BOT_ID=... PYTHON_BIN=... LAUNCHER=... \
BACKEND_REPO=... SMTP_PORT=... node selfhost/tests/task_inbox_progress_browser.mjs
```

本机实测（2026-12-02，同一提交）：同一群的两个同名任务中，只有 A 的行预览显示
`补充：NOTE-A 真实计划补充…`（来自 `plans.comment` 的真实 `note_message_ids`），B 没有；
无关群公告既不在 A 也不在 B 的预览中。点击 A/B 分别定位到同一群各自的 `?messageId=` 来源。
较旧来源（来源消息早于一页 100 条）任务显示可见提示并按群打开、不带伪造消息 id。
A 置顶、B 稍后一小时、D 归档均通过可见控件完成；第二窗口看到相同任务；
同一浏览器清除 A 的配对会话后 B 登录为空且打开该群得到“无法加载这个群聊”；
整套入口重启并 A 重新登录后，A 的置顶、真实补充与来源、B 的稍后、D 的归档全部保留。
执行前后 `group_work` 行数均为 0（没有隐式 Agent 任务或模型调用）。证据目录：
`/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/controller-review-03/followups-20261202/oss-full-modules-94NL0A9N/task-ui/` 下的 `t13b-journey.json` 和 `t13b-*.png`。
