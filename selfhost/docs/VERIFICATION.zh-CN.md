# 首版验收记录

2026-11-30 的验收使用全新测试账号、临时数据库和回环连接。原版代码固定在 [v0.1.150](https://github.com/makecindy/cindy/releases/tag/v0.1.150)。新增服务的 Python 依赖固定为 aiohttp 3.14.5。

| 检查 | 结果与边界 |
| --- | --- |
| 源码获取 | 上游客户仓固定版本包含 24,285 个被 Git 跟踪的文件。独立公开协议仓在本仓保存 69 个文件，逐项对照原版内容与 Git 文件模式。 |
| 群聊和队列 | Linux 的独立虚拟环境通过 10 项 HTTP、WebSocket、持久化和队列测试。覆盖同一伙伴在两群的并发任务，同一群主线工作的顺序，跨账号和移除成员后的访问，工作者中断、租约过期接管、拒绝旧结果、结算去重，以及交接总量限制。 |
| 端点配置 | 4 项生成器回归测试通过。上游原版解析器接受测试中的两区回环开发配置和两区 HTTPS 配置，拒绝生产模式 HTTP。配置中统计到 51 条地址引用和 41 个主机名；配置清单与运行时出站流量需分别验收。 |
| 手机协议 | 两份未改动的原版移动端 TypeScript 模块实际运行。10 个 HTTPS 请求全部返回 200，真实 WSS 收到对应新消息。运行于 Node，展示层依赖由测试替身提供。[复现步骤、哈希与样例](../tests/UPSTREAM-MOBILE.zh-CN.md) |
| 待验部分 | 原生 Windows、Android 和 Web 登录操作，使用自建身份的两种中转，真实 Codex / Claude Code 跨机长任务及其原生会话续接，完整断网策略和端到端去云。 |

Linux 本机回归结果摘要：

```text
python -m unittest discover -s selfhost/chat -v
Ran 10 tests in 3.667s
OK

python -m unittest discover -s selfhost/tools -q
Ran 4 tests in 0.615s
OK
```
