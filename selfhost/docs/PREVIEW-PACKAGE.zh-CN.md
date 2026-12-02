# 自托管预览离线包：安装、升级与回退

这份指南面向在自有机器上运行 Aindy 自托管预览的操作员。离线包只包含
`selfhost/` 运行时代码、后备网页（fallback UI）和原版 Web 适配器源码；
**不包含** profile、SQLite 数据库、账号令牌、模型网关、`node_modules`、
虚拟环境、预构建原版 renderer 或 Claude 闭源二进制。

包管理器 `selfhost/deploy/preview_package.py` 只使用 Python 标准库。预览本身
仍需要 Python 3.11+、`selfhost/chat/requirements.txt` 中的依赖，以及 Node 18+
（后备浏览器界面）。这些依赖由操作员在离线机器上预先准备。

## 1. 构建可核对的小包

在 data3 的临时输出目录构建，源树保持只读：

```sh
cd /path/to/cindy-selfhost-work
python selfhost/deploy/preview_package.py build \
  --version 0.1.0-preview.1 \
  --output /path/on/data3/aindy-browser-preview-0.1.0-preview.1.tar.gz \
  --json
```

同一源树重复构建应得到相同的归档 SHA-256。构建结果包含：

- `manifest.json`：版本、源仓库 commit/tree、release base、文件大小/SHA-256/
  权限、组件与许可证、运行时要求、排除项；
- `SHA256SUMS`：包内每个文件及 manifest 的校验和；
- `LICENSE`、`NOTICE`、`selfhost/UPSTREAM.json` 和
  `selfhost/upstream/cindy-protocol` 的许可证/告知文件；
- 运行预览所需的 Python 源码、后备 UI 和 `apps/host/src/selfhost-web-groups.mjs`。

构建命令不联网、不执行包内脚本、不读取 profile。

核对：

```sh
python selfhost/deploy/preview_package.py verify \
  --archive /path/on/data3/aindy-browser-preview-0.1.0-preview.1.tar.gz --json
sha256sum -c /path/on/data3/aindy-browser-preview-0.1.0-preview.1.tar.gz.sha256
```

## 2. 安装并启动隔离的后备浏览器

代码目录（`--root`）与用户数据目录（`--data-dir`）必须分开。以下示例只使用
合成账号和空闲回环端口：

```sh
python selfhost/deploy/preview_package.py install \
  --archive /path/on/data3/aindy-browser-preview-0.1.0-preview.1.tar.gz \
  --root /path/on/data3/preview-pkg --json

python /path/on/data3/preview-pkg/current/selfhost/deploy/preview-release.py init \
  --data-dir /path/on/data3/preview-profile \
  --name "Preview owner" --port 43181 --ui-port 43182 --json

python /path/on/data3/preview-pkg/current/selfhost/deploy/preview-release.py start \
  --data-dir /path/on/data3/preview-profile --json
```

启动后访问 `http://127.0.0.1:43182/`，用 `ui-code` 配对；随后可创建合成群、
发消息并运行 `smoke`。停止：

```sh
python /path/on/data3/preview-pkg/current/selfhost/deploy/preview-release.py stop \
  --data-dir /path/on/data3/preview-profile --json
```

`status` 显示 current、previous 和已安装版本：

```sh
python selfhost/deploy/preview_package.py status \
  --root /path/on/data3/preview-pkg --profile /path/on/data3/preview-profile --json
```

## 3. 原地升级

升级只替换 `preview-pkg/releases/` 下的代码，profile 不变。必须先停止预览；
`upgrade` 会检查 profile 未运行、数据格式可兼容，并在默认情况下用现有
`preview-release.py backup` 生成一份停止状态的可恢复归档。

```sh
# 先用 v2 包构建/核对，然后：
python selfhost/deploy/preview_package.py upgrade \
  --root /path/on/data3/preview-pkg \
  --archive /path/on/data3/aindy-browser-preview-0.1.0-preview.2.tar.gz \
  --profile /path/on/data3/preview-profile --json

python /path/on/data3/preview-pkg/current/selfhost/deploy/preview-release.py start \
  --data-dir /path/on/data3/preview-profile --json
```

升级后账号 actor ID、群、消息、已完成任务和项目数据保留；本地账号令牌和
profile 会话文件不被复制或替换。重新启动会产生新的后备 UI 配对码，浏览器需
重新配对；已经登录的原版 Web 会话若仍有效可继续使用，否则重新登录。

同一版本重复执行 `upgrade` 是幂等的：只校验归档与已安装内容一致，不改变
current/previous。

### 在途任务与失败重试

如果 profile 里仍有 `queued/running/stopping/needs_input` 任务，`upgrade` 会
拒绝切换版本，并先生成可恢复备份，在错误中返回备份绝对路径。确认这些任务
可取消/完成后重试；若操作员明确接受取消在途任务，可加 `--allow-active`
让现有备份路径继续（备份会按既有清理规则取消活动租约）。

归档损坏、manifest/哈希不符、目标版本目录冲突或权限失败会在切换 current
之前停止；旧版本和 profile 原数据保持不变。修复原因后重试同一命令即可。

## 4. 回退

```sh
python selfhost/deploy/preview_package.py rollback \
  --root /path/on/data3/preview-pkg \
  --profile /path/on/data3/preview-profile --json

python /path/on/data3/preview-pkg/current/selfhost/deploy/preview-release.py start \
  --data-dir /path/on/data3/preview-profile --json
```

回退只是切回上一版代码，profile 数据保持原样；随后从恢复后的后备页面读回
原有群、消息和已完成任务。若 profile 的 `config.schemaVersion` 高于目标版本
支持的格式，命令会拒绝强制降级并提示先做备份/迁移；不会在正在运行的实例上
操作，也不会清空当前版本。需要从备份恢复时，使用已有的
`preview-release.py restore --archive ... --data-dir <新目录>` 路径，再启动
新目录验证；不要覆盖正在使用的 profile。

### 旧 preview.1 / 只有 profile 的部署

官方 `releases/selfhost-v0.1.0-preview.1` 归档的 SHA-256 是
`16a75684bd2d87c1bae74c19b77d827a90111ce6f12523c42ae208a09dd424d6`。旧包没有
`preview_package.py`，也没有 `preview-release.py backup` 子命令。迁移时先只读
解包到 data3 临时目录，再从该源码构建带 `+legacy` 标记的过渡版本，最后升级到
当前包：

```sh
mkdir -p /path/on/data3/preview-legacy
tar -xzf /path/to/selfhost-v0.1.0-preview.1/aindy-browser-preview-0.1.0-preview.1.tar.gz   -C /path/on/data3/preview-legacy
python selfhost/deploy/preview_package.py build   --source /path/on/data3/preview-legacy/aindy-browser-preview-0.1.0-preview.1   --version 0.1.0-preview.1+legacy   --output /path/on/data3/aindy-browser-preview-0.1.0-preview.1+legacy.tar.gz
```

升级前 `upgrade` 会尝试旧版 `preview-release.py backup`；旧版没有该命令时，
自动改用私有 profile 原样快照，保证仍有可恢复边界，不会无备份切换代码。

如果只有 profile 目录，先用普通命令把它复制到新的私有目录并重定向绝对路径：

```sh
python selfhost/deploy/preview_package.py adopt-profile   --source-profile /path/to/old/profile   --data-dir /path/on/data3/new-profile --json
```

源 profile 必须已停止；命令只读源目录，保留账号令牌、项目、群、消息和历史，
只改写副本的 `config.json`/`runner/ui-real.json` 绝对路径。之后用当前包的
`preview-release.py start --data-dir /path/on/data3/new-profile` 启动。

### 落盘字节校验与修复

`install`/`upgrade`/`rollback` 不只比较 manifest：会逐个核对已安装版本的
文件大小和 SHA-256，并检查 `preview-ui.html`、后备 UI 服务、后端入口和
Host 适配器等必要文件。缺失文件可用同版本可信归档修复；已被本地修改的文件
不会被静默覆盖，命令会拒绝并保留原文件。`status` 的
`installedFilesValid`/`error` 显示当前版本是否完整。版本指针和 state 更新
在同一个安装锁内；若进程在指针切换后被终止，下一次 `status`/安装/回退会
根据实际 `current` 符号链接修复 state，保留原 current 可用版本。

## 5. 许可证与来源

包内 `manifest.json` 的 `components` 记录实际复用组件：

| 组件 | 来源/版本 | 许可证 | 是否随包 |
| --- | --- | --- | --- |
| Cindy 自托管代码 | v0.1.150，commit `49da5e4`（`selfhost/UPSTREAM.json`） | Apache-2.0 | 是（`LICENSE`、`NOTICE` 和源码） |
| cindy-protocol | commit `aa1d60b`（`selfhost/upstream/cindy-protocol`） | Apache-2.0 | 是（含自身 LICENSE/NOTICE） |
| aiohttp | `selfhost/chat/requirements.txt` 锁定 3.14.5 | Apache-2.0 | 否，操作员环境 |
| PyJWT | 锁定 2.15.1 | MIT | 否，操作员环境 |
| Node.js | 18+ | MIT | 否，操作员环境 |
| Claude Code | 操作员自行安装 | 专有 | **否，绝不分发** |

原版 Web UI 的预构建 renderer（`apps/desktop/.vite/renderer/main_window/index.html`）
不随离线包提供；若要启动原版入口，需要操作员准备完整 monorepo 的 renderer、
`node_modules/tsx`、Node 18+ 和 openssl。离线包只保证后备界面可独立启动。
`selfhost/UPSTREAM.json` 和 `selfhost/RELEASE-BASE.txt` 固定了上游来源。

## 6. 必须新增的差异

本模块只新增离线包管理和验收，不重写现有预览、备份或原版 Web 服务：

- `selfhost/deploy/preview_package.py`：确定性打包、校验、安装、升级、回退和状态；
  通过子进程复用已安装的 `preview-release.py` 的 stop/start/backup/restore；
- `selfhost/docs/PREVIEW-PACKAGE.zh-CN.md`：本操作员指南；
- `selfhost/tests/preview_package_e2e.py`：合成 profile 的可重复构建、安装、
  升级、回退、在途任务/不兼容格式拒绝、备份恢复和后备网页验收；
- `selfhost/README.md`：快速启动页面的入口链接。

现有 `preview-release.py`、`preview_backup.py`、`original-web.py`、原版
Host/Web 适配器和 SQLite 数据格式保持不变。包内只增加版本/哈希清单和来源
元数据，不改变服务 API 或登录协议。

## 7. 安全边界

- 只操作 data3 上的合成 profile 和回环端口；不触碰真实用户数据、3018/3019、
  稳定预览、其他席位工作树或外部主机。
- 不使用真实模型/云推理；测试只启动空闲 runner 或用测试模式。
- 包和 profile 权限为 `0600/0700`；归档不包含账号令牌、SMTP/模型网关凭据。
- 不推送远端、不发布 tag/二进制、不修改总矩阵或台账。

## 8. 本次合成验收结果

本次交付在 data3 临时目录生成并安装离线包，未使用 Docker、真实用户数据、
3018/3019、外部主机或云推理。规范化产物：

- 版本：`0.1.0-preview.2`（基线 `2dddbd58`）；
- 归档：`/media/data3/dengkw/projects/cindy-selfhost-work/releases/selfhost-v0.1.0-preview.2/aindy-browser-preview-0.1.0-preview.2.tar.gz`；
- 源码 commit、归档 SHA-256、字节数和包内文件数以同一目录的
  `verification.json` 和 `build.json` 为准（本文件随包发布，不能在自身中
  固化包含自身的归档哈希）。

验收命令（合成 profile 位于 data3 临时目录）：

```sh
TMPDIR=/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/tmp/preview-package-e2e \
CINDY_PREVIEW_BACKUP_TMP=$TMPDIR \
CINDY_PREVIEW_PYTHON=/media/data3/dengkw/projects/cindy-selfhost-work/verify/venv/bin/python \
python selfhost/tests/preview_package_e2e.py -v
```

结果：`Ran 2 tests ... OK`。合成数据为 1 个项目、1 个群、2 条消息、1 个已完成
任务；升级、重复升级、回退、在途任务拒绝、不兼容格式拒绝、损坏归档拒绝、
中途失败重试、缺失 UI 修复、本地编辑拒绝、回退目标校验和备份恢复/启动全部
通过；同时用只读官方 preview.1 归档完成 legacy 构建、升级、回退和 profile
adopt 迁移。证据：

- `/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/jobs/release/preview-package-e2e-20261202.log`
- `/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/jobs/release/evidence-preview-package.json`
- `/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/jobs/release/preview-package-artifact-verify.log`

后备 UI 由 Node 进程提供并实际访问页面与群 API；原版 renderer 未随包提供，
按第 5 节准备。归档只包含开源源码/许可证/清单，不含账号、数据库、令牌、
模型环境或 Claude 二进制。
