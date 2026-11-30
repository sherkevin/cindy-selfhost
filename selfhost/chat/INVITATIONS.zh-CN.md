# 通过自己的链接邀请其他账号进群

群主可以通过自有 HTTPS 分享站生成邀请。拿到链接的人能看到群名、邀请账号和成员摘要，登录后预览并确认加入。一个有效链接可邀请多人，群主可以单独撤销它。原版移动端的邀请、解析、接受、撤销和群设置模块均已连到自建服务。[上游链接及权限约定](https://github.com/makecindy/cindy/blob/v0.1.150/docs/dev-rules/protocol-compatibility/bot-group-invite-public-link.md)

### 配置

安装 `python -m pip install -r selfhost/chat/requirements-invitations.txt`。在独立的私有配置目录新建密钥文件，写入 32 个安全随机字节的标准 Base64 编码。在 Linux 上可执行以下命令，目标文件应为一个尚未使用的新路径。保存后备份密钥和对应数据库，既有链接需要同一把密钥解密。

```sh
umask 077
python -c "import base64, secrets, sys; f=open(sys.argv[1],'x'); f.write(base64.b64encode(secrets.token_bytes(32)).decode()); f.close()" /private/invite-share.key
```

| 服务变量 | 内容 |
| --- | --- |
| `OPEN_CINDY_SHARE_KEY_FILE` | 上述私有密钥文件的绝对路径。 |
| `OPEN_CINDY_SHARE_GLOBAL` | 海外版分享站 HTTPS 来源，例如 `https://groups.example.test`。只提供国内版时可省略。 |
| `OPEN_CINDY_SHARE_CN` | 国内版分享站 HTTPS 来源。每个站点对应一个区域；只使用一个公网 IP 时，可以用两个独立 TLS 端口，也可只启用所需区域。 |
| `OPEN_CINDY_AUTH_REGION` | 本群服务接受的账号区域，默认 `global`。 |

客户端的 `shareBaseUrl` 填写与所在区域构建配置一致的自有来源，保留原始 Host。分享站需要 `/api/shares`、`/api/chat-invites/`、`/chat-invite/` 与 `/invite-assets/`，聊天 API 仍在 `/v1/`。分享地址只含 32 位不透明编号。群令牌采用 AES-256-GCM 加密存储。匿名取口令在 POST 正文响应中交付，在客户端打开的网页里仅存于内存。反向代理的访问日志也应省略邀请编号、请求体及认证头。

“允许所有成员邀请朋友”默认关闭。群主或管理员可在群设置中使用当前版本号开启，普通成员可生成自己的邀请，不能撤销其他成员的邀请。关闭后普通成员生成的邀请不能通过群聊预览或加入。撤销一条邀请保留已经加入群的成员资格。移除成员后，读取已发或新发的消息都会被拒绝。

### 实测

隔离环境启动一个 HTTPS 群服务与分享站，创建三个账号、两个群和两名伙伴。两位访客通过同一个链接主动加入其中一群，另一群仍不可读。一位访客用原版移动聊天模块发消息，房主读到同一条消息。成员邀请开关往返生效，重复请求返回相同结果。移除成员后，原消息历史和新消息详情均拒绝读取。撤销原分享后，匿名取口令、网页和重新加入都失败，已加入的另一位成员仍可读。

Chrome 实际打开自建 HTTPS 邀请页，看到正确群名、邀请人、成员数和可操作的“Open Cindy”按钮。原手机聊天和邀请模块在 Node 中运行。原生系统唤起、拍照扫码和手机界面仍待相应客户端验收。

从 fork 根目录安装浏览器测试依赖 Playwright、Chromium 或 Chrome，并运行：

```sh
python selfhost/tests/upstream_invites.py --upstream . --esbuild /path/to/esbuild --openssl /path/to/openssl --chrome /path/to/chrome
```
