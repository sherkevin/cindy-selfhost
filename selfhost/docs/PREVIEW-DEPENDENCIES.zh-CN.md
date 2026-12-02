# 安装包依赖检查与后续 Web 模块

## 当前冻结范围

当前 preview.2 候选只打包本项目已追踪、可分发的运行源码。`selfhost/deploy/preview_package.py`
的 `_allowed_source` 和 `REQUIRED_FILES` 共同定义必须存在的运行文件；构建时会同时检查
源树和归档，缺失即拒绝。当前已覆盖：

- 后备 Web：`selfhost/deploy/preview-ui.html`、`preview-ui-server.mjs`；
- 群/任务适配：`apps/host/src/selfhost-web-groups.mjs`、`selfhost-web-inbox.mjs`；
- 模型用量：`selfhost/models`；
- 设备文件：`selfhost/device`；
- Git 工作树：`selfhost/chat/worktree.py`；
- 原版 Web 适配源码（renderer 预构建仍需操作员提供）。

## 后续 history/import 模块的接入检查（不在本轮复制）

后续已验收的 Web history/import 模块预计涉及：

- `apps/host/src/selfhost-web-history.mjs`
- `apps/host/src/selfhost-web-import.mjs`
- 若它们被 `apps/host/src/selfhost-web.mjs` 引用，还需把该入口及其实际传递依赖纳入白名单

在对应提交**已被集成基线接受并合入本席工作树**之前，本轮候选不复制、不打包这些
未验收分支的代码。接入时按以下顺序检查：

1. 只从已接受的本席工作树构建候选，输出必须放在 `jobs/release` 私有目录，不覆盖
   `releases/selfhost-v0.1.0-preview.2` 冻结归档。
2. 构建后检查 tar/manifest 是否包含 history/import 及其真实依赖；不能只看 tar 自检。
3. 运行构建/归档反例，确认删除新入口时 build/verify 会拒绝。
4. 对安装落盘的新入口运行 `node --check` 和实际导入；有外部 Node 包时在
   `manifest.runtime.externalNodePackages` 与文档列明。
5. 先跑 `preview_package_e2e.py` 的构建/归档反例，再用真实 Chromium + 合成账号验证
   history/import 页面；真实模型执行只在已授权网关下进行。

接入前还要确认：

- `_allowed_source` 显式列出新入口（不要用整棵 `apps` 目录）；新 base dirs 才加入扫描。
- `REQUIRED_FILES` 加入新入口及其**实际传递依赖**；构建/verify 缺件必须拒绝。
- 不把 `node_modules`、测试证据、profile、真实凭据或闭源 Claude 复制进包。
- 候选只写 `jobs/release`，不覆盖冻结发布路径。

## 真实模式与合成模式

真实模式（`init --real`）使用固定模型 `tencent-cloud/deepseek-v4.1-flash-1017[1m]` 和
操作员环境中的已授权网关；页面显示“真实模式 · 原生模型执行”，任务由本地 runner 自动
领取并回复。合成模式只用于 UI/队列验证，页面显示“测试模式 · 合成执行”；两者都不能
把后台系统消息或普通聊天当作显式派工。真实模式的伙伴、群和任务证据写入 data3 私有
日志；不复制、不打印网关凭据。
