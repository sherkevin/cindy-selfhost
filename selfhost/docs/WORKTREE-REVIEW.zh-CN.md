# 单项目 Git 工作树审阅、退修与合并或放弃

操作员在现有项目数据库上，为一个已授权、本地合成的 Git 仓库建立交付工作树。开发者用自己已有的运行器凭据修改合成文稿并提交；独立审核员用项目已签发的审核凭据查看真实 diff、退修或通过；项目负责人用项目负责人凭据明确确认后合入主分支，或放弃尚未合入的交付。所有操作都是服务端固定的 Git 动作：不接受 shell、任意 Git 参数、远端地址或自由填写的角色名。身份来自现有的项目负责人/审核员凭据和开发者的运行器凭据。

## 命令

```sh
python selfhost/chat/worktree.py --db DB init PROJECT ROOM REPO \
  --developer BOT_ID --manager-token-file LEAD_TOKEN
python selfhost/chat/worktree.py --db DB show DELIVERY
python selfhost/chat/worktree.py --db DB list PROJECT
python selfhost/chat/worktree.py --db DB write DELIVERY FILE --text-file PRIVATE_FILE \
  [--previous-sha SHA|none] --runner-token-file DEVELOPER_TOKEN
python selfhost/chat/worktree.py --db DB commit DELIVERY --message "..." --runner-token-file DEVELOPER_TOKEN
python selfhost/chat/worktree.py --db DB diff DELIVERY [--base SHA]
python selfhost/chat/worktree.py --db DB review DELIVERY --decision accepted|needs_changes|rejected \
  --note "..." --reviewer-token-file REVIEWER_TOKEN --expect-commit SHA
python selfhost/chat/worktree.py --db DB merge DELIVERY --operation-id REQUEST_ID \
  --expect-main SHA --confirm --manager-token-file LEAD_TOKEN
python selfhost/chat/worktree.py --db DB abandon DELIVERY --operation-id REQUEST_ID \
  --manager-token-file LEAD_TOKEN [--discard]
```

## 身份与生命周期

- **init**：负责人凭据必须具有 `manager` 角色；开发者必须是项目已批准、且在该群里的伙伴机器人。服务端从现有项目和群关联建立工作树，取当前主分支提交为审阅基点，在 `<repo>/.cindy-worktrees/<delivery>` 新建 `cindy/<delivery>` 分支的工作树。主工作区已有的未提交文件不会复制进工作树。
- **write / commit**：开发者的运行器凭据解析出的伙伴必须就是该交付的开发者；读取/写入按上一版 SHA-256 比较交换，提交即一次交付版本。基线、当前提交和 diff 都由真实 Git 对象计算。
- **show / diff**：同时给出审阅基点、交付提交、`--numstat` 和统一 diff，以及全部审阅记录。审阅记录的 `reviewerId` / `reviewerName` / `reviewerKind` 来自实际审核凭据，不是命令行自报的名字。
- **review**：审核凭据必须具有 `reviewer` 角色，且不是开发者本人；审阅者必须指明所审提交。提交变化后旧确认不再适用。
- **merge**：负责人凭据必须具有 `manager` 角色；要求当前提交有 `accepted` 记录和显式 `--confirm`，且 `--expect-main` 等于当前主分支。若主分支**已在磁盘检出**，执行真实 `git merge --ff-only`，主目录中打开的文件和 Git index 一起更新为审核通过的版本，不留下人为的反向暂存修改；不相关的未提交、已暂存、未跟踪内容保留。若相关文件有本地修改，返回 `MAINLINE_DIRTY`，保留原文件/分支/状态，提交或暂存后可用新操作重试。未检出或裸库只做比较交换的引用更新，并在结果中返回 `checkedOut: false`。
- **abandon**：默认检查交付工作树是否干净；有未提交或未跟踪编辑时返回 `WORKTREE_DIRTY` 和工作树路径，要求先提交或显式 `--discard`，绝不静默强删。它只删除该交付的工作树，主分支引用、主工作区和其它工作树不变。
- **中断与重复**：commit 或 merge 的 Git 动作已落盘但记录未写入时，下一次运行会采用磁盘上的提交/引用并补齐记录；相同 `--operation-id` 只结算一次，同 ID 不同参数返回 `OPERATION_CONFLICT`。
- 两个项目/交付相互独立；每个 CLI 调用都是新进程，重启后从 SQLite 状态和磁盘工作树继续。

## 复用的上游开源部件

| 上游 | 许可 | 复用点 |
| --- | --- | --- |
| `packages/project-context/src/git.ts` | Apache-2.0 | `findRepoRoot`、`getCurrentHead`、`getDiff`、`getDiffText` 的 Git 语义 |
| `packages/maker-shared/src/worktreePaths.ts` | Apache-2.0 | 托管工作树目录 `.cindy-worktrees` |
| `packages/lizi-mcps/src/xdt-helper/create_task_worktree.ts` | Apache-2.0 | `git worktree add` 与 `cindy/<name>` 分支的任务工作树语义 |
| `selfhost/chat/delivery.py`、`supervisor.py`、`runner_api.py` | 本仓库 | 文件名/大小边界、项目/房间/角色/凭据 |

新增差异：Python 服务端的 SQLite 交付、审阅与回执状态；检出主分支上的真实快进合并；受保护的放弃；从现有凭据解析身份。未引入新依赖（Git CLI 与 Python 标准库）；不使用 agent、shell 或任意命令，不 fetch 或推送远端。

## 验证

- `test_worktree_delivery` **4/4 通过（48.563 秒）**：检出主分支合并后 `git show main` 与主目录文件都是审核版本，无 `M brief.md` 反向暂存，未提交/已暂存/未跟踪的无关内容保留；相关文件本地修改时 `MAINLINE_DIRTY` 保留原状态并可重试；放弃保护未跟踪草稿，`--discard` 才丢弃；负责人/审核员/开发者凭据分别授权，两项目独立；中断后 commit/merge 补齐记录。
- 旧交付回归 `test_delivery` + `test_supervisor` **9/9 通过（205.525 秒）**。
- 机器可读回执见[工作树审阅回执](../tests/worktree-review-20261202.json)。

## 边界

仅本地合成 Git 仓库与回环 SQLite；不推送远端、不使用真实用户数据、不运行模型、不包含原版桌面/手机界面。合并只在该交付的目标主分支已检出时更新主目录与 index；未检出/裸库只更新引用，操作员需自行检出。工作树、评审记录和凭据文件都在操作员私有目录与项目数据库中，不跨机器、不提升权限。
