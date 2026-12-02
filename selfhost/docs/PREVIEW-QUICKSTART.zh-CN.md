# 本机可体验预览（中文快速启动）

这个预览启动仓库里已有的自建登录与群聊后端 `selfhost/chat/server.py`，并默认在同一台机器上再启动一个**明确标注为后备的最小浏览器界面**。它不另建聊天后端，也不连接任何上游 Cindy 服务；浏览器、后端和界面都只使用回环地址。

当前可用的交互链路：

- 用一次性配对码登录本机界面；
- 查看/创建伙伴；
- 查看/创建群，发送文字消息并点名伙伴；
- 查看该群的真实任务队列，按伙伴身份领取和完成一次任务；
- 停止后重启，账号、群、消息和任务记录仍在。

最小界面复用现有 Web 群聊适配器 `apps/host/src/selfhost-web-groups.mjs`（群列表、时间线、发送），但它**不是**原版 v0.1.150 renderer。原版 renderer 的构建前置条件见文末。所有数据、日志和临时文件都放在 data3 的独立目录。

## 1. 准备环境

需要 Python 3.11 或更新版本。浏览器界面还需要 Node 18 或更新版本。以下命令在仓库根目录执行。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r selfhost/chat/requirements.txt
```

启动器本身只用 Python 标准库；后端需要 `aiohttp` 和 `PyJWT`。如果依赖装在别处，在 `init` 时用 `--python /path/to/python`，选择会记入配置；Node 用 `--node /path/to/node` 或 `CINDY_PREVIEW_NODE`。没有 Node 时仍可用 `--no-ui` 只跑后端。

## 2. 初始化自己的账号

```sh
export CINDY_PREVIEW_HOME=/media/data3/dengkw/projects/cindy-selfhost-work/preview/release
python selfhost/deploy/preview-release.py init --name "你的名字" --port 3018
```

`init` 会创建权限 `0700` 的独立目录，用现有 `init-user` 创建一个只属于输入名字的本地账号，把令牌写入 `0600` 的 `account.json`（不会打印），并准备一个相邻的回环界面端口。输出里的 `ui.enabled`、`ui.url` 和 `nodeFound` 说明界面是否可用。

如果需要指定界面端口：

```sh
python selfhost/deploy/preview-release.py init --name "你的名字" --port 3018 --ui-port 3019
```

只想跑后端：

```sh
python selfhost/deploy/preview-release.py init --name "你的名字" --no-ui
```

`init --email` 只登记邮箱身份，并会自动关闭最小界面：该账号没有本地 bootstrap 令牌，而且预览不读取 SMTP，验证码无法投递。预览登录请使用本地账号 + 配对码；正式邮件登录请走已有部署路径。

## 3. 启动并打开浏览器

```sh
python selfhost/deploy/preview-release.py start
```

成功时终端会打印：

- 后端地址，例如 `http://127.0.0.1:3018`；
- 最小浏览器界面地址，例如 `http://127.0.0.1:3019`；
- 一次性**配对码**。

用浏览器打开界面地址，输入配对码即可登录。配对码只用于这一次启动，保存在预览目录的 `ui-code`（`0600`）。重新 `start` 或 `restart` 会更换配对码；停止时删除。使用 `--json` 时配对码不会进入 JSON 输出；从 `ui.pairingCodeFile` 指向的文件读取。

界面上的操作：

1. **伙伴**：输入名称后点「添加」，创建归属于当前账号的伙伴。
2. **群**：输入群名、勾选伙伴后点「建群」。
3. **消息**：在群视图输入文字；勾选一个或多个伙伴会由后端排队任务。发送后右侧任务面板出现 `queued` 记录。
4. **任务**：点「领取」按伙伴身份领取，再点「完成」提交一段合成文本。完成后群时间线会出现伙伴回复。

任务操作调用的是后端真实的 execution 领取/租约/提交路径，但**不会调用真实模型**；完成文本由页面按伙伴身份提交。界面每约 1.8 秒轮询当前群的消息和任务，没有额外 WebSocket。

## 4. 后端健康、日志、停止

```sh
python selfhost/deploy/preview-release.py status     # 或 health
python selfhost/deploy/preview-release.py logs --lines 40
python selfhost/deploy/preview-release.py stop
```

`status` 同时检查后端进程、`/api/auth/providers`、需要令牌的 `/v1/me` 和界面 `/api/health`；返回 JSON 时包含 `ui.enabled`、`ui.healthy`、`ui.url` 和原始 renderer 的检测结果 `webUi.rendererPresent`。`stop` 先停界面再停后端，并确认端口关闭。

常用参数：

```sh
# 强制界面 / 只跑后端
python selfhost/deploy/preview-release.py start --ui
python selfhost/deploy/preview-release.py start --no-ui
python selfhost/deploy/preview-release.py restart --no-ui

# 机器可读
python selfhost/deploy/preview-release.py status --json
```

## 5. 后端协议级验收

保持服务运行，再执行：

```sh
python selfhost/deploy/preview-release.py smoke
```

`smoke` 不经过浏览器，直接用本地令牌通过真实 HTTP 完成：读 `/v1/me`、登记伙伴、建群、发点名消息、领取任务、提交完成、读回回复。结果写入 `smoke.json`，不含令牌。停止再启动后可复核：

```sh
python selfhost/deploy/preview-release.py restart
python selfhost/deploy/preview-release.py smoke --check
```

## 6. 隔离与安全边界

- 后端硬编码绑定 `127.0.0.1`；界面 Node 服务也只监听 `127.0.0.1`。测试读取 `/proc/<pid>/net/tcp` 核对监听地址，不开放公网端口。
- 浏览器只拿到 HttpOnly、SameSite=Strict 的配对会话 Cookie；bootstrap 令牌和配对码都不进入页面或日志。配对码文件、账号文件和日志权限均为 `0600`。
- **预览完全不继承 `OPEN_CINDY_SMTP_*`**：即使 `init --email` 登记了邮箱身份，后端启动时也不会拿到 SMTP 配置，不会发送真实邮件，`/api/auth/providers` 会显示 `email: false`。邮箱选项只登记身份；预览登录请使用本地账号 + 配对码。
- 启动器使用最小环境变量集合，不继承代理变量；界面进程只调用回环后端。
- 运行记录里的进程必须由 `/proc/<pid>/cmdline` 证明属于本预览；如果 `/proc` 不可访问或进程无法验证，`stop`/`start` 会拒绝发送信号或覆盖记录，绝不会“尽力停止”一个未验证的 PID。
- 预览目录独立于仓库和正式数据。不要把 `3018`/界面端口转发到公网；需要给只允许出站的客户端使用时，按[单 IP HTTPS 入口](README.zh-CN.md)另行部署。

目录结构：

```text
$CINDY_PREVIEW_HOME/
  account.json        账号与本地令牌（0600）
  config.json         端口、区域、能力、Node 与界面开关
  run.json            后端和界面进程信息
  ui-code             本次启动的浏览器配对码（0600，停止时删除）
  smoke.json          最近一次后端 smoke 结果
  data/preview.sqlite 账号、群、消息和任务
  logs/server.log     后端日志
  logs/ui.log         最小界面日志
```

## 7. 原版 renderer / Host Web 的状态与确切阻塞

本交付**没有**原版浏览器界面，也没有假装有。当前检出缺少以下前置条件：

1. `apps/desktop/.vite/renderer/main_window/index.html` 不存在。
2. 根 `node_modules` 不存在；data3 上也没有 Vite 6.4.3、`@vitejs/plugin-react`、React 等前端依赖，`pnpm` 也不在 PATH 中。
3. 原版 renderer 构建需要完整 monorepo 依赖：锁定 `pnpm@11.28.9`，安装 41 个 workspace 包和原生 `better-sqlite3`，然后运行 `pnpm --filter desktop exec vite build --config vite.renderer.config.ts`。
4. 原版 Host Web 还需要从源码启动 Host（依赖 `ws`、`better-sqlite3`、`tsx` 等），并满足 `CINDY_SELFHOST_WEB_ORIGIN` 必须是 HTTPS 的要求；本预览是有意的回环 HTTP，若接入 Host 需要额外的本机 TLS 入口和证书信任。
5. `apps/web/shim.js` 在仓库中，但它是注入原版 renderer 的 Host 桥，不是独立页面；没有 renderer 和 Host 依赖时不能单独形成界面。后备界面因此复用 `selfhost-web-groups.mjs` 的群聊投影/发送逻辑，而不是伪装成原版 Web 客户端。
6. 浏览器自动化也不可用：`/usr/bin/chromium-browser` 只是 snap 占位程序，系统没有可执行的 Chromium/Firefox。因此本轮验证了界面 HTML 和全部 HTTP 交互路由，但没有用真实浏览器点击。界面页面本身不依赖脚本构建，打开 `ui.url` 即可。

在补齐这些构建产物之前，请把本预览当作“真实后端 + 明确标注的最小后备界面”；不要声称原版 renderer 或原生客户端已经可用。`status` 的 `webUi.rendererPresent` 会持续如实报告。

## 8. 故障排查

| 现象 | 处理 |
| --- | --- |
| `端口 ... 已被占用` | 用 `--port`/`--ui-port` 换回环端口；不要停止不认识的进程 |
| `缺少 aiohttp 或 PyJWT` | 激活装有 `selfhost/chat/requirements.txt` 的虚拟环境，或用 `--python` 指定 |
| `浏览器界面未启动` / `nodeFound: false` | 安装 Node 18+，或只使用后端；`--no-ui` 可显式关闭 |
| 配对码无效 | 重新执行 `start` 取得新码；停止后旧会话失效 |
| `smoke` 提示没有本地令牌 | 该账号是 `--email` 账号；用本地账号另建预览目录 |
| `无法验证` | 运行记录里的 PID 不能被证明属于本预览；不要强行删除正在使用的数据库，先人工核对 |
| `status` 返回码 3 | 后端或界面未运行/不健康；运行 `start`，再查看 `logs` |
| 想重来 | 先 `stop`，再换一个 `CINDY_PREVIEW_HOME` |

验收命令（使用已有虚拟环境，临时目录放在 data3）：

```sh
TMPDIR=/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/tmp/preview-e2e \
CINDY_PREVIEW_PYTHON=/media/data3/dengkw/projects/cindy-selfhost-work/verify/venv/bin/python \
python selfhost/tests/preview_release_e2e.py -v
```

测试覆盖：后端健康、身份、回环监听、界面 HTML、错误/正确配对码登录、伙伴/群/消息/任务领取与完成、后端 smoke、干净停止、重启持久化、可选能力，以及两项安全回归——无法验证的 PID 不会被停止，邮箱预览不会继承或使用 SMTP。
