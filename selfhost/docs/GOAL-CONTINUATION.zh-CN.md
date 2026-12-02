# 长期目标执行与额度中断后的安全续跑

本模块把原版 goal-mode 的“目标继续执行、限额等待后安全续跑”接到自建服务已有的有限阶段目标（`selfhost/chat/milestones.py`）、任务队列与租约、运行器凭据和交付工作树上。没有新增调度器：目标仍是操作员登记的有限阶段配方，领取、续租、停止和结算仍走原有队列与 runner 入口。

## 对照原版与复用

| 原版（Cindy v0.1.150，Apache-2.0） | 自建实现 |
| --- | --- |
| `docs/product-rules/goal-mode.md`：目标运行期间补充消息优先，结束后继续原目标；显式停止优先 | `milestones.py` 的阶段目标与任务链；补充消息仍由现有队列处理 |
| `apps/desktop/src/main/goal-host/controller.ts`：`active/paused/blocked/complete/budgetLimited/usageLimited`；`usageLimited` 非终态，到 `usageResetAt` 续跑；`maxTurns` / `budgetTokens` / `noProgressLimit` | 新增 `usage_limited` 非终态、`resume_at` 与 `failure`；沿用 `maxStarts` / `maxSeconds` / `maxResumes` 预算和 `stop_at` |
| `apps/desktop/src/main/goal-host/usageLimit.ts`：Claude `rate_limit`、Codex `usageLimitExceeded`、429/529 与文本兜底；余额耗尽不算额度等待 | `selfhost/runner/model_adapters.py` 识别 Claude `is_error` 中的 usage/rate/quota/credit 文本并抛 `QuotaError`；其它错误仍按失败处理 |
| `docs/product-rules/usage-limit-auto-continue.md`：普通任务与目标共用重置时刻；显式取消/撤权/终态阻止续跑 | 运行器保守地报告 `failure:"usage_limit"` 或 `"disconnected"`；只有负责人显式 `resume` 且已过 `resumeAt` 才续跑 |

新增差异：自建端不运行桌面计时器，而是在现有 `Milestones.sweep` 内实现**可配置、有界**的自动续跑；等待由服务端 `usage_limited` 状态与 `resumeAt` 表示。Sweep 由服务启动（`build_app` 的 `install_runner`）和现有 runner 写请求（领取/心跳/回执）及状态读取触发，不新增调度器。合成验收用 fake 原生 CLI 和 runner 入口模拟可识别的中断，不调用模型、不诱发真实额度耗尽；真实模型路径另有独立的一次短调用证明。

## 目标身份

- **目标**：一个群（`control_rooms`）上的有限阶段配方，归属项目与负责人 manager 凭据。
- **任务**：每个阶段派给该群 leader 的一条 `group_work`；`milestone_attempts.origin` 记录该任务的源消息，续跑复用同一个 `group_work.id`、源消息和任务链。
- **会话与工作树**：运行器按“伙伴、群、话题”保存原生会话；交付工作树是 `delivery_rooms` 绑定的私有目录。额度/断线失败时运行器保留该 lane 的原生会话；续跑领取同一任务，在同一个工作树上继续。
- **停止**：显式 `pause` / `cancel`、负责人凭据撤销或群结束都使等待和续跑失效；已终态不会自动恢复。

## 操作

本地 CLI（读取现有项目 grant 文件；变更需要 manager）：

```sh
python selfhost/chat/goal.py --db DB --project PROJECT --room ROOM \
  --token-file MANAGER_GRANT status
python selfhost/chat/goal.py --db DB --project PROJECT --room ROOM \
  --token-file MANAGER_GRANT start --operation-id start-1
python selfhost/chat/goal.py --db DB --project PROJECT --room ROOM \
  --token-file MANAGER_GRANT resume --operation-id resume-1
python selfhost/chat/goal.py --db DB --project PROJECT --room ROOM \
  --token-file MANAGER_GRANT pause --operation-id pause-1
python selfhost/chat/goal.py --db DB --project PROJECT --room ROOM \
  --token-file MANAGER_GRANT cancel --operation-id cancel-1
```

同一组操作也可通过现有 HTTP 入口（`/selfhost/v1/projects/{project}/rooms/{room}/milestones` 与 `.../{start|pause|resume|cancel}`）用项目 grant 调用。`status` 返回 `state`、`step`、`chargedStarts`、`resumes`、`autoResumes`、`autoResume`、`stopAt`、`reason`、`resumeAt`、`failure` 和每次尝试的 `result`/`evidence`。

## 自动续跑配置

阶段配方可选增加 `autoResume`（省略即维持原来的显式续跑）：

```json
{"maxStarts": 15, "maxSeconds": 600, "maxResumes": 3,
 "autoResume": {"enabled": true, "delaySeconds": 30, "backoffSeconds": 60, "maxAttempts": 2},
 "stages": [ ... ]}
```

- `delaySeconds`（0–300）是第一次额度/断线等待；第 n 次自动续跑失败后的等待为 `backoffSeconds * 2^(autoResumes-1)`，封顶 300 秒。`maxAttempts`（1–10）限制自动续跑次数。`configure` 校验字段、类型和范围；非法配方返回 `INVALID_PARAMS`。
- 停止条件：自动次数耗尽、`resumes`（显式+自动）达到 `maxResumes`、`chargedStarts` 达到 `maxStarts`、`stopAt` 到期、负责人 grant 被撤销/过期、群被归档/解散、没有可续跑的任务，或出现不可重试的普通失败。前四种以 `needs_attention`/`auto-resume budget reached` 停止；撤权/群关闭分别以 `manager grant expired or revoked`/`room closed` 停止；普通失败仍是 `needs_attention` 且不自动重试。
- 单次执行：`sweep` 用条件更新 `state='usage_limited' AND auto_resumes=<读到的值>` 抢占一次续跑，只有获胜者重新排队；重复唤醒（并发 sweep、重复状态读取、多个 runner 领取）不会重复执行或重复写回。续跑仍使用同一个 `group_work.id`、同一个 attempt/origin 和同一个工作树。
- 启动恢复：聊天服务启动时 `build_app`→`install_runner` 会执行一次 sweep，已到 `resumeAt` 且仍授权的 `usage_limited` 目标无需人工再次派单即可续跑。`goal.py` 只在通过项目/房间绑定校验之后才构造目标服务，被拒绝的跨项目调用不会触发任何目标写入。
- 运行器会话：额度/断线错误现在携带被打断回合生成的原生会话 id；`text_runner` 在失败时保存该会话并把 `jobs.failure` 标为可重试。续跑领取同一任务时，同一 lane 以 `--resume` 继续该原生会话（不再新建会话）；普通失败仍丢弃会话。

**先校验绑定。** CLI 与 HTTP 入口在任何读取或变更之前都先核对 `Supervisor.room(project, room)`：房间必须属于该 grant 所在的项目。跨项目传入另一项目的房间会在读取状态或执行 start/pause/resume/cancel 之前返回 `ROOM_NOT_FOUND`；已撤权（`token_hash` 为空）或已过期的 grant 返回 `INVALID_CREDENTIAL`。同项目的 manager 对 status 与四个变更操作均正常。

## 中断与续跑

1. 运行器在原生回合遇到可识别的额度/限流错误时，以 `action:"fail", failure:"usage_limit"` 提交；断线类中断提交 `failure:"disconnected"`。其它错误仍只提交普通 `fail`。
2. 目标从 `active` 进入 `usage_limited`，保留同一个 attempt/origin、任务和工作树，并记录 `resumeAt = 失败时刻 + 等待窗口`（配置了 `autoResume` 时用 `delaySeconds`/退避，否则用默认 5 秒）。额度/断线路径保留该 lane 的原生会话 id；其它错误仍丢弃会话，避免复用可疑上下文。
3. 到了 `resumeAt` 后：配置了 `autoResume` 的目标由下一次 sweep 自动续跑，无需 manager 再次派单；未配置的目标仍只接受显式 `resume`。显式 `resume` 必须由该项目的 manager 凭据发起，且 `now >= resumeAt`、`resumes < maxResumes`、`chargedStarts < maxStarts`、`now < stopAt`。两条路径都把**同一个** `group_work` 重新排队（不新建派单），下一次领取返回相同的任务 id/源消息；运行器在同一工作树上继续，额度/断线路径还会以 `--resume` 继续原原生会话。`milestone_attempts.origin`（任务 identity）保持不变，`chargedStarts` 只按新的领取累加、预算不被重置；中断回合的 runner 回执（`runner_operations`）保留。
4. 相同 `operationId` 的重放返回原回执；同 ID 不同参数返回 `OPERATION_CONFLICT`。`pause`/`cancel`、撤销 manager、已终态或非本项目/非 manager 的调用都会被拒绝（`QUOTA_WAIT`、`STAGE_BUDGET_OR_STATE`、`NOT_AUTHORIZED`、`PROJECT_NOT_FOUND`、`INVALID_CREDENTIAL`）。自动续跑每次都会重新检查 manager 仍有效、群仍开启；`pause`/`cancel` 后的终态不会被 sweep 恢复。
5. 刚过领取代数的重复任务按原租约语义结算；已终态不会因迟到事件自动恢复。

## 验收

- `test_milestones` **17/17 通过（174.177 秒）**：既有正常阶段、重启、预算、拒绝路径，加上 7 个新用例——配置校验、无需人工派单的自动续跑、退避+重启自动续跑+次数上限停止、`maxResumes` 预算停止、取消后不续跑、撤权后停止、普通失败不重试。自动续跑用例断言同一 `group_work.id`、同一 attempt/origin、透传的 runner 回执，以及重复状态读取/重复领取不重复执行。
- `test_runner_text` **8/8 通过（0.003 秒）**：额度/限流文本识别；新增会话保留与可重试失败路径的单元覆盖随该模块测试。
- 既有群管理、任务执行与工作树交付回归 `test_group_management` + `test_worktree_delivery` + `test_delivery` + `test_supervisor` + `test_recruitment` **26/26 通过（231.489 秒）**。
- 进程崩溃自动续跑 E2E（`tests/harness/goal_auto_resume_e2e.py`）：真实 `server.py serve` + 真实 `text_runner.py` + 真实队列/租约；fake 原生 CLI 第一次返回可识别的额度错误，随后对服务进程和 runner 进程各发一次 SIGKILL，重启服务后由其启动 sweep 自动续跑，重启 runner 领取同一任务并以 `--resume` 继续同一原生会话。结果 `autoResumes=1`、同一任务 id、2 次租约、恰好 2 次 fake 调用（第 2 次 `mode=resume` 且 session 相同）；额外状态读取与空转 runner 不产生第 3 次执行。该 E2E 的目标最后因 fake 回复不是阶段验收而按既有规则停在 `needs_attention`，这是预期的无证据停止，与续跑无关；完整阶段完成由 `test_milestones` 的单测覆盖。
- 真实模型正常调用路径：用同一个 `native_turn` 适配器对指定模型 `tencent-cloud/deepseek-v4.1-flash-1017[1m]` 做一次短调用，2.457 秒返回 `GOAL_REAL_OK ...`，会话 id 与模型匹配；只有这一次调用，未切换模型、未故意耗尽额度。
- 机器可读回执见[自动续跑回执](../tests/goal-auto-resume-20261203.json)。

**真实与合成的边界。** 单测与 E2E 经真实 HTTP 入口、真实任务队列/租约、真实 SQLite 和真实进程完成；额度/断线是 fake 原生 CLI 产生的可识别文本，不调用模型、不消耗真实额度。唯一真实模型调用是上述一次短探测（正常路径证据），不是目标续跑的额度来源。未覆盖真实桌面/手机界面、真实供应商额度耗尽或真实重置时钟、长时间真实目标、跨主机并发 sweep（SQLite 写事务串行化之外的分布式场景）或 Web UI。原版 goal-host 的桌面计时器与预算令牌没有移植为自建调度器；自动续跑复用现有 sweep 和队列路径。
