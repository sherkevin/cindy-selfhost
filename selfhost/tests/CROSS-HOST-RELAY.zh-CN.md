# Windows 与 Linux 自建 AgentNet 中转实测

Windows 上的“审核员”通过 Linux 上的自建中转发出一条合成请求，Linux 上的“项目负责人”收到并回复，Windows 读回了相同编号的回执。两台计算机分别生成自己的密钥。审核员入网后获得普通成员权限。数据面使用上游 AgentNet 的认证 WebSocket，中间的 SSH 隧道只提供网络通道。

| 环节 | 实际运行结果 |
| --- | --- |
| Linux | Node v20.20.2 运行原版中转、签发成员证书，并运行项目负责人客户端 |
| Windows x64 | Node v24.13.0 运行原版审核员客户端，申请加入、领取证书、校验目录、发出请求并收回回复 |
| 审核员 → 负责人 | Windows 发出 162 字节密文，Linux 解密得到预期合成任务和编号 |
| 负责人 → 审核员 | Linux 发出 155 字节密文，Windows 解密，校验来源、文本及同一编号 |
| 样例关联编号 | `f50de387-b55e-4a0e-84d5-8e898ef08379`，每次运行重新生成 |
| 当次两端执行包 SHA-256 | `e7b5184cdd1822a065b71060b7285c55b180ed182ab92666e42104f014400acb`；运行前对上传的文件重新计算并核对 |
| 清理 | Windows 控制端已关闭两个客户端和 SSH 正向转发，确认 Linux 专属临时目录已删除 |

**复用范围。** 测试从 v0.1.150 提交 `49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815` 的 Git 对象直接提取三个软件包，再用原版 `startAgentNetRelay`、`AgentNetClient`、`createJoinRequest`、`approveJoin`、`pollJoin` 和加解密方法运行。试验驱动负责转交一次性配对资料与批准请求、构造消息、核对回执。业务消息与回执只经中转 WebSocket。中转只监听 Linux 的 `127.0.0.1`，Windows 的 SSH 入口只监听本机，UDP 关闭。[中转实现](https://github.com/makecindy/cindy/blob/49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815/packages/agent-net-relay/src/server.ts) · [客户端](https://github.com/makecindy/cindy/blob/49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815/packages/agent-net-relay/src/client.ts) · [配对及证书](https://github.com/makecindy/cindy/blob/49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815/packages/agent-net-relay/src/identity.ts)

**验收范围。** 本次角色由测试程序扮演。群聊同步、模型执行、云端负责人控制、断线重投、手机及桌面界面需要各自的验收记录。这里使用的 SSH 由 Windows 主动连向已有 SSH 通道的 Linux。Linux 仅有出站网络时，还需要单独验证两端主动连接一台可达的自建公网中转。

## 从 fork 根目录复跑

需要 Windows x64、Python 3.10+、Node、npm、Git 和 OpenSSH 客户端。Linux 需要 Python 3 和 Node 20.20.2 或兼容版本。准备一个已信任主机密钥、能无交互登录的 SSH 别名，以及一个已存在、允许写入的 Linux 项目目录。将下列两个占位值替换为自己的配置。

```powershell
$relayScratch = Join-Path $env:TEMP ("relay-interop-" + [guid]::NewGuid().ToString("N"))
npm install --prefix $relayScratch --ignore-scripts --no-fund --no-audit --no-package-lock jose@6.2.3 ws@8.21.1 esbuild@0.28.1
python selfhost/tests/cross_host_relay.py --upstream . --node-modules "$relayScratch/node_modules" --local-scratch $relayScratch --ssh-host YOUR_SSH_ALIAS --remote-project-dir /absolute/path/to/your/project
```

脚本使用随机回环端口。远端仅在提供的目录里创建权限为 0700 的随机子目录。测试结束即清理远端子目录及本机临时打包目录，依赖留在指定的本机目录中，可重复使用。标准输出给出两端操作系统、Node 版本、证书角色、收发字节数、关联编号及清理结果。测试身份私钥只驻留在各自进程内。
