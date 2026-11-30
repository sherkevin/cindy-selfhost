# 桌面与手机的自建启动清单

自建配置让原版桌面和手机加载器只采用构建时指定的自有 HTTPS 服务，并在断网时复查已缓存的地址。基线为 [Cindy v0.1.150](https://github.com/makecindy/cindy/tree/v0.1.150)。范围是 CN、Global 安装包的启动清单发现与区域切换。手机的开发模式与 CindyDev 不能启用此配置。

## 在独立的构建目录启用

仓库中的 `config/native-endpoint-profile.json` 默认为 `{"mode":"upstream"}`。要制作自建包，在专用构建副本中将其替换为下例，并使用自己的实际来源。每个来源只能写规范化的 HTTPS 协议、主机及可选的非默认端口。请用客户端系统信任的证书。使用公网 IP 时，证书也须对这个 IP 有效。

```json
{
  "mode": "selfhost",
  "cn": "https://cn.example:8443",
  "global": "https://world.example",
  "sharedChatOrigin": "https://chat.example:8443",
  "useRegionalMirror": false
}
```

- **一台服务器。** 将 `cn` 和 `global` 写成同一 HTTPS 来源。在该服务提供 `/cn/endpoint.json` 与 `/global/endpoint.json`。共享聊天可使用单独声明的来源，分享站可使用本区域来源根地址。其余业务地址必须以本区域的 `/cn` 或 `/global` 路径段开头。反向代理应按路径转给相应服务并由服务端继续校验所在区域和用户权限。两个区域共用服务器时，运维方仍需为身份签发者与会话提供正确的区域隔离。
- **两套区域服务。** 两个来源可使用不同主机或不同端口。各自主清单仍按上述区域路径提供。区域内的业务 URL 可选择该来源上的其他路径。WSS 服务端口必须匹配区域的 HTTPS 端口。
- **共享群聊。** `sharedChatOrigin` 可写自有群服务来源，两个区的 `chatApiBaseUrl` 都可使用它。写 `null` 后聊天遵循本区规则。认证、模型、设备中转和 IM Hook 按本区校验。没有部署的端点留空。
- **备用清单。** `useRegionalMirror: true` 会在主入口传输失败后试本区来源的 `/mirror/cn/endpoint.json` 或 `/mirror/global/endpoint.json`。这是同一来源的备用路径，主机整体故障时由缓存或随包清单接替。使用默认 `false` 时不尝试镜像。

以下是同一服务器兼作 CN 和 Global 的 CN 清单示例。将示例地址换成实际自有来源，在 Global 清单中更换 `region`、认证路径与 CDN 路径。群服务自身及发放登录令牌的服务须事先部署。

```json
{
  "schemaVersion": 1,
  "region": "cn",
  "authApiBaseUrl": "https://services.example/cn/auth",
  "chatApiBaseUrl": "https://chat.example:8443",
  "cdnBaseUrl": "https://services.example/cn"
}
```

若要全新安装后连不上服务器也能读到自有端点，在同一构建副本中将 CN 与 Global 的已验证清单分别放入 `config/endpoint.json` 和 `config/endpoint.global.json`。默认的官方随包清单无法通过自建来源校验。缓存只能按精确的原始清单 URL 和区域复用，所有字段都会重新解析。主入口返回无效配置时直接报错。

## 验证记录

从 fork 根目录执行。新测试依赖 Node、Vite 和 esbuild，可使用原工作区安装的模块；若 esbuild 仅安装在工具目录，设置 `ESBUILD_MODULE` 为其 `lib/main.js` 绝对路径，Vite 可从桌面工作区或该工具目录解析。测试过程只在临时目录复制发布源码和生成合成配置。

```sh
node --test selfhost/tests/native_profile.mjs
node --test scripts/__tests__/client-endpoint-build-env.test.mjs
```

Windows 上的 9 项自建测试、7 项原版构建环境测试、40 项原版共享清单恢复测试、2 项原版桌面清单加载器测试均通过。自建测试调用实际 Vite 主进程配置和 Expo app.config，确认两种区域的主、副清单基址已注入。它们执行原版加载器，桌面缓存实际写盘，手机持久存储、网络和时间相关响应使用测试替身。本次没有构建或安装原生安装包。

| 检查 | 观察结果 |
| --- | --- |
| 主清单的地址、端口、协议与区域 | 错误主清单 URL 在调用传输函数前失败。正文中的官方服务、错误端口、区域不匹配、非 TLS、凭据 URL 被拒。|
| 恢复路径 | 主入口、镜像、缓存和随包清单中的业务地址都经过相同的来源校验。自建配置未尝试上游默认 GitHub 镜像。缓存恢复与自有随包兜底分别通过。|
| 原版配置 | 原版区域镜像、随包兜底和对自建域的缓存拒绝得到验证。|
| 清单下载跳转 | Electron 自建分支将请求的 redirect 设置为 error。Mobile 自建分支显式调用 Expo Fetch 并指定 manual 和 omit；测试确认参数并模拟了 302。没有在图形客户端或真机上观察到网络层的跳转行为。[Android 实现](https://github.com/expo/expo/blob/sdk-58/packages/expo/android/src/main/java/expo/modules/fetch/NativeRequest.kt) · [iOS 实现](https://github.com/expo/expo/blob/sdk-58/packages/expo/ios/Expo/Fetch/NativeResponse.swift) |

启动成功后，更新下载、遥测、推送、WebView、插件、外部模型以及服务返回的下载链接各有独立的网络路径。正式内测仍需用隔离安装包和允许名单出口记录覆盖这些行为，真机推送与后台运行另行验收。

[单区域、单 IP 的 Caddy 配置和原版客户端实测](../deploy/README.zh-CN.md)
