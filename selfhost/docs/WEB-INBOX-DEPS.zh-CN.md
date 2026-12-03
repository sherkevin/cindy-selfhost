# Web 任务历史/导入新增运行时模块依赖清单

供发布席打包使用；这两个文件必须进入 Host runtime/安装包的文件白名单。

| 文件 | 依赖 | 说明 |
| --- | --- | --- |
| `apps/host/src/selfhost-web-history.mjs` | 无 | 搜索/导出归属、规范化导入包、校验 |
| `apps/host/src/selfhost-web-import.mjs` | `node:crypto`（内置）、`node:sqlite`（动态导入的内置模块）、`./selfhost-web-history.mjs` | 持久导入日志、事务/补偿、租约与恢复 |
| `apps/host/src/selfhost-web-worktree.mjs` | `node:child_process`、`node:fs`、`node:path`、`node:crypto`、`node:sqlite`（均为内置） | 交付列表、CLI show/diff、用当前账号 reviewer 授权提交审阅 |

- `apps/host/src/selfhost-web.mjs` 新增导入：
  - `./selfhost-web-history.mjs`
  - `./selfhost-web-import.mjs`
  - `./selfhost-web-worktree.mjs`
- `apps/web/shim.js` 是浏览器桥，无新增 npm 包。
- 没有新增第三方 npm 依赖或原生扩展；`node:sqlite` 使用 Host 已要求的 Node 内置模块。
- 回归：`node selfhost/tests/task_web_module_manifest.mjs` 会检查本地依赖存在、无第三方导入，并输出
  `t17-module-manifest.json`；发布席据此补全白名单。
