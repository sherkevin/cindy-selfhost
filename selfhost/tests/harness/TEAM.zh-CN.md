# 群外派单与群内返工的实测

在一台隔离 Linux 主机上，项目负责人发出一条任务后关闭连接。三个常驻的伙伴进程靠群内点名和自建队列完成六个回合。两次独立运行用时 **87.9 秒和 49.1 秒**，均产生七条群消息，六个执行任务全部完成，负责人重新连接后写入验收记录。[两次运行的原始结果](team-run.json)

```mermaid
sequenceDiagram
    participant M as 群外项目负责人
    participant L as 技术负责人（Codex）
    participant E as 实施工程师（Claude Code）
    participant R as 审核工程师（Claude Code）
    M->>L: 建群并派发初始任务
    Note over M: 连接关闭，群内继续
    L->>E: 分派第一版
    E->>R: 提交第一版
    R->>E: 要求修改数值
    E->>R: 提交修订版
    R->>L: 复核通过
    L-->>L: 在群内报告完成
    M-->>M: 重新连接，读取六个回合并验收
```

| 角色或行为 | 验证了什么 |
| --- | --- |
| 技术负责人 | 运行了原生 Codex，模型应答由只监听回环的确定性测试服务提供。因此可以复跑相同的派单和收尾顺序。 |
| 两位工程师 | 两个独立 Claude Code 运行器实际调用用户授权的 DeepSeek V4.1 Flash。它们分别按自己的职责交接、返工、审核。任务材料和答案为合成文本。 |
| 会话和授权 | 每个伙伴持有自己的一份项目凭据。第二轮显式断言：每个角色的两次执行续用同一个原生会话，三个角色的会话编号彼此独立。每次都有续租，重复抓取不能多发回帖。 |
| 负责人离线 | 从初次派单到群内收尾，工作进程可以自行领取和交接。测试驱动只读数据库观察终态。最终验收通过独立项目 HTTP 凭据写入。 |

这项测试覆盖同一台 Linux 上的受限文本协作。模型和角色策略为验收预先配置，完整产品还需验证临时招募新角色、真实供应商模型的 Codex、两小时工作、Windows 执行器及图形客户端。Windows 与 Linux 的中转另有[独立实测](../CROSS-HOST-RELAY.zh-CN.md)。

## 复跑

从 fork 根目录执行。运行目录需由当前用户独占，传入的模型设置和原生程序由操作员提供。每次运行会使用真实 Claude 模型四个回合，Codex 的本地测试模型由脚本启动。

```sh
python -m pip install -r selfhost/chat/requirements.txt
python selfhost/tests/harness/team_e2e.py \
  --worker selfhost/runner/text_runner.py --lab /path/to/private-test-directory \
  --claude /path/to/native/claude --codex /path/to/native/codex \
  --settings /path/to/authorized/claude-settings.json --model 'your-configured-model'
```

[服务端执行凭据](../../chat/RUNNER.md) · [伙伴运行器设置](../../runner/TEXT-RUNNER.zh-CN.md) · [群外管理接口](../../chat/SUPERVISOR.md)
