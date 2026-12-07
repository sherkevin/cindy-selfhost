# D02-02 P0 第 1 轮部分验证证据

本目录只保存 2026-12-07 独立验收时在隔离 QA 工作区实际执行的**部分**检查。
它们不构成 P0 验收通过：没有运行原版 Web 界面、真实 HTTP Runner 路由、Chromium、
授权卡渲染或完整集成回归。完整结论见 [../ACCEPTANCE.md](../ACCEPTANCE.md)。

固定对象：

- 固定待验/集成候选：`9dd55712471ceb7e8a9986215ae1999388acc8e5`
- 业务代码提交（该候选的父提交）：`bf8d9686de575d5aacdab22b366040b83f6f317a`
- 目标基础：`bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`
- 工作分支：`sop/aindy-v28-d02-20261206`

## 环境阻塞（原规定验收无法执行）

- `python3 -c "import aiohttp"` → `ModuleNotFoundError`；`python3 -m pip` 不存在，环境无网络。
- `python3 -m unittest -v test_capability_authorization` → 在 `delivery.py` 导入 `aiohttp` 时失败；当前 Python 3.10.12，仓库 README 要求 3.11+。
- `python3 selfhost/tests/harness/d02_authorization_run.py --dir ...` → 在 `prepare_build()` 尝试建立 `node_modules` 符号链接时因只读文件系统失败；`qa` 同级也没有 `task-ui` 的 `node_modules`/`.vite`。
- `/usr/bin/chromium-browser` 需要 snap，环境没有 `/snap`；`node --import tsx` 缺 `tsx`。
- 开发者证据 `selfhost/tests/capability-authorization-20261204.json` 的基准为 `4a9317a7...`、原候选为 `a4335a0b...`，其隔离界面截图未随仓库提交；`PROGRESS.md` 引用的 `/media/data3/dengkw/acceptance/.../candidate-recovery/d02-combined-regression.log` 在本工作区不存在。它们不是当前固定候选 `9dd55712` 的可复核独立证据。
- 因此，开发者自测（75 项后端 + 双账号界面）和历史初审不能替代对当前固定候选的独立验收。

## 实际执行的部分检查

### 1. 后端授权语义探针

```sh
cd docs/tasks/D02/D02-02/evidence
PYTHONDONTWRITEBYTECODE=1 python3 d02-02-partial-auth-probe.py
```

探针加载候选自己的 `store.py`、`work_queue.py`、`delivery.py`，用真实 SQLite store、
真实 `Delivery.gate`/`actions` 和一个只按候选 `RunnerAPI.lease` 语义实现的最小
fake runner，直接驱动允许/拒绝/过期/撤销后重试/群内提示可见性与非主人写入。
`aiohttp` 只在导入 `delivery.py` 时需要名字存在，探针在临时目录生成一个无 HTTP
行为的空壳；不把任何 aiohttp/HTTP 路径计入通过。

实际结果见 `d02-02-partial-auth-probe.json`：

- 拒绝：`GROUP_AUTHORIZATION_REQUIRED`，每个执行轮次一条提示，提示作者为 bot，
  文本含伙伴名，两位人类成员都读到同一提示。
- 允许：同一运行中的执行在群授权改为 `tools` 后通过。
- 撤销后重试：改为 `none` 后运行中的执行变为 `cancelled`，`next_job` 返回空；
  撤销本身不新增提示；恢复 `chat` 后的新执行再次 403 并出现第二条提示。
- 过期：过期执行凭据返回 `GRANT_EXPIRED`，不生成群授权提示。
- 非主人写授权：`ACTOR_NOT_OWNED`。
- `actions` 内的事务内检查：`chat` 返回 `GROUP_AUTHORIZATION_REQUIRED`；`tools`
  通过授权检查后因本探针未配置交付清单返回 `DELIVERY_NOT_CONFIGURED`。

### 2. Web 适配器授权卡投影探针

```sh
cd docs/tasks/D02/D02-02/evidence
node d02-02-partial-projection-probe.mjs
```

探针从候选 `apps/web/shim.js` 原文提取 `CAPABILITY_NOTICE_TEXT` 与
`projectCapabilityNotices` 并实际执行，验证服务端两条提示文本分别映射为
`GROUP_AUTHORIZATION_REQUIRED` / `GROUP_AUTHORIZATION_UNAVAILABLE`，且人类作者、
已删除消息和普通文本不被误标。结果见 `d02-02-partial-projection-probe.json`。
它不验证原版渲染器是否真正画出 `BotGroupCapabilityNotice` 卡片。

### 3. 语法/AST

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -c "import ast; ..."   # store/work_queue/delivery/runner_api/test_capability_authorization/d02_authorization_run
node --check apps/web/shim.js
node --check apps/host/src/selfhost-web-groups.mjs
node --check selfhost/tests/harness/d02_authorization.mjs
```

结果：`D02_PY_AST_OK`、`D02_SHIM_SYNTAX_OK`、`D02_HOST_SYNTAX_OK`、`D02_HARNESS_SYNTAX_OK`。

## 边界

- 没有真实 HTTP 请求、Runner 路由 403/200、原版群设置抽屉、授权卡 DOM、双账号
  浏览器、渲染器构建或 75 项回归；不能替代 P0-01 的“按原入口与测试条件实际验证”。
- fake runner 的语义按候选 `RunnerAPI.lease` 静态检查后实现，仍可能与真实
  `runner_leases`/`control_rooms`/`recruit_slots` 行为不同。
