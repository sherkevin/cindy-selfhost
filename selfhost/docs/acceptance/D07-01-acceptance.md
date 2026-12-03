# D07-01｜验收报告

2026-12-03 总控复验通过。原编号 S01。原版 Web，Linux x64，Chromium。基线 5723b443，修订候选 333d8053e18981168d0d54716783ad4e4a1e8d2b。

[原 PRD 和验收文档](https://github.com/sherkevin/cindy-selfhost/blob/7bb12b0c6d82ba7bc68e9f5d6a3f4de0a35e8da5/selfhost/docs/task-management-v1.1/prd/D07-01.md) · [首次未通过记录及最小复现](https://github.com/sherkevin/cindy-selfhost/blob/59754a186022a59166abb46487c188051e22bf19/selfhost/docs/task-management-v1.1/acceptance/D07-01.md)

| 原验收条件 | 总控复核结果 |
|---|---|
| 建两个项目、目录、命名 | 原版群聊创建入口生成 Alpha UI 与 Beta 两个独立项目。原版项目设置记录了不同的主目录，目录权限均为 0700，别名保存成功。 |
| 任务菜单与标签 | 原版任务菜单创建标签，Alpha UI 的任务有 D07 Tag，Beta 没有混入标签。 |
| 换窗 | 复用原版主窗和独立 Chromium 窗口实录，分别选中 Beta 和 Alpha 任务，标题、目录与侧栏相符。 |
| 项目内搜索 | 原 e84ac34d 搜索时混入其他项目。总控在新提交独立重跑同一反例，全局检索包含两项目，按会话或目录筛选各只返回目标，三次均保留目录。另核原版浏览器实际结果节点，Alpha UI 和 Beta 分别只有一个命中，点击后各自目标 URL 与命中任务 ID 一致。 |
| 重启后归属与账号隔离 | 比对停止、重启前后的两个任务，标题、项目名称、目录与标签逐项一致。另一测试账号更新和改名未成功，原账号再次读取别名和标签未改变。 |

独立回归使用 Node v24.23.0。以下检查 67/67 通过，0 跳过。先前仅 57 项的通过结果未用于替代本轮项目搜索复验。

```sh
node --import tsx --test apps/host/src/selfhost-web-{projects,tags,history,inbox}.test.mjs apps/host/src/web-shim.test.mjs apps/host/src/server.test.mjs
```

VIP 原始证据相对 verify/direct-claude-20261202 保存。jobs/task-ui/turn-027-d07/ 下有 alpha-ui-created.json、beta-created.json、settings-final.json、tag-final.json、window-main.png、window-popup.png、browser-evidence-final/d07-browser.json、project-search.json、project-search.png、restart-probe.json、second-deny.json 和 owner-after-second.json。总控实跑日志在 controller-review-03/followups-20261202/close-partials-20261203-0940/takeover-20261203-v11/controller-1657/ 下的 d07-full1806.log、d07-retest1806.log。浏览器部分使用工程师原始证据逐项复核。仅覆盖本项原版 Web，不代表已有新版安装包或完成原生桌面多窗验收。
