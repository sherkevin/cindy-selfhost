# 电脑批准手机登录

用户在已用邮箱登录的自建 Cindy 桌面端打开“远程控制 Cindy”。手机上的 Cindy 扫码申请登录，电脑显示申请设备，用户点允许后手机才能取得自己的登录会话。两个设备可分别退出。

```mermaid
sequenceDiagram
    actor Owner as 用户
    participant Desktop as 已登录的电脑
    participant Service as 自建身份服务
    participant Mobile as 手机
    Desktop->>Service: 申请两分钟有效的登录码
    Service-->>Desktop: 一次性扫码凭据
    Mobile->>Service: 认领并登记由本机生成的证明摘要
    Service-->>Desktop: 申请设备名称及平台
    Owner->>Desktop: 核对设备后允许或拒绝
    Desktop->>Service: 提交决定
    Mobile->>Service: 用本机保留的证明领取结果
    Service-->>Mobile: 允许时只签发一次个人会话
```

服务延用上游五个 HTTP 请求、二维码字段与 PKCE S256 摘要。数据库只保存扫码凭据及手机证明的摘要。发码设备退出或被管理员撤销时，未领取的码同步失效。个人邮箱登录后签发的新桌面会话可以出码。早期版本缺少设备类型记录，使用旧会话的电脑需要重新进行一次邮箱登录。已登录的手机或 Web 会话可以继续访问其已有数据。

自建桌面构建把二维码指向本区域自有来源的 `/device-sign-in/`。通过系统相机打开时，此页说明如何用已安装的应用继续。只提供站内说明，没有自动软件下载。Caddy 的这一路径不打开访问日志，不允许加载第三方内容，也不发送来源页面信息。自行使用其他代理时应避免记录带有一次性凭据的查询字符串。[自有 HTTPS 入口](../deploy/README.zh-CN.md)

## 实测记录

使用官方稳定版的桌面/移动身份 SDK 和真实二维码编解码，在单 IP 实验 HTTPS 入口执行。电脑账号经本地 SMTP 验证。第二个 SDK 在移动端角色下生成自己的证明并获得相同账号的独立会话。重复认领、未批准领取、另一设备尝试领取、拒绝、仅允许成功领取一次、刷新和独立退出均已检查。数据库回归覆盖到期、进程重启、同一用户另一台电脑无权批准，以及批准后撤销原桌面会话。

此次扫码步骤通过原版编解码传递数据。Redmi K70 摄像头、原生扫码页和跨区域安装包切换待实测。基于第三方身份的桌面回调仍待实现。[HTTPS 观察记录](../tests/edge-receipt.json) · [原版协议约定](https://github.com/makecindy/cindy/blob/v0.1.150/docs/dev-rules/protocol-compatibility/auth-signup-qr-login.md)
