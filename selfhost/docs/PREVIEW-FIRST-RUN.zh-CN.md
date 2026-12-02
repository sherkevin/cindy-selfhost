# 首次运行：从安装到第一个群和伙伴

这是现有**后备 Web**（`preview-ui.html`）的普通用户操作顺序。它不是原版 v0.1.150 renderer；原版 renderer 的预构建条件见
[`PREVIEW-PACKAGE.zh-CN.md`](PREVIEW-PACKAGE.zh-CN.md)。

## 1. 安装和启动

先按 [`PREVIEW-PACKAGE.zh-CN.md`](PREVIEW-PACKAGE.zh-CN.md) 安装 preview.2 包，并准备 Python 3.11+、Node 18+ 和
`selfhost/chat/requirements.txt`。代码目录与 profile 数据目录分开：

```sh
python selfhost/deploy/preview_package.py install \
  --archive /path/on/data3/aindy-browser-preview-0.1.0-preview.2.tar.gz \
  --root /path/on/data3/preview-pkg

python /path/on/data3/preview-pkg/current/selfhost/deploy/preview-release.py init \
  --data-dir /path/on/data3/preview-profile \
  --name "你的名字" --port 46181 --ui-port 46182

python /path/on/data3/preview-pkg/current/selfhost/deploy/preview-release.py start \
  --data-dir /path/on/data3/preview-profile
```

`init` 只在空目录创建**一个**本地账号；对已有 profile 再次执行会拒绝，不会清空群、伙伴或任务。已有账号直接执行 `start` 即可。

`start` 会给出本次后备 Web 地址（回环端口）和一次性的**配对码**。配对码只用于本机页面登录；重新 `start` 会生成新码，不要把码写进工单、日志或聊天。页面自身不会打印或持久化配对码。

## 2. 登录

打开 `start` 输出的后备 Web 地址，把**本次**配对码粘贴到“首次连接本机预览”框并点击登录。登录只读取当前 profile 的本地账号；退出登录不会删除群或伙伴。错误配对码会被拒绝，不会创建新账号。

## 3. 按页面顶部引导完成第一个群

登录后页面顶部显示四步引导：

1. **登录本地账号**：成功后自动打勾。
2. **添加至少一个伙伴**：在左侧“伙伴”输入名称（例如“工程师 A”），点击“添加伙伴”。测试模式创建本地合成伙伴；真实模式创建/热添加已配置的真实伙伴。
3. **创建群并勾选伙伴**：在“群”下输入群名，勾选刚添加的伙伴，点击“建群”。
4. **发送合成任务**：在群消息输入框**显式勾选伙伴**，输入一条测试任务（例如“合成启动任务”），点击“发送”。只有当前账号在该群发出的消息、且消息明确选择了伙伴、并由后端形成真实任务记录时，这一步才会打勾；普通群聊（未选伙伴）和空伙伴群不会推进。测试模式随后可在右侧“当前群的任务”点击“领取”和“完成”，输入完成文本；完成后消息会出现在时间线。真实模式由本地 runner 自动领取，不显示手工完成按钮。

引导会随当前选中的群和真实任务记录推进；空伙伴/空群会显示下一步提示。切换群或刷新页面后，引导按当前群重新计算，不会把手动聊天或另一个群的任务算作本群完成。创建群或添加伙伴后无需刷新页面。

## 4. 重启和状态保留

停止：

```sh
python /path/on/data3/preview-pkg/current/selfhost/deploy/preview-release.py stop \
  --data-dir /path/on/data3/preview-profile
```

再次 `start` 并使用新的配对码登录，原账号、伙伴、群、消息和已完成任务仍在。页面顶部引导会显示“首个群和伙伴已就绪”。重复 `init` 会被拒绝，不会重置已有数据。

## 5. 失败、断线和权限

- **配对失败**：确认使用本次 `start` 的配对码；重新 `start` 后旧码失效。错误码不会创建账号。
- **网络/后端短断**：群刷新失败会在页面显示错误；后端恢复后重新选择群即可，不会删除本地数据。
- **权限拒绝**：只允许选择当前群里的伙伴；后端拒绝的参与者或操作会显示错误，页面不会把它当作成功。
- **账号隔离**：不同 `--data-dir` 是不同本地账号和数据库；不要共用同一个 profile 跑两个账号。另一个 profile 的群不会出现在当前账号。
- **真实模型**：`init --real` 只使用操作员已授权的网关/模型；没有真实网关或合成测试条件时使用默认测试模式，不把模拟结果当作真实模型验收。

后续 history/import 模块的打包依赖检查见[依赖检查方案](PREVIEW-DEPENDENCIES.zh-CN.md)。

## 6. 范围与限制

本页面是现有后备 Web，不修改原版 renderer，也不启动 Docker、公网端口或外部模型。原版 Web 需要完整 monorepo 的预构建 renderer、`node_modules/tsx`、Node 18+ 和 openssl；本指南只覆盖后备入口。真实双机、设备文件和用量账本的运行还需要操作员环境中的外部 Node 依赖。
