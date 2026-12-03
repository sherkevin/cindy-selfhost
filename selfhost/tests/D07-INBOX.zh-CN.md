# D07-02 / S02 收件箱、置顶、稍后与离线完成

原版 Web 任务收件箱沿用 renderer 的分区与行尾操作。专属测试覆盖：完成、独立置顶、
稍后处理、同会话双窗口并发、离线完成与离线稍后、重连只重放一次、离线期间另一窗口出现新进展，
以及第二合成账号看不到原账号任务/群。

Web shim 在离线时把同账号意图写入 `localStorage`（`cindy-selfhost-inbox-pending:<owner>:*`），
通过 `sessionsPush.onPatched` 立即把乐观 patch 推给 renderer；重连时按原 operationId 调
`taskInboxPatch`，Host 用 `replayFrom`（planRevision/latestPlanNote/status/snoozedUntil）做 stale
判断，过期意图不写入，因此新进展保留。服务端重启后任务状态从 Host profile 的 inbox JSON 恢复。

复跑时用隔离的 Host、端口和两个合成账号。启动器提供下列环境变量。
`START_JSON` 是启动器结果文件，`BOT_ID` 属于 `ROOM_ID`。
`OWNER_STATE` 和 `SECOND_STATE` 分别指向两个已登录的 Playwright 存储状态文件，
仅在隔离目录使用，不提交、不作为评审附件。三个补测脚本的 `STATE_FILE` 指当前操作账号，
第二账号测试还需 `OWNER_STATE` 反查原账号不可见。

```sh
set -eu
: "${REAL_E2E_ROOT:?}" "${CINDY_WORKTREE:?}" "${HOST_ORIGIN:?}" "${PROFILE_DIR:?}"
: "${ROOM_ID:?}" "${ACCOUNT_EMAIL:?}" "${SECOND_EMAIL:?}" "${MAIL_FILE:?}" "${CHROME_BIN:?}"
: "${START_JSON:?}" "${BOT_ID:?}" "${OWNER_STATE:?}" "${SECOND_STATE:?}"
export REAL_E2E_ROOT CINDY_WORKTREE HOST_ORIGIN PROFILE_DIR ROOM_ID ACCOUNT_EMAIL
export SECOND_EMAIL MAIL_FILE CHROME_BIN START_JSON BOT_ID OWNER_STATE
export OUT="$REAL_E2E_ROOT/evidence" BOT="$BOT_ID"
node selfhost/tests/task_inbox_browser.mjs
STATE_FILE="$OWNER_STATE" node selfhost/tests/task_inbox_offline_snooze.mjs
STATE_FILE="$OWNER_STATE" node selfhost/tests/task_inbox_pin_alone.mjs
STATE_FILE="$SECOND_STATE" node selfhost/tests/task_inbox_second_account.mjs
START_JSON="$START_JSON" PROFILE_DIR="$PROFILE_DIR" \
  STATE_FILE="$OWNER_STATE" SECOND_STATE="$SECOND_STATE" \
  node selfhost/tests/task_inbox_sidebar_cross_window.mjs
```

逐项记录命令、实际退出码及证据路径到 `checks.json`。主旅程提供 `inbox-journey.json`
和 `inbox-*.png`。补测分别提交 `offline-snooze.json`、`pin-alone.json`、`second-action.json`，
并单列 `offline-snooze.png`、`offline-snooze-after-reconnect.png`、`pin-alone.png`、`second-action.png`。
重启核对使用同一份 profile，按任务 ID 逐条比较状态、置顶、稍后与归档时间。
第 34 轮实跑 Host 重启前后各有 8 条且逐字段相等（`restart-compare.json` 的 `preCount`/`postCount` 均为 8、`equal=true`）。

任务列表按计划最新进度排序。后台状态更新不提前唤回稍后任务，属于该计划的新输入按其消息时间唤回。
只有配对账号可以修改自己的 Host 隐藏项目和主视图设置。`task_inbox_sidebar_cross_window.mjs` 在同一账号的两个原版窗口中隐藏一个真实项目与主视图 ID，窗口 B 立即收到 storage 刷新；两窗 reload 后仍保留，Host `owners/<key>/sidebar-settings.json` 落盘，第二合成账号读不到这两个值。浏览器的置顶顺序与 Host 分开保存。

账号切换会清理旧账号的收件箱 pending 与本地置顶顺序，并按新账号重载 sidebar 镜像；本地回退只保存 `pinnedOrder`，隐藏项目/主视图仍走 Host settings。离线稍后测试不宣称离线重载 Host 页面（浏览器隔离期间页面无法重新取回），重连后额外断言实际“稍后处理”分区出现该行与时间。呈现层测试在 reload 后展开稍后分区断言任务可见，而不只检查 API 行。
