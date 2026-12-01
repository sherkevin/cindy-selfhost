# 伙伴的主力电脑

一个伙伴只在它的主力电脑上运行。服务端保存的是「哪台电脑」，不保存那台电脑上的文件、模型连接或凭证。手机和别的电脑是入口，不是运行位置。

| 你要做的事 | 请求 | 结果 |
| --- | --- | --- |
| 第一次登记（主力电脑还空着） | `PATCH /v1/actors/{id}`，`{"homeDeviceId":"laptop","expectedHomeDeviceId":null}` | `{"homeDeviceId":"laptop"}` |
| 主动迁到另一台电脑 | 带上你看到的当前值：`expectedHomeDeviceId: "laptop"`，`homeDeviceId: "desktop"` | 换成新值，旧电脑之后的写入被拒 |
| 别人先到了 | 同上，但当前值已经变了 | `409`，`error.code` 为 `HOME_DEVICE_CONFLICT`，`error.details.homeDeviceId` 告诉你现在是谁 |
| 收回（删除本机副本） | `{"disabled":true,"homeDeviceId":"laptop","expectedHomeDeviceId":"laptop"}` | 伙伴标记为已收回，之后用它的身份写任何东西都返回 `403 ACTOR_DISABLED` |
| 让出（主力电脑退役） | `homeDeviceId: null`，并带上当前值 | 重新变回空，下一台来登记的电脑拿到它 |

只有该伙伴所属账号能改它，且对象必须是 `bot`；改自然人或其他账号的伙伴一律 `403 ACTOR_NOT_OWNED`。`homeDeviceId` 和 `disabled` 同时出现在 `/me` 与 `/actors` 的返回里。

### 为什么是比较并设置

两台电脑同时启动，各自读到「这个伙伴还没登记主力电脑」，然后一起写入。谁都不该赢得毫无代价：后到的那台会拿到 `409` 和先到者的编号，按原版客户端的处理方式接受这个结果，而不是覆盖掉对方再报告成功。迁移和收回用同一条规则，所以一台已经失去这个伙伴的拷贝，既不能把它迁走，也不能把它收回。

登记、迁移、收回都不进幂等回执表。同一份请求重复到达时会重新做一次比较，而不是把上一次的结果原样回放——否则第二次请求会显示成功，而实际状态早就变了。

### 兼容的客户端形态

固定 v0.1.150 的三处调用都已核对：`apps/desktop/src/main/companion-cloud/homes.ts` 的首次登记（`expectedHomeDeviceId: null`）、`runtime.ts` 的迁移与收回（收回时带 `disabled: true`）、`apps/mobile/src/chat/chatServerClient.ts` 的 `setHome` 读取 `homeDeviceId` 与 `error.details`。桌面端自己的模拟实现 `uiMock.ts` 用的是同一条判据：期望值与当前值不同即冲突。

### 数据库

`actors` 增加 `home_device`（文本，可空）和 `disabled`（整数，默认 0）。旧库在启动时就地补列，不重建、不丢数据。写入语句改为显式列名，避免列顺序变化把值写错位置。

### 边界

- 服务端核对的是**账号对伙伴的归属**，不核对 `homeDeviceId` 这个字符串是否真的来自那台设备。设备身份要等 device-link 配对接上以后才能验证；在那之前，任何持有该账号令牌的客户端都能声称自己是某台设备。
- `companionHome` 仍然默认关闭。主力电脑只是「哪台电脑运行」的登记，配套的资料快照上传、模型与能力配置迁移、定时任务在主力电脑继续执行都还没有实现。
- 收回只挡住这个伙伴自己写入。它作为群成员的历史、被点名后产生的执行请求等下游行为属于后续切片。

### 证据

专项 10 项，全部通过：空位登记、重复登记幂等、竞争失败者拿到赢家、主动迁移后旧值被拒、让出后重新可登记、跨账号与自然人拒绝、字段形状拒绝、收回走同一比较、收回后写入被拒、旧库就地补列。联合回归 **17 模块 / 90 项全部通过，0 失败、0 跳过**。[机器可读结果](../tests/companion-home-20261201.json)

复跑：安装 `requirements-invitations.txt`，在 `selfhost/chat` 执行 `python -m unittest -v test_companion_home`。测试使用独立临时数据库、回环 HTTP 和合成账号；不代表原生界面、真机配对、公网部署或真实模型行为，不升级 80 项综合验收表。
