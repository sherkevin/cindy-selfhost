# 群里的 Cindy：每群一个公共助手（§9 首片）

固定上游 v0.1.150 的群聊把「群里的 Cindy」建模为一个不属于任何账号的公共 bot：`/me` 同时返回 `capabilities.groupAssistant = 1` 和顶层 `groupAssistantActorId`；移动端只有在后者是合法 UUID 时才保留该能力，桌面端也用它识别公共助手。成员视图用 `assistant: true` 标记，房间视图用 `room.assistant` 表示开关；设置页通过同一 PATCH 提交 `assistant: true/false`。执行领取端按 `requester_id` 过滤：公共 Cindy 的回合只由发起请求的账号领取，其他成员没有入口。

服务端按同一口径实现，作为部署开关提供：

- `AINDY_GROUP_ASSISTANT=1` 时，`/me` 声明 `groupAssistant: 1` 与 `groupAssistantActorId`；未开启时响应与之前完全一致。Cindy 的 actor id 由固定命名空间生成（`uuid5`），所有群共用同一个公共身份。
- 新建的群自动加入 Cindy 并默认开启；服务首次启用该能力时，升级前已经存在的群保持关闭（与 §9「新建的群默认开，服务端升级前就有的群默认关、接话方式不变」一致），由群管理打开后才加入，跳过私聊、已归档、已解散的房间。开关只影响群聊，直聊永远没有它。它是 `kind='bot'` 的成员，但 `ownerActorId` / `ownerName` 在成员视图中为空，客户端因此显示朴素的「Cindy」，不附加任何人的名字；`/actors` 不返回它，也不能像伙伴一样被移除（成员管理只接受解禁动作）。
- 派发：`all` 模式下未点名的群消息只创建 Cindy 一个执行，伙伴不再入队；`mentioned` 模式下未点名保持安静；显式 @Cindy 正常创建它自己的回合，@伙伴仍按原逻辑派发。单发言队列的 `continue` 在无点名时同样优先 Cindy。
- 开关：群主/管理员 PATCH `assistant`，关闭时移除成员并撤销它在该群尚未完成的执行，重新打开恢复同一个公共身份，不会产生第二个 Cindy。没有 `room_settings` 行的群按开启处理，关闭动作因此始终生效。
- 执行归属：公共 Cindy 没有自己的账号。发起人在自己的账号下用 `X-Chat-Actor: <Cindy>` 领取，服务端只返回 `requested_by` 等于该账号的执行；完成/心跳同样要求该账号，并继续校验执行器与租约。用 Cindy 身份做领取/执行以外的写操作会被拒绝，普通伙伴仍走严格的账号归属检查。停止只认本轮请求人；讨论队列中 Cindy 的步骤也按发起人判定跳过与整卡停止归属。

验证（合并后的主树，2026-12-02）：

- 专项 `test_group_assistant` 6/6：公共身份与能力位、未点名 `all` 只派 Cindy、@Cindy 单回合且仅请求人可停、开关关闭恢复伙伴派发并可再开、助手不能按普通成员移除、升级前已有的群保持关闭而升级后新建的群默认开启。
- 受影响后端 10 模块 99/99（425.9 秒）：合同、计划、单发言、跳过、回复模式、通知、生命周期、工作队列、运行控制、runner API。
- 固定 v0.1.150 未修改移动客户端在真实回环 HTTPS/SQLite 上 56 次请求 PASS：客户端凭合法 `groupAssistantActorId` 采用能力、未点名消息只产生 Cindy 执行、请求人领取并完成后消息投影为 Cindy、`mentioned` 模式未点名安静、非请求人停止 403、原生设置动作关闭开关后恢复伙伴派发、再打开还原同一身份。执行器为合成 worker。
- 完整后端 **30 模块 / 228 项全部通过，0 失败、0 跳过（1065.262 秒）**，同日小节见 `docs/VERIFICATION.zh-CN.md`。

复跑：
```sh
python selfhost/tests/upstream_group_assistant.py --upstream <固定上游源码> --node <node> --esbuild <esbuild>
cd selfhost/chat
AINDY_GROUP_ASSISTANT=1 python -m unittest -v test_group_assistant
```

边界：本片自身不声明 `groupAssistantDevice`，固定桌面端在该能力缺失时不会领取公共 Cindy 的回合，因此这个部署开关默认关闭，只适用于由受控执行器领取的部署。每成员选择执行电脑、`assistantComputers`、`/assistant-device` 与未绑定等待提示见第二片 [群里的 Cindy：每位成员选择执行电脑](GROUP-ASSISTANT-DEVICE.zh-CN.md)：开启 `AINDY_GROUP_ASSISTANT_DEVICE=1` 后 `/me` 才声明该能力。真实桌面/手机图形界面、设备选择、真实模型与人工验收未做，矩阵维持 10/13/57。
