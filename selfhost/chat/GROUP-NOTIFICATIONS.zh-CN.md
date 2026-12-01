# 群消息个人通知偏好

按固定 v0.1.150 的 bot-group-chat.md §8.5：/me 声明 groupNotificationSettings:1，使用已有 /conversations/{id}/read 的 notificationMode 写入本人偏好；all、mentions、none 三档；未手动设置时十位已加入的真人起默认 mentions（不计伙伴）。显式选择即使等于默认也保留；不改变读位、话题关注、接话与其他成员权限。

SQLite reads 增加 nullable notification_mode 列，旧库自动迁移，仍然只有一份个人偏好。快照 room.default_notification_scope 与 reads 的 muted/notification_scope 供原版投影消费。read.changed 在本人 actor scope 发布 readSeq/threadRootId/following/muted/notificationScope 完整状态；普通读位写入保留偏好。拒绝直聊、非真人、越权、话题通知写入及非法值。

专项 3/3：旧库迁移和重启、读位及话题关注独立、撤权和直聊拒绝，合入主树后复跑仍 3/3。原版移动客户端两同账号实例与其他测试账号在合并后的主树上共 111 次 HTTPS 请求通过，包括十真人门槛、三档、同账号同步、偏好与读位隔离及事件权限。证据 ../tests/group-notifications-20261202.json。受影响的四模块 24/24 在合并后复跑全通过（含专项 3 项、合同 8 项、话题 2 项、个人代答 11 项）；随后完整后端回归 **28 模块 / 202 项全部通过、0 失败、0 跳过（959.578 秒）**。本轮不验原生 GUI、桌面通知、APNs、灵动岛或 Android 推送。

复跑：按 selfhost/chat 的已有测试依赖运行 python -m unittest -v test_group_notifications；仓库根运行 python selfhost/tests/upstream_notifications.py --upstream <固定 v0.1.150 checkout> --esbuild <esbuild>。使用隔离临时目录。
