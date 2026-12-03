# S07 Git 工作树闭环验收

固定 v0.1.150 原要求：一次性 Git 仓库，创建工作树、修改、审阅、合并或放弃，保护未提交数据。

- 真实浏览器候选 133dad6d：原版 Web 中的审阅入口展示 Git diff、来源、提交及审阅记录；拒绝/退修/通过、刷新恢复、第二账号拒绝、恶意 HTML 仅文本显示均通过。
- 原实际管理操作：manager CLI 完成真实快进合并与放弃，普通 reviewer 不可越权合并/放弃；相关脏文件保护、无关暂存及未跟踪数据保持。
- 总控集成补充：数据库写事务内重新读取交付状态、提交版本、审核凭据及 Web 群成员权限，防止网页检查至写入间的撤权竞争。原4个真实 Git 用例全部通过；新增撤权/恢复/审核授权撤销用例在修正测试夹具的事务边界后通过（总计5项）。
- 发布包 v4 运行合同必须包含 Host 审阅适配器；新增适配器必须进入新包运行清单。离线资产附包候选独立保留（真实配对409未通过），不随本次稳定版发布。

原生浏览器审阅使用普通合成账号会话；管理者合并/放弃是明确授权的 CLI 入口，不向浏览器暴露 manager 令牌。真实浏览器登录及独立资产运行是另一个发布门禁；完整产品的桌面端/跨机/耐久验收不由本条替代。

证据：VIP `controller-review-03/followups-20261202/hourly-20261203-09-review/{s07-turn021-receipt.json,worktree-security.json,worktree-manager.json,worktree-review-browser.json}`；总控 `close-partials-20261203-0940/batch-20261203-1031/logs/{worktree.log,worktree-r2.log,contracts.log}`，测试集成源码 b900bcb8、0ee8d4af，原始失败夹具保留。
