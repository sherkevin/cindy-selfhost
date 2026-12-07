# D02-01 P0 第 1 轮部分验证证据

本目录只保存 2026-12-07 独立验收时在隔离 QA 工作区实际执行的**部分**检查。
它们不构成 P0 验收通过：没有运行原版 Web 界面、真实 HTTP Chat Server、Chromium
或完整集成回归。完整结论见 [../ACCEPTANCE.md](../ACCEPTANCE.md)。

固定对象：

- 待验候选：`bf8d9686de575d5aacdab22b366040b83f6f317a`
- 目标基础：`bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`
- 工作分支：`sop/aindy-v28-d02-20261206`

## 环境阻塞（原规定验收无法执行）

- `python3 -c "import aiohttp"` → `ModuleNotFoundError: No module named 'aiohttp'`；`python3 -m pip` 不存在，环境无网络，无法安装 `selfhost/chat/requirements.txt`。
- `python3 -m unittest -v test_partner_history` → 在 `test_contract.py` 导入 `aiohttp.test_utils` 时失败。当前 Python 为 3.10.12，仓库 README 要求 3.11+。
- `node --import tsx --test apps/host/src/web-shim.test.mjs` → `ERR_MODULE_NOT_FOUND: Cannot find package 'tsx'`；工作树没有 `node_modules`。
- `/usr/bin/chromium-browser` 是 snap 包装器，环境没有 `/snap`，`chromium-browser --version` 直接报 “requires the chromium snap”。
- B01 原版浏览器 harness 的 `preview init` 失败：`Claude Code 可执行文件不存在：/home/dengkw/.local/bin/claude`。即使补上该文件，仍需 aiohttp、Chromium、`node_modules` 才能继续。
- 开发者证据 `selfhost/tests/b01-partner-20261204.json` 的候选为 `4517e3f8...`，其列出的 `/media/data3/dengkw/projects/cindy-selfhost-work/verify/...` 证据路径在本工作区不存在；`PROGRESS.md` 引用的 `/media/data3/dengkw/acceptance/.../candidate-recovery/d02-combined-regression.log` 也不存在。它们不是当前候选 `bf8d9686` 的可复核独立证据。

## 实际执行的部分检查

### 1. 语法/AST

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -c "import ast; ..."   # 8 个候选 Python 文件
node --check apps/web/shim.js
node --check apps/host/src/selfhost-web-groups.mjs
node --check selfhost/tests/harness/b01_partner_web.mjs
```

结果：`PY_AST_OK`、`SHIM_SYNTAX_OK`、`HOST_GROUPS_SYNTAX_OK`、`B01_MJS_SYNTAX_OK`。

### 2. 数据层探针

```sh
cd docs/tasks/D02/D02-01/evidence
PYTHONDONTWRITEBYTECODE=1 python3 d02-01-partial-data-probe.py
```

探针加载候选自己的 `selfhost/chat/store.py` 与 `profiles.py`，直接驱动创建、改名、
头像校验、角色变更、归档/恢复、同 external 重导入和第二账号拒绝。由于 `Store`
在导入 `media.py` 时需要 `aiohttp` 名字存在，探针在临时目录生成一个**只提供导入名**
的空壳；它没有任何 HTTP 行为，也不把 aiohttp 相关路径计入通过。

实际结果见 `d02-01-partial-data-probe.json`：创建/改名/头像、`member → admin`、
归档后同一 actor 且 `disabled=true`、恢复后同一 actor/名称/头像/角色、同 external
重导入同一 actor、第二账号无 bot 且更新被 `ACTOR_NOT_OWNED` 拒绝。

### 3. Host 适配器探针

```sh
cd docs/tasks/D02/D02-01/evidence
node d02-01-partial-host-probe.mjs
```

探针直接导入候选自己的 `apps/host/src/selfhost-web-groups.mjs`，用一个按服务端
所有权/去重/MIME 规则实现的 **mock Chat Server** 调用 `createPartner`、
`updatePartner`、`ownedBots`、`companionImport*`。实际结果见
`d02-01-partial-host-probe.json`：PNG/JPEG MIME 嗅探、预设头像直通、归档/恢复
状态映射、重复导入同一 actor、第二账号 `NOT_FOUND`。

## 边界

- 两个探针都不经过真实 HTTP、SQLite 路由、原版 Web 渲染器、Chromium 或原版
  伙伴创建/资料页点击；不能替代 P0-01 的“按原入口与测试条件实际验证”。
- mock Chat Server 的语义按候选服务端代码检查后实现，仍可能与真实 aiohttp/SQLite
  行为不同。
