# 长期目标执行与额度中断后的安全续跑

本模块把原版 goal-mode 的“目标继续执行、限额等待后安全续跑”接到自建服务已有的有限阶段目标（`selfhost/chat/milestones.py`）、任务队列与租约、运行器凭据和交付工作树上。没有新增调度器：目标仍是操作员登记的有限阶段配方，领取、续租、停止和结算仍走原有队列与 runner 入口。

## 对照原版与复用

| 原版（Cindy v0.1.150，Apache-2.0） | 自建实现 |
| --- | --- |
| `docs/product-rules/goal-mode.md`：目标运行期间补充消息优先，结束后继续原目标；显式停止优先 | `milestones.py` 的阶段目标与任务链；补充消息仍由现有队列处理 |
| `apps/desktop/src/main/goal-host/controller.ts`：`active/paused/blocked/complete/budgetLimited/usageLimited`；`usageLimited` 非终态，到 `usageResetAt` 续跑；`maxTurns` / `budgetTokens` / `noProgressLimit` | 新增 `usage_limited` 非终态、`resume_at` 与 `failure`；沿用 `maxStarts` / `maxSeconds` / `maxResumes` 预算和 `stop_at` |
| `apps/desktop/src/main/goal-host/usageLimit.ts`：Claude `rate_limit`、Codex `usageLimitExceeded`、429/529 与文本兜底；余额耗尽不算额度等待 | `selfhost/runner/model_adapters.py` 识别 Claude `is_error` 中的 usage/rate/quota/credit 文本并抛 `QuotaError`；其它错误仍按失败处理 |
| `docs/product-rules/usage-limit-auto-continue.md`：普通任务与目标共用重置时刻；显式取消/撤权/终态阻止续跑 | 运行器保守地报告 `failure:"usage_limit"` 或 `"disconnected"`；只有负责人显式 `resume` 且已过 `resumeAt` 才续跑 |

新增差异：自建端不运行桌面计时器；等待由服务端 `usage_limited` 状态与 `resumeAt` 表示，负责人通过现有 manager 凭据和 `resume` 操作继续。合成验收用 runner 入口直接模拟可识别的中断，不调用模型、不诱发真实额度耗尽；真实路径使用同一个运行器。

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

同一组操作也可通过现有 HTTP 入口（`/selfhost/v1/projects/{project}/rooms/{room}/milestones` 与 `.../{start|pause|resume|cancel}`）用项目 grant 调用。`status` 返回 `state`、`step`、`chargedStarts`、`resumes`、`stopAt`、`reason`、`resumeAt`、`failure` 和每次尝试的 `result`/`evidence`。

**先校验绑定。** CLI 与 HTTP 入口在任何读取或变更之前都先核对 `Supervisor.room(project, room)`：房间必须属于该 grant 所在的项目。跨项目传入另一项目的房间会在读取状态或执行 start/pause/resume/cancel 之前返回 `ROOM_NOT_FOUND`；已撤权（`token_hash` 为空）或已过期的 grant 返回 `INVALID_CREDENTIAL`。同项目的 manager 对 status 与四个变更操作均正常。

## 中断与续跑

1. 运行器在原生回合遇到可识别的额度/限流错误时，以 `action:"fail", failure:"usage_limit"` 提交；断线类中断提交 `failure:"disconnected"`。其它错误仍只提交普通 `fail`。
2. 目标从 `active` 进入 `usage_limited`，保留同一个 attempt/origin、任务和工作树，并记录 `resumeAt = 失败时刻 + 等待窗口`。额度/断线路径保留该 lane 的原生会话；其它错误仍丢弃会话，避免复用可疑上下文。
3. `resume` 必须由该项目的 manager 凭据发起，且 `now >= resumeAt`、`resumes < maxResumes`、`chargedStarts < maxStarts`、`now < stopAt`。它把**同一个** `group_work` 重新排队（不新建派单），下一次领取返回相同的任务 id/源消息；运行器在同一工作树上继续。`milestone_attempts.origin`（任务 identity）保持不变，`chargedStarts` 只按新的领取累加、预算不被重置；中断回合的 runner 回执（`runner_operations`）保留。
4. 相同 `operationId` 的重放返回原回执；同 ID 不同参数返回 `OPERATION_CONFLICT`。`pause`/`cancel`、撤销 manager、已终态或非本项目/非 manager 的调用都会被拒绝（`QUOTA_WAIT`、`STAGE_BUDGET_OR_STATE`、`NOT_AUTHORIZED`、`PROJECT_NOT_FOUND`、`INVALID_CREDENTIAL`）。
5. 刚过领取代数的重复任务按原租约语义结算；已终态不会因迟到事件自动恢复。

## 验收

- `test_milestones` **9/9 通过（261.851 秒）**：既有正常阶段、重启、预算、拒绝路径，加上两个新用例——额度中断→`usage_limited`→重置后 `resume` 复用同一任务并完成阶段、终态/撤权/跨项目/未授权拒绝；以及断线中断→显式取消阻止续跑。
- 既有任务执行与工作树交付回归 `test_worktree_delivery` + `test_delivery` + `test_supervisor` **13/13 通过（311.260 秒）**。
- 机器可读回执见[目标续跑回执](../tests/goal-continuation-20261203.json)。

**真实与合成的边界。** 本轮验收经真实 runner HTTP 入口、真实任务队列/租约和真实 SQLite 完成；额度与断线是合成的可识别失败，不调用模型、不消耗真实额度。真实模型路径使用同一个运行器和 `QuotaError` 识别。未覆盖真实桌面/手机界面、真实供应商额度耗尽、长时间真实目标或 Web UI。原版 goal-host 的自动计时器与预算令牌没有移植为自建调度器。
