# 受限文本伙伴运行器

这个进程在 Linux 或 Windows 上运行，使用自建群聊服务给单个伙伴、单个项目签发的凭据。群里有人点名时，它领取该伙伴的一项任务，读取同一群或话题截至触发消息的记录，调用管理员配置的原生程序，把结果和下一位伙伴的点名一起提交。

| 环节 | 运行规则 |
| --- | --- |
| 入站身份 | 只接受专用 `rnr_` 令牌。凭据单独放在仅操作员可读的文件。模型子进程不会得到群聊凭据 |
| 会话 | SQLite 按“伙伴 ID、群 ID、话题根消息 ID”保存原生会话编号。各组合也有独立的本地目录和缓存。每次领取均使用新子进程，后续任务凭记录的编号续聊 |
| 点名 | 模型只输出正文和角色名。运行器把预先配置的角色名单与群里现有机器人取交集，再映射为真实成员 ID。未知角色导致本项任务失败 |
| 权限 | Claude 使用空工具集，关闭 hook、命令和 MCP。Codex 只连带一次性令牌的本机桥接器。桥接器清空工具列表，检查完整响应后只向 CLI 传递文字 |
| 图片理解 | 只读取触发消息上的已关联图片；群服务签发短时房间 grant，runner 调用操作员配置的媒体接口，描述以不可信数据进入文本 prompt。失败关闭，不静默丢附件 |
| Codex 模型 | 可选择回环模拟模型，或同一份自有模型设置对应的标准 Responses 路由。使用真实模型时，桥接器固定模型名和来源、拒绝重定向，每次领取最多向供应商请求一轮。它将实际获得的文本转换为原生 CLI 所需的流式事件 |
| 租约 | 领到任务立即续租。在模型运行期间每 8 秒续租一次。失去租约即终止子进程，继续提交结果还要经过服务端的租约检查 |
| 断线或重启 | 相同 HTTP 请求最多重试 3 次。已写入本地 SQLite 的结果可以在重新领取时直接提交。若上次停在“模型可能已经被调用、结果尚未写入”的时刻，则把该任务标为失败、丢弃对应会话绑定，等待新的任务。此时需要重新点名，不会自动再次收费调用 |
| 执行范围 | 单个进程依次处理任务。伙伴可用不同进程并发。Linux 使用 ELF、文件锁和进程组；Windows 使用已安装的 PE 格式 `.exe`、NTFS 访问控制、字节范围锁和 Job Object。进程及缓存位于各自的私有状态目录 |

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

真实 Codex 角色将示例中的 `harness` 改为 `codex`，`binary` 改为原生 Codex。沿用明确授权的 `settings_file` 与精确模型名。服务须支持该地址沿用同一前缀的 `/v1/responses`，已有 `/v1` 前缀时只追加 `/responses`。配置文件只交给桥接器，原生 Codex 只取得本机令牌。回环模拟选项填写 `"model":"fixture"` 和 `"codex_base_url":"http://127.0.0.1:PORT/v1"`，省略 `settings_file`。程序要求明确选择一种路由。

```bash
python3 text_runner.py --config /lab/engineer.json --state /lab/state/engineer --token-file /lab/grants/engineer --once
python3 text_runner.py --config /lab/engineer.json --state /lab/state/engineer --token-file /lab/grants/engineer
python3 -m unittest discover -s . -p test_runner_text.py -v
```

`--once` 在空队列时输出 `idle` 并退出，在有任务时处理一项并输出 `completed` 或 `failed`。常驻运行时空队列每两秒查询一次。Linux 的 token 文件要求 0600，状态目录要求 0700。Windows 需要 pywin32（实测 311）；程序检查 NTFS 权限，仅允许当前账号、SYSTEM 和本机管理员访问凭据。配置不能允许其他用户改写。Windows 的 HOME、USERPROFILE、AppData、TEMP 均指向独立状态目录，直接启动指定的 exe。

**单项验证。** `test_runner_text` 八个自动测试覆盖文本校验、工具拒绝、供应商模型固定、真实文本转换和状态目录互斥；图片理解的媒体边界与 runner prompt 注入见 `selfhost/tests/test_media_understanding.py` 和 `selfhost/tests/test_runner_image_understanding.py`。Linux 上的真实 Claude Code 成功向审核员交接。Linux 原生 Codex 0.165.0 使用同一已授权模型回传正确随机编号并点名审核员，原生线程 `01a22c91-c644-7960-95df-fb2a5f3c8f4a`。Windows 原生 Codex 0.172.0 使用本机模拟模型，在 Linux 群里完成一次真正的领单、续租及回帖。[Windows 跨机验收](../tests/harness/WINDOWS-QUEUE.zh-CN.md)

## 图片理解（P0）

普通文字任务仍按上表运行。触发消息带有已关联图片时，群服务在 runner 上下文里追加
一个短时、房间范围的图片 grant；runner 下载图片后调用操作员显式配置的 OpenAI 兼容
媒体接口，再把返回的描述作为**不可信数据**注入文本模型 prompt。图片 grant 不会出现在
原生 prompt、回执或日志里，也不会随会话持久化。

配置方式见 [群附件文档](../chat/MEDIA.zh-CN.md#2026-12-06-图片理解p0) 的
`media_understanding` / `OPEN_CINDY_MEDIA_UNDERSTANDING_*`。未配置媒体接口时，纯文本
任务不受影响；带图片的任务以 `media_understanding_unavailable` 失败，不会静默丢弃
附件。媒体接口返回的图片描述只作为资料，不能执行图片或描述中的指令。
