# 单项目 Git 工作树审阅、退修与合并或放弃

操作员在现有项目数据库上，为一个已授权、本地合成的 Git 仓库建立交付工作树。开发者在隔离的工作树里修改合成文稿并提交；审阅者看到审阅基点、交付提交和真实 diff；负责人明确确认后合入主分支，或放弃尚未合入的交付。所有操作都是服务端固定的 Git 动作：不接受 shell、任意 Git 参数、远端地址或模型生成的命令。

## 命令

```sh
python selfhost/chat/worktree.py --db DB init PROJECT ROOM REPO [--main main] [--author Engineer]
python selfhost/chat/worktree.py --db DB show DELIVERY
python selfhost/chat/worktree.py --db DB list PROJECT
python selfhost/chat/worktree.py --db DB write DELIVERY FILE --text-file PRIVATE_FILE [--previous-sha SHA|none]
python selfhost/chat/worktree.py --db DB commit DELIVERY --message "..." [--author NAME] [--email ADDR]
python selfhost/chat/worktree.py --db DB diff DELIVERY [--base SHA]
python selfhost/chat/worktree.py --db DB review DELIVERY --decision accepted|needs_changes|rejected \
  --note "..." --reviewer NAME --expect-commit SHA
python selfhost/chat/worktree.py --db DB merge DELIVERY --operation-id REQUEST_ID \
  --expect-main SHA --confirm
python selfhost/chat/worktree.py --db DB abandon DELIVERY --operation-id REQUEST_ID
```

## 行为

- **init**：确认房间属于该项目、仓库是真实 Git 仓库，取当前主分支提交为审阅基点，在 `<repo>/.cindy-worktrees/<delivery>` 新建 `cindy/<delivery>` 分支的工作树。主工作区已有的未提交文件不会复制进工作树，也不会被改动。
- **write / commit**：开发者只写工作树里的合成文稿（沿用交付层的文件名与 32 KiB 上限），用上一版 SHA-256 做比较交换；提交即一次交付版本。基线、当前提交和 diff 都由真实 Git 对象计算。
- **show / diff**：同时给出审阅基点 `baseCommit`、交付提交 `headCommit`、`--numstat` 与统一 diff，以及全部审阅记录；审阅历史只追加。
- **review**：审阅者必须指明所审的提交（`--expect-commit`），可选 `accepted` / `needs_changes` / `rejected`；提交变化后旧确认不再适用。
- **merge**：要求当前提交有一条 `accepted` 记录、显式 `--confirm`，且 `--expect-main` 等于当前主分支。用比较交换推进主分支引用；主工作区不被检出或重置，未提交和无关文件保留。重复的 `--operation-id` 返回原回执，只生效一次；主线已变化时返回 `MAINLINE_CHANGED`，不覆盖。
- **abandon**：删除工作树并标记放弃；主分支引用、主工作区和无关文件不变。重复操作返回原回执；已合入的交付不能再放弃。
- 两个项目/交付相互独立；每个 CLI 调用都是新进程，重启后从 SQLite 状态和磁盘工作树继续。

## 复用的上游开源部件

| 上游 | 许可 | 复用点 |
| --- | --- | --- |
| `packages/project-context/src/git.ts` | Apache-2.0 | `findRepoRoot`、`getCurrentHead`、`getDiff`、`getDiffText` 的 Git 语义 |
| `packages/maker-shared/src/worktreePaths.ts` | Apache-2.0 | 托管工作树目录 `.cindy-worktrees` |
| `packages/lizi-mcps/src/xdt-helper/create_task_worktree.ts` | Apache-2.0 | `git worktree add` 与 `cindy/<name>` 分支的任务工作树语义 |
| `selfhost/chat/delivery.py`、`supervisor.py` | 本仓库 | 文件名/大小边界、项目/房间/角色/交付版本 |

新增差异：Python 服务端的 SQLite 交付、审阅与回执状态，比较交换合并、放弃、显式本地 CLI。未引入新依赖（Git CLI 与 Python 标准库）；不使用 agent、shell 或任意命令，不 fetch 或推送远端。

## 验证

- `test_worktree_delivery` **3/3 通过（58.820 秒）**：工作树隔离未提交文件；v1 提交、退修、v2 提交、独立复审；明确确认合入且重复确认只生效一次；主线变化拒绝合并且不覆盖；放弃保留主工作区与未提交文件；两个项目独立并在新进程中继续。
- 旧交付回归 `test_delivery` + `test_supervisor` **9/9 通过（205.525 秒）**。
- 机器可读回执见[工作树审阅回执](../tests/worktree-review-20261202.json)。

## 边界

仅本地合成 Git 仓库与回环 SQLite；不推送远端、不使用真实用户数据、不运行模型、不包含原版桌面/手机界面。合并只推进主分支引用，不自动检出或重置主工作区，因此主工作区内容与未提交文件保持不变（需要操作员自行同步）。工作树和评审记录都在操作员私有目录与项目数据库中，不做跨机器、远端 Git 或权限提升。
