# Cindy 自建兼容服务的调研工具

选用 **ripgrep 跟踪客户端调用、WireMock 模拟 HTTP 应答、Playwright 验证 Web 操作**。Cindy 已公开客户端、部分协议和端点配置，能够直接看到发送请求和消费应答的代码。未公开的服务端业务逻辑要从这些可观察的约定出发独立实现，再用真实客户端验收。[客户端 v0.1.148](https://github.com/makecindy/cindy/tree/v0.1.148) · [公开协议仓库](https://github.com/makecindy/cindy-protocol)

## 各工具用在哪里

| 问题 | 工具 | 在这个项目里的用法 |
| --- | --- | --- |
| 哪些功能会连接哪些服务？ | ripgrep + 本仓的端点清点脚本 | 从端点配置追到调用方，再核对 HTTP 方法、路径、字段、分页、错误和重试。本次已用两种工具检查公开配置。[ripgrep](https://github.com/BurntSushi/ripgrep) |
| 怎样设计离线的应答样例？ | WireMock 独立版 | 在本机用合成数据返回成功、权限不足、游标过期等应答，并核验客户端发出的请求。HTTP 可用常规版，官方将 WebSocket 模拟列为 4.x 测试版特性。涉及实时投递的最终验收应直连独立实现的服务。[独立版](https://wiremock.org/docs/running-standalone/) · [应答与核验](https://wiremock.org/docs/verifying/) · [WebSocket 支持范围](https://wiremock.org/docs/websockets/) |
| 同一操作在界面上是否成功？ | Playwright + Appium UiAutomator2 | Web 用两个独立浏览器环境测试发消息、另一端收到、断开重连补齐。Electron 可单独测试，Playwright 将其支持标为实验性。Android APK 另用 Appium 在模拟器或授权设备上操作同一测试群。浏览器模拟手机尺寸只能验证网页布局。[Web 模拟协议](https://playwright.dev/docs/mock) · [Electron 支持](https://playwright.dev/docs/api/class-electron) · [Android 驱动](https://github.com/appium/appium-uiautomator2-driver) |
| 发行包里还有哪些依赖？ | Syft | 从构建出的镜像和程序目录生成软件物料清单（SBOM），记录包名、版本，再对照发布时的许可证和告知文件。组件清单与实际网络去向需要分别核验。[Syft](https://github.com/anchore/syft) |
| 改动是否破坏现有接口？ | oasdiff | 对已有 OpenAPI 文件的端点做版本差异比较，提示必填字段、响应类型或路径的变化。仅由 TypeScript 描述的 WebSocket 帧和会话恢复行为，应使用协议样例和实现测试。[oasdiff](https://github.com/oasdiff/oasdiff) |
| 什么时候需要反编译？ | Ghidra、JADX | 如果自有构建的原生组件或 Android 安装包与开源源码表现不同，再分别用于确认打包结果。客户端二进制只含分发到设备上的程序，无法从中取得仅运行于远端的服务器代码。[Ghidra](https://github.com/NationalSecurityAgency/ghidra) · [JADX](https://github.com/skylot/jadx) |

## 已完成的公开端点清点

2026-11-30 使用 Python 标准库工具读取 Cindy 发布标签 `v0.1.148` 对应提交 `a5029cae95a0b1bf9578c554df5035fa8e95d6fc` 的三份公开 JSON。国内版清单有 **24** 个 URL 字段，国际版有 **24** 个，清单镜像另有 **2** 条。合计 **50 条引用、40 个不同主机名**，其中 40 条使用 HTTPS，10 条使用 WSS。数字只统计配置中的地址，实际触达情况仍需运行验证。[国内清单](https://github.com/makecindy/cindy/blob/v0.1.148/config/endpoint.json) · [国际清单](https://github.com/makecindy/cindy/blob/v0.1.148/config/endpoint.global.json) · [镜像清单](https://github.com/makecindy/cindy/blob/v0.1.148/config/endpoint-manifest-mirrors.json)

国内版的群聊地址也指向 `chat.cindy.app`。两个清单镜像均指向 GitHub 上游的 `main` 分支。正式安装包优先取线上清单，所以自建发行需要同时检查源码配置、包内配置、线上清单和镜像回退。在三份静态配置之外，更新程序、SDK 默认值、动态发现和本地运行的 Agent 工具也可能产生外连。[上游配置加载规则](https://github.com/makecindy/cindy/blob/v0.1.148/config/README.md)

以下各命令块从仓库根目录开始，先进入 `selfhost`；相邻的 `../config` 是上游原版配置。清点结果随所检出的版本变化。

```sh
cd selfhost
python tools/inventory_endpoints.py ../config
python tools/inventory_endpoints.py ../config --allow-host chat.example.org --allow-host auth.example.org
```

工具仅解析本地文件并输出 JSON。输出列出配置文件、字段、协议、主机和端口。第二条命令按主机名精确匹配，示例域名须替换为完整的自有清单。对固定版本快照运行，列出全部域名或将它们全部纳入允许清单时，退出码为 `0`。只允许示例主机时返回 `1`，报告了全部 40 个范围外主机。将测试副本里的 URL 换成布尔值时返回 `2`。WireMock、Appium、Syft、oasdiff、Ghidra 和 JADX 在本次调研中核对了官方能力；上述统计来自清点脚本。

## 最新发布版 v0.1.150

按提交 `49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815` 重跑，国内清单有 **25** 条地址，国际清单有 **24** 条，镜像有 **2** 条。合计 **51 条引用、41 个主机名**，其中 41 条 HTTPS、10 条 WSS。相较 v0.1.148，国内配置新增 `cloudInstanceApiBaseUrl`。[国内清单](https://github.com/makecindy/cindy/blob/v0.1.150/config/endpoint.json) · [国际清单](https://github.com/makecindy/cindy/blob/v0.1.150/config/endpoint.global.json)

固定提交的 Git 树含 24,285 个文件条目，其中桌面目录 13,624，移动端 3,266，Host 321，headless 82，Agent-Net relay 34，Device-Link relay 26。这些数包含源码、测试、项目文件和素材，LFS 指针按文件计。在 `apps packages scripts config` 四个目录，含指定上游域名文本的文件有 172 个，含 `chatApiBaseUrl` 的文件有 18 个。这里的匹配含测试与字符串示例，逐个核查调用路径才能判断哪些会实际联网。以下命令使用 Git Bash 或 POSIX shell，在上游仓库内运行，直接从固定提交读取。

```sh
cd selfhost
rev=49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815
git -C .. ls-tree -r "$rev" | awk '$2 == "blob" { n++ } END { print n }'
git -C .. grep -I -l -i -E 'cindy[.]app|cindy[.]com[.]cn|raw[.]githubusercontent[.]com/makecindy' "$rev" -- apps packages scripts config
git -C .. grep -I -l -F 'chatApiBaseUrl' "$rev" -- apps packages scripts config
```

## 为本地开发生成独立配置

输出目录必须是新目录。命令只读上游 `../config`，一次性生成国内、国际和镜像配置。保留显式指定的服务地址，清空其余地址。默认关闭清单镜像与 CDN。需要 Python 3.11+，调用上游 TypeScript 解析器的示例还需要 Node.js 22.13+。

```sh
cd selfhost
python tools/generate_dev_config.py ../config ./selfhost-local-config --chat-base http://127.0.0.1:3018
python tools/inventory_endpoints.py ./selfhost-local-config --allow-host 127.0.0.1
node --experimental-strip-types tools/check_upstream_manifest.mjs .. ./selfhost-local-config dev-file
python tools/test_dev_config.py -v
```

单机模式只配置两处聊天地址，适合检查服务连通和协议。若需要两区登录，请分别提供已经实现对应认证协议的服务。自有 HTTPS 配置示例如下，`.example` 域名仅作占位。

```sh
cd selfhost
python tools/generate_dev_config.py ../config ./selfhost-https-config \
  --chat-base https://chat.example \
  --cn-auth-base https://auth-cn.example --global-auth-base https://auth-global.example \
  --manifest-base https://assets.example/config --mirror-base https://mirror.example/config
node --experimental-strip-types tools/check_upstream_manifest.mjs .. ./selfhost-https-config https
```

指定清单站点时，生成器额外输出 `cn/endpoint.json` 与 `global/endpoint.json`，与顶层两区文件逐字一致。清单站点与可选镜像都按此目录结构提供文件。工具仅生成内容，部署和提供服务由运行方完成。上游桌面开发版支持通过 `XDT_ENDPOINT_MANIFEST_FILE` 指向所选区域的绝对文件路径。上游自带的 local 生成命令会继承部分生产地址，因此使用独立配置时应核对客户端实际选用的文件。[开发版加载逻辑](https://github.com/makecindy/cindy/blob/v0.1.150/apps/desktop/src/main/clientEndpointsService.ts) · [上游 local 生成逻辑](https://github.com/makecindy/cindy/blob/v0.1.150/scripts/shared/endpoint-local-file.mjs)

**已验证**：四个本地回归测试通过，覆盖只读输入、独立输出、未配置字段、非法地址、失败时的输出完整性。另将 v0.1.150 的原版解析器用于真实清单生成结果。两区都接受回环 HTTP 开发配置，严格 HTTPS 模式都拒绝这份 HTTP 配置，两区都接受自有 HTTPS 样例。HTTPS 样例的两区清单及镜像合计 8 条配置引用，均落在给定的 5 个示例主机。此处验证的是配置解析与字段范围。正式包还会核验分区信任域、缓存及镜像来源，新发行需将这些锚点配置为自有域，并实测重启、离线缓存和更新。[上游协议校验](https://github.com/makecindy/cindy/blob/v0.1.150/packages/maker-shared/src/clientEndpointSchema.ts) · [域名信任策略](https://github.com/makecindy/cindy/blob/v0.1.150/packages/maker-shared/src/clientEndpointOrigins.ts) · [缓存与镜像](https://github.com/makecindy/cindy/blob/v0.1.150/packages/maker-shared/src/clientEndpointResilience.ts)

## 自建版本的验收

使用合成账号、自有模型入口和本地测试群。将测试容器或虚拟机的出站网络限定为本次自有服务和已授权的模型地址，保留目标主机、时间及成功或失败状态。分别覆盖首次启动登录、建群、跨设备发消息、@ 两个伙伴执行、断网恢复、附件、更新检查和清单服务器失联。每项都要同时核对功能结果及出站记录，再给对应客户端标记“已验收”。Web 模拟测试、Windows 安装包和 Android 原生端分别登记。
