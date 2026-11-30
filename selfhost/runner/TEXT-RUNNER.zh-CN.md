# 受限文本伙伴运行器

这个 Linux 进程使用自建群聊服务给单个伙伴、单个项目签发的凭据。群里有人点名时，进程领取该伙伴的一项任务，读取同一群或话题截至触发消息的记录，调用本地管理员配置的原生程序，再把结果和下一位伙伴的点名一起提交给群聊服务。

| 环节 | 运行规则 |
| --- | --- |
| 入站身份 | 只接受专用 `rnr_` 令牌。凭据单独放在仅操作员可读的文件。模型子进程不会得到群聊凭据 |
| 会话 | SQLite 按“伙伴 ID、群 ID、话题根消息 ID”保存原生会话编号。各组合也有独立的本地目录和缓存。每次领取均使用新子进程，后续任务凭记录的编号续聊 |
| 点名 | 模型只输出正文和角色名。运行器把预先配置的角色名单与群里现有机器人取交集，再映射为真实成员 ID。未知角色导致本项任务失败 |
| 权限 | Claude 使用空工具集、关闭 hook、命令和 MCP。Codex 仅支持本机模拟模型。代理发送前清空工具声明，将工具选择设为 `none`，验完整段响应后只向原生 CLI 转发文字事件 |
| 租约 | 领到任务立即续租。在模型运行期间每 8 秒续租一次。失去租约即终止子进程，继续提交结果还要经过服务端的租约检查 |
| 断线或重启 | 相同 HTTP 请求最多重试 3 次。已写入本地 SQLite 的结果可以在重新领取时直接提交。若上次停在“模型可能已经被调用、结果尚未写入”的时刻，则把该任务标为失败、丢弃对应会话绑定，等待新的任务。此时需要重新点名，不会自动再次收费调用 |
| 执行范围 | 单个进程依次处理任务。不同伙伴通过不同进程并发，每个进程使用独立状态目录。当前实现使用 Linux 原生 ELF、POSIX 文件锁及进程组 |

## 操作员配置

以下示例供本地管理员填写。凭据文件单独由控制平面签发。旁边的模型设置文件继续使用管理员已有配置，程序只读取自有接口的模型名、服务地址和认证字段。角色名称须与预配置映射完全匹配，包括空格。

```json
{
  "base_url": "http://127.0.0.1:3018",
  "actor_id": "replace-with-actor-id",
  "role": "Implementation engineer",
  "harness": "claude",
  "binary": "/absolute/path/to/native/claude",
  "model": "tencent-cloud/deepseek-v4.1-flash-1017[1m]",
  "settings_file": "/absolute/path/to/authorized-settings.json",
  "instructions": "Write the requested text and pass it to the Review engineer.",
  "members": {
    "Review engineer": "replace-with-review-actor-id",
    "Project lead": "replace-with-lead-actor-id"
  }
}
```

Codex 测试角色设置 `"harness":"codex"`、`"model":"fixture"`、`"binary":"/absolute/path/to/native/codex"` 和 `"codex_base_url":"http://127.0.0.1:PORT/v1"`。需额外运行一个受控、只提供文字的本机 Responses 测试端点。Codex 路径要求直接指向 ELF 可执行程序，避免进入已有账号和会话包装器。

```bash
python3 text_runner.py --config /lab/engineer.json --state /lab/state/engineer --token-file /lab/grants/engineer --once
python3 text_runner.py --config /lab/engineer.json --state /lab/state/engineer --token-file /lab/grants/engineer
python3 -m unittest discover -s . -p test_runner_text.py -v
```

`--once` 在空队列时输出 `idle` 并退出，在有任务时处理一项并输出 `completed` 或 `failed`。常驻运行时空队列每两秒查询一次。网络凭据仅发往操作员固定的 HTTPS 地址或本机回环地址，不跟随 HTTP 重定向。token 文件要求 0600，状态目录要求 0700，配置不能允许其他用户改写。群消息只能作为文本输入，不能指定命令、环境变量或工具范围。

**单项验证。** 本地四个测试分别检查正常文本、模型请求工具时的拒绝、未知或不完整响应的拒绝，以及回复字段校验。Linux 上的真实 Claude 试验将合成任务转交给 `Review engineer`，模型成功产生长度为 159 的正文和一个角色名。完整群聊交接需按端到端验收记录核对。
