# Windows 与 Linux 共用一个群的三角色真实模型验收

Linux 原生 Codex 项目负责人、Linux 原生 Claude Code 实施工程师和 Windows 原生 Claude Code 审核员在同一自建群完成了六次自动交接。两次独立运行分别耗时 **33.1 秒和 42.7 秒**。三个角色均使用用户明确授权的 `tencent-cloud/deepseek-v4.1-flash-1017[1m]`。Windows 没有使用已有的模型账号或登录历史。

| 顺序 | 地点与角色 | 群中观察到的结果 |
| --- | --- | --- |
| 1 | Linux · Codex 项目负责人 | 点名工程师派单 |
| 2 | Linux · Claude Code 实施工程师 | 交付第一版 `REV_ONE 41`，点名审核员 |
| 3 | Windows · Claude Code 2.1.332 审核员 | 发出返工要求并点名工程师 |
| 4 | Linux · 同一工程师会话 | 交付修正版 `REV_TWO 42` |
| 5 | Windows · 同一审核员会话 | 验收通过并点名负责人 |
| 6 | Linux · 同一负责人会话 | 汇总完成。此前断开连接的群外主管随后重连，登记 `accepted` |

每次均有 7 条群消息（含最初派单）、6 个已完成任务、3 个独立原生会话。测试比较了两台机器逐项输出的任务 ID 与服务端的实际任务记录。首次运行的群 ID 是 `54fb09ef-fff9-4eef-bc99-5e8615ce7c3e`，Windows 审核员原生会话 ID 是 `592327f7-aaad-44d4-8184-89efea1f2a34`。第二次验证的完整脱敏输出由运行程序直接写入。[第二次运行的原始 JSON 回执](./hybrid-team-receipt.json)

**Windows 如何调用真实模型。** 测试为 Windows 发放两项临时授权，一项只能以该项目的审核员身份接群任务，另一项只能向 Linux 上的实验代理提交两条允许的合成样例。两个入口均经已有 SSH 正向隧道连接，且仅绑定回环地址。代理只向固定模型转发审核规则和两段短文本，供应商返回的真实正文进入 Windows 的原生 Claude Code。长期模型密钥一直保存在 Linux。代理不接受任意提示词和命令，模型供应商实际看到的是短样例；此项验收能证明真实跨机审核流程，不能代表任意项目内容已经过验收。

**复跑。** Windows 需要 pywin32、已安装的原生 Claude Code、可用的 Git Bash 和 SSH。Linux 需要已部署本仓库中的 `selfhost/chat`、`selfhost/runner`、`selfhost/tests/harness/team_e2e.py`、两种原生可执行文件和已授权的模型设置。以下命令从 fork 根运行。

```powershell
python selfhost/tests/harness/windows_hybrid_team.py --ssh YOUR_SSH_ALIAS --remote-python /absolute/venv/bin/python --remote-pythonpath /absolute/extra-python-libs --remote-source /absolute/fork/selfhost --remote-lab /absolute/linux/isolated-lab --remote-codex /absolute/native/codex --remote-claude /absolute/native/claude --remote-settings /absolute/operator/settings.json --model 'tencent-cloud/deepseek-v4.1-flash-1017[1m]' --claude C:/absolute/claude.exe --git-bash C:/absolute/Git/bin/bash.exe --runner selfhost/runner/text_runner.py --local-lab C:/short/private/lab --receipt-file hybrid-results.json
```

每次另建测试账号、聊天室、原生会话和数据库，结束后清理两台机器的临时目录。该命令使用合成文本并产生真实模型请求。上述测试未打开手机、桌面或 Web 界面。
