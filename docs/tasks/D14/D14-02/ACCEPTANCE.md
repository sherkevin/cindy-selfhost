# D14-02 · MCP、插件市场、发布和更新 · 验收报告

## 第 1 轮 · P0（2026-12-07）

- 验收阶段：P0（P1、P2 未获授权，不启动、不计达成）。
- 工作分支：`sop/aindy-v28-d14-20261206`。
- 待验开发候选：`8066a5e5fbfb2843d731486003924147ba11b5f8`（PRD 固定候选，以下全部验收均固定在该提交，不以分支最新提交代替）。
- 集成候选：`8066a5e5fbfb2843d731486003924147ba11b5f8`；目标基础提交 `bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`。
- 候选范围：新增 `apps/desktop/src/main/plugin-market/__tests__/lifecycle.test.ts`（448 行）；`git diff bcf3f8d3 8066a5e5 -- . ':(exclude)docs/**'` 仅此 1 个文件，业务生产代码无改动。
- 验收结论：**P0-01 必需判据通过，未发现 S0/S1 缺陷，无 S2 整改项**。正式合入被受保护 git 拒绝（integration approval not recorded），未完成/未核实，按规范保持待验收（`review`）。

### 1. 验收依据核对

- PRD P0-01 与历史原矩阵判据一一对应：「发现、安装、授权、升级和卸载，校验版本及凭据生命周期」。
- 原规定测试条件（自建目录、两个版本的测试插件）与入口（插件市场与 MCP 配置）已核对；P0 判据按插件市场生命周期实际验证，MCP 配置不在本行矩阵判据内，未扩大或缩小范围。
- P1/P2 的待澄清事项与验收标准明确为「未授予本级开发范围」，本轮不启动、不计达成。
- 未发现缺失的必要验收依据或必须外部决定的事项；无需澄清。P0 之外不自动晋升。

### 2. 独立验收环境与方法

- 环境：Node v24.22.1；工作树无 `node_modules`，无 `pnpm`，无外网 DNS。官方 `vitest` 无法在本沙箱启动；开发候选记录中使用的临时 loader 已随 `/tmp` 清理，不能作为本轮证据。
- 独立方法：从固定候选 `8066a5e5` 用 `git archive` 导出只读副本，按用例原有 `vi.hoisted`/`vi.mock` 语义机械前置 mock 注册、将生产静态导入改为动态导入，随后以 Node 原生 TypeScript 转换执行**同一份测试文件**；断言、夹具数据与用例逻辑未改动。运行器仅实现该测试实际使用的 vitest API（`describe`/`it`/`it.each`/`vi.hoisted`/`vi.mock`/`vi.fn`/`vi.spyOn` 与所用 matcher）。
- 真实生产模块：`discoverMarketplace`、`installCustomMarketPlugin` 及其清单/身份/版本闸、`obtainGhostInstallConsent`、`PluginMarketLedger`、`createGhostSecretStore`、`createGhostKvStore`、`createGhostUninstallDataCleanup` 均直接加载候选提交源码。
- 受控夹具边界（与候选用例声明一致）：仅 Electron `app.getPath`、日志、`cindy-brain` 的运行时装入端口（`getGhostManager().inspect`、`installOrUpdateMarketGhostPackage`、保留 ID 守卫）与打包端口（`packGhostDirToFile`）。`parse5`/`zod` 仅为跨模块导入提供**调用即报错**的环境占位，生命周期路径未调用。
- 局限（非产品缺陷）：本环境不能执行官方 `vitest` 与真实 Electron 运行时装入；正式 CI 发布前仍应在具备依赖的环境复跑 `pnpm --dir apps/desktop exec vitest run src/main/plugin-market/__tests__/lifecycle.test.ts` 及完整回归。本轮不以该局限替代实际断言执行。

### 3. 逐项验收结果

| 验收判据 | 实际验证与证据 | 结论 |
| --- | --- | --- |
| 发现 | 真实 `discoverMarketplace` 从自建市场目录（`.agents/plugins/marketplace.json`）发现 `1.0.0`；改写为 `2.0.0` 后重新发现得到 `2.0.0`。相邻发现回归 `sources-discover.test.ts` 24/24 通过。 | 通过 |
| 安装 | 真实 `installCustomMarketPlugin` 首装 `1.0.0`：真实清单校验、打包清单比对、身份/版本闸、确认决策后提交；安装结果版本 `1.0.0`，账本记录 `1.0.0`。安装前置闸回归 `install-manifest-read.test.ts` 9/9 通过。 | 通过 |
| 授权 | 真实 `obtainGhostInstallConsent` 首装弹出网络主机/凭据/代码权限（`network:host:api.example.com`、`network:secret:api_key`、`code`）；同权限升级不重复弹窗（提交决策 `unprompted`，prompt 次数仍为 1）；权限扩张升级在用户拒绝时以 `MUTATION_CANCELLED` 终止且只展示新增 `fs` 权限。授权模块回归 `ghostInstallConsent.test.ts` 42/42 通过。 | 通过 |
| 升级 | 同来源 `1.0.0 → 2.0.0` 升级成功；账本版本更新为 `2.0.0`、`releaseId` 为 `customMarketReleaseId('test-market','demo','2.0.0')`；旧凭据仍可读。预期版本仍为 `1.0.0` 的 2.0.0 包在进入运行时装入前以 `PRECONDITION_FAILED` 拒绝，运行时装入调用次数保持 1。 | 通过 |
| 卸载 | 真实 `createGhostUninstallDataCleanup` 清除凭据、KV、发布模型/引擎清单、私有文件、下载、代输入交接、引擎账号；账本保留 `2.0.0` tombstone（`installed=false`）并记录默认安装 opt-out。包移除端口不在该聚焦用例内，属未改动的既有卸载链路。KV 回归 `ghostKvStore.test.ts` 15/15 通过。 | 通过 |
| 版本校验 | 发现版本、安装身份/版本闸、升级账本版本与 release 身份、卸载后 tombstone 版本均实际断言；账本回归 `ledger.test.ts` 58/58 通过。 | 通过 |
| 凭据生命周期 | 安装后签发并读取凭据、尾指纹 `e-v1`；同源升级后凭据键保留；升级后轮换为 `token-value-v2` 且尾指纹 `e-v2`；卸载后读取与尾指纹均为 `null`。历史凭据别名迁移回归 `ghostSecretAliasMigration.test.ts` 6/6 通过。 | 通过 |
| 正反例 | 正例：完整「发现→安装→授权→升级→卸载」链路。反例：版本不匹配拒绝；权限扩张升级被用户拒绝；拒绝后不产生新授权事实。 | 通过 |
| 必要回归 | 7 个相关套件共 156/156 通过：lifecycle 2、sources-discover 24、install-manifest-read 9、ledger 58、ghostInstallConsent 42、ghostKvStore 15、ghostSecretAliasMigration 6。候选对 `apps/`、`packages/` 无生产代码改动，回归面仅新增测试文件。 | 通过 |
| 测试有效性（防空洞断言） | 对候选导出副本注入 4 个单点缺陷，均被新增用例捕获：版本闸失效、卸载不清凭据、同权限升级重复弹窗、账本 tombstone 置为仍安装；恢复后 2/2 通过。 | 通过 |
| 正式合入 | 见第 5 节：受保护 git 拒绝，`integration approval not recorded`；未合入、未产生远端主干变更。 | 未完成（保持待验收） |

### 4. 缺陷与整改

- S0：无。
- S1：无。
- S2：无。
- 观察项（非缺陷）：本沙箱无法运行官方 `vitest` 与真实 Electron 运行时；已用固定候选源码的独立执行与相关回归覆盖判据，正式 CI 仍需按第 2 节命令复跑。

### 5. 合入核验

- 合入前：固定候选 `8066a5e5fbfb2843d731486003924147ba11b5f8`，目标基础 `bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`；非文档差异已核对为仅新增测试文件。
- 合入前回归：固定候选导出源码 7 套件 156/156 通过，新增用例 2/2 通过；防空洞变异 4/4 被捕获（见第 3、6 节）。
- 合入尝试（2026-12-07 18:50 UTC）：执行 `git push origin 8066a5e5fbfb2843d731486003924147ba11b5f8:refs/heads/selfhost`。
- 实际结果：受保护 git 拒绝，输出 `protected git: integration approval not recorded; keep review pending`（退出码 1）。未发生远端主干变更，没有可核实的合入 SHA；不重试、不强推、不绕过审批。
- 结论：必需验收项已通过，正式合入尚未完成/核实，保持待验收；待集成审批记录后按授权重新执行合入并追加实际 SHA 与合入回归。

### 6. 证据索引

- 详细环境、命令、逐套件输出与变异矩阵：[evidence/2026-12-07-P0-round1.md](evidence/2026-12-07-P0-round1.md)。
- 回归原始输出：[evidence/2026-12-07-P0-round1-regression.log](evidence/2026-12-07-P0-round1-regression.log)。
- 变异验证原始输出：[evidence/2026-12-07-P0-round1-mutations.log](evidence/2026-12-07-P0-round1-mutations.log)。
- 候选测试文件 SHA-256：`8c588c1c89244ccb4dd734acdc2c36b28ee44630d3fb7b5374bb23f2bd49ded3`。
