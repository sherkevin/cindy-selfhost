# 讨论队列：只跳过自己伙伴的未开始发言

固定上游 v0.1.150 的 `apps/mobile/src/chat/chatServerClient.ts` 跳过分支：仅 `kind='talk'` 的 `running` / `waiting` 队列可用。跳过未来 `pending` 步骤要求计划声明 `supportsPendingSkip === true` 且不带 `executionId`；跳过当前队首只允许在它仍为 `queued` 时，并须提交与 `activeExecution` 完全一致的 `executionId`。客户端的归属门是 `mayStopWork(members, self, target.botId, plan.creator_id)`；对个人伙伴只看 `isOwned`，`plan.creator_id` 只在公共 Cindy（assistant）分支生效。`actPlan` 另要求调用者是计划发起人或群管理，所以非发起人/非管理的伙伴主人在这版固定客户端上没有跳过入口；服务端仍以该步骤伙伴的主人作为唯一边界，不因群管理身份放行。这与产品规则 §4.0（2026-11-16 修订）一致：个人伙伴仅主人可停止，单步跳过同样检查该步的归属，群主/管理员不获得额外权限。

服务端按同一口径复核：当前账号必须是该步骤伙伴的主人，计划版本必须匹配，未来步骤必须仍为 `pending`，当前步骤必须仍在 `queued`；已经领取的执行不能用 skip 停止。未来步骤标记 `skipped`、不创建执行；当前 `queued` 步骤取消执行后标记 `skipped`，再按原顺序推进。跳过不改变后续位置，第六位起仍等 `continue`；等待期间跳过最后一个未完成的 `pending` 步骤时关闭队列；`continue` 接受当前步骤为 `done` 或 `skipped`。已跳过步骤不参与整卡停止的归属检查。只作用于 talk 讨论队列，不改变工作分工卡 §7.4。

验证（均在合并后的主树上）：专项 `test_owned_queue_skip` 20/20（原单发言 16 项 + 新增 4 项：pending 后跳过当前 queued 且重放不重复、已领取执行拒绝跳过、其他主人的伙伴拒绝跳过、等待中跳过最后一个 pending 关闭队列）；受影响四模块 62/62（合同 8、计划 18、单发言 16、跳过子类 20，224.155 秒）；固定 v0.1.150 未修改移动客户端在真实回环 HTTPS/SQLite 上 67 次请求 PASS，覆盖原版 `actPlan` 的 pending / queued 跳过、普通成员拒绝、被跳过的伙伴无法领取、剩余伙伴按序、等待期间跳过最后一步后关闭。完整后端回归 **29 模块 / 222 项全部通过、0 失败、0 跳过（875.440 秒）**。执行器为合成 worker，未验真实模型或 GUI。

复跑：
```sh
python selfhost/tests/upstream_owned_queue_skip.py --upstream <固定上游源码> --esbuild <esbuild>
cd selfhost/chat
AINDY_SINGLE_SPEAKER=1 python -m unittest -v test_owned_queue_skip
```

边界：不实现已领取执行的部分停止与续跑；不改变普通成员的卡片管理权限；不冒充完整 C07——真实桌面/手机图形界面、真实双引擎与人工验收未做。
