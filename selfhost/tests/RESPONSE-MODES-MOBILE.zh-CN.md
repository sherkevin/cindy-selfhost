# 原版移动客户端回复模式协议验收

固定 Cindy v0.1.150 源码，经 `upstream_mobile.build_client` 校验 Git blob 后直接构建。真实回环 HTTPS、SQLite、两个合成账号、三个客户端实例、两位测试伙伴，调用原版 `groupSettings`、`manageGroup`、`send`、`load`、`chatGroupView`，共 44 次 HTTP 请求（含预期权限拒绝）。

新群默认 `all` 并在原版客户端视图呈现；无点名主群消息向每位伙伴各排一次执行；显式点名只唤醒目标；无点名话题消息同样向所有合资格伙伴派发；群主切换 `mentioned` 后另一端及另一账号读取到新值，无点名消息不排执行；普通成员不能修改模式；改回 `all` 恢复派发。话题派发按产品规则 4.1 而非 4.0：本服务未声明 `groupSingleSpeaker`，不能提前套用单发言队列只唤醒第一位的规则。独立候选先后两次实际测试均保留，当前回执对应纠正后的版本。

## 计划操作回归

首次复跑既有计划场景失败：测试夹具未按桌面原版发送分工挂起标记，默认 `all` 先排普通回复，第一次领取的不是计划步骤。按固定桌面端 `chatServer.ts:5208,5232-5236` 补齐 `deferExecution: true`、`planningMode: explicit` 等字段，每次建卡前新增该消息普通执行数为零的断言。纠正后实际 78 次 HTTPS 请求符合预期，建卡、开始、继续、完成、删步、改派、取消及停止通过。

正式发布 `0d90a500` 后，两个场景在发布提交上重跑，结果与候选一致：回复模式 44 次请求 PASS，计划操作 78 次请求 PASS（`planReads` 12、`planPosts` 10）。

[机器可读回执](response-modes-mobile-20261202.json)。合计 122 次 HTTP 请求；只验协议、原版客户端视图投影及合成执行器，不验真实模型、真实图形界面、单发言队列及完整 C07。

复跑（仓库根，固定上游源码及隔离依赖）：

```sh
python selfhost/tests/upstream_response_modes.py --upstream <v0.1.150-checkout> --esbuild <esbuild-path>
python selfhost/tests/upstream_plans.py --upstream <v0.1.150-checkout> --workspace <隔离目录> --esbuild <esbuild-path>
```
