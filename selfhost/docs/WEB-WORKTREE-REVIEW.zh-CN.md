# 原版 Web：交付变更审阅（Git 工作树后端）

`preview.4` 的 `selfhost/chat/worktree.py` 后端提供真实 Git 工作树的 show/diff/review。
本席在**原版群页面**（从任务收件箱进入的原版任务入口）增加「审查交付变更」入口：Host 读取
当前登录账号可读群里的交付，显示基线与交付提交、分支、开发者、项目/群来源、真实 `--numstat`
与统一 diff、历史审阅；审阅决定（拒绝/退修/通过）通过既有 reviewer 授权执行。

## 操作员准备（一次性）

1. 已用 `preview-release.py init --real` 建立 profile、项目、项目群和伙伴；
2. 在合成 Git 仓库上运行 `worktree.py init PROJECT ROOM REPO --developer BOT --manager-token-file ...`，
   用现有 runner 令牌 `write/commit` 一次真实合成变更；
3. 用 `Supervisor.add_reviewer(project, <Web owner actor>)` 把 **Web 登录账号本人**加入既有
   reviewer 控制列表；owner 必须已有绑定邮箱（现有登录路径）。
4. 启动 `original-web.py` 时无需额外凭据：Host 从 profile 的 Chat DB 和已配置的 worktree CLI/
   Python 读取交付；审阅时 Host 把当前登录账号 **自己的 access token** 写入 profile 下 0600 的
   临时文件，调用固定 `worktree.py review`，随后删除。令牌不进入页面、argv、日志或状态文件。

## 用户旅程

- 从收件箱/任务列表进入原版项目群页面；有可审阅交付时右下角显示「审查交付变更」。
- 抽屉显示来源项目/群、开发者、分支、基线提交、交付提交、仓库、文件统计、真实 diff 与审阅记录。
- 填写审阅说明后点击 **拒绝 / 退修 / 通过**；Host 用当前账号自己的 reviewer 授权提交，刷新后
  三条记录都保留，交付提交不变。
- 第二账号没有该群/交付入口；直接调用 Host 审阅动作返回 `NOT_FOUND`，列表为空。
- **合入**仍由操作员用既有 manager 凭据执行 `worktree.py merge`：Web 不持有 manager 服务令牌，
  页面明确提示这一点；本席没有把 manager 授权下放到网页。

## 复用与边界

复用原版群页面/任务入口、`selfhost/chat/worktree.py`、现有 reviewer/manager/runner 授权和合成
Git 仓库；新增仅 `apps/host/src/selfhost-web-worktree.mjs`、Host 动作、`apps/web/shim.js` 的
入口/抽屉与专项测试/文档。无新增 npm 依赖；不调用模型、不改 runner、不推送、不开公网。

## 本机实测（2026-12-03）

隔离 profile + 合成 Git 仓库 + 原版 Chromium：原版项目群页面按钮出现；抽屉显示 head
`ab425f56…`、base `d0f3925a…`、分支 `cindy/f15a2016`、开发者 `Inbox3 partner`，diff 含新文件
`delivered-section.md`；拒绝、退修、通过三条记录均由 `Inbox3 owner`（human，reviewer 授权）写入；
刷新后三条记录与 head 保留；真实 `git log/show/diff` 与数据库 review 行一致；第二账号无按钮、
`worktreeList` 空、`worktreeReview` 返回 `NOT_FOUND`。证据：
`controller-review-03/followups-20261202/hourly-20261203-09-review/worktree-review-browser.json`
及 `t20-*.png`、`worktree-web-setup.json`。未验：网页内合入（manager 授权不下放）；没有任何
模型/任务执行变化。
