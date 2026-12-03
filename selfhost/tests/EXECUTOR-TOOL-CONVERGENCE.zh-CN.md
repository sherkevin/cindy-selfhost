# 执行器控制与工具边界收敛（preview.6）

基线：`44b81b5b`（在 preview.6 `97a48358` 上正常 Git 合并，保留 agent/21 的 412ffc83 成果）。先核对正式 selfhost、`features.tsv`、总控对 agent/20 的独立结果：总控 `agent-convergence.log` 4/4 通过（18.278 秒），确认上一轮 S03/B01/B03/C10 局部能力已合入；本轮只补**未满足条件**，不重复已通过测试。总控的两小时 `endurance-r2` 未触碰。

## S03：真实执行器的暂停、插话、恢复、中止重开

上一轮只验证了聊天队列的控制协议和计划补充，未满足“原版运行按钮对应真实执行器的暂停/实际插话/恢复/中止重开”。本轮在现有 `text_runner` + `group_work` 上补齐，不新建调度器：

- `group_work` 增加 `paused` 与 `interjection_seq`（原地迁移）。`POST .../executions/{id}/control` 的 `pause`/`resume` 由伙伴主人发起，`runEpoch` 与运行轮次比较并设置；`stop` 保持原语义。
- runner 在每个回合边界读取心跳控制状态：暂停时**不再发帖**，已产生的付费答案保存在本地 `jobs` 行；恢复后才把同一答案发到群里。暂停期间 `stop` 丢弃答案并把执行结算为 `cancelled`。租约到期/执行器重启的 reclaim 保留 `paused=1`：新执行器领取同一 work id 时先等待，只有明确 resume 才发布；服务端 `complete` 在 `paused` 时返回 `409 EXECUTION_PAUSED`，堵住最后一次心跳后暂停的竞态。
- 运行中插话只投递**本回合授权范围**：计划步骤只取该 plan/position 的未处理补充；普通回合只取本 lane、同一请求人且点名该伙伴的消息。投递时**不**推进 `interjection_seq`、不标记 handled；runner 在把补充纳入原生回合后通过 `acknowledged` 确认，服务端才推进游标/标记 handled。断线或确认丢失会重新投递，runner 本地 jobs 记录已处理 id，重复投递只确认不重跑；每批最多 5 条，未确认的下一批仍可投递，不会静默丢失。旧 runner 不声明能力时仍走原计划重跑，不破坏旧行为。
- 实测（`test_runtime_executor_control`，40.120 秒）：真实 HTTP 服务 + 真实 `text_runner` 进程 + 合成会休眠的原生 CLI。暂停后群内无答案；恢复后出现 `EXEC_OUTPUT BASE`；运行中补充 `Add the restart note` 后同一回合第二轮输出 `EXEC_OUTPUT INTERJECTION_SEEN`，只产生一条答案；暂停后停止无答案；停止后新需求正常；暂停时杀掉 runner、租约到期后同一 work id 被新 runner 领取，断言仍 `paused` 且无答案、原生调用数不变，**只有 resume 后**才发出已保存答案。执行输出、`paused`/`interjection_seq`、`jobs` 结果与执行状态均持久在 SQLite。

## T02：一次性仓库、受限目录、真实 Git 输出、审阅差异与撤权

`test_t02_worktree_tools`（13.066 秒）：一次性合成仓库 + 0700 受限目录。开发者用现有 worktree 入口写入受限目录中的载荷，真实 `git diff` 返回 `diff --git a/guide.md b/guide.md` 与 `+Reviewed operator text`，审阅者按提交审核，负责人合并后 `git show main:guide.md` 与主目录一致；`../escape.txt` 被拒绝；撤销 developer runner grant 后重试写入返回 `INVALID_RUNNER_TOKEN`，撤销 reviewer grant 后重试审核返回 `INVALID_CREDENTIAL`。受限目录内容保持原样。

## B01/B03/C10 与 C07/T09 的剩余对照

- B01/B03/C10：总控已独立通过上一轮 4 项；本轮 `test_runtime_partner_convergence` **6/6 通过（55.798 秒）**，其中新增的 pause 竞态提交、暂停中撤权、授权范围/批量/确认插话测试使用真实 HTTP/SQLite 队列。仍未覆盖：原版 Desktop/Mobile 的伙伴资料页、授权卡/插件 OAuth UI、群设置 UI；这些属于 `apps/host`/`apps/web` 与 task-ui 席位，本服务只提供已测的项目/群/伙伴/审核接口。
- C07：单机既有编排已由 `test_plans`（18 项）、`test_supervisor`（6 项）与群计划/执行器回归覆盖拆解、重试、审核和验收；**两种真实引擎与两台独立执行机**未跑，属总控门禁。
- T09：单机 Lead/Worker 的既有编排与上一轮真实 Git 旅程有证据；**第二台执行机与手机查看**未跑，属总控门禁。两小时耐久由总控 `endurance-r2` 独立执行，本席不重启、不重复。

## 复跑

```sh
cd selfhost/chat
CINDY_TEST_ROOT=/absolute/data3/tmp python -m unittest -v test_runtime_executor_control
python -m unittest -v test_t02_worktree_tools
python -m unittest -v test_contract test_group_management test_runtime_partner_convergence
python -m unittest -v test_runner_api test_work_control test_plans test_work_queue test_owned_running_stop test_owned_queue_skip
```

实跑：执行器 1/1（39.816s）、收敛 6/6（66.795s）；T02 既有成果保留、未重跑全量；队列/runner 回归 76/76（761.473s）、runner text 8/8（0.006s）、contract/group 13/13（104.797s）。原始日志与 SQLite/runner 状态在 data3 的 `verify/tmp/t22-*`。

## 边界

只使用 data3 合成账号、合成仓库与本地 SQLite；原生 CLI 为合成程序，不调用真实模型/额度；队列、HTTP、runner 进程、Git 和状态是真实的。不碰正式服务、真实凭据、其他项目/工作树；不改 80 矩阵，不发布，不重启总控耐久任务。桌面/手机按钮、授权卡 UI、第二引擎/第二执行机/手机端仍是精确的外部门禁。

## 023 闭环：插话分页/确认与浏览器按钮

- **有界分页、无饥饿**：普通回合的插话扫描按 50 条一页推进，每心跳最多处理 500 条；游标只走到已处理的最后一条，不会越过未处理消息。计划步骤只取该 plan/position 的未处理备注。测试在 60 条无关消息后投递合法插话，仍能在一次心跳内找到。
- **确认只接受本轮已交付 ID**：心跳先持久化 `interjection_delivered`，确认时只接受该集合中的 ID；房间任意消息、另一 lane、另一任务的 ID 都返回 `400 INVALID_INTERJECTION_ACK`，不移动游标。游标只推进到未被确认的已交付项之前；计划备注只在确认后标记 handled。
- **断线/重试/重启**：未确认的交付项在 SQLite 中保留并在下一次心跳重投；服务重启后仍可重投；runner 的本地 `jobs.interjections` 记录已处理 ID，重复投递只确认不重复调用原生 CLI。每批 5 条，6 条备注先 5 后 1。
- **真实按钮适配**：新增 `tests/harness/control-ui.html` 与 `control_ui_drive.mjs`（Node 24 内置 WebSocket + DevTools 协议，无 npm 依赖）。测试用真实 headless Chromium 点击 Pause、发送插话、Resume、Reopen、Pause、Stop；页面状态依次为 running（paused 标记）、completed（答案含 `INTERJECTION_SEEN`）、running、cancelled，与执行结果一致。该适配模块是本功能专用，未修改 task-ui 的附件/历史工作树；原版 Desktop/Mobile 控制按钮仍由 task-ui 负责。
- 复核：执行器 **1/1（53.381 秒，EXIT:0）**、收敛 **7/7（232.794 秒，EXIT:0）**、queue/runner **33/33（475.472 秒，EXIT:0）**、浏览器 **1/1（30.675 秒，EXIT:0）**；T02 既有成果保留且未重跑全量。制品依赖无新增 package/requirements 变更，`node --check` 通过。

## 024 闭环：删除重复实现与非 plan 分页/部分确认，产品 Host 按钮

- **重复定义**：`work_queue.py` 中 `_interjection_item` 与 `interjections` 各定义两遍，后定义覆盖前定义；已删除第二份，只保留有界分页与 delivered 集合的实现。
- **非 plan 7 条/60+ 无关**：7 条合法非 plan 备注第一次返回 1–5，确认前 3 条后第二次返回 4–7，全部确认后为空；60 条无关消息后再来合法备注仍能在一心跳内找到。部分确认只推进到最低未确认交付项之前，未确认项保留在 `interjection_delivered` 中。
- **伪确认**：未交付的房间消息、另一 lane、另一任务 ID 都返回 `400 INVALID_INTERJECTION_ACK`；服务重启后未确认项重投；plan 队列仍按自己的 plan/position 取备注，不混入普通消息。
- **产品 Host 入口**：新增 `selfhost/deploy/preview-runtime-control.html`，由真实 preview Host（`preview-ui-server.mjs`）在 `/runtime-control` 提供 Pause / Send interjection / Resume / Stop / Reopen 按钮；页面通过 Host 的 `/api/rpc` 调用既有 `executionControl`、`planComment`、`send` 适配动作，不修改 task-ui 媒体/历史逻辑。测试用真实 headless Chromium 登录 pairing code 并点击，状态为 running(paused)、completed（答案含 `INTERJECTION_SEEN`）、running、cancelled。`tests/harness/control-ui.html` 仍只是测试夹具，不作为产品入口。
- 复核：收敛 **8/8（208.465 秒，EXIT:0）**、执行器 **1/1（69.047 秒，EXIT:0）**、产品 Host 浏览器 **1/1（94.942 秒，EXIT:0）**、adapter 夹具 **1/1（28.451 秒，EXIT:0）**；queue/runner 33 项见 `t24-queue.log`。无新增 package/requirements，产品 Host 只新增页面/路由并复用既有适配器。公共文件 `preview-ui-server.mjs` 的改动单独提交并注明；未改 task-ui 工作树。

## 025 闭环：正常任务列表可见入口

- 删除了 `/runtime-control` 专用页面与路由；S03 控件改为直接渲染在真实 preview Host 的**任务列表**行内。用户登录后从群列表进入群，任务行上直接出现暂停、恢复、停止、插话输入与重开按钮；无需手输任何任务控制 URL。
- 控件只对 `state.partners` 中本账号拥有的伙伴任务显示（任务与账号绑定）；插话按钮只在任务带有 `plan_id` 时出现，重开按钮发送普通点名消息，不新建专用接口。
- 浏览器测试从正常根路径 `/` 登录 pairing code、点击可见群行、在任务行点击暂停；一次提交七条插话；恢复后任务完成且时间线包含 `INTERJECTION_SEEN`；重开后暂停并停止，任务状态为 `cancelled`。截图保存于 `verify/tmp/t25-product-evidence/shots/{paused,completed,stopped}.png`。
- 复核：产品任务列表浏览器 **1/1（63.292 秒，EXIT:0）**；此前核心收敛 **8/8（208.465 秒）**、执行器 **1/1（69.047 秒）**、queue/runner **33/33（406.596 秒）** 均 EXIT:0；T02 既有成果保留。
- 公共入口改动（`preview-ui.html`、`preview-ui-server.mjs`、删除专用页）与 S03 核心修复分开提交；没有改动 task-ui 媒体/历史逻辑或工作树。

## 027 闭环：原版 renderer 任务详情按钮（真实 Chromium）

- 复用总控 turn08-final-web 的原版启动/登录基线：本轮新建隔离 profile、唯一端口、隔离 CINDY_HOST_* 目录、回环 SMTP 和一次性 pairing，正常邮箱验证码登录原版 Host。
- 在原版群任务卡片（`data-testid=bot-group-plan`）注入 S03 控制条，按钮通过 Host 的既有 `executionControl` / `planComment` / `send` / `planCreate` 适配动作工作；不新开控制 API，不改 task-ui 媒体/历史逻辑。
- 浏览器实际点击：暂停 → 面板 `running (paused)`；提交 7 条插话；恢复；受控执行器按心跳确认 5+2 条并完成，面板 `completed`；重开新计划；暂停；停止并由执行器 cancel，面板 `failed` 且执行记录 `cancelled`。截图 01-running/02-paused/03-completed/04-stopped。
- 真实 DeepSeek 任务由同一原版 renderer 基线在候选 source 上完成（`t27-run/run-2jcd4mdf`，`browserExit 0`，真实回复 `LINK-MX7CDZVC`）；S03 阶段使用受控执行器验证暂停/插话协议，合成 CLI 仅作故障反例。
- 回归：收敛 8/8（40.614s，EXIT:0）、queue/plan 33/33（169.619s，EXIT:0）。T02 保留未重跑；两小时耐久与物理双机未触碰。

## 028 闭环：双卡精确绑定、忙时排队、停止后重开与原版最终状态

- **双卡精确绑定**：原版 renderer 的 `bot-group-plan` 增加 `data-plan-id`；`selfhost-runtime-control.js` 改为遍历每张卡，按该卡 planId 取同名计划的当前 step/execution，不再取首卡或全群优先计划。A（completed）与 B（running）同时存在时，B 的暂停/插话/恢复/停止不会调用 A 的 execution；A 的重开只使用 A 的 bot/step。预构建 renderer 没有该属性时，以 React fiber 的 `memoizedProps.plan.id` 兜底（有注释，后续所有构建都带属性后可删）。
- **忙时排队**：每个 planId 一条串行队列；连续点击七条插话全部入队并依次调用 `planComment`，不因 busy 静默丢弃。输入框保留草稿，失败在面板显示错误并可重试；不做专用控制 URL。
- **原版最终状态**：Host 计划视图新增当前 step 的 `lastExecution`；被取消的执行在 step 上投影为 `cancelled`，renderer 用既有 `bots.groupChat.task.state.cancelled` 显示“已取消”，不再显示“没做完/正在做”。停止后卡片显示 `已取消`，面板显示 `cancelled`、`重开`；重开先结束仍打开的旧计划再创建新计划。暂停时卡片头 `running`、面板 `running (paused)`、暂停按钮隐藏/恢复按钮显示，状态一致。
- **真实浏览器实测**（`s03_original_web.mjs`，原版 Host + 本轮重建的 task-ui renderer，fresh profile/端口/CINDY_HOST_*、隔离邮箱与回环 SMTP）：先做 A 完成、再做 B running，两张真实计划卡同时存在；B 暂停、七条插话 5+2 确认、恢复、完成；随后新建 C，暂停、停止（execution `cancelled`、卡片/面板 `已取消`），再点“重开”生成新计划 D；刷新页面、重启 Host 并重开浏览器（重新正常登录）后 C 仍 `cancelled`、D 仍按真实执行状态显示。截图 `01-two-cards`…`07-after-restart`。
- **边界**：S03 阶段由受控 HTTP 执行器完成，答案文本是测试合成；真实自有 DeepSeek 原版 UI 任务沿用 `t27-run/run-2jcd4mdf`（browserExit 0，真实回复 `LINK-MX7CDZVC`），没有把合成结果写成真实模型结果。双卡 UI 测试没有重新跑两小时耐久或物理双机。
- **复跑**：renderer 需按 `apps/desktop` 的 `vite build --config vite.renderer.config.ts` 重建；验收 `python selfhost/tests/harness/s03_original_web_run.py --dir <fresh data3 dir>`；单元双卡审计 `node selfhost/tests/harness/two_card_control_audit.mjs`。
- **复核**：双卡单元审计 1/1（EXIT 0）；收敛+契约 21/21（104.913s，EXIT 0，包含原 8 项 RuntimeControlConvergence）；queue/plan/runner 76/76（429.597s，EXIT 0，包含原 33 项）；原版浏览器 browserExit 0、Host health 200、chat 端口可达、startExit/initExit 0。

## 029 闭环：真实 text_runner 暂停期间插话不再丢失/重复发布

- **审核反例复现**：真实 Store/GroupWork/Plans + 真实 `text_runner` + 合成休眠原生 CLI，计划步骤运行中暂停，暂停期间通过 `planComment` 写入插话，恢复后等待完成。修复前：原生调用仅 1 次、插话未进提示词、旧答案发布 2 次、插话被置 handled、计划 done；与总控 028 意见一致。
- **根因与修复**：`text_runner` 暂停持有答案时只发不带 interject 能力的 `heartbeat(False)`，恢复后直接 `complete`；服务端随后把未处理 note 交给 `plans.after_turn` 重排，runner 因本地 job=ready 复用旧结果。现在暂停等待使用带 `interject` 能力的心跳收集合法 note（不确认），恢复后在同一原生 session 追加一次 `OPERATOR_INTERJECTION` 回合，确认 note、持久化更新后的答案，再发布；`complete` 前只发布这一份最终答案。停止仍立即取消且不发布。
- **新增回归** `test_paused_plan_interjection_is_processed_and_published_once`：暂停时插话，恢复后断言原生调用 2 次、`EXEC_OUTPUT BASE` 0 条、`EXEC_OUTPUT INTERJECTION_SEEN` 1 条、note handled=1、计划 done。修复前该测试超时失败，修复后通过；既有暂停/恢复/停止/租约重启测试同时通过（2/2，49.289s，EXIT 0）。
- **证据 SHA 绑定**：本轮修复提交 `80c5cd742fa16febf44fd2ebe3c9c0caa3cf0111`；受审基线 `dbf23587c2a0876c336c2a64a4b1c2388404def5`。上一回执中的 `2472ed4167a6e66289b6ddfeb7d080b3a4a46c8d` 是代码提交，`dbf23587` 是其仅回执变更的子提交，二者产品代码相同；本轮浏览器 `result.json`/`s03.json` 直接记录 `80c5cd74`，执行器日志首行也记录同一 SHA。
- **原版浏览器复验**（同一隔离入口，`80c5cd74`）：两张真实计划卡、暂停 7 条插话 5+2、恢复、停止显示 `已取消`、重开新计划、刷新及 Host/浏览器重启后状态自洽，`browserExit 0`。S03 阶段仍使用受控执行器；真实 DeepSeek 原版基线保留 `t27-run/run-2jcd4mdf`（真实回复 `LINK-MX7CDZVC`），未硬编码模型结果。
- **复跑**：`CINDY_TEST_ROOT=<data3 tmp> python -m unittest -v test_runtime_executor_control`；原版 `python selfhost/tests/harness/s03_original_web_run.py --dir <fresh>`；回归 21/21（90.379s）与 76/76（296.177s）均 EXIT 0。

## 030 闭环：暂停中执行器被接管/重启后的插话处理

- **审核反例**：计划步骤运行中暂停并持有答案，杀掉真实 runner、把租约置过期，新 runner 以 paused=1 领取同一 work；暂停等待期间写 planComment，再 resume。修复前：新 runner 的 claim 等待只发不带 interject 能力的心跳，恢复后因本地 jobs=ready 跳过原生回合并重放旧答案，note 被服务端置 handled，最终旧答案 2 条、插话答案 0 条（与总控 029 意见一致）。
- **修复**：新增 claim/重启路径的 `wait_initial()`，用带 interject 能力的心跳收集暂停期间的合法 note（不确认）；若本地 jobs 已是 ready 且收到 note，则不重跑初始回合，而是在已有 native session 上只追加一次 `OPERATOR_INTERJECTION` 回合，更新并持久化结果，再发布；note 确认后服务端 after_turn 不再重排旧答案。无插话的暂停重启仍复用持久化答案且不增加原生调用（既有测试保持）。
- **新增回归** `test_paused_reclaim_interjection_is_processed_and_published_once`：暂停→杀 runner→租约回收→新 runner 领取→暂停中 planComment→resume；断言原生调用 2 次、旧答案 0 条、插话答案 1 条、note handled=1、计划 done。修复前超时失败，修复后通过；同一 runner 存活路径与既有暂停/停止/租约测试共 3/3（66.889s，EXIT 0）。
- **原版浏览器**：以本轮候选 `7352d8e6` 重新跑两卡、七条插话 5+2、停止显示已取消、重开、刷新及 Host/浏览器重启；browserExit/startExit/initExit 0，result/s03 直接记录候选 SHA。S03 控制阶段仍为受控执行器；真实 DeepSeek 基线保留 `t27-run/run-2jcd4mdf`（真实回复 `LINK-MX7CDZVC`）。
- **回归**：21/21（165.009s）与 76/76（471.699s）均 EXIT 0。证据 SHA 链：受审基线 b542303c → 本轮代码提交 7352d8e6；上一轮 80c5cd74 与 b542 的关系及 2472ed4/dbf23587 等价说明保留在 receipt 的 shaBinding 中。

## 031 闭环：完成等待窗口的第二次暂停插话

- **审核反例**：真实 text_runner + 真实 Store/GroupWork/Plans + 合成 CLI：第一次暂停恢复后，runner 在 absorb 中处理第一条插话的原生回合；用户再次暂停并写第二条插话再恢复。旧 `complete_job` 的 `wait_resume` 只用 `heartbeat(False)`，不取插话；服务端 after_turn 把第二条 note 置 handled 并重排，runner 复用旧答案再次发布。连续两次实测：原生调用 2 次、旧答案 2 条、第二条插话 0 条、note handled=1。
- **修复**：`complete_job` 改为带 interject 能力的心跳循环；暂停时收集 note，恢复后调用同一个 `absorb()` 在同一 native session 处理并确认，重新读取持久化的 result/mentions 再 complete；absorb 同步保存 native/result/mentions/native_seconds，避免只更新内存。等待循环以实际 note/complete 状态推进，不靠固定次数或延迟掩盖；`absorb` 在无原生上下文的旧 ready 路径未定义时不会静默复用。
- **回归**：新增 `test_second_pause_during_completion_keeps_second_interjection`：第一次暂停/插话/恢复后，在第一条插话原生回合运行时第二次暂停并写第二条插话；断言原生调用 3 次、旧答案 0、最终插话答案 1、两条 note 均 handled、计划 done。与此同时 `test_paused_plan_interjection_is_processed_and_published_once`、`test_paused_reclaim_interjection_is_processed_and_published_once`、既有暂停/停止/重启测试全部通过；执行器+产品测试 5/5（148.041s，EXIT 0），控制 UI 1/1（27.821s）。
- **测试隔离补丁**：应用总控 `D02-tests-combined.patch`，使用 `CINDY_TEST_ROOT` 下本次私有临时子目录，关闭 runner/preview/chrome 日志句柄并关闭 HTTP server；`test_control_ui`、`test_runtime_control_product` 与执行器测试均通过。
- **原版浏览器**：以候选 `376c7f84` 重新跑正常登录、两卡、暂停、七条插话 5+2、恢复、停止显示已取消、重开、刷新与 Host/浏览器重启，`browserExit/startExit/initExit 0`；受控执行器明示，真实 DeepSeek 基线保留 `t27-run/run-2jcd4mdf`。
- **回归**：收敛 21/21（177.841s）、队列/计划/runner 76/76（693.556s）EXIT 0。证据 SHA：受审基线 2b6c418a；本轮代码提交 376c7f84；最终 HEAD 仅回执/文档子提交。

## 032 闭环：重领后完成窗口的后来插话

- **审核反例**：runner A 暂停持有答案后被杀，runner B 重领同一 work（paused=1），用户先 resume（没有在重领等待中写插话，pre_notes 为空、prior 已 ready），随后在 B 的 complete 等待窗口再次 pause 并写 planComment，再 resume。旧候选因 `rebuild` 只在 pre_notes 非空时成立，重领路径跳过原生块，`absorb` 保持 None；`complete_job` 遇到 later note 抛 `RuntimeError("Interjection arrived without a native turn")`，runner 进程退出，work/plan 停在 running，插话 handled=0。
- **修复**：任何 `prior=ready` 的持有答案都进入 native context 构建（`rebuild` 不再依赖 pre_notes），用已持久化的 result/native 初始化，不重复基础原生回合；`complete_job` 的暂停等待用 capabilities 心跳收集 later note，调用同一 `absorb()` 在既有 native session 追加一次处理，持久化 updated result/mentions 后才 complete。`pending`/`paused_notes` 按 handled 过滤，已确认旧 note 不会让等待循环空转；不再抛未处理异常。
- **新增回归** `test_reclaim_then_late_pause_completion_interjection`：暂停→杀 runner→租约重领→先 resume→完成窗口再 pause 并写插话→resume；断言原生调用 2 次、BASE 0、最终 INTERJECTION_SEEN 1、note handled=1、计划 done，runner 不退出。修复前该路径触发 RuntimeError，修复后通过。
- **回归**：执行器+产品 **6/6（311.372s，EXIT 0）**，覆盖同 runner、重领等待插话、重领后完成窗口、活进程第二次暂停、七条/既有暂停停止重启；控制 UI 1/1（27.821s）；收敛 21/21（177.841s）与队列 76/76（693.556s）复用未受影响的日志；原版浏览器工件 candidate=376c7f84（UI 未变，受控执行器 7 条 5+2、停止取消、重开、刷新/重启）复用。
- **版本/证据**：受审基线 032ba92d；本轮代码提交 3056a508；浏览器/执行器证据分别记录 376c7f84/3056a508，最终 HEAD 为回执/文档子提交。测试隔离补丁 batch-ccc1b6fe/D02-tests-combined.patch 已应用；所有临时目录/日志在 data3 本席。

## 033 闭环：重建已持有答案时保留 actor-id mentions / 结构化决策

- **审核反例**：真实 runner 的持有答案带 `mentions ["peer"]`，暂停后杀 runner、重领、用户直接 resume。旧实现把 job 行中已映射的 actor-id 列表再次当 role 名查 `allowed`，抛 KeyError；job/step failed、plan waiting、0 答案。`rebuild` 还把 prior 的 recruit 决策覆盖为 null。
- **修复**：`rebuild` 的初始 `obj` 使用 job 行已存的 actor-id mentions，`fresh=False` 时直接沿用；只有新原生回合（首次或插话 absorb）才把 role 名映射为 actor ID。`resolved_decision` 在无新模板选择时保留 prior 的 recruit/release 决策；新原生回合才重新校验模板。这样重启重领恢复不丢已持有答案、mentions 和协作决策。
- **回归**：fake CLI 加 `FAKE_MENTION` 编译夹具；新增 `test_reclaim_held_answer_preserves_actor_mentions`：带 mentions 的答案暂停→杀 runner→重领→直接 resume，断言 BASE 1 条、job mentions 仍为 peer actor-id、计划 done、原生调用仅 1 次。执行器+产品 **7/7（170.841s，EXIT 0）**，控制 UI 1/1（26.974s）。同 runner、重领等待、重领后完成窗口、活进程第二次暂停、停止/重启既有路径全部通过。
- **复用**：原版浏览器 UI/renderer 证据沿用候选 376c7f84（本轮未改 UI）；收敛 21/21 与队列 76/76 沿用前轮未受影响日志。
- **版本/证据**：受审 1a0f4f09；本轮代码提交 7dddbcb0；最终 HEAD 为回执/文档子提交。测试隔离补丁已应用，临时目录/日志清理在 data3 本席。
