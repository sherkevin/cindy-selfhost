# D07-01 / S01 项目目录、命名、标签与侧栏

入口仍是原版 v0.1.150 Web renderer：群/项目创建对话框、侧栏项目头、项目设置、任务右键菜单。
自托管群（项目 room）在 Host 上获得一个独立的真实主目录，目录位于所选 profile 的
`original-web/projects/`（可用 `CINDY_SELFHOST_PROJECT_ROOT` 指定 data3 私有根），权限 0700；
项目资料按账号保存在 `original-web/d07-projects-<account>.json`，任务标签保存在
`original-web/d07-tags-<account>.json`。两者都只属于当前合成账号。

原版 ProjectSettingsDialog 经 Web shim 使用现有的 project snapshot/alias/update 形状：
名称是显示别名，不重命名文件夹；目录显示并保存真实主目录；ProjectIcon 在没有图片/自动图标时
回退到按名称生成的字母图标。任务行带 `workingDir`/`projectDir`、项目别名和标签，因此侧栏按
真实项目分组，任务菜单可创建/附加标签；重启 Host 后从同一 JSON 和 Chat Server SQLite 恢复。

复跑（真实隔离 profile，原版 Chromium）：

```sh
HOST_ORIGIN=http://127.0.0.1:<host>/ STORAGE_STATE=<synthetic-state.json> \
  PROJECT_A='D07 Alpha Project' PROJECT_B='D07 Beta Project' TAG_NAME='D07 Tag' \
  OUT=<evidence-dir> CHROME_BIN=<chrome-headless-shell> WT=<worktree> \
  node selfhost/tests/d07_project_browser.mjs
```

主机单元回归：

```sh
node --import tsx --test apps/host/src/selfhost-web-projects.test.mjs \
  apps/host/src/selfhost-web-tags.test.mjs apps/host/src/web-shim.test.mjs apps/host/src/server.test.mjs
```

边界：D01 首次启动、D02 任务控制、D05 文件入口和 D04 媒体历史不在本模块；没有新增运行时依赖。
Web 的“新窗口”是同一原版 renderer 的独立浏览器窗口，桌面原生窗口行为不在 Web 门禁内。

项目范围搜索使用 renderer 的真实 scope：本地项目传 `sessionIds`，远端项目传
`workingDirs`。任一列表存在就是严格范围（空列表返回空结果）；两个列表同时存在时取交集。
搜索结果 summary 保留 `workingDir`、`projectDir`、`projectKey`、`projectName`、workspaceKind
和任务标签；全局搜索不传这些列表，因此仍返回全部项目。原版 UI 的项目菜单
「在项目内搜索任务」已验证只显示所选项目的节点，点击后任务窗口显示对应项目目录。
