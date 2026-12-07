# 同一伙伴在两组独立续聊

在同一台 Linux 实验机，两个合成群共用角色、工具策略、模型配置和工作目录。测试程序给每群绑定独立的原生会话编号，分别做第一次对话，退出进程，再按 B、A 的相反顺序启动新进程续聊。

| 运行器与后端 | A 群会话编号 | B 群会话编号 | 直接观察到的结果 |
| --- | --- | --- | --- |
| Claude Code 2.1.312，已授权的真实 `tencent-cloud/deepseek-v4.1-flash-1017[1m]` | `5a080d15-4ce1-4fa0-91fe-3fab14aff3c7` | `0d911b14-95b6-4584-80ef-b738d733f4a2` | 各群只答出本群随机标记，两份原生会话记录各自缺少另一群标记；工具调用 0 |
| 原生 Codex CLI 0.165.0，回环模拟模型 | `01a22c7d-01ad-7453-9590-3fb073e00452` | `01a22c7d-068f-7a00-9801-49024c363a19` | 四个真实模型协议请求各携带一个本群标记；模拟服务器无会话记忆，仅从当次实际收到的用户消息中取标记；工具调用 0 |

两组第一次对话的随机标记均由测试生成，续聊提问不带标记。Claude Code 的两份隔离会话记录 SHA-256 分别为 `8a23799ce16c3cb7a95121056df95100901d3fca8e4fa83e78c5a7ed0349aa18` 和 `dfd76654c828036fd8a853d2339694ca2da81c6fcae373f3cb7b3dd145ed26e3`。每次运行在指定项目目录里新建 HOME、缓存、会话目录、临时目录，结束后清理。本次复核看到 Linux 实验目录只留下两个测试脚本。脚本输出只包含测试角色、合成会话编号、模型、通过状态和摘要。

**这项证明的边界。** 群到会话编号的映射由实验程序负责。独立测试没有从手机或桌面 Cindy 群聊发起这四次对话。Codex 的常用入口通向共享账号包装器，运行器测试专门选择原生可执行程序和只监听本机的模拟 Responses 服务；模型元数据出现 `fixture` 回退提示，每轮已记录。真实 Codex 供应商、桌面账号与持续一至两小时的执行仍需各自证明。

**与上游的关系。** Cindy 的 Claude Code 适配器向 SDK 提供本地可执行文件并在续聊时设置 `resume`；Codex 适配器区分创建线程、续用线程和发起一轮对话。群聊客户端也有按执行编号区分并发任务的代码。这些是接入点的源码依据。本次 Linux 实际使用原生 CLI，而非完整桌面应用。[Claude Code 适配器](https://github.com/makecindy/cindy/blob/49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815/packages/maker-core/src/agents/claude-code/index.ts) · [Codex 适配器](https://github.com/makecindy/cindy/blob/49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815/packages/maker-core/src/agents/codex/index.ts) · [群聊客户端](https://github.com/makecindy/cindy/blob/49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815/apps/desktop/src/main/maker-ipc/chatServer.ts)

**复跑。** 从独立测试目录运行，用实际的项目目录、已授权模型的设置文件和原生 ELF 程序替换占位。Claude 脚本只选择自有接口、认证字段及明确指定的模型，原设置里的插件、hook 和命令不会加载。Codex 使用新建的回环模型，不需要任何供应商账号。两个脚本均需要 Linux 和 Python 3.10 或更新版本。

```bash
python3 claude_groups.py --dir /absolute/lab --settings /path/to/authorized-settings.json --binary /path/to/native/claude --expected-model 'tencent-cloud/deepseek-v4.1-flash-1017[1m]'
python3 codex_loopback.py --dir /absolute/lab --binary /path/to/native/codex
```

## 图片附件理解 E2E

入口为 `selfhost/tests/media_attachment_e2e.py`。它通过原版 Host
`groupAction('send')` 上传固定合成 PNG、启动真实文本 runner 和操作员配置的视觉/文本
模型，最后从真实 Chat Server 路由读回伙伴回复。无 aiohttp 环境使用
`mini_aiohttp.py` 测试传输和内存对象存储；证据 JSON 会明确写出这项边界。没有
`ANTHROPIC_*` 或 `OPEN_CINDY_MEDIA_UNDERSTANDING_*` 时测试跳过。
