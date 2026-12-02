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
CINDY_TEST_TMP=/path/to/test-tmp \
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
| **P07** 可体验预览 | **原版界面已实跑（局部）** | Chromium 中加载 v0.1.150 原版渲染器，完成配对、邮箱验证码登录、建伙伴、建群、邀请、发指令、建计划任务、刷新后读取任务状态；见下节回执。 |
| **S01** 项目目录、命名、标签和侧栏 | **局部** | 原版“新建群聊”对话框完成群（项目）创建与命名，侧栏/成员列表来自服务端。`projectDir` 仍是桌面本机概念，自建群服务不保存，投影为 `null`。 |
| **S03** 运行控制、插话、中止与恢复 | **局部** | 原版群页面刷新后显示“正在做第 1 步”的计划卡；协议层已实测停止排队执行与计划开始/继续/重试/停止。真实执行器心跳与断点续跑需 runner（P04/P05）一起验。 |
| **S07** Git worktree、审查和变更 | **未验** | 依赖 Host 本机 SQLite + git 与桌面主进程；`worktreeRecycle.*` 仍是明确拒绝的占位。 |
| **S09** 历史、搜索、导入和导出 | **局部** | 原版群页面刷新后从服务端恢复指令、成员和运行中的计划。搜索/导入/导出未接入该 Web 界面。 |
| **B01** 伙伴创建、角色、头像、导入与归档 | **局部** | 原版伙伴名册对话框可达，但本隔离配置没有模型目录，点击“生成伙伴”会显示“请在上方选择可用模型后继续。”；测试随后用同一 preload 桥（`localDb.bots.create`）创建具名伙伴并成功拉入群。改名/停用与群内角色在协议层已验；头像图片、导入与“恢复归档”未接入。 |

## 在隔离环境构建并运行原版界面（2026-12-02 实测）

### 构建与空间

全部构建在 worktree 内、缓存与临时目录在 `/media/data3/.../direct-claude-20261202/task-ui-build/`，
没有全局安装，没有公网监听。峰值与最终占用均低于 3 GB 约定，结束时 data3 仍有约 29 GB 空闲。

| 步骤 | 实际命令 / 结果 |
| --- | --- |
| 工作区 | `git sparse-checkout disable`，恢复根 `package.json`、`pnpm-lock.yaml`、`pnpm-workspace.yaml` 与全部工作区包（工作树 236 MB → 468 MB）。 |
| 包管理器 | `npm install --prefix task-ui-build/tools pnpm@11.28.9`（仅本地前缀；无全局 shim）。 |
| 依赖 | `pnpm install --frozen-lockfile --ignore-scripts --filter "desktop..." --filter "@cindy/host..." --store-dir <data3>`，3 分 49 秒；`better-sqlite3` 用 `prebuild-install` 取到 2.1 MB 原生绑定。为守 3 GB 预算，删除了未使用的非 linux-x64 平台二进制。 |
| 渲染器 | `VITE_CINDY_AUTH_REGION=global node_modules/.bin/vite build --config vite.renderer.config.ts`，1 分 57 秒，产物 96 MB（`apps/desktop/.vite/renderer/main_window`）。 |
| 浏览器 | Chrome for Testing 153.0.8010.12 `chrome-headless-shell`，压缩包 119,809,080 字节，解压后 197 MB；`ldd` 缺失库为 0。 |
| 开屏所需的引擎 | 按锁文件重新取回原版 `@anthropic-ai/claude-agent-sdk-linux-x64@0.3.321`，解出 `apps/claude-code-bin/linux-x64/claude`（341,910,032 字节，`--version` = `2.1.321 (Claude Code)`）。原版开屏在没有任何引擎二进制时会显示“环境初始化失败”。 |

最终 worktree + 构建目录合计 **2.6 GB**，其中 `node_modules` 1.4 GB、渲染器 96 MB、
Chrome 261 MB、Claude 二进制 327 MB。

### 运行拓扑（全部回环）

```text
Chromium ──http──> Cindy Host 127.0.0.1:34567
                     │  CINDY_SELFHOST_WEB_ORIGIN=https://127.0.0.1:34443
                     ▼
            HTTPS 反向代理（私有 CA，含 WSS 升级）
                     │
                     ▼
       自建 Chat Server 127.0.0.1:34180（SQLite）
                     │
                     └── 回环 SMTP sink 127.0.0.1:34025（只投递合成账号验证码）
```

Host 使用一次性 profile（`CINDY_HOST_OWNER=preview-owner`）与测试专用的 `secret-tool`
替身（固定合成密钥，仅 PATH 内的该子进程可见；不读取系统钥匙串或任何用户凭据）。

### 浏览器回执（通过）

2026-12-02T05:11:21Z，原始 v0.1.150 渲染器在 Chromium 中完成：

1. 配对 `#pair=<一次性码>` 并进入原版登录页；
2. 首次条款同意后，用邮箱验证码登录（回环 SMTP 收码），界面显示 `Preview owner 2`；
3. 打开原版伙伴名册并输入名字；这一次（首次回执）模型目录为空，界面显示
   “请在上方选择可用模型后继续。”，因此退回同一 preload 桥创建具名伙伴
   （回执 `partnerCreationMode: preload-bridge-fallback`）。**这条 fallback 已被下节的
   纯界面验收取代，不再作为伙伴创建的通过依据。**
4. 原版“新建群聊”对话框创建群（项目），并在群头邀请该伙伴（成员：`Preview owner 2`,
   `Browser partner …`）；
5. 在原版群输入框发送 `Browser instruction: report the preview status.`；
6. 在该请求上建立 1 步计划并开始；刷新页面后，原版计划卡显示
   `data-plan-status="running"`、`data-plan-kind="work"`、1 个步骤，正文
   `…正在做 · 2 秒…`；历史恢复出同一指令、成员和 `planStatuses: ["running"]`。

回执与截图在构建目录（不在仓库内）：

```text
task-ui-build/smoke/evidence/browser-smoke.json          # passed: true
task-ui-build/smoke/evidence/01-signed-in.png
task-ui-build/smoke/evidence/02-partner-create.png
task-ui-build/smoke/evidence/03-group-created.png
task-ui-build/smoke/evidence/04-partner-invited.png
task-ui-build/smoke/evidence/05-instruction-sent.png
task-ui-build/smoke/evidence/06-task-status-after-reload.png
```

### 伙伴创建改走可见控件 + 操作员模型（追加验收）

首次回执里伙伴创建绕过了模型选择（preload 桥 fallback），且模型链由页面初始化脚本预置，
不能作为普通用户路径的验收。追加验收改为：

- **操作员目录**：操作员把一份显式、无密钥的 JSON 目录传给 Host：
  `CINDY_SELFHOST_BOT_CATALOG=[{"harness":"claude","providerId":"...","providerName":"...","model":"...","modelName":"..."}]`。
  本次值取自 `selfhost/models` 的脱敏实测回执
  `model_preview_live_20261202.json`（`model=tencent-cloud/deepseek-v4.1-flash-1017[1m]`，
  `providerId=ambient-env`）；也可用 `CINDY_PREVIEW_BOT_MODEL` /
  `CINDY_PREVIEW_BOT_PROVIDER` / `CINDY_PREVIEW_BOT_PROVIDER_NAME` /
  `CINDY_PREVIEW_BOT_MODEL_NAME` / `CINDY_PREVIEW_BOT_HARNESS` 提供。测试不读取任何凭证。
- **Host 校验**：`apps/host/src/selfhost-web-catalog.mjs` 只接受
  `harness/providerId/providerName/model/modelName` 五个非密钥字段；出现 `apiKey`、`token`、
  `endpoint`、`headers` 等字段直接拒绝且回显不含原值。配置缺失、空数组、非法 JSON 或非法条目
  返回 `MODEL_CATALOG_UNAVAILABLE`，消息说明应设置的环境变量；不会生成任何假模型。
  原版模型选择器在目录读取失败时显示本地化错误与重试入口。单元测试
  `selfhost/tests/task_preview_catalog.mjs` 5 项覆盖上述契约。
  手工负向 UI 实测（坏 JSON 目录）：选择器显示“模型列表暂时无法更新，请重新加载模型。”和
  “重新加载模型”按钮，没有任何模型行；点击“生成伙伴”显示“请在上方选择可用模型后继续。”。
  证据：`task-ui-build/smoke/evidence/catalog-error-ui.json`（`passed: true`）及
  `neg-catalog-picker.png`、`neg-catalog-create.png`。
- **Web 适配**：`maker.listProviders` 通过 Host RPC `modelCatalog` 读取该目录，把每个配置的
  供应商名、模型名/ID 投影进原版选择器；没有 localStorage 预置，也没有页面脚本注入。
  浏览器 profile 从空模型链开始，由用户在伙伴页可见选择器中选择。
- **验收动作**：全新浏览器 profile 登录后进入 `/bots/roster`，输入伙伴名；点击模型选择器，
  在可见列表中选中操作员模型，确认对话框显示该模型后点击“生成伙伴”。若伙伴未创建，
  流程失败，不调用 `localDb.bots.create` 兜底。随后用原版“新建群聊”建房间、在原版输入框
  发送消息，刷新后同时核对页面 DOM 与桥接历史。
- **回执（2026-12-02，已提交测试 `1 test / 0 fail`，138.7 秒）**：
  - 目录经 `CINDY_SELFHOST_BOT_CATALOG` 传给 Host；`source: model-receipt`，
    `model=tencent-cloud/deepseek-v4.1-flash-1017[1m]`，`providerId=ambient-env`，
    `providerName=Ambient Claude Code BYOK provider`。
  - 全新浏览器 profile，无 localStorage/页面脚本预置。在名册可见选择器中看到并点选该模型
    （`modelOptionVisible: true`、`modelSelectedViaPicker: true`）；对话框随后显示
    `Claude Code · tencent-cloud/deepseek-v4.1-flash-1017[1m]`（`modelVisibleInDialog: true`）。
  - `partnerCreationMode: roster-dialog`，伙伴 `Browser partner 597485`
    （actor `7c749a9a-bbcb-4eb8-9c13-10208bdc8ce8`）；没有调用 preload 创建兜底。
  - 原版“新建群聊”创建群 `Browser preview project 43977`
    （`5112f4cd-6304-4959-9ff7-2065944fd516`），成员为 `Preview owner` 与该伙伴。
  - 原版输入框发送 `Browser instruction: report the preview status.`
    （消息 `b47eea84-37fc-49a1-9508-c243b70ea9cf`）；刷新后
    `messageVisibleAfterReload: true`，桥接历史恢复同一消息。
  - 计划卡 `data-plan-status="running"`、`data-plan-kind="work"`，1 步，正文
    “正在做 · 2 秒”；历史 `planStatuses: ["running"]`。
  - 证据目录：`tmp/task-preview-browser-0Rh2Ym/evidence/browser-smoke.json` 与
    `01-signed-in.png` … `06-task-status-after-reload.png`。
  - **没有发生模型执行**：目录只是显示/路由配置，未配置任何模型凭证；伙伴没有收到模型轮次，
    计划执行停在排队等待执行器，历史中没有伙伴回复。

### 原版 Web 界面 + 真实预览 Claude Code runner（真实模型回执）

这一段把 P07 接到集成分支已有的真实 runner：伙伴由操作员用预览 CLI 合法登记，Web 界面只做
普通用户动作（登录、打开项目房间、@ 伙伴、发任务、刷新读回复）。

- **隔离搭建（全部回环）**：用集成检出中的 `selfhost/deploy/preview-release.py init --real
  --partner … --claude …` 在 data3 新目录建账号、项目、具名伙伴和项目级 runner 授权；用
  `server.py bind-email` 把合成邮箱绑到同一 owner。随后运行同一个 `selfhost/chat/server.py`
  （回环 SMTP 发登录码）、supervisor `POST /selfhost/v1/projects/{project}/rooms` 建项目房间，
  以及已有 `selfhost/runner/preview_agent.py`（Runner 配置使用 `model_env: true`）。批准的
  `ANTHROPIC_BASE_URL`/`ANTHROPIC_AUTH_TOKEN` 只复制进 runner 子进程环境，不进入命令行、
  文件、日志或 Host；Host 自身启动时会剥离这些变量。
- **可见用户步骤**：原版登录页邮箱验证码登录 → 伙伴侧栏点开项目房间 → 输入框键入 `@`，
  在可见成员列表中点选 `Preview partner` → 发送
  `Please reply with the exact token TURN5-… and confirm you received this task.` →
  等待 runner 完成 → 刷新原版页面，回复仍在时间线中。
- **实测回执**：真实模型回复
  `TURN5-MX5RNRDK — confirmed, I received this task.`，作者 `Preview partner`
  （bot id `25a8f89e-90db-4371-ac3c-97ef5955255e`）。runner 回执
  `status: completed`、`model: tencent-cloud/deepseek-v4.1-flash-1017[1m]`、
  `harness: claude`、`heartbeatCount: 4`、`nativeElapsedSeconds: 27.667`；
  执行记录从 `running` 变为 `completed`。**这是真实模型调用，不是 fixture。**
  截图与回执：`task-ui-build/real-e2e/evidence/real-runner.json`、
  `01-signed-in.png`、`02-room-open.png`、`03-reply-after-refresh.png`。
- **边界**：项目、房间、伙伴、runner 令牌和邮箱绑定由操作员 CLI 完成（本切片只要求界面完成
  登录/打开房间/派单/读回复）；房间是 supervisor 的项目房间，不是 UI 新建；只验证一轮短文本
  任务，未覆盖长任务、计划卡、多轮续聊、失败重试或跨机 runner；真实回复由 preview runner
  的既有队列/租约/结算产生，Host 原生 Claude Code 会话未参与。

### 可复跑的 GUI 测试

仓库内新增 `selfhost/tests/task_preview_browser.mjs`：它自行启动上述回环栈（临时 profile、
新合成账号、私有 CA、SMTP sink、HTTPS 代理、随机端口 Host），再用 Playwright 驱动原版界面。
渲染器未构建、Playwright/Chrome/openssl/引擎二进制缺失时会 **skip 并打印缺失项**。

```sh
# 1) 依赖与渲染器（上一节命令）
# 2) 把 Chrome for Testing headless-shell 指给测试
export CINDY_CHROME=/path/to/chrome-headless-shell
export CINDY_PYTHON=/path/to/venv/bin/python
export CINDY_PREVIEW_MODEL_RECEIPT=/path/to/model_preview_live_receipt.json   # 或 CINDY_PREVIEW_BOT_MODEL + CINDY_PREVIEW_BOT_PROVIDER
export CINDY_TEST_TMP=/media/data3/.../tmp
node --test selfhost/tests/task_preview_browser.mjs
```

测试自己把操作员目录作为 `CINDY_SELFHOST_BOT_CATALOG` 传给 Host；浏览器 profile 不预置
localStorage 或页面状态。伙伴创建只通过原版名册控件完成：先在选择器里选中操作员模型，
再点击“生成伙伴”；若伙伴没有出现在桥接列表，测试失败，不会再调用 preload 创建接口。
目录契约另有快速单元测试：

```sh
node --test selfhost/tests/task_preview_catalog.mjs   # 5 tests, no network
```

真实 runner 的浏览器验收（需要集成检出中的预览 CLI/runner 与已批准模型环境）：

```sh
CINDY_PREVIEW_LAUNCHER=<integrated>/selfhost/deploy/preview-release.py \
CINDY_PREVIEW_PYTHON=/path/to/venv/bin/python \
CINDY_PREVIEW_CLAUDE=/path/to/native/claude \
CINDY_CHROME=/path/to/chrome-headless-shell \
CINDY_TEST_TMP=/media/data3/.../tmp \
node --test selfhost/tests/task_preview_real_runner.mjs
```

测试自行创建新的隔离 profile、绑定合成邮箱、启动同一 Chat Server/HTTPS 代理/真实 runner/
Host，并把批准模型变量只放进 runner 子进程环境；没有清理掉证据目录。缺少集成 CLI/runner、
Chrome、渲染器或模型环境时会 skip 并说明缺项。本机实测（2026-12-02）：提交的 `selfhost/tests/task_preview_real_runner.mjs` 在集成检出的
预览 CLI/runner 下完成原版 Web 界面验收。三次独立运行（每次全新 profile、数据库和合成账号）
都得到真实模型回复：`TURN5-MX5RSFX1`、`TURN5-MX5RZBDD`、`TURN5-MX5S5BUM`；runner 回执均为
`status: completed`，模型 `tencent-cloud/deepseek-v4.1-flash-1017[1m]`，
`nativeElapsedSeconds` 分别为 4.8 / 3.624 / 2.627。证据在对应
`tmp/task-preview-real-*/evidence/real-runner.json` 与 `01-signed-in.png`、
`02-room-open.png`、`03-reply-after-refresh.png`。批准的模型变量只进入 runner 子进程环境。

本机实测（2026-12-02）：`node --test selfhost/tests/task_preview_browser.mjs` **1 test / 0 fail，
用时 138.7 秒**，证据见上节。更早 194.5 秒的记录使用的是预置模型链的旧流程，已被可见选择器
流程取代，不作为本次伙伴创建验收依据。测试每次使用新的临时数据库、合成账号和浏览器
profile，不会撞上合成邮箱的每日验证码额度。

### 本次实测的边界

- Host 的原生账号没有登录（`cindy-host login` 走桌面浏览器设备码，本自建认证服务未实现该端点）。
  因此 `runtime.state=error`，`/api/*` 的 owner 接口与 `/events` 返回 409；界面顶部会显示
  “正在连接 Cindy 后台服务…”。本次验证的伙伴/群/任务界面全部走 `/selfhost-web/*`，不受该限制。
- 追加验收已让伙伴创建走原版对话框的可见控件，并使用操作员配置的模型（来源见上节）。
  模型链按浏览器内的登录账号保存。创建伙伴的接口仅写入名称和身份，当前缺少把选择持久绑定到该伙伴执行器的步骤。
  在设置页直接创建自定义供应商仍会提示“保存失败”；已核实的配置入口是操作员传给 Host 的模型目录。
- 计划任务由测试通过适配层 `planCreate` 打开（Web 预览没有桌面 planner），再调用原版
  `startBotGroupPlan`；没有运行真实模型轮次。

## 精确阻塞与可运行下一步

### 1. 原版 Web 上的真实派工

操作员预先登记项目、房间、伙伴及其 Runner 授权后，用户可用浏览器登录，在群内点名派工并读取 DeepSeek 的实际回复。独立验收核对了派单的收件人、后台完成记录，以及刷新后屏幕上回复气泡的消息 ID 和全文。启动遮罩消失后气泡可见，顶部仍可能显示后台连接提示。

在网页内创建的新伙伴还需要操作员绑定执行器。上述自动化测试使用临时账号、回环邮件服务与临时房间，结束时会关闭测试服务。体验持续运行的后备浏览器界面请使用同目录的 [中文快速启动指南](PREVIEW-QUICKSTART.zh-CN.md)。

### 2. 其他未验

- 群附件/媒体投影：`content` 里的 `media` 块目前不转成 `BotGroupAttachment`（服务端媒体路由见
  `selfhost/chat/media.py`，但 Web 端下载/预览未接）。
- `readers`（谁读过）：服务端没有该路由，适配层明确返回 `UNSUPPORTED_CAPABILITY`。
- S07 worktree/审查与 S09 搜索/导入/导出仍是桌面本机能力，未接入自托管 Web。
- 未登录 Host 原生账号带来的 409 横幅如要消除，需要给自建认证服务补桌面登录端点并以
  同一账号登录 Host；本次不改 `selfhost/chat`。

## 最小可用预览

在完整检出中按上一节完成 `pnpm install` + 渲染器构建 + 引擎二进制，然后运行
`selfhost/tests/task_preview_browser.mjs`，即可在本机 Chromium 中实际走通
“登录 → 伙伴 → 群（项目）→ 指令 → 计划任务状态 → 刷新恢复”。更早的协议测试
`selfhost/tests/task_preview_group_actions.mjs` 仍是无需 GUI 依赖的快速回归。
