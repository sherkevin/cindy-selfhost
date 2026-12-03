# 原版 Web renderer 装配与独立启动

本指南针对已正式发布的 `selfhost-v0.1.0-preview.3` 包。它复用现成的 v0.1.150
renderer、Host 源码和 `node_modules`，不重新构建 renderer、不下载依赖、不复制
`node_modules`。装配目录只包含指向这些既有资产的符号链接和一份可核对 manifest。

## 1. 安装 preview.3

使用现有的 `preview_package.py`，把冻结归档安装到 data3 私有目录：

```sh
python selfhost/deploy/preview_package.py install \
  --archive /path/to/aindy-browser-preview-0.1.0-preview.3.tar.gz \
  --root /path/on/data3/preview3
```

不要覆盖该冻结归档，也不要在其中写入候选包。

## 2. 检查并装配 renderer/Host

```sh
python selfhost/deploy/preview_original_web.py check \
  --assets /path/to/original-web-checkout --json

python selfhost/deploy/preview_original_web.py assemble \
  --root /path/on/data3/preview3 \
  --assets /path/to/original-web-checkout --json

python selfhost/deploy/preview_original_web.py verify \
  --root /path/on/data3/preview3 --json
```

`check`/`assemble` 会核对：

- `apps/desktop/.vite/renderer/main_window/index.html` 和 `assets/`；
- `apps/host/src/main.ts`、`loaders/register-raw.mjs`、Host/desktop `package.json`；
- `node_modules/tsx`、根 `package.json`、`LICENSE`、`NOTICE`；
- 每个文件的 SHA-256、renderer assets 的目录摘要和 Host/desktop 的来源 commit。

缺件会返回退出码 2 并列出准确路径，不会创建半装配。`verify` 在文件或摘要变化
时拒绝，已安装的旧版本和 profile 数据不变。

## 3. 独立启动原版入口

需要真实模式 profile、已授权模型环境和回环 SMTP 配置。启动：

```sh
OPEN_CINDY_SMTP_HOST=127.0.0.1 OPEN_CINDY_SMTP_MODE=loopback \
OPEN_CINDY_SMTP_PORT=<smtp-port> OPEN_CINDY_SMTP_FROM=<sender> \
python selfhost/deploy/preview_original_web.py start \
  --root /path/on/data3/preview3 \
  --profile /path/to/real-profile --link-harness --json
```

`start` 调用安装包内的 `original-web.py`，使用装配目录作为 `--repo`、安装包
`current` 作为 `--backend-repo`。状态和停止：

```sh
python selfhost/deploy/preview_original_web.py status --root ... --profile ... --json
python selfhost/deploy/preview_original_web.py stop --root ... --profile ... --json
```

原版 Host 的内部账号运行时需要解锁系统 Secret Service；这属于 Host 自有的
运行前提。页面群聊与自建 `/selfhost-web` 通道仍走回环。启动日志中的配对码
只在终端显示，文档、回执和截图不复制配对码或邮件验证码。

## 4. 真实模式边界

原版 renderer 的完整真实任务旅程需要：

- 现成的 v0.1.150 renderer 构建产物和 Host 源码（本工具不重建）；
- Node 24+（任务导入依赖 `node:sqlite`）、`node_modules/tsx`、`node_modules/playwright-core`（测试）；
- 已授权 `tencent-cloud/deepseek-v4.1-flash-1017[1m]` 网关环境；
- 原生 Claude Code 和回环 SMTP（邮箱验证码登录）。

装配 symlink 依赖本机已有的 checkout，不是可移植完整二进制包。只验证
loopback 回环和合成账号；不做物理双机或生产发布。真实/合成模式都不得把
后台系统消息、普通聊天或自动派生消息当作显式派工。

## 5. 验收与限制

本模块的 Chromium 验收覆盖：装配、登录、打开含真实伙伴的房间、显式点名、
真实 DeepSeek 回复、刷新读取；另用 preview.3 的升级/回退以及缺件/坏摘要
拒绝验证旧版本与数据不变。未验门禁：原版 renderer 重建、完整安装包联网行为、
物理双机和真实公网发布。

## 集成版本资产一致性

新运行文件清单版本（v2）同时携带所有 Host 自托管适配器。装配和启动前必须核对外置 checkout 与当前安装包中的适配器字节一致、源码提交和链接来源一致、所有指定文件摘要完整。旧装配缺少新增摘要时需要重新装配；源码或资产发生变化必须重新验证。资产变化不会阻止已运行实例的状态查询和停止。此清单核验的是列出的文件和 renderer assets，不是对整个外置依赖树的签名或可信执行证明。

## 6. 离线资产附包（preview.6）

为进一步减少对外部 renderer/Host 构建目录的依赖，可从已存在的 task-ui 资产构建一个
独立的、可校验的资产附包。它包含 renderer 构建产物、Host/desktop 运行源码、
desktop resources、packages 源码和许可证；不包含 node_modules、Claude 闭源二进制、
profile、凭据或测试证据。

```sh
python selfhost/deploy/preview_original_web.py bundle-build \
  --assets /path/to/original-web-checkout \
  --adapter-source /path/on/data3/preview4/current \
  --source-commit <assets-commit> \
  --package-version 0.1.0-preview.6 \
  --version 0.1.0-preview.6+web-assets \
  --output /path/on/data3/jobs/release/<candidate>/aindy-original-web-assets-0.1.0-preview.6+web-assets.tar.gz \
  --json
```

`--adapter-source` 把安装包中的 Host 适配器字节写入附包；当外部资产 checkout 的
适配器已经变化时，仍能生成与当前 preview.6 包严格匹配的资产附包。附包 manifest
记录 packageVersion、assets source commit、文件 SHA-256 和许可证。相同输入重复
构建应得到相同归档 SHA-256；本轮稳定归档 158,815,883 字节（14,177 个文件）。

```sh
python selfhost/deploy/preview_original_web.py bundle-verify --archive ... --json
python selfhost/deploy/preview_original_web.py install-assets \
  --archive ... --root /path/on/data3/preview4 \
  --node-modules /path/to/existing/node_modules --json
python selfhost/deploy/preview_original_web.py assemble \
  --root /path/on/data3/preview4 --assets /path/on/data3/preview4/original-web-assets \
  --node-modules /path/to/existing/node_modules \
  --harness /path/to/external/claude --json
```

安装附包时检查 `packageVersion` 与已安装 preview.6 一致；不同版本、损坏归档、
缺件或摘要不符会 fail closed，旧 preview.6 的 current 和 profile 不变。对于
bundle 模式，`assemble` 直接使用已安装资产目录作为 `--repo`（不另建 symlink
森林），只把外部 `node_modules` 和 Claude harness 链接进来；这减少对外部
renderer/Host checkout 的运行依赖，但 Node 运行时依赖和原生 Claude 仍需操作员
提供，不能称为独立二进制包。

## 7. 真实模式边界补充

资产附包的真实 Chromium 验收仍使用合成 profile、回环 SMTP 和已授权
`tencent-cloud/deepseek-v4.1-flash-1017[1m]`；真实任务通过原版页面点名真实伙伴并
读取 DeepSeek 回复，刷新后仍可见。未验证原版 renderer 重建、物理双机、完整
安装包联网行为或生产发布。配对码和 SMTP 验证码不出现在证据文件中。
