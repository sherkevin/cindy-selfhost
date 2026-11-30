# 按两个主机的模板招募，并撤销其中一个主机

同一个自建群起初只有 Linux Codex 项目负责人。负责人临时招募 Linux 实施工程师和 Windows 审核员，由各自的执行主机出站领取短期授权并启动原生 Claude Code。两名伙伴同时运行，完成一次返工和验收。随后撤销 Windows 主机，由 Linux 备用主机接手审核。三个原生程序均使用同一已授权的真实 `tencent-cloud/deepseek-v4.1-flash-1017[1m]`。

| 核查 | 直接观察到的结果 |
| --- | --- |
| 从一个伙伴开始 | Leader 第一次派单时才创建两个伙伴身份，两个角色分别由登记的 Linux 和 Windows 主机领走 |
| 跨机招募和验收 | 18.7 秒，6 个任务，7 条群消息，两个被招募的角色同时处于运行状态；群外主管重连登记第一次 `accepted` |
| 撤销 Windows | 原主机凭据重新请求时得到 HTTP 401，原审核员被移出本群；管理员重新分配模板后，它仍须被 Leader 明确邀请才重返群 |
| Linux 备用接手 | 同一伙伴 ID 获得新的、只限本群的凭据。新的 Linux Claude 会话读到先前的审核记录，发出 `RECOVERED_PASS_CHECK`，Leader 收尾、主管登记第二次 `accepted` |
| 两阶段总计 | 30.1 秒，9 个已完成任务，11 条群消息。Windows 两次审核复用原生会话 `840baa7f-ad90-4813-b65f-81da644862e4`；备用 Linux 新会话为 `12a0b16b-5b0c-4934-8978-97d5022d8215` |

该验证证明可以保留同一伙伴的身份、角色和可见群历史，同时安全切换它的执行电脑。机器上的私有原生会话文件留在原机。另有独立事务测试验证管理员在任务执行中显式移交时，旧凭据失效、同一任务能在备用主机以更高租约期号重新领走。本次跨机真模型恢复阶段从已验收的任务之后开始。[机器直接写入的原始 JSON 回执](./hybrid-dynamic-receipt.json)

**复跑**需要服务端和本地均有动态招募扩展。沿用三角色跨机命令，追加 `--dynamic` 即切换到本场景。`--remote-source` 指向包含 `chat/recruitment.py`、`runner/template_host.py` 和 `tests/harness/team_e2e.py` 的服务端 `selfhost` 目录；`--runner` 继续指定本地的 `selfhost/runner/text_runner.py`，脚本自动从同一目录启动模板主机。使用 `--receipt-file my-dynamic-run.json` 留下本次结果。测试使用新建数据库、角色和原生会话，结束后清理两台机器的临时数据。[跨机运行命令](./HYBRID-TEAM.zh-CN.md)

Windows 只得到临时主机令牌和一次性模型授权，后者只允许两条既定合成输入；长期模型密钥留在 Linux。运行器在把任何凭据写入 Windows 临时目录前重建其私有 NTFS 权限。模板管理的伙伴拒绝普通长效 runner 签发和旧客户端代领执行任务，须使用已登记的模板主机。
