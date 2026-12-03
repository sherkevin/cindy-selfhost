# 自治开发交付旅程（preview.3）

本模块在已发布的 preview.3（`d3350aff`，`selfhost-v0.1.0-preview.3`）上验收一条可恢复的合成开发交付旅程：Leader、Developer、Reviewer 三个角色各自接到真实群任务，开发者产生可审核文件，独立审核先退修再复验，负责人合入，然后继续下一任务；中途杀掉 runner 与聊天服务再重启，旅程从持久化状态继续。没有新增第二套队列、权限或 Git 实现，复用现有 `supervisor`、`runner_api`、`work_queue`、`worktree.py` 和 `milestones` 的事务与授权路径。

## 入口

```sh
/media/data3/dengkw/projects/cindy-selfhost-work/verify/venv/bin/python3 \
  selfhost/tests/harness/autonomous_delivery_journey.py \
  --dir /media/data3/dengkw/projects/cindy-selfhost-work/verify/tmp/p05-journey \
  --model 'tencent-cloud/deepseek-v4.1-flash-1017[1m]' \
  --binary /home/dengkw/.local/bin/claude \
  --minutes 120 --tasks 1000
```

- `--minutes` / `--tasks` 是耐久验收的上限；每完成一个任务就把 `nextTask`、当前 delivery、基点和提交写入 `journey-state.json`（0600，data3）。
- `--resume` 在同一 `--dir` 上重启入口：跳过建库/建房，按持久化的 `nextTask` 继续下一任务。中途未完成的 delivery 会在下一次以当前主线新建交付继续。
- 每次运行都会启动真实 `server.py serve` 子进程、真实 Dev/Reviewer runner 子进程；Leader 任务由本入口用 leader runner grant 领取并心跳，结束时完成。
- `journey_worker.py` 只通过 runner HTTP 领取任务，按任务文本执行固定的 `worktree` 操作；不接受 shell、任意 Git 参数或自报角色。Dev 任务可要求一次真实模型回合，模型路由来自继承的运营方环境（`model_env`）。

## 验收流程

1. 隔离合成 Git 仓（`main` 上保留未提交的 `local-notes.txt`）、项目、群与三个 bot；manager/reviewer 项目 grant 和 leader/dev/reviewer 的 runner grant 全部来自现有授权入口。
2. Leader 任务入队并由 leader grant 领取；每个交付任务依次派给 Developer、Reviewer，执行：
   - Dev 首稿（任务 0 为真实模型生成 `feature.txt`，含 `JOURNEY_MODEL_V1`）；
   - Reviewer 以 `needs_changes` 退修；
   - Dev 追加 `REVIEW_FIX` 并提交第二版；
   - Reviewer 独立复验 `accepted`；
   - Leader 以 manager grant 明确确认合入，主目录同步为审核版本；
   - 重复同一 merge operation 返回同一回执，主线不变；
   - 继续下一任务（`feature-2.txt`），同样退修/复验/合入。
3. 首次退修后：停掉 Dev/Reviewer runner，把 rework 任务入队，杀掉聊天服务，重启服务与两个 runner；从 SQLite/交付记录读回 `open`、首稿提交与退修 review 后继续。
4. 拒绝与边界：旧提交的迟到审核返回 `COMMIT_CHANGED`；reviewer 合入返回 `NOT_AUTHORIZED`；developer 合入返回 `INVALID_CREDENTIAL`；另一工作树的草稿在主交付合入后仍在；`../escape.txt` 被 `INVALID_FILENAME` 拒绝；主目录未提交文件保留；被放弃的另一交付只删除自己的工作树。

## 实跑结果（2026-12-03）

- **2 分钟耐久运行**：请求 2.0 分钟，实际 **127.262 秒**，完成 **15 个任务**；队列中 **61 条** Leader/Developer/Reviewer 任务全部 `completed`；主分支 16 个文件；真实模型 `tencent-cloud/deepseek-v4.1-flash-1017[1m]` 一次 **3.524 秒**生成首稿（session `c637ab02-7972-4011-b0f6-fb0d3d44119f`，提交 `bc93c72e999a2b241874b338533339ea14a750ae`），审核通过后的合并提交 `a22fb8f20c997b3d382d1584283f4d61208fd396`。
- **重启注入**：杀掉 `dev-runner`、`review-runner`、`chat-service`；重启后读回 `open`/首稿提交/退修 review，排队的 `cf4a0faf-…` rework 任务被重新领取并完成。
- **入口恢复**：第一次 `--tasks 1` 完成后，另起进程带 `--resume --tasks 2` 从 `nextTask=1` 继续，主线新增 `feature-2.txt`，`resumedFrom=1`。
- **回归**：`test_worktree_delivery` 4/4 通过（42.363 秒）。
- 原始日志与机器回执：`/media/data3/dengkw/projects/cindy-selfhost-work/verify/tmp/p05-journey-durable-01.log`、`.../p05-journey-durable-01/receipt.json`、`.../p05-resume-01-second.log`、`.../p05-worktree-regression.log`。

## 两小时与边界

- 两小时入口是上面的 `--minutes 120 --tasks 1000`；**本轮没有实跑两小时**，实跑为 127.262 秒（15 个任务）。2 小时耐久性、长时间资源增长和真实运营负载仍未验证，不得把本次单次/两分钟结果当成两小时实测。
- 模型只用了指定的 `tencent-cloud/deepseek-v4.1-flash-1017[1m]`，仅任务 0 一次短调用；没有使用付费默认模型、公开端口、真实账号或真实项目数据。仓库、项目、群、runner 与所有回执都在 data3 的合成目录中。
- 未覆盖：真实用户项目、真实多主机并发、Web/桌面 UI、真实供应商额度耗尽。合成 Git 仓与合成任务不代表生产仓库。
