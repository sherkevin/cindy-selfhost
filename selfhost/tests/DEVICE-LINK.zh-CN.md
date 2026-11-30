# 同一账号的设备配对和断线恢复

2026-11-30，在 Windows 的独立检出目录运行了 Cindy v0.1.150 自带的中转和互通测试。只用了本机回环和临时设备身份。主人、一台控制端和另一台控制端分别拥有自己的设备凭证与签名密钥。[上游测试入口](https://github.com/makecindy/cindy/blob/v0.1.150/packages/device-link-relay/scripts/run-interop.ts) · [互通断言](https://github.com/makecindy/cindy/blob/v0.1.150/scripts/device-link/interop.test.ts)

| 实际运行的操作 | 观察结果 |
| --- | --- |
| 主人创建加入码，两台控制端分别提出申请 | 主人检查配对证明并签发设备证书后，两台控制端均加入。 |
| 控制端接收推送，中途断开 WebSocket，重新连接 | 移动端恢复逻辑取回断线期间的消息 `interop-gap`。 |
| 一台控制端有四个待处理的读取操作，第二台发起独立请求 | 第二台请求完成，两端连接保持在线。新旧 SDK 四种组合均通过。 |
| 构建可独立运行的中转命令，读取版本 | `node dist/relay.mjs --version` 输出 `{"event":"version","relayVersion":"0.5.8"}`。 |

使用 Node 24.13.0、Vitest 3.2.7、tsx 4.23.1、ws 8.21.1 和 esbuild 0.28.1。具有上游工作区依赖时，在仓库根运行：

```sh
pnpm --filter @cindy/device-link-relay run interop
pnpm --filter @cindy/device-link-relay run bundle
node packages/device-link-relay/dist/relay.mjs --version
```

本次按需装入锁定版本的测试依赖，实际从仓库根执行 `node --import tsx packages/device-link-relay/scripts/run-interop.ts`。它启动真实中转并调用上游的正式客户端和移动端恢复逻辑。Vitest 输出 `Test Files 1 passed (1)`、`Tests 2 passed (2)`。主机提供合成会话数据，界面和物理手机需单独验收。

**跨账号共享仍需开发。** 这套中转已经解决同账号设备互通。上游桌面与移动端还为跨账号共享另建连接，默认指向官方服务。设备配对成功只能说明上表覆盖的通道可自建。[上游路由设计](https://github.com/makecindy/cindy/blob/v0.1.150/docs/dev-rules/protocol-compatibility/self-hosted-relay.md)
