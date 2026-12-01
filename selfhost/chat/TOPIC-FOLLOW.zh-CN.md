# 群话题关注和未读

固定上游 v0.1.150 移动客户端的 `followThread` 先取 snapshot 的当前读位，再 POST `/v1/conversations/{id}/read`，提交 `threadRootId/readSeq/following/operationId`。服务端持久化账号自己的关注状态，与读位独立；关注或取消关注不会推进已读位置，旧设备提交的读位不会覆盖较新的读位。普通已读更新仍单调增加。

群 snapshot 按时间倒序返回最近最多 100 条消息，包含话题回复，供原版话题索引与未读数计算；普通 messages 列表仍按主时间线或指定话题分页。状态变化由账号作用域的 read.changed 事件传播。非成员不能关注、读状态或查历史；其他群的根消息、回复消息和非法 following 值均拒绝。

隔离验证：原版客户端创建两个话题、回复、搜索、表情反应、关注、阅读与取消关注共 21 次实际 HTTPS 请求全部通过；新增 test_topic_follow 2/2，通过真实 HTTP 与 SQLite 验证重启保留关注及读位、跨账号隔离、成员撤权和非法参数。已并入 23d82bfc，并在该树上通过 23 模块 / 146 项完整后端回归（560.620 秒）。此证据不代表原生界面拼音查找与外链点击已验，也不提高 C04 整行状态。

复跑：安装现有 requirements，进入 selfhost/chat，运行 python -m unittest -v test_topic_follow；仓库根运行 python selfhost/tests/topic_follow.py <固定上游源码 checkout> <esbuild 路径>，PATH 使用可运行 fetch 的 Node，TMPDIR 指向独立验证目录。测试仅使用合成身份、回环 HTTPS 与临时数据库。
