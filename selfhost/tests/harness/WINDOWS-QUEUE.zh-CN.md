# Windows 原生执行器跨机领取 Linux 群任务

Windows 的审核员用原生 Codex CLI 0.172.0 领取了 Linux 自建服务里的真实群任务，续租一次，将匹配的随机回执写回同一群。Windows 使用本机模拟模型，Linux 调度者在派单后断开连接。两端只开放回环监听，现有 SSH 信任链提供正向转发。

| 观测点 | 结果 |
| --- | --- |
| 任务及房间 ID | `1c59e28c-fa70-4f70-a74e-3e87678e9a65` 与 `50e6b6cc-c532-4a1f-b424-187fac6ef0a6`，两端各自报告一致 |
| Windows 原生线程 | `01a22c92-1982-7300-8db1-ff38e0f47360`，模拟模型接到且只接到本次挑战 |
| Linux 群内回执 | `3d5f2b74-3309-4c49-9a93-a0db7e48cb14`，任务完成，共两条消息，包括首次派单与回复 |
| 授权与清理 | Windows 只得到一名伙伴、一个项目的测试令牌。群管理令牌留在 Linux。成功运行后两端临时目录已清理 |
| 平台边界 | Windows Python 使用 pywin32 311 校验私有 NTFS 权限及独占状态锁。此次的模型输出由回环模拟函数生成，原生 Windows 客户端、Linux 群聊队列和 SSH 均真实运行 |

在装有 Python、pywin32、OpenSSH、原生 codex.exe 的 Windows 上，从 fork 根运行。Linux 需要一个已授权的 SSH 别名、一份装好群聊依赖的解释器、一份当前版本 `selfhost/chat` 源码和允许写入的私有实验目录。`--remote-pythonpath` 可指定专门安装依赖的目录，依赖已在该解释器中时可传空字符串。

```powershell
python selfhost/tests/harness/windows_queue_e2e.py --ssh YOUR_SSH_ALIAS --codex C:/absolute/path/to/codex.exe --runner selfhost/runner/text_runner.py --local-lab C:/short/private/lab --remote-lab /absolute/linux/test --remote-chat /absolute/fork/selfhost/chat --remote-python /absolute/venv/bin/python --remote-pythonpath /absolute/extra-python-libs
```

Linux 测试脚本经 SSH 加密通道交给远端解释器，SQLite 数据和临时缓存在指定目录内创建。程序运行期间凭据只经已验证主机密钥的 SSH 通道传输。输出记录包含 OS、版本、任务号、会话号、回执号、续租次数、随机挑战以及清理结果。
