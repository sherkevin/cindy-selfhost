# 持续自治开发验收（preview.4）

本模块在 preview.4（`344e9222`，`selfhost-v0.1.0-preview.4`）上推进真实持续自治验收。它复用上一轮已合入的 `autonomous_delivery_journey.py` 与 preview.4 的 Goal/队列/审核/Git 工作树能力，不重复短旅程已验收的部分；本轮的增量是**连续多轮真实需求、每轮真实模型、明确完成条件与任务预算、真实进行中的执行器重启恢复、可接续检查点**。没有新增调度器或第二套权限。

## 入口与完成条件

```sh
/media/data3/dengkw/projects/cindy-selfhost-work/verify/venv/bin/python3 \
  selfhost/tests/harness/autonomous_delivery_journey.py \
  --dir /media/data3/dengkw/projects/cindy-selfhost-work/verify/tmp/p05-t09-final-01 \
  --model 'tencent-cloud/deepseek-v4.1-flash-1017[1m]' \
  --binary /home/dengkw/.local/bin/claude \
  --minutes 120 --tasks N
```

- `--minutes` 是墙钟预算，`--tasks` 是任务预算；每个任务是一轮“需求→开发→独立审核→退修→复验→合并→下一需求”。达到任务预算或时间预算才停止。
- 完成条件写在回执 `completion`：每个请求轮次都有模型标记、两次独立审核（needs_changes 与 accepted）、一次合并和下一轮需求；`completedThrough` 必须达到 `taskBudget`。
- `--resume` 从 `journey-state.json` 的 `nextTask` 继续，用于两小时长跑或中断后续接；状态含项目/房间/bot/凭据文件路径（token 文件本身为 0600，位于 data3）。
- 每轮真实调用一次指定模型生成首稿；退修由确定性修复完成，避免用 sleep 或空转填充自治。回执逐轮记录 `startedAt/devCommittedAt/rejectedAt/reworkCommittedAt/acceptedAt/mergedAt/seconds`、任务 id、work id、两次提交和模型 session。

## 可控执行器重启（真实进行中）

第 0 轮 Dev 任务领取后，journey worker 在模型调用前写 `model_started`。入口看到该事件后立即对 Dev worker 进程组发 SIGKILL，然后用现有队列 `requeue` 把**同一个 group_work id** 放回队列，重启 Dev worker。新 worker 领取同一任务 id（新的 epoch）并重新调用模型；最终提交和合并来自恢复后的执行器。回执记录 `midTurnRestart`（kill/requeue 时刻、job id、`sameTask=true`）。合并只结算一次：同一 merge operation 重放返回同一回执，主线不变。

## 实跑结果（2026-12-03）

- **preview.4 已合入证据复核**：上一轮 `autonomous_delivery_journey.py` 在 preview.4 上 1 轮通过，28.565 秒，主分支合入模型文件。
- **首个有界批次**：`--minutes 8 --tasks 2`，实际 **47.269 秒**，2 个完整闭环。两次真实模型调用：6.565 秒（session `20e50858-8105-47c1-8b8d-3d648013f4d5`，提交 `f53afbc8d64de0465d929b35e7f483173849ce14`）与 7.525 秒（session `0191c99a-fcb9-4514-8208-35c227c07b77`，提交 `09e0984b1505a06bc7d61b45ae38e6fa1b3d8da3`）。第 0 轮在模型开始时被 SIGKILL/requeue，恢复同一 work id（`6a6e382b…`）；两轮各有 2 次独立审核并合入，主分支 `e48e58c402e9c8c35fc8f3947ffb4c5d1a2e16a7`。
- **检查点续跑**：另一进程 `--resume --tasks 3` 从 `nextTask=2` 继续第 3 轮，实际 **19.618 秒**，模型 4.921 秒（session `1d8d79cc-eaa0-42e2-baaa-70b686abd9dd`，提交 `a8f65ce6bb72c2e864e5b247b62c58835a4e2211`），主分支 `de6ca652314e20b41ec4fa41ce514cdf64dfe705`，三个需求文件均在。
- **合计**：3 个完整闭环，66.887 秒批次+续跑墙钟；全部任务 `completed`；同任务恢复且无重复合并。
- **安全/失败证据**：迟到审核 `COMMIT_CHANGED`；reviewer 合入 `NOT_AUTHORIZED`；developer 合入 `INVALID_CREDENTIAL`；`../escape.txt` 为 `INVALID_FILENAME`；另一工作树草稿在主交付合入后仍在；主目录未提交 `local-notes.txt` 保留；重复 merge 返回同一提交。
- 原始日志与回执：`.../verify/tmp/p05-t09-final-01.log`、`.../p05-t09-final-01/receipt-batch.json`、`.../p05-t09-final-01-resume.log`、`.../p05-t09-final-01/receipt.json`、`.../p05-preview4-check-01.log`。

## 两小时门禁与边界

- **两小时没有实跑**。本轮是 47.269 秒（2 轮）+ 19.618 秒（1 轮）的有界批次，不是两小时耐久实测；不得把短批次或模拟升级为两小时/80 矩阵。
- 可接续检查点：`/media/data3/dengkw/projects/cindy-selfhost-work/verify/tmp/p05-t09-final-01/journey-state.json`，`nextTask=3`；续跑命令为上面的入口加 `--resume --tasks N --minutes M`。原 5400 秒上限内未安排两小时长跑。
- 模型只使用指定的 `tencent-cloud/deepseek-v4.1-flash-1017[1m]`；每轮一次短调用，无付费默认模型、公开端口、真实账号或真实项目数据。仓库、项目、群、凭据文件和证据均在 data3 合成目录。
- 未覆盖：真实用户仓库/项目、物理双机、手机/桌面/Web UI、真实供应商额度耗尽、两小时连续运行。回执的 `remainingGates` 与 `notRun` 保留这些未验项。
