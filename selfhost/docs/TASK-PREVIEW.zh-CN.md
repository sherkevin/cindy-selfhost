# 原生任务与伙伴体验：自托管 Web 预览说明

基线：`4ca6d3c663756d03b5a68c4091533856950fcb85`（Cindy v0.1.150 自托管分支）。
本工作树：`feat/aindy-preview-20261202-task-ui`。
对应验收行：**P07 / S01 / S03 / S07 / S09 / B01**。共享功能矩阵 `selfhost/parity/features.tsv` 未改动。

本次不重写桌面任务界面，也不复制一份新的 UI。原生渲染器仍由上游 `apps/desktop/src/renderer` 提供；自托管
Web 侧只补 **Host 桥接**，把自建群服务已有的项目（群）、伙伴（bot actor）、任务（计划/执行）和历史投影成
`BotGroupDetail` / `BotGroupMessageView`，使原版界面拿到真实服务端状态而不是空列表。

## 这次实际改了什么

| 文件 | 作用 |
| --- | --- |
| `apps/host/src/selfhost-web-groups.mjs` | 完整的群/伙伴/任务投影与动作：计划卡（`cindy.plan`）、任务卡（`cindy.task` 两版）、引用、过程定位、成员、计划列表、`openPlan`、通知/已读；`manage`、`ownedBots`、`createGroup`、`updateGroup`、`planAction`、`planComment`、`executionControl`、`mask`、`mentions`、`react`、`reactors`、`thread`、`followThread`、`reply`、`refreshProfile`、`createPartner` / `getPartner` / `updatePartner`。 |
| `apps/host/src/selfhost-web.mjs` | 自建 Chat Server 的非 2xx 响应保留稳定错误码（`error.code`）与 `details`，渲染器可走既有的 `ChatServerResult` 失败分支。 |
| `apps/web/shim.js` | 把原版渲染器调用的 `maker.chatServer.*`、`maker.startBotGroupPlan` 等计划动作、`maker.createBotGroup`/`updateBotGroup`/`ownedBots`，以及 `localDb.bots.list/get/create/update` 接到自托管 RPC。渲染器本身不改。 |
| `selfhost/tests/task_preview_group_actions.mjs` | 新增的真实协议集成测试：启动真实 Python 群服务，走完整任务/伙伴流程并重启恢复。 |

没有修改 `selfhost/chat`、`selfhost/deploy`、桌面渲染器或共享功能矩阵。

## 可复跑的实际证据

需要 Python 3.11+ 与 `aiohttp`（仓库已有虚拟环境），以及 Node.js 18+（本机 24）。测试只用 Node 内置
`node:test`、`fetch` 和真实 Python 服务，不需要安装 npm 依赖。

```sh
cd selfhost/chat && ../../<venv>/bin/python -m pip install -r requirements.txt   # 仅首次
cd <repo>
CINDY_PYTHON=<venv>/bin/python \
CINDY_TEST_TMP=/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/tmp \
node --test selfhost/tests/task_preview_group_actions.mjs
```

2026-12-02 本工作树实际结果：

```text
✔ partner → group → instruction → plan task → result, with history after restart (7.4s)
✔ partner management, group settings and read state go through the Web adapter (8.1s)
✔ the browser shim exposes the renderer channels for tasks and partners
ℹ tests 3  ℹ pass 3  ℹ fail 0
```

测试覆盖的真实服务端行为：

1. **伙伴**：创建具名 bot actor、写资料（名称/头像）、按账号列出、重命名、停用（`status=archived`）。
2. **项目**：以伙伴为成员建群；列表/详情能看到成员、角色与 `actorKind=bot`。
3. **指令**：真人发消息并点名伙伴；服务端为该伙伴排入一条执行（`status=queued`）。
4. **任务**：把请求排成计划步骤；Web 投影返回 `planId`、`plans[].steps[]`、`openPlan`。
5. **进度与结果**：`planAction(start)` 后伙伴电脑领取该执行（`executions/claim`）并以 `complete` 写回结果；
   计划变为 `done`，结果消息带 `authorBotId`/`authorKind=bot`。
6. **运行控制**：所有者停止排队中的执行，服务端返回 `cancelled`。
7. **历史与恢复**：按序翻页不重复；停止并重启同一个 SQLite 服务后，项目、伙伴、计划、消息和已读位置一致。
8. **群/伙伴管理**：邀请第二位伙伴、改角色为 admin、改名/主题、已读、按群通知偏好；未实现能力返回
   `UNSUPPORTED_CAPABILITY` 而不是假成功。

## 逐行状态

| 行 | 本次结论 | 证据 / 边界 |
| --- | --- | --- |
| **P07** 可体验预览 | **局部可跑** | Web 适配层已能驱动真实任务/伙伴流程；完整预览仍以原版渲染器构建为前提（见下节阻塞）。 |
| **S01** 项目目录、命名、标签和侧栏 | **局部** | 群名称/主题、成员侧栏、项目别名与最近工作目录路由已接通；`projectDir` 是桌面本机概念，自建群服务不保存，当前为 `null`。 |
| **S03** 运行控制、插话、中止与恢复 | **局部** | 已实测停止排队执行；计划的开始/继续/重试/停止动作已映射。真实执行器心跳与断点续跑需 runner（P04/P05）一起验。 |
| **S07** Git worktree、审查和变更 | **未验** | 依赖 Host 本机 SQLite + git 与桌面主进程；本工作树无依赖，`worktreeRecycle.*` 仍是明确拒绝的占位。 |
| **S09** 历史、搜索、导入和导出 | **局部** | 历史分页与重启恢复已实测；服务端 `search` / `import` 路由存在但未接入渲染器；导出未实现。 |
| **B01** 伙伴创建、角色、头像、导入与归档 | **局部** | 创建/读取/改名/停用与群内角色已实测；头像图片上传受服务端 `accepts_avatar` 限制（仅 `cindy://avatar/...` 或管理员自有的 HTTPS 源），Web 文件选择器未接入；导入与“恢复归档”走桌面生命周期接口，未接入。 |

## 精确阻塞与可运行下一步

### 1. 原版渲染器（GUI）构建阻塞

本工作树是 **sparse checkout**（`git sparse-checkout list` 仅含 `apps/host`、`apps/web`、
`apps/desktop/src/{main,renderer}`、`packages/{maker-shared,maker-core}`、部分 `docs` 等），并且：

- 仓库根 `package.json`、`pnpm-lock.yaml` 与大多数工作区包（如 `@cindy/auth-client`、`@cindy/device-link`、
  `@cindy/model-providers`）不在工作树内；
- 没有任何 `node_modules`，`pnpm` 未安装，npm 缓存为空；
- Host 运行还需要 `better-sqlite3`（原生 ABI）、`drizzle-orm` 等，渲染器需要 Vite 构建。

因此 `pnpm --filter desktop exec vite build --config vite.renderer.config.ts` 与
`pnpm start-host serve` 在本隔离目录**无法执行**；按任务约束也不启动大规模依赖下载。GUI 未实际运行，
上述结论均来自协议层与服务端实测，不是界面验收。

**下一步（集成方或 release 工作树）**：

1. 在完整检出（含根锁文件）中 `pnpm install --frozen-lockfile`，用与 Node ABI 匹配的 `better-sqlite3`；
2. `pnpm --filter desktop exec vite build --config vite.renderer.config.ts`；
3. 设置隔离的 `CINDY_HOST_DATA_DIR` / `CINDY_HOST_APP_DATA_DIR` / `CINDY_HOST_ENDPOINT_DIR` /
   `CINDY_HOST_REGION` 与 `CINDY_SELFHOST_WEB_ORIGIN`，启动 `pnpm start-host serve`；
4. 配对浏览器后即可用原版界面走“建伙伴 → 建群（项目）→ 发指令 → 看计划/结果 → 刷新/重开恢复”。
   本次新增的 shim 路由就是为这一步准备的。

### 2. 真实 DeepSeek 指令执行阻塞

本隔离会话没有可用的本地 DeepSeek/OpenAI 兼容端点或凭据（只存在运行环境的 `ANTHROPIC_*` 继承变量，
未读取或输出）。因此测试里的“伙伴结果”由真实服务端的执行领取/完成协议写入，**不是模型生成**。
真实模型执行要等 models（P09/M01–M04）与 runner（P04/P05）的配置接入后，在同一执行协议上替换执行器。

### 3. 其他未验

- 群附件/媒体投影：`content` 里的 `media` 块目前不转成 `BotGroupAttachment`（服务端媒体路由见
  `selfhost/chat/media.py`，但 Web 端下载/预览未接）。
- `readers`（谁读过）：服务端没有该路由，适配层明确返回 `UNSUPPORTED_CAPABILITY`。
- Host 自带的 `apps/host/src/selfhost-web.test.mjs` 依赖 `@cindy/auth-client` 与 `tsx`，本工作树无法运行；
  已用 `node --check` 校验语法，并让新增测试直接覆盖同一适配层。

## 最小可用预览

现在即可复跑的最小可用预览是上面的协议测试（真实账号、真实伙伴、真实群/项目、真实计划任务、真实执行
领取与结果、真实重启恢复）。它不是图形界面，但使用的就是原版 Web 渲染器将要调用的同一组
`selfhost-web-groups.mjs` 动作；完成第 1 节的构建后无需再改适配层即可在浏览器中打开原版任务/伙伴界面。
