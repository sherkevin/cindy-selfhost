# 原版 Web 界面入口（操作员预览）

`selfhost/deploy/original-web.py` 把**原版 v0.1.150 Web 渲染器**接到一个已经由预览 CLI
建立的自托管项目上：原版 Host 提供页面，原版登录页用自建邮箱验证码登录，群/项目、伙伴和
任务界面读取自建 Chat Server；已有的预览 Claude Code runner 继续用同一队列、租约和
`model_env` 继承契约执行。它不新建后端、不启动备用 HTML 界面，也不提供公网入口。

所有进程只监听 `127.0.0.1`，网页端口首次启动时自动选择并保存；以后同一 profile 沿用该端口。状态记录在
`<profile>/original-web/state.json`（0600），只包含 PID、启动时间、端口、URL、日志目录和
非密钥的模型名，不含访问令牌、模型令牌或 SMTP 密码。

## 前提

| 项 | 要求 |
| --- | --- |
| 仓库 | 集成后的完整检出，含 `selfhost/deploy/preview-release.py`、`selfhost/chat/server.py`、`selfhost/runner/preview_agent.py`、`apps/host` 与 **已构建** 的 `apps/desktop/.vite/renderer/main_window` |
| Node | Node 22.13+（Host 用），`node_modules/tsx` 已按锁文件安装 |
| 原生 Claude Code | `preview-release.py init --real --claude <绝对路径>` 指向的实际可执行文件；入口只链接、不复制或重打包 |
| 模型 | runner 子进程继承 `ANTHROPIC_BASE_URL` 与 `ANTHROPIC_AUTH_TOKEN`（或 `ANTHROPIC_API_KEY`）。入口不写凭证文件，不打印值，也不传进 Chat Server/Host/TLS 代理 |
| 邮箱投递 | **真实 SMTP**：前台设置 `OPEN_CINDY_SMTP_HOST`、`OPEN_CINDY_SMTP_PORT`、`OPEN_CINDY_SMTP_FROM`，按服务补 `OPEN_CINDY_SMTP_MODE`（`starttls`/`tls`/`loopback`）、`OPEN_CINDY_SMTP_USER`、`OPEN_CINDY_SMTP_PASSWORD`。入口不创建测试邮件服务 |
| 系统钥匙串 | Host 自有账号运行时要解锁 Secret Service（GNOME Keyring）。原版 Web 的登录与群/伙伴界面走自建 `/selfhost-web` 通道，钥匙串未解锁时通常仍可使用，但会出现“正在连接 Cindy 后台服务”的提示；入口不安装钥匙串替身。若页面被该提示挡住，请先解锁登录钥匙串再重启 |

## 一次性准备（操作员）

```sh
# 1) 新隔离 profile：项目、命名伙伴、项目级 runner 授权。--ui-port 是兼容预览 CLI 的
#    必填参数，本入口不使用它（不会启动备用 HTML 界面）。
python selfhost/deploy/preview-release.py init \
  --data-dir /data3/.../profile --name "项目负责人" \
  --port 35120 --ui-port 35121 \
  --real --claude /opt/claude/bin/claude \
  --partner "预览伙伴" --project-name "示例项目"

# 2) 把登录邮箱绑定到同一 owner（actor 见 profile/account.json）。
python selfhost/chat/server.py --db /data3/.../profile/data/preview.sqlite \
  bind-email <owner-actor-id> operator@example.com
```

## 启动

```sh
# 真实 SMTP（按自己的邮件服务填写；不要使用生产凭据）
export OPEN_CINDY_SMTP_HOST=smtp.example.com
export OPEN_CINDY_SMTP_PORT=587
export OPEN_CINDY_SMTP_MODE=starttls
export OPEN_CINDY_SMTP_FROM=cindy-preview@example.com
export OPEN_CINDY_SMTP_USER=cindy-preview@example.com
export OPEN_CINDY_SMTP_PASSWORD='...'

# 已批准的模型入口只供 runner 子进程继承
export ANTHROPIC_BASE_URL='https://...'
export ANTHROPIC_AUTH_TOKEN='...'

python selfhost/deploy/original-web.py start --profile /data3/.../profile
```

首次启动会打印：

- **常用地址**：`http://127.0.0.1:<host-port>/#/bots/groups/<room-id>`，配对后可直接收藏；
- **一次性配对链接**（60 秒）：`http://127.0.0.1:<host-port>/#pair=<code>`；
- **登录邮箱**：第 2 步绑定的地址；
- 项目房间名、PID、日志目录和运行时诊断。

打开配对链接 → 原版连接页完成配对 → 原版登录页输入邮箱 → 收到验证码后登录 → 侧栏中的
项目房间即可收发消息。项目房间不存在时，入口会用已有的 supervisor 接口读取/创建
`--room-name`（默认 `Project room`），不会绕开项目管理权限。

`start` 把子进程置于独立会话后返回；再次运行会拒绝已运行的 profile。若 Host 需要
启动检查所需的引擎二进制，首次加 `--link-harness`（把 profile 的原生 Claude 链接到
`apps/claude-code-bin/<platform>/claude`，该目录已被 Git 忽略）。

拆分检出时（本分支的 Host/渲染器与集成后端不在同一目录）可用
`--repo <Host/渲染器检出> --backend-repo <集成后端检出>`。

## 日常操作

```sh
python selfhost/deploy/original-web.py status --profile <profile> [--json]
python selfhost/deploy/original-web.py pair --profile <profile>     # 重新生成一次性配对链接
python selfhost/deploy/original-web.py stop  --profile <profile> [--json]
python selfhost/deploy/original-web.py logs  --profile <profile>
```

- `status` 校验记录中的 PID 和 Linux `/proc` 启动时间，报告后端/Host 健康、URL、邮箱、端口和
  诊断；不会触碰不属于该 profile 的进程。
- `stop` 只停止 state 中 PID 与启动时间仍匹配的进程；无法匹配的进程不会被误杀。
- 浏览器配对 Cookie 最长 12 小时；过期后用 `pair` 重新生成链接。回环证书有效期为一年。在到期前一周内执行一次 `stop` 和 `start` 会自动续签；以前的两天证书也会在下次启动时更新。服务停止期间房间书签暂时无法访问。再次运行 `start` 并重新配对后，原书签会打开同一房间。

## 失败时的精确诊断

| 现象 | 处理 |
| --- | --- |
| `自建邮箱验证码登录需要真实的 SMTP 投递配置` | 设置上表的 `OPEN_CINDY_SMTP_*`；本入口不提供测试收信服务 |
| `owner 账号还没有绑定邮箱` | 运行入口给出的 `server.py ... bind-email <actor> <email>`；邮箱只用于正常验证码 |
| `原版渲染器未构建` | `pnpm --filter desktop exec vite build --config vite.renderer.config.ts` |
| `Host 源码或 node_modules/tsx 缺失` | 按锁文件安装固定工作区依赖 |
| `原版渲染器启动检查需要一个本机引擎二进制` | 加 `--link-harness`，或按提示手动建立同一链接 |
| `真实 runner 的模型环境缺失` | 前台导出 `ANTHROPIC_BASE_URL` 与令牌变量；只进入 runner 子进程 |
| `Host 自有账号运行时：Unlock the system keyring` | 解锁 GNOME Keyring/Secret Service；自建 Web 群聊通道不依赖它，但会有连接提示 |
| `后端端口 ... 已被占用` | 用空闲端口重新 `preview-release.py init`；不要与旧 profile/演示服务共用端口 |
| Host 退出 | `original-web.py logs` 查看 `host.log`；入口会输出最后日志 |

## 验证

```sh
CINDY_PREVIEW_LAUNCHER=<integrated>/selfhost/deploy/preview-release.py \
CINDY_PREVIEW_BACKEND=<integrated> \
CINDY_PREVIEW_PYTHON=<venv>/bin/python \
CINDY_PREVIEW_CLAUDE=<native claude> \
CINDY_TEST_TMP=/media/data3/.../tmp \
python selfhost/tests/task_preview_launcher.py -v
```

本机实测（2026-12-02）：**1 test OK，46.2 秒**。测试新建隔离 profile、绑定合成邮箱、启动入口，
经正常自建邮箱接口请求验证码并从测试用的回环 SMTP 夹具收到 6 位码，然后核对
`status`/`pair`/根 URL，最后 `stop` 并确认 PID 与状态清除。回环 SMTP 夹具只在测试进程内，
入口本身仍要求操作员提供真实 SMTP 设置，不发布任何收信服务。

另做了一次原版浏览器手工 smoke：用入口打印的一次性配对链接完成配对，在原版登录页用上面绑定的
邮箱验证码登录，打开常用房间地址；原版时间线中已有伙伴的真实 runner 回复
（`TURN5-MX5RNRDK — confirmed, I received this task.`）。Host 自有账号运行时报告
“Unlock the system keyring”，入口把它作为诊断打印，`/selfhost-web` 房间界面仍可用。
证据：`task-ui-build/real-e2e/launcher-evidence/launcher-browser.json` 与
`launcher-room.png`。入口没有安装钥匙串替身，也没有启动测试邮件服务。

## 边界

- 项目、房间、伙伴和 runner 令牌由操作员 CLI 准备；本入口负责启动、配对、状态和停止，不在
  界面里创建项目和伙伴。
- 只验证原版 Web 界面在回环地址上的自托管使用；不是公网部署，不配置反向代理、TLS 公网证书或
  组织 SSO。
- Host 自有账号运行时的钥匙串提示保留；本入口不伪造钥匙串，也不把钥匙串缺失当作自建群聊
  失败的替代。
- 真实模型执行仍由已有的预览 runner 完成；本入口不改变队列、租约、授权或模型契约。
- Windows 的原生入口、完整安装包和跨机 runner 不在本次范围。
