# D02-01 · 伙伴创建、角色、头像、导入与归档 · 验收记录

## 2026-12-04 · 历史验收摘要

**仅阶段性结果，整项验收尚未完成。** 本节根据原验收记录整理，未新增测试。完整原始证据按任务编号留档。

### 判据

创建命名伙伴、更换角色、归档及恢复，保留身份关联

### 已有结果与边界

伙伴资料及导入、归档已交候选，自测 23 项通过，初审和复审通过。尚待集成回归和正式合入。

按原标准复核待验候选及其正式合入情况。

## 2026-12-07 · P0 第 1 轮独立验收（候选 bf8d9686）

### 固定对象

- 验收阶段：P0（P1/P2 未授予开发范围，不启动、不计达成）。
- 轮次：迁移后的第 1 轮独立验收。
- 工作分支：`sop/aindy-v28-d02-20261206`。
- 待验候选：`bf8d9686de575d5aacdab22b366040b83f6f317a`。
- 目标基础提交：`bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`；目标主干：`selfhost`。
- 本报告提交：本轮文档提交（见文末“本轮提交与合入”）；报告不把自身提交哈希写入正文。

### 验收依据检查

P0-01 与历史原矩阵“创建命名伙伴、更换角色、归档及恢复，保留身份关联”一一对应；
原入口为伙伴创建与资料页，原测试条件为可用合成模型、测试头像。标准清晰且可验证，
未发现需要修改需求、补充已授权范围或降低标准的事项。P1/P2 无已授权新增范围。

### 逐项验收结果

| 判据 | 本轮结论 | 可复核情况 |
| --- | --- | --- |
| 原版入口创建命名伙伴并保留身份 | **未验证（环境阻塞）** | 未运行原版 Web；数据层探针验证了创建、改名、头像持久化与 actor id 不变。 |
| 更换角色 | **未验证（环境阻塞）** | 未运行原版群设置/成员角色入口；数据层探针验证同一 actor 的群成员角色 `member → admin`。 |
| 归档及恢复，保留身份关联 | **未验证（环境阻塞）** | 未运行原版归档/恢复入口；数据层探针验证归档后同一 actor 且 `disabled=true`，恢复后同一 actor、名称、头像、角色与成员关系保留。 |
| 目录导入、重复导入与头像 | **未验证（环境阻塞）** | 未运行原版“从其他 Agent 导入”；Host 适配器探针在 mock Chat Server 上验证同一 external id 复用同一 actor、PNG/JPEG MIME 嗅探、重复导入标记。 |
| 第二账号权限反例 | **未验证（环境阻塞）** | 未取得原版界面拒绝画面；数据层返回 `ACTOR_NOT_OWNED`，Host 适配器返回 `NOT_FOUND`，第二账号列表不含该伙伴。 |
| 必要集成回归 | **未执行** | 本工作区无法运行 aiohttp 服务端测试、Host shim 测试、原版浏览器测试或渲染器构建；只完成静态语法/AST 与两个部分探针。 |
| 正式合入 | **未执行** | `selfhost` 未改动；未执行候选合入。 |

结论：**P0 未达到可判定通过的状态**。这不是发现了可整改的 S0/S1 代码缺陷，而是
原规定验收环境不可用、当前固定候选没有可核实的当前版本 UI/HTTP 证据，属于需要
外部协助的阻塞。

### 环境与证据核查

- `python3 -c "import aiohttp"` → `ModuleNotFoundError`；`python3 -m pip` 不存在，环境无网络，无法安装 `selfhost/chat/requirements.txt`。`test_partner_history`、`test_runtime_partner_convergence` 等都在导入 `aiohttp.test_utils` 时失败。
- 当前 Python 为 3.10.12；`selfhost/README.md` 要求 Python 3.11 或更新版本。
- `/usr/bin/chromium-browser` 是 snap 包装器，环境没有 `/snap`；原版 B01 harness 的 `preview init` 直接报 `Claude Code 可执行文件不存在：/home/dengkw/.local/bin/claude`。
- `node --import tsx --test apps/host/src/web-shim.test.mjs` → `ERR_MODULE_NOT_FOUND: Cannot find package 'tsx'`；工作树没有 `node_modules`。
- 开发者证据 `selfhost/tests/b01-partner-20261204.json` 绑定的是旧候选 `4517e3f867a1faa726543560a44243e314bfdc2f`（正式基线 `e411f7ae...`），不是当前固定候选 `bf8d9686`；其列出的 `/media/data3/dengkw/projects/cindy-selfhost-work/verify/...` 证据路径在本工作区不存在。
- `PROGRESS.md` 引用的 `/media/data3/dengkw/acceptance/aindy-v21-SNDX2lTd/control-v28/evidence/candidate-recovery/d02-combined-regression.log` 在本工作区不存在；其 30/30 回归也无法复跑。该回归清单未包含核心的 `test_runtime_partner_convergence`。
- 因此，开发者自测、历史初审/复审摘要和旧候选浏览器证据均不能替代对 `bf8d9686` 的独立验收。

### 本轮实际执行并通过的部分检查（不替代 P0）

- Python 候选模块 AST/语法检查：通过（`store.py`、`profiles.py`、`server.py`、`delivery.py`、`runner_api.py`、`work_queue.py`、`deploy/original-web.py`）。
- `apps/web/shim.js`、`apps/host/src/selfhost-web-groups.mjs`、`selfhost/tests/harness/b01_partner_web.mjs` 的 `node --check`：通过。
- 数据层探针：创建/改名/头像、`member → admin`、归档/恢复同一 actor 且名称/头像/角色保留、同 external 重导入同一 actor、第二账号拒绝，均通过。证据：[`evidence/d02-01-partial-data-probe.json`](evidence/d02-01-partial-data-probe.json)，SHA-256 `2830bffc3a765d9d460fcc77a4e9fab5d86f1cc1b555dfbbe8593322cd48d35e`。
- Host 适配器探针（mock Chat Server）：PNG/JPEG MIME、预设头像、归档/恢复状态、重复导入同一 actor、第二账号 `NOT_FOUND`，均通过。证据：[`evidence/d02-01-partial-host-probe.json`](evidence/d02-01-partial-host-probe.json)，SHA-256 `10195e477547479a8fcdf290d238013589382b65cfdffae20a49f3c742ae4000`。
- 完整证据说明与复跑命令：[`evidence/README.md`](evidence/README.md)。

### 缺陷、整改与澄清要求

- 截至本轮静态审查，未定位到可整改的 S0/S1 代码缺陷；不以“代码看起来正确”代替验收，因此不据此退回开发。
- 需要外部协助（澄清）：
  1. 提供可执行的 QA 测试环境：Python 3.11+、`aiohttp==3.14.5`、PyJWT、Chromium、`node_modules`/`tsx`，以及原规定合成模型/测试头像与 Claude 测试夹具；或
  2. 提供**绑定当前候选 `bf8d9686`、基础 `bcf3f8d3`** 的完整可复核证据（原版 Web 创建/改名/头像/角色/导入/归档/恢复/第二账号反例截图与日志、服务端 B01 收敛回归、Host shim、渲染器构建、合并祖先核验），并允许本 QA 实际复跑或核验原件；或
  3. 明确说明是否允许在缺少上述环境时仅按部分证据判定——本 QA 不自行降低 P0 标准。
- 另需确认：`bf8d9686` 同时包含 D02-02（能力授权）业务代码；历史 `PROGRESS.md` 明确要求两项当前版本均由独立 QA 核实后才能正式合入。本轮不代替 D02-02 验收，也不得仅凭 D02-01 的结论合入其代码。

### 合入情况

本轮未合入。未执行 `git push origin bf8d9686...:refs/heads/selfhost`；`selfhost` 目标主干仍应以 `bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5` 为准。待澄清/外部协助后恢复验收。

### 本轮提交与合入

- 报告提交：本轮 `docs/tasks/D02/D02-01` 的文档提交（提交哈希由回执记录；本报告不自指）。
- 待验候选：`bf8d9686de575d5aacdab22b366040b83f6f317a`（未改变）。
- 合入提交：无。
