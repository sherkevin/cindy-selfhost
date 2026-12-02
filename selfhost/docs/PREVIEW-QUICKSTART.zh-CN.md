# 本机可体验预览（中文快速启动）

这个预览启动仓库里已有的自建登录与群聊后端 `selfhost/chat/server.py`，并默认在同一台机器上再启动一个**明确标注为后备的最小浏览器界面**。它不另建聊天后端，也不连接任何上游 Cindy 服务；浏览器、后端和界面都只使用回环地址。

预览有两种模式，页头会明确标注：

- **测试模式**（默认）：手动合成的领取/完成，只验证 UI、消息和任务队列，不调用模型。
- **真实模式**（`init --real` 显式打开）：启动器预配置项目、真实伙伴和项目级 runner 授权，并运行已合并的 `selfhost/runner/preview_agent.py`。任务由原生 Claude Code 使用已授权的本地 DeepSeek 网关和固定模型执行，真实回复进入群时间线。没有手动领取/完成按钮。

真实模式当前可用链路：

- 用一次性配对码登录本机界面；
- 选择启动器预配置的真实伙伴，创建/选择项目群；
- 发送任意安全文字任务；
- 本地 `preview_agent` 通过现有项目 runner 授权领取任务，调用原生 Claude Code / DeepSeek，写入真实回复；
- 同一群继续发送第二条任务，使用同一原生会话；
- 停止并重启后继续在同一条会话中工作；只要仍在同一群、同一话题。
- 所有数据、日志、令牌和模型设置都在 data3 的独立预览目录；浏览器看不到 runner/manager 凭据。

最小界面复用现有 Web 群聊适配器 `apps/host/src/selfhost-web-groups.mjs`（群列表、时间线、发送的测试模式投影），真实模式则使用现有 supervisor 项目 API 与 `preview_agent.py`。它**不是**原版 v0.1.150 renderer。原版 renderer 的构建前置条件见文末。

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

### 真实模型模式（显式 opt-in）

真实模式只使用操作员已经配置好的本地 DeepSeek 网关和固定模型 `tencent-cloud/deepseek-v4.1-flash-1017[1m]`。先在当前 shell 设置模型环境（不要把值写进仓库或命令参数）：

```sh
export ANTHROPIC_BASE_URL='https://<已授权本地网关>/...'
export ANTHROPIC_AUTH_TOKEN='...'          # 或 ANTHROPIC_API_KEY
```

然后使用本地账号初始化，并指定原生 Claude Code 路径：

```sh
python selfhost/deploy/preview-release.py init --name "你的名字" \
  --real --claude /media/data3/dengkw/ai-stack/bin/claude
```

`init --real` 会：

- 用现有 supervisor/runner CLI 创建真实项目、一个项目伙伴，并签发一个 manager 和一个 runner 项目凭据；
- 把两个凭据写入预览目录内各自的 `0600` 文件；
- 把当前 `ANTHROPIC_BASE_URL` 和令牌写入 `0600` 的 `runner/model-settings.json`，值不进入输出、浏览器、runner 配置、命令行或日志；
- 用 `preview_agent.py --check` 验证配置、原生 Claude Code 路径和模型名后才写 `config.json`。

真实模式不允许 `--email` 或 `--no-ui`；它需要本地 bootstrap 账号和浏览器界面。模型名固定，不接受其他模型。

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

1. **伙伴**：测试模式可输入名称后点「添加」；真实模式显示启动器预配置的「真实 runner」伙伴，不能新建。
2. **群**：输入群名、勾选伙伴后点「建群」。真实模式默认勾选真实伙伴，并只允许该伙伴。
3. **消息**：在群视图输入文字并发送。
4. **任务**：
   - 测试模式：右侧任务面板可点「领取」/「完成」提交合成文本，用于验证任务链路；**不调用模型**。
   - 真实模式：面板只显示真实任务状态，没有领取/完成按钮。本地 `preview_agent` 会自动领取，调用原生 Claude Code / DeepSeek，回复自动出现在时间线。任务可能需要几秒到几十秒。

界面每约 1.2 秒（真实模式）或 1.8 秒（测试模式）轮询当前群的消息和任务，没有额外 WebSocket。

## 4. 后端健康、日志、停止

```sh
python selfhost/deploy/preview-release.py status     # 或 health
python selfhost/deploy/preview-release.py logs --lines 40
python selfhost/deploy/preview-release.py stop
```

`status` 同时检查后端进程、`/api/auth/providers`、需要令牌的 `/v1/me`、界面 `/api/health`，以及真实模式下的 `preview_agent` 进程；返回 JSON 时包含 `ui.*`、`real.runner.*` 和原始 renderer 的检测结果 `webUi.rendererPresent`。`stop` 依次停真实 runner、界面、后端，并确认端口关闭。

常用参数：

```sh
# 强制界面 / 只跑后端（测试模式）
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

真实模式的完整验收（需要已设置 `ANTHROPIC_*` 和原生 Claude Code；会进行 3 次真实模型调用）：

```sh
TMPDIR=/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/tmp/preview-real-e2e \
CINDY_PREVIEW_PYTHON=/media/data3/dengkw/projects/cindy-selfhost-work/verify/venv/bin/python \
CINDY_PREVIEW_REAL_EVIDENCE=/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/tmp/preview-release-real-evidence.json \
python selfhost/tests/preview_release_real_e2e.py -v
```

测试通过浏览器 HTTP 路由登录、建群、发送两条真实任务、重启后发送第三条，校验三次都由同一原生会话和同一模型完成，并确认真实模式拒绝手动 claim/complete。回执只包含 marker、模型名和哈希，不含令牌或原始会话/房间 ID。

## 6. 隔离与安全边界

- 后端硬编码绑定 `127.0.0.1`；界面 Node 服务也只监听 `127.0.0.1`。测试读取 `/proc/<pid>/net/tcp` 核对监听地址，不开放公网端口。
- 浏览器只拿到 HttpOnly、SameSite=Strict 的配对会话 Cookie；bootstrap 令牌和配对码都不进入页面或日志。配对码文件、账号文件和日志权限均为 `0600`。
- **预览完全不继承 `OPEN_CINDY_SMTP_*`**：即使 `init --email` 登记了邮箱身份，后端启动时也不会拿到 SMTP 配置，不会发送真实邮件，`/api/auth/providers` 会显示 `email: false`。邮箱选项只登记身份；预览登录请使用本地账号 + 配对码。
- 启动器使用最小环境变量集合，不继承代理变量；界面进程只调用回环后端。
- 真实模式的模型网关和令牌只写入 `runner/model-settings.json`（`0600`）；manager/runner 项目凭据分别写入 `runner/manager.token` 和 `runner/runner.token`（`0600`）。浏览器只持有配对 Cookie，永远看不到这些凭据；界面 Node 进程只在内存中使用 manager 凭据。
- 真实模式没有手动 claim/complete 路由；界面 API 会返回 `REAL_MODE_MANUAL_EXECUTION_DISABLED`。只有现有 `preview_agent.py` 能通过项目 runner 授权领取并提交。
- 运行记录里的进程（后端、界面、真实 runner）必须由 `/proc/<pid>/cmdline`（或 `ps`）证明属于本预览；如果进程无法验证，`stop`/`start`/`restart` 会拒绝发送信号或覆盖记录，绝不会“尽力停止”一个未验证的 PID。
- 预览目录独立于仓库和正式数据。不要把 `3018`/界面端口转发到公网；需要给只允许出站的客户端使用时，按[单 IP HTTPS 入口](README.zh-CN.md)另行部署。

目录结构：

```text
$CINDY_PREVIEW_HOME/
  account.json        账号与本地令牌（0600）
  config.json         端口、区域、能力、Node、界面开关和真实模式引用
  run.json            后端、界面和真实 runner 进程信息
  ui-code             本次启动的浏览器配对码（0600，停止时删除）
  smoke.json          最近一次后端 smoke 结果
  data/preview.sqlite 账号、群、消息和任务
  logs/server.log     后端日志
  logs/ui.log         最小界面日志
  logs/runner.log     真实 runner 日志（脱敏事件）
  logs/runner-receipt.jsonl  真实 runner 脱敏回执
  runner/runner.json          真实 runner 操作员配置（无令牌）
  runner/model-settings.json  模型网关/令牌（0600）
  runner/manager.token        项目 manager 凭据（0600，仅界面服务读取）
  runner/runner.token         项目 runner 凭据（0600，仅 preview_agent 读取）
  runner/state/               原生会话持续状态（0700）
```

## 7. 原版 renderer / Host Web 的状态与确切阻塞

本交付**没有**原版浏览器界面，也没有假装有。当前检出缺少以下前置条件：

1. `apps/desktop/.vite/renderer/main_window/index.html` 不存在。
2. 根 `node_modules` 不存在；data3 上也没有 Vite 6.4.3、`@vitejs/plugin-react`、React 等前端依赖，`pnpm` 也不在 PATH 中。
3. 原版 renderer 构建需要完整 monorepo 依赖：锁定 `pnpm@11.28.9`，安装 41 个 workspace 包和原生 `better-sqlite3`，然后运行 `pnpm --filter desktop exec vite build --config vite.renderer.config.ts`。
4. 原版 Host Web 还需要从源码启动 Host（依赖 `ws`、`better-sqlite3`、`tsx` 等），并满足 `CINDY_SELFHOST_WEB_ORIGIN` 必须是 HTTPS 的要求；本预览是有意的回环 HTTP，若接入 Host 需要额外的本机 TLS 入口和证书信任。
5. `apps/web/shim.js` 在仓库中，但它是注入原版 renderer 的 Host 桥，不是独立页面；没有 renderer 和 Host 依赖时不能单独形成界面。后备界面的测试模式复用 `selfhost-web-groups.mjs` 的群聊投影/发送逻辑，真实模式复用现有 supervisor 项目 API 和 `preview_agent.py`，而不是伪装成原版 Web 客户端。
6. 浏览器自动化也不可用：`/usr/bin/chromium-browser` 只是 snap 占位程序，系统没有可执行的 Chromium/Firefox。因此本轮验证了界面 HTML 和全部 HTTP 交互路由，但没有用真实浏览器点击。界面页面本身不依赖脚本构建，打开 `ui.url` 即可。

在补齐这些构建产物之前，请把本预览当作“真实后端 + 明确标注的最小后备界面”；不要声称原版 renderer 或原生客户端已经可用。`status` 的 `webUi.rendererPresent` 会持续如实报告。

## 8. 故障排查

| 现象 | 处理 |
| --- | --- |
| `端口 ... 已被占用` | 用 `--port`/`--ui-port` 换回环端口；不要停止不认识的进程 |
| `缺少 aiohttp 或 PyJWT` | 激活装有 `selfhost/chat/requirements.txt` 的虚拟环境，或用 `--python` 指定 |
| `浏览器界面未启动` / `nodeFound: false` | 安装 Node 18+，或只使用后端；`--no-ui` 可显式关闭 |
| `真实模式需要预配置的 ANTHROPIC_BASE_URL...` | 在启动 shell 中设置已授权的 `ANTHROPIC_*`；工具不会打印这些值 |
| `真实 runner 配置检查失败` | 检查 `--claude` 是否为原生 ELF、模型设置文件是否为 `0600`、模型名是否精确 |
| 真实任务一直 `queued` | 查 `logs` 的 runner 段；确认 runner 进程仍在、后端健康、项目授权未过期（30 天） |
| 真实任务 `failed` | 模型/网关/原生 CLI 错误会结束该任务，不会伪造回复；重新发一条任务即可，不会自动重试已可能计费的调用 |
| 真实模式停止时正在执行任务 | 先等回复完成再 `stop`；停止会终止 runner，未写回的结果不会进入群，原生子进程可能自行结束 |
| `--real` 与 `--email`/`--no-ui` 同时使用 | 真实模式需要本地 bootstrap 账号和浏览器界面；二者不能组合 |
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
