# D02-02｜验收报告

状态：待独立审核。原自测及恢复后回归见 PROGRESS.md；尚无独立通过结论，不得合入。

## 2026-12-07 · P0 第 1 轮独立验收（固定候选 9dd55712）

### 固定对象

- 验收阶段：P0（P1/P2 未授予开发范围，不启动、不计达成）。
- 轮次：迁移后的第 1 轮独立验收。
- 工作分支：`sop/aindy-v28-d02-20261206`。
- 固定待验/集成候选：`9dd55712471ceb7e8a9986215ae1999388acc8e5`。
- 业务代码提交（该候选的父提交）：`bf8d9686de575d5aacdab22b366040b83f6f317a`。
- 目标基础提交：`bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`；目标主干：`selfhost`。
- 本报告提交：本轮文档提交（见文末“本轮提交与合入”）；报告不把自身提交哈希写入正文。

### 验收依据检查

P0-01 与历史原矩阵“允许、拒绝、过期、撤销后重试，群内可见结果与权限一致”一一对应；
原入口为伙伴请求授权提示，原测试条件为两个测试用户。标准清晰且可验证，未发现需要
修改需求、补充已授权范围或降低标准的事项。P1/P2 无已授权新增范围。

### 逐项验收结果

| 判据 | 本轮结论 | 可复核情况 |
| --- | --- | --- |
| 允许 | **未验证（环境阻塞）** | 未运行原版群设置/文件工具 HTTP 路由；后端探针验证同一运行中的执行在授权改为 `tools` 后通过。 |
| 拒绝 | **未验证（环境阻塞）** | 未运行原版授权卡与真实 403 路由；后端探针返回 `GROUP_AUTHORIZATION_REQUIRED`，每个执行轮次一条伙伴提示，两位人类成员均可见。 |
| 过期 | **未验证（环境阻塞）** | 未运行真实 Runner 凭据过期矩阵；后端探针以过期 epoch 返回 `GRANT_EXPIRED`，且不生成群授权提示。 |
| 撤销后重试 | **未验证（环境阻塞）** | 未运行原版“只有你能用”设置；后端探针验证运行中执行被取消、撤销后 `next_job` 为空、撤销本身不新增提示、恢复 `chat` 后的新执行再次 403 并出现第二条提示。 |
| 群内可见结果与权限一致 | **未验证（环境阻塞）** | 未运行双账号原版时间线；后端探针只验证两位人类成员都能读到同一伙伴提示，未生成/显示最终结果消息。 |
| 非主人写授权 403 | **未验证（环境阻塞）** | 未运行原版群设置写入口；store 层验证 `ACTOR_NOT_OWNED`。 |
| 授权卡渲染 | **未验证（环境阻塞）** | 只从 `apps/web/shim.js` 提取 `projectCapabilityNotices` 执行文本→代码映射；未渲染 `BotGroupCapabilityNotice` 卡片。 |
| 必要集成回归 | **未执行** | 本工作区无法运行 aiohttp 服务端测试、Runner HTTP 路由、Host shim、原版浏览器或渲染器构建；只完成静态语法/AST 与两个部分探针。 |
| 正式合入 | **未执行** | `selfhost` 未改动；未执行候选合入。 |

结论：**P0 未达到可判定通过的状态**。这不是发现了可整改的 S0/S1 代码缺陷，而是
原规定验收环境不可用、当前固定候选没有可核实的当前版本 UI/HTTP/授权卡证据，属于
需要外部协助的阻塞。

### 环境与证据核查

- `python3 -c "import aiohttp"` → `ModuleNotFoundError`；`python3 -m pip` 不存在，环境无网络。`test_capability_authorization` 在导入 `delivery.py` 时失败；当前 Python 3.10.12，仓库 README 要求 3.11+。
- `d02_authorization_run.py` 在 `prepare_build()` 尝试建立 `node_modules` 符号链接时因只读文件系统失败；`qa` 同级也没有 `task-ui` 的 `node_modules`/`.vite`。
- `/usr/bin/chromium-browser` 是 snap 包装器，环境没有 `/snap`；`node --import tsx` 缺 `tsx`，原版双账号界面无法启动。
- 开发者证据 `selfhost/tests/capability-authorization-20261204.json` 的基准为 `4a9317a7...`、原候选为 `a4335a0b...`，其 11 张界面截图未随仓库提交；`PROGRESS.md` 引用的 `/media/data3/dengkw/acceptance/.../candidate-recovery/d02-combined-regression.log` 在本工作区不存在。
- 因此，开发者自测（75 项后端 + 双账号界面）和历史初审不能替代对当前固定候选 `9dd55712` 的独立验收。

### 本轮实际执行并通过的部分检查（不替代 P0）

- Python 候选模块 AST/语法检查：通过（`store.py`、`work_queue.py`、`delivery.py`、`runner_api.py`、`test_capability_authorization.py`、`d02_authorization_run.py`）。
- `apps/web/shim.js`、`apps/host/src/selfhost-web-groups.mjs`、`selfhost/tests/harness/d02_authorization.mjs` 的 `node --check`：通过。
- 后端授权语义探针（真实 SQLite store + 候选 `Delivery.gate`/`actions` + 按 `RunnerAPI.lease` 语义实现的 fake runner）：拒绝/提示可见/去重、允许、撤销取消、恢复后新执行拒绝、过期 401 无提示、非主人写入拒绝、`actions` 事务内检查，均通过。证据：[`evidence/d02-02-partial-auth-probe.json`](evidence/d02-02-partial-auth-probe.json)，SHA-256 `96854df0e83e37bf873879e80b45058baf472303b13756a2cea8528840a2665b`。
- Web 适配器授权卡投影探针（从候选 `apps/web/shim.js` 提取原文函数执行）：两条服务端提示分别映射为 `GROUP_AUTHORIZATION_REQUIRED`/`GROUP_AUTHORIZATION_UNAVAILABLE`，人类作者/已删除/普通文本不误标。证据：[`evidence/d02-02-partial-projection-probe.json`](evidence/d02-02-partial-projection-probe.json)，SHA-256 `25f2becfec428d856c3be3e4926ac70b1c5ea71063f45581fd76cc2c67e3a890`。
- 完整证据说明与复跑命令：[`evidence/README.md`](evidence/README.md)。

### 缺陷、整改与澄清要求

- 截至本轮静态审查，未定位到可整改的 S0/S1 代码缺陷；不以“代码看起来正确”代替验收，因此不据此退回开发。
- 需要外部协助（澄清）：
  1. 提供可执行的 QA 测试环境：Python 3.11+、`aiohttp==3.14.5`、PyJWT、Chromium、`node_modules`/`tsx`、`task-ui` 构建，以及原规定两个测试用户、伙伴 runner 与文件清单夹具；或
  2. 提供**绑定当前固定候选 `9dd55712`、业务代码 `bf8d9686`、基础 `bcf3f8d3`** 的完整可复核证据（原版双账号群设置/授权卡/时间线截图与日志、Runner 文件工具 403/200、过期 401、撤销取消、恢复后重试、非主人 403、75 项后端回归、渲染器构建、合并祖先核验），并允许本 QA 实际复跑或核验原件；或
  3. 明确说明是否允许在缺少上述环境时仅按部分证据判定——本 QA 不自行降低 P0 标准。
- 另需确认：`9dd55712` 同时包含 D02-01 的文档提交；历史 `PROGRESS.md` 要求 D02-01/D02-02 两项当前版本均由独立 QA 核实后才能正式合入。本轮不代替 D02-01 验收，也不得仅凭 D02-02 的结论合入。

### 合入情况

本轮未合入。未执行 `git push origin 9dd55712471ceb7e8a9986215ae1999388acc8e5:refs/heads/selfhost`；`selfhost` 目标主干仍应以 `bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5` 为准。待澄清/外部协助后恢复验收。

### 本轮提交与合入

- 报告提交：本轮 `docs/tasks/D02/D02-02` 的文档提交（提交哈希由回执记录；本报告不自指）。
- 固定待验/集成候选：`9dd55712471ceb7e8a9986215ae1999388acc8e5`（未改变）。
- 合入提交：无。
