# D07-03 / C04 话题列表、成员搜索、反应与链接

原版 Web 群聊沿用 renderer 的话题列表和成员设置页。本功能专属验收覆盖：

- 话题列表的未读分割、关注、打开话题后的读位，以及读位之后另一账号的新回复；
- 群设置「成员」中的拼音检索，`yu` 只定位到中文成员「俞明」；
- 消息表情回应的添加、刷新后保留和再次点击取消；
- 消息中的回环 HTTP 链接在原版消息里可点击，并在新的浏览器页打开测试页。

## 可复核命令

在隔离 profile 上启动原版 Web、私有 SMTP sink 和一个回环 HTTP 测试页，导出两个合成账号的 Playwright
`storageState`。测试群必须包含两个合成账号、一个中文名成员和至少一个带回复的话题；
这些是受控夹具，不向真实群或真实用户发消息。

```sh
set -eu
: "${START_JSON:?}" "${OWNER_STATE:?}" "${SECOND_STATE:?}" "${OUT:?}"
: "${ROOM_ID:?}" "${LINK_URL:?}" "${CINDY_WORKTREE:?}" "${CHROME_BIN:?}"
START_JSON="$START_JSON" OWNER_STATE="$OWNER_STATE" SECOND_STATE="$SECOND_STATE" \
  OUT="$OUT" ROOM_ID="$ROOM_ID" LINK_URL="$LINK_URL" \
  TOPIC_ROOT_TEXT="${TOPIC_ROOT_TEXT:-Topic alpha root}" \
  CINDY_WORKTREE="$CINDY_WORKTREE" CHROME_BIN="$CHROME_BIN" \
  node selfhost/tests/task_topics_browser.mjs
```

脚本输出 `topics-members-reactions-links.json`，并生成：

- `topics-unread.png`：原版话题列表的「有新回复」分割；
- `topic-new-unread.png`：读位之后另一账号通过可见回复框发送的新回复；
- `topic-second-window.png`：同一账号第二窗口读到相同的未读；
- `pinyin-member.png`：群设置成员页输入 `yu` 后的「俞明」；
- `reaction-added.png`：消息上可见的 👍 回应；
- `link-message.png`：消息中的回环链接；
- `link-target.png`：点击后真实打开的测试页内容。

## 结果字段

- `threadDivider` / `threadNewText`：打开话题时旧读位后的蓝色 `NEW` 分割线；
- `threadFollowControl`：话题面板关注开关可见；
- `threadsBefore[].unread`、`unreadBefore`：列表分组和实际未读数；
- `threadsAfterRead`：打开话题后读位清零；
- `newUnread`、`secondWindowUnread`：之后的真实新回复在两个账号窗口一致；
- `secondUnread.count=0`：第二账号自己的读位和原账号隔离；
- `memberSearch`：拼音检索结果只含中文成员；
- `reactionAdded` / `reactionAfterReload` / `reactionAfterToggle`：添加、刷新保留、取消；
- `linkTargetUrl` / `linkTargetBody`：回环测试页的真实 URL 和内容。

Host 的话题投影由 `threadProjection` 从快照消息、`reads` 和 `threadRootId` 生成；打开话题时
`thread` 动作先取打开前读位并作为 `readBefore` 返回，再用 `markRead` 推进该账号的话题读位；
同一结果返回 `following` 供面板关注开关使用。

本轮目标回归 79/79 通过。
