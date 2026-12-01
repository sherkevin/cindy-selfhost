# 原版移动群聊协议验收（2026-12-01）

后端固定为 `f052d862265c85efe1f1a20f74ae252faafc47e4`，上游 Cindy v0.1.150（`49da5e4c`）。构建入口校验原版聊天客户端和订阅模块的 Git blob；未修改原版逻辑。两条独立操作链使用两个合成账号、两个伙伴、两个群和真实回环 HTTPS/WSS、SQLite。原版协议调用之外的建群、伙伴登记和测试 worker 领取/完成使用真实后端 API，而非模拟服务。

| 原矩阵 | 实际证据 |
|---|---|
| C01 | 89 次 HTTP 请求：创建两群、邀请加入、自有伙伴入群与撤回、管理员角色、真人转让、退出和移出级联撤销伙伴及本群工作、旧邀请不可复活、撤销后历史/后续消息权限拒绝、另一群隔离。 |
| C02 | 两个独立账号的实际消息收发；断开期间三条消息，重新连接后完整、无重复地补齐；历史一致，读位持久且按账号隔离。 |
| C03 | 真实 WSS 断线与重连、连续游标、跨群消息不泄漏、移出后订阅连接关闭。 |
| C06 | 重复点名提交同一消息，恰好一个队列任务，非目标伙伴不能领取；真实领取及完成请求幂等，最终仅一条测试 worker 回复。 |

同步场景发起 47 次真实 HTTP 请求，成员场景 89 次；均通过，包含预期的权限拒绝。同期后端联合回归 14 模块、71 项通过、0 失败、0 跳过。[机器可读结果](native-chat-protocol-20261201.json)。

## 复跑

在独立临时目录、Python 3.12 虚拟环境安装 `selfhost/chat/requirements.txt` 和 `requirements-invitations.txt`。准备 Node 24.13.0、esbuild 0.25.12、OpenSSL 与固定上游源码 checkout；测试生成短期回环 TLS 证书、合成账号及临时数据库，结束自动清理。

```sh
python selfhost/tests/upstream_sync.py --upstream /path/to/pinned/cindy --scenario sync
python selfhost/tests/upstream_sync.py --upstream /path/to/pinned/cindy --scenario members
```

## 边界

矩阵四行按原有协议操作条件验收，不代表原生 GUI 已安装或实际使用、真实模型/工具已执行、生产部署已完成；测试 worker 的一次完成不是任意外部副作用的 exactly-once 保证。封禁/解散、个人列表移除、其他聊天能力及各端安装、真实 Agent 执行仍分别验收。
