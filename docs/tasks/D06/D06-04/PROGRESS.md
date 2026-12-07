# D06-04 · 桌面 Windows、macOS 与 Linux · 完成情况

## 2026-12-04 · 迁移摘要

- 历史状态为待澄清。已有桌面私有证书颁发机构相关证据。
- 待必要条件核实后再评估，前置清空不自动开工。
- 没有未完成的直接前置任务。
- 沿用[原始需求与验收标准](PRD.md)，局部验证不改变完整验收条件。


## 2026-12-04 · 批量需求澄清

- 确认 Windows、Linux 优先，macOS 后续必做；已有桌面证书证据保留。三平台独立安装与真实工作流验收仍须完成，状态转待开发。
- 后续功能仍须实施，优先级不是需求取消；阶段验收不等于整项完成。原验收标准及历史保留。
- 当前状态：待开发，未宣称开发已经启动或验收通过。


## 2026-12-06 · V2.8 迁移检查点（非生产）

- 原状态：待开发；迁移候选状态：P0 待开发。
- 原 PRD/进展/验收固定来源均保留。
- 当前前置：无。
- 旧 Git 进展保留为证据检查点；新版完成情况迁移为唯一在线文档，生产启用前由控制器完成同步验收。

## 2026-12-07 · P0 安装包与双平台工作流预检（外部条件阻塞）

- 状态：P0 未完成；未宣称 Windows/Linux 安装包或真实工作流通过，提交 clarification_candidate。
- 范围审计：P0-01 要求 Windows 与 Linux 两个平台分别以独立安装包、空配置安装、登录、建群、接收消息、重启恢复并逐项留证。P1 macOS 不在本轮范围。
- 已有实现审计（不重做）：
  - `apps/desktop/forge.config.ts` 已配置 Linux `MakerDeb` 与 Windows 条件 `MakerNSIS`；`apps/desktop/scripts/package-desktop.mjs` 分别归集 `.deb` 与 `Setup.exe`、校验 packaged source/drizzle/skill 资源并写 `build-info.json`。
  - `apps/desktop/resources/linux/install-user.sh`、`register-desktop.sh` 和 Windows `installer.nsh`/`installer-directory.nsh` 存在；Windows 原生安装器检查脚本 `check-windows-installer.mjs` 明确要求 Windows + NSIS 工具链。
  - 历史证据：`selfhost/docs/DESKTOP-PRIVATE-CA.zh-CN.md`/`selfhost/tests/native-windows-evidence/` 是 Windows Electron 源码构建的登录、群消息、WSS 和退出证据，不是安装包安装/重启恢复证据；`docs/testing/windows-input-devices.tdd.md` 记录 2026-09-09 的 unsigned Windows 本地 `Setup.exe` 构建和 packaged smoke，但明确未安装、未完成工作流。Linux 文档记录的是发布/安装设计和合成脚本验证，没有真实安装包与桌面工作流回执。
- 当前环境实测：
  - `node --version` = v24.22.1；工作区无 `node_modules`/`pnpm`/Electron/Forge 依赖；`require.resolve` 对 `electron`、`@electron-forge/cli`、`@electron-forge/maker-deb`、`@felixrieseberg/electron-forge-maker-nsis` 均为 missing；无 Windows 主机/桌面会话。
  - `node --check`/TypeScript strip 检查 `package-desktop.mjs`、`forge-cli.mjs`、`forge.config.ts`、`forge-linux.ts` 语法通过；`bash -n` 检查 `install-user.sh`、`register-desktop.sh` 通过；`node apps/desktop/scripts/check-windows-installer.mjs` 因缺 `app-builder-lib` 失败（且本机非 Windows）；`node --test apps/desktop/scripts/__tests__/install-omarchy.smoke.mjs` 因缺 `jq`/`bsdtar` 等 Linux 前置失败；`apps/desktop/release/artifacts` 不存在。
  - 未执行 Windows/Linux 独立安装包构建、空配置安装、登录、建群、接收消息、重启恢复；不得用源码构建或合成安装器脚本替代规定证据。
- 阻塞：需要外部提供 Windows 和 Linux 的获准实机/桌面环境及构建依赖、测试认证/群聊服务，或由负责人明确可接受的等价安装与运行证据范围。写入 PRD P0 待澄清事项。
