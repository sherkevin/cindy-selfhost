# 从群外通过 HTTPS 管理项目

项目负责人可以在另一台机器上用 MCP 接入自己的群服务。负责人登录自有身份服务，批准客户端读取、派单或审核项目。群后台独立保存任务。这里使用 MCP 官方 SDK 的 Streamable HTTP 传输，与本机版共用 11 个工具。[本机版和工具说明](README.zh-CN.md) · [MCP 授权标准](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization)

```mermaid
sequenceDiagram
    actor Owner as 群外负责人
    participant Client as MCP 客户端
    participant IdP as 自有登录服务
    participant Bridge as 自有项目管理入口
    participant Chat as 自有群服务
    Owner->>Client: 打开项目
    Client->>Bridge: 发现身份服务与权限
    Owner->>IdP: 登录并批准本次权限
    IdP-->>Client: 发放限定用途的短期令牌
    Client->>Bridge: 建群、派单或查状态
    Bridge->>Chat: 使用此人、此客户端绑定的项目凭据
    Chat-->>Client: 通过管理入口返回群内进展
```

### 提供入口

在本目录安装锁定的依赖，运行 `npm ci --omit=dev --ignore-scripts`。设置 `CINDY_MCP_CONFIG` 为受限配置文件的绝对路径，再运行 `node remote.mjs`。默认监听 `127.0.0.1:3087`，可通过 `CINDY_MCP_PORT` 改端口。由自有 HTTPS 反向代理只转发 `/mcp` 和 `/.well-known/oauth-protected-resource/mcp`，保留请求原始 `Host`。客户和身份服务须信任证书。公网 IP 可以作为 HTTPS 地址，证书需涵盖该 IP，且客户端和身份服务均能到达它。仅有内网地址的执行机可继续向公网群服务主动连接。

以下配置为结构样例。每个已批准的「登录账号 + 客户端」绑定一个项目。项目凭据由群服务管理员签发，保存在入口主机的私有文件中。不同外部负责人使用不同的项目凭据，以区分审核人。[项目凭据创建、角色和撤销](../chat/SUPERVISOR.md)

```json
{
  "issuer": "https://login.example.test/realms/projects",
  "jwks": "https://login.example.test/realms/projects/protocol/openid-connect/certs",
  "resource": "https://control.example.test/mcp",
  "chatOrigin": "https://chat.example.test",
  "bindings": [
    {
      "subject": "account-id-from-the-issuer",
      "clientId": "project-supervisor",
      "project": "12345678-1234-4234-9234-123456789abc",
      "scopes": ["project.read", "project.manage", "project.review"],
      "grantFile": "/private/project-supervisor.grant"
    }
  ]
}
```

### 配置自有身份服务

在身份服务注册一个授权码客户端，登记客户端提供的准确回调地址，启用 PKCE S256。授权服务签发符合 RFC 9068 的访问令牌。入口校验签名、固定签发者、资源完整地址、有效期、登录账号、客户端和权限。验签公钥从已配置签发者同源的 JWKS 地址读取。支持 RS256 和 ES256，令牌有效年龄上限一小时。令牌仅传入管理入口，群服务单独检查项目凭据及其角色。[访问令牌规范](https://www.rfc-editor.org/rfc/rfc9068.html) · [ChatGPT 插件的授权流程](https://developers.openai.com/plugins/build/auth)

| 权限 | 允许的操作 |
| --- | --- |
| `project.read` | 列出伙伴、群、任务，读取群消息和审核记录。每个账号至少需要读取权限。 |
| `project.manage` | 在上述范围内建群、向成员派单。群服务对应的凭据须具备 manager 角色。 |
| `project.review` | 提交验收、退回或拒绝记录。群服务凭据须是 reviewer 或 manager。 |

删除本地绑定并重启管理入口可停止该授权映射。在群服务撤销项目凭据可立即阻止已签发的登录令牌继续操作项目。

**已验证的开源登录服务为 Keycloak 26.8.2。** 给专用客户端开启标准授权码流程、用户同意和 S256。其高级配置启用 `access.token.header.type.rfc9068`。配置专用客户端作用域、资源地址的 audience 映射、账号 ID 的 subject 映射及本客户端固定值的 `client_id` 声明。客户端准确登记回调地址。自建部署需保存 Keycloak 自己的数据库、密钥和 HTTPS 配置。实验的账号和临时数据库每次重新创建。[可复核的客户端和声明映射](../tests/keycloak_mcp.py) · [Keycloak 的访问令牌类型设置](https://www.keycloak.org/2025/04/keycloak-2620-released)

### 独立复测

从 fork 根目录，安装聊天服务的 Python 依赖、Playwright、Chrome（或 Chromium）、OpenSSL，在 MCP 目录安装含开发依赖的 npm 包，然后运行 `python selfhost/tests/remote_mcp.py`。系统未配置命令路径时可传入 `--openssl` 和 `--chrome`。

实验在回环 HTTPS 中使用 Chrome、MIT 许可的 oidc-provider 和官方 MCP 客户端。浏览器完成登录及同意，SDK 使用授权码与 S256 验证码换取令牌。两个独立项目用于验证隔离。实测管理端发现 11 个工具，建群、派单、阅读群消息并留下独立的退回记录。另测试错误签发者、资源、超时、令牌类型、绑定密钥的令牌、客户端、账号、网页来源、两层权限和跨项目读取。实验身份服务的演示登录与临时数据仅供验收。公网 ChatGPT 工作区真实授权及调用另行验收。[完整复跑入口](../tests/remote_mcp.py) · [身份服务源码](https://github.com/panva/node-oidc-provider)

第二次验收使用真实 Keycloak 产品、真实密码登录页面及同意页面。通过浏览器授权后同样发现 11 个工具，建群、派单与独立审核均成功。两个实验的网关、群服务、浏览器和身份服务均在 Windows 的回环 HTTPS 上运行。要复跑，在上面的命令后加 `--keycloak /path/to/keycloak-26.8.2.zip --java /path/to/java --scratch /path/to/isolated-directory`。测试先核对发行包 SHA-256 为 `321ffee62ec28fab18fe885d8cd62cc814edce72a35cd062dc81b504c1a406b3`。[官方发行包](https://github.com/keycloak/keycloak/releases/tag/26.8.2)
