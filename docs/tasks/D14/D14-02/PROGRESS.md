# D14-02 · MCP、插件市场、发布和更新 · 完成情况

## 2026-12-04 · 迁移摘要

- 历史状态为待开发。尚无完整验收记录。
- 核对已有实现和测试，再补齐尚未通过的验收项。
- 没有未完成的直接前置任务。
- 沿用[原始需求与验收标准](PRD.md)，局部验证不改变完整验收条件。


## 2026-12-06 · V2.8 迁移检查点（非生产）

- 原状态：待开发；迁移候选状态：P0 待开发。
- 原 PRD/进展/验收固定来源均保留。
- 当前前置：无。
- 旧 Git 进展保留为证据检查点；新版完成情况迁移为唯一在线文档，生产启用前由控制器完成同步验收。

## 2026-12-07 · P0 开发候选（专项验收用例）

- 结论：核对既有实现后，未发现需要为本任务改动的 P0 产品缺陷；本轮补齐原验收缺口，新增 D14-02 专项生命周期用例，作为 P0 开发候选待独立验收。
- 范围：仅 T06 / D14-02。入口为插件市场与 MCP 配置；新增用例覆盖插件市场「发现 → 安装 → 授权 → 升级 → 卸载」及版本、授权和凭据生命周期。相邻 D14 任务仍按各自编号验收。
- 新增用例：`apps/desktop/src/main/plugin-market/__tests__/lifecycle.test.ts`。
  - 正例：真实 `discoverMarketplace` 从自建市场发现 1.0.0，再在包目录升级到 2.0.0 后重新发现；真实 `installCustomMarketPlugin` 完成首装与同源升级；真实 `obtainGhostInstallConsent` 首装弹出网络主机/凭据/代码权限并在权限不变的升级中不重复弹窗；真实 `createGhostSecretStore` 完成凭据签发、读取、尾指纹、升级后保留与轮换；真实 `PluginMarketLedger` 保存 1.0.0→2.0.0 版本和 release 身份，卸载后保留 2.0.0 tombstone；真实 `createGhostUninstallDataCleanup` 清除凭据、KV、私有文件、下载、代输入交接和引擎账号数据。
  - 反例：2.0.0 包在 `expectedVersion=1.0.0` 下被真实安装身份闸以 `PRECONDITION_FAILED` 拒绝，未进入运行时安装；权限扩张升级在用户拒绝时以 `MUTATION_CANCELLED` 终止，确认事实只包含新增 `fs` 权限。
  - 夹具边界：仅 Electron 运行时、包打包与运行时装入端口使用受控夹具；清单校验、发现、确认决策、账本、凭据存储和卸载数据清理均走真实生产模块，符合 PRD 对受控夹具的允许范围。
- 实际执行（本沙箱，Node v24.22.1）：
  - 命令：`NODE_NO_WARNINGS=1 node --experimental-transform-types --experimental-loader /tmp/d14-loader/loader.mjs /tmp/d14-loader/run-lifecycle-test.mjs`
  - 结果：同一测试文件的 2 个用例全部 PASS，墙钟约 1.04s。
  - 说明：本工作区未安装 `node_modules` 且无外网，无法启动 vitest 本体；上述执行直接加载仓库 TypeScript 源码，并以临时 loader 提供 Electron/打包/装入端口的同款受控夹具。该结果证明业务逻辑与断言实际通过，但不替代验收环境中的正式 `vitest` 全量/定向回归。
- 未执行项（如实记录）：因依赖缺失，本轮未运行 `pnpm --dir apps/desktop exec vitest run src/main/plugin-market/__tests__/lifecycle.test.ts` 及相邻 `plugin-market`、`plugin-oauth`、`mcp-integrations`、`cindy-brain` 回归套件；需由验收环境按原命令复跑。本候选不宣称已通过全量回归或已完成正式合入。
- 候选完整 SHA：`8066a5e5fbfb2843d731486003924147ba11b5f8`（本任务专项用例提交；进展文档随后追加）。

## 2026-12-07 · 独立验收（第 1 轮，P0）

- 固定候选 `8066a5e5fbfb2843d731486003924147ba11b5f8`（目标基础 `bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`）；验收固定在该提交，未以分支最新提交代替。
- 结论：P0-01 必需判据通过，未发现 S0/S1 缺陷，无 S2 整改项；验收明细见 [验收报告](ACCEPTANCE.md)。
- 独立证据：从固定候选导出源码执行同一份新增用例，真实加载 `discoverMarketplace`、`installCustomMarketPlugin`、`obtainGhostInstallConsent`、`PluginMarketLedger`、`createGhostSecretStore`、`createGhostKvStore`、`createGhostUninstallDataCleanup`；仅 Electron 运行时、日志、打包端口与运行时装入端口使用受控夹具。
- 回归：7 个相关套件 156/156 通过（lifecycle 2、sources-discover 24、install-manifest-read 9、ledger 58、ghostInstallConsent 42、ghostKvStore 15、ghostSecretAliasMigration 6）。
- 防空洞验证：版本闸失效、卸载不清凭据、同权限升级重复弹窗、账本 tombstone 置为仍安装 4 个单点变异均被新增用例捕获；恢复后 2/2 通过。
- 环境限制（非产品缺陷）：本沙箱无 `node_modules`/`pnpm` 与外网，无法运行官方 `vitest` 与真实 Electron 运行时；正式 CI 仍需复跑 `pnpm --dir apps/desktop exec vitest run src/main/plugin-market/__tests__/lifecycle.test.ts` 及完整回归。
- 下一步：按授权将固定候选合入 `selfhost`，回读远端主干并追加合入 SHA 与合入回归证据。

## 2026-12-07 · P0 合入尝试（保持待验收）

- 固定候选 `8066a5e5fbfb2843d731486003924147ba11b5f8` 的必需验收与回归已通过；按授权执行 `git push origin 8066a5e5fbfb2843d731486003924147ba11b5f8:refs/heads/selfhost`。
- 实际结果：受保护 git 拒绝，输出 `protected git: integration approval not recorded; keep review pending`（退出码 1）；未发生远端主干变更，未产生可核实的合入 SHA。
- 处置：不重试、不强推、不绕过审批；按规范保持待验收，等待集成审批记录后重新执行合入。实际合入状态与后续回归将在下一轮追加。
- 本轮结果：`review`（必需验收项通过，正式合入未完成/未核实）。
- 报告提交：`6decd9deaf17a39634fca8a776cbb582ea4bfd7f`（P0 第 1 轮验收报告与证据；待验候选 `8066a5e5fbfb2843d731486003924147ba11b5f8`；合入提交未产生）。
