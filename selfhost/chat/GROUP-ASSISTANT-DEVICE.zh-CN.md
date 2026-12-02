# 群里的 Cindy：每位成员选择执行电脑（§9 第二片）

首片让每个群有一个不属于任何账号的公共 Cindy；本片补齐「谁问就在谁的电脑上跑」：请求人在本群选择自己的执行电脑，服务端只把该回合交给这台电脑领取。固定上游 v0.1.150 的契约（`docs/dev-rules/protocol-compatibility/group-assistant-device.md`）包括四部分：`/me` 的 `capabilities.groupAssistantDevice`、群快照的 `assistantComputers` 与 `room.assistant_device_id`、`POST /conversations/:roomId/assistant-device`、以及未绑定时的等待与提示。

服务端实现（部署开关 `AINDY_GROUP_ASSISTANT_DEVICE=1`，且必须同时开启 `AINDY_GROUP_ASSISTANT=1`）：

- 能力位只在两片都开启时声明 `groupAssistantDevice: 1`；未声明时客户端不探测、不领取群 Cindy 的执行，首片行为保持不变。
- 电脑目录：`account_devices` 记录账号登录过的设备与桌面领取时报告的名字；`assistant_computers(actor)` 合并该表与 `login_sessions` 中的设备，快照为群成员返回本人的 `assistantComputers: [{id,name}]` 和 `room.assistant_device_id`（未绑定为 null）。其他成员的电脑不会出现在本人的列表里。
- 绑定：`POST /conversations/:roomId/assistant-device` 只接受 `{operationId, deviceId}`，要求调用者即会话本人、是群成员、且该群启用了 Cindy；普通请求只能绑定本账号已有的设备（`DEVICE_NOT_OWNED`）。桌面建群或加群携带 `X-Chat-Desktop: 1` 时，服务端从已认证会话取设备并自动绑定，不信任请求体；手机直连与升级前的成员关系由本人手动选择。
- 领取：公共 Cindy 的执行仍只允许请求人领取，且只有在设备等于该群为该成员绑定的电脑时才领取得到。未绑定时，第一次领取把该回合置为 `needs_input`，写入一条 `cindy.group-assistant` 的 `executor_unavailable` 卡片（`requesterId` 为请求人、`reason: 'unbound'`），并继续寻找其他群可运行的回合。绑定成功后 `release_waits` 把本人该群所有等待中的请求改回 `queued`，原请求继续。
- 执行视图：命中绑定时 `start()` 记录设备，`view()` 返回 `executor: {deviceId}`；同一账号的其他电脑、未绑定设备的密钥都领取不到，也不会消耗该回合。其他成员既看不到这条等待（客户端按 `needs_input` 与请求人过滤），也不能领取。
- 租约归属：已领取执行的重复 claim，以及 heartbeat / complete / fail / cancel 等执行写入，都必须来自实际领取设备；服务端在返回幂等回执之前先校验请求人与设备。升级前已领取、`device` 为空的旧租约按上游「已领取的任务沿用原租约」继续，不受新校验阻断。
- 关闭开关：撤销 Cindy 时，等待中的 `needs_input` 与排队/运行中的执行一起取消（`revoke_bot` 状态集合扩展）。

验证（合并后的主树，2026-12-02）：

- 专项 `GroupAssistantDevice` 6/6（27.337 秒）：能力位与本人设备、未绑定等待与 `unbound` 卡片、绑定后放行并只在绑定设备领取（`executor.deviceId`）、同账号另一设备领取为 null、拒绝非本人设备、桌面建群自动绑定、桌面加群自动绑定、关闭开关取消等待中的请求。
- 独立复核 `AssistantDeviceReview` 2/2（8.939 秒）：同账号另一设备重放已领取的 claim 与 heartbeat 均 403，原设备 heartbeat 与完成不受影响；等待中的 `needs_input` 可由请求人直接取消，随后绑定不会复活。复核在隔离快照上先复现这两项失败（同账号另一设备重放可返回活动租约、等待项停止后进入无租约的 `stopping`），修复后纳入主树测试。
- 模块 `test_group_assistant` 12/12（首片 6 项 + 本片 6 项），加上复核模块共 14/14（66.203 秒）。
- 受影响后端 10 模块 92/92（418.311 秒）。
- 固定 v0.1.150 未修改移动客户端在真实回环 HTTPS/SQLite 上 45 次请求 PASS：`/me` 声明能力与本人设备、快照只列本人电脑且未绑定、未绑定请求由客户端投影为 `assistantDeviceWaits` 且其他成员看不到、原生 `assistantDevice` 动作绑定后放行、另一台电脑领取不到、执行视图带 `executor.deviceId`、回答投影为 Cindy。首片原生脚本仍为 56 次请求 PASS。
- 完整后端 **32 模块 / 255 项全部通过，0 失败、0 跳过（1149.601 秒）**，同日小节见 `docs/VERIFICATION.zh-CN.md`。

复跑：
```sh
python selfhost/tests/upstream_group_assistant_device.py --upstream <固定上游源码> --node <node> --esbuild <esbuild>
cd selfhost/chat
AINDY_GROUP_ASSISTANT=1 AINDY_GROUP_ASSISTANT_DEVICE=1 python -m unittest -v test_group_assistant test_assistant_device_review
```

边界：`reason: 'offline'` 已由同日「电脑离线提示」小节补齐（服务端按账号记录每台电脑最近一次探测，静默超过 90 秒即视为离线并提示一次）；等待中的 `needs_input` 仍没有超时（上游把 `unclaimed_timeout` 限定在 `queued`，文档将其列为服务端遗留）。未验证真实桌面/手机图形界面的电脑选择与卡片、真机、真实模型或人工验收；80 项矩阵维持 10 已验 / 13 局部 / 57 未验。
