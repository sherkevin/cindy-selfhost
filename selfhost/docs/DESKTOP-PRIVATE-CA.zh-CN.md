# Windows 自建桌面版的 HTTPS 证书

自建版本可以直接连接有受信任证书的公网域名或 IP。证书的 Subject Alternative Name 必须包含实际连接的域名或 IP。私有证书颁发机构也可使用。管理员把它的**公共 CA 证书**放入受控的只读文件，将绝对路径传给 `OPEN_CINDY_DESKTOP_CA_FILE`，并重启桌面程序。保管好 CA 私钥，客户端只需要公共证书。

只有构建时已指定的 CN、Global 或共享聊天 HTTPS 主机及其精确端口能使用这张 CA。桌面请求仍验证服务器身份、有效期及信任链，私有 CA 的 HTTP 客户端拒绝跳转。配置仅涉及启动清单、身份验证、自建服务 HTTP 接口及聊天 WSS。Windows、Android、浏览器和其他应用的证书库不受影响。网络管理员应另行准备 Web／Android 所需的受信证书。

## 从全新桌面资料验证

1. 从同一提交构建 Electron 的主进程、preload 与窗口，按自建配置生成各地区清单。在独立的测试用户／机器中为 HOME、appData、密钥和项目设置新的位置。
2. 用上游开发启动参数 `--isolated=native-acceptance`，让上游自行生成带 `-dev2-native-acceptance` 的新目录和独立的 CindyDev 身份。如需停止交易或定时任务，可用 `--passive`。同时设置任意 `XDT_USER_DATA_DIR` 会让上游把该目录识别为另一种共享模式，空目录可能拒绝首次写入用户。
3. 在窗口中输入预登记的测试邮箱，确认条款后收取一次性验证码，用新验证码登录。核对界面显示该测试用户，再打开测试群收发消息。保存去标识的接口状态、截图与时间。请勿发布验证码、证书私钥、本地数据库或原始应用日志。

## 自动验证

在已安装桌面依赖并可运行 OpenSSL 的项目根运行 `node --test selfhost/tests/private_ca.mjs`。Windows 可通过 `OPENSSL` 指定 OpenSSL 可执行文件。测试启动三个真实的本地 TLS 端口，使用即时生成的证书，覆盖正确证书与请求体、错误 IP、未知签发者、重定向拒绝、1 MiB 清单限制和不同来源／原版构建的系统传输。

2026-11-30 在 Windows 11 x64 上，独立构建的 Electron 42.11.12 完成自建清单发现、邮件登录，并在正式窗口显示测试用户。四组证书测试全部通过。Chromium 自带组件曾向测试拦截代理请求 `redirector.gvt1.com`，该请求被拒绝。此处验证的是上述服务的证书策略与桌面登录。分发包签名、Android 真机以及整机网络层控制需要分开验收。

在第二轮 Windows 11 原生 Electron 42.11.12 测试中，邮箱登录后从群输入框按 Enter 发送消息。合成审核员回信后 539 毫秒，原窗口已显示两条消息。中途测试网关重启，原生客户端重新建立了 WebSocket。用户退出后，服务器确认撤销登录，长连接关闭并回到邮箱登录页。此轮使用源码构建的原生窗口，测试回信由程序发送。安装程序及 Windows 系统级全流量另验。截图仅展示社区互操作测试中的上游界面。

[窗口与协议时间线](../tests/native-windows-evidence/native-window-trace.json) · [真实群窗口](../tests/native-windows-evidence/native-room-reply.png) · [退出后的窗口](../tests/native-windows-evidence/native-signed-out.png)

原生窗口第一次打开群时，资料刷新请求和伙伴资料更新分别 3 次和 2 次返回 HTTP 400。对照原版请求实现后，原生复测两个接口均返回 200。全新桌面资料重新登录后能读到先前的两条消息。测试中隔离代理拒绝了 Chromium 自身发往 `redirector.gvt1.com` 的两次请求。本记录区分应用成功的自建请求、被拦截的 Chromium 请求和全机出站。

自建服务使用本地身份记录刷新个人资料，伙伴主人可更新名称和内置头像。两个群显示同一个伙伴名称，房间消息仍各自保存。如需发布自定义 HTTPS 头像，管理员须配置确实自有的 `OPEN_CINDY_AVATAR_ORIGIN`，此验收未覆盖实际的公共图片上传服务。[原生接口复测](../tests/native-windows-evidence/native-profile-retest.json)
