# 群外派单与群内返工的实测

在一台隔离 Linux 主机上，项目负责人发出一条任务后关闭连接。三个常驻的伙伴进程靠群内点名和自建队列完成六个回合。两次独立运行用时 **87.9 秒和 49.1 秒**，均产生七条群消息，六个执行任务全部完成，负责人重新连接后写入验收记录。[两次运行的原始结果](team-run.json)

随后将原生 Codex 也接到同一自有模型服务。三个角色全部使用真实模型，**60.4 秒**内完成相同的六次接单、一次返工和群外验收。每个角色两次接单使用同一原生会话，三个角色彼此独立。该次运行仍在一台 Linux 主机上。[三个真实模型角色的原始记录](team-real.json)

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
| 技术负责人 | 前两次运行由回环测试模型应答。第三次加入真实模型，仍然通过六轮交接。 |
| 两位工程师 | 两个独立 Claude Code 运行器实际调用用户授权的 DeepSeek V4.1 Flash。它们分别按自己的职责交接、返工、审核。任务材料和答案为合成文本。 |
| 会话和授权 | 每个伙伴持有自己的一份项目凭据。第二轮显式断言：每个角色的两次执行续用同一个原生会话，三个角色的会话编号彼此独立。每次都有续租，重复抓取不能多发回帖。 |
| 负责人离线 | 从初次派单到群内收尾，工作进程可以自行领取和交接。测试驱动只读数据库观察终态。最终验收通过独立项目 HTTP 凭据写入。 |

另两次实验将审核员移到 Windows，三个角色均连接自配模型。两台机器通过仅绑定回环的 SSH 通道相连，用时 33.1 秒和 42.7 秒。上述角色都在开始前配置。另有独立实验从一个 Codex Leader 开始，在群内临时招募两位 Claude Code 并同时开工。[动态组队与并行回执](../../docs/DYNAMIC-RECRUITMENT.zh-CN.md)。长任务和图形客户端分别验收。[Windows 与 Linux 协作记录](HYBRID-TEAM.zh-CN.md) · [AgentNet 中转记录](../CROSS-HOST-RELAY.zh-CN.md)

## 复跑

从 fork 根目录执行。运行目录需由当前用户独占，传入的模型设置和原生程序由操作员提供。以下命令使用真实 Claude 模型四个回合，Codex 使用脚本启动的本地测试模型。添加 `--real-lead` 可让 Codex 也调用操作员配置的模型服务，该服务需支持 Responses 接口。

```sh
python -m pip install -r selfhost/chat/requirements.txt
python selfhost/tests/harness/team_e2e.py \
  --worker selfhost/runner/text_runner.py --lab /path/to/private-test-directory \
  --claude /path/to/native/claude --codex /path/to/native/codex \
  --settings /path/to/authorized/claude-settings.json --model 'your-configured-model'
```

[服务端执行凭据](../../chat/RUNNER.md) · [伙伴运行器设置](../../runner/TEXT-RUNNER.zh-CN.md) · [群外管理接口](../../chat/SUPERVISOR.md)
