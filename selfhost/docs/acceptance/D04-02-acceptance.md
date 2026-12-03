# D04-02｜验收报告

功能：历史、搜索、导入和导出（原矩阵 S09）

对应 [PRD 和验收文档](https://ucnik4pxez5h.feishu.cn/docx/PcHUdSBx8oG8sexBU0DcVvMwnge)。

验收负责人：Aindy Chat 总控；日期：2026-12-03；候选：`c30062ac74fdab74266b8bdab8974b79cbea1d41`；集成基线：`738be36507697305fdc0830c92ca4a34ba2eb049`。

## 验收标准与实际结果

| 原验收标准 | 实际证据与结果 | 判定 |
|---|---|---|
| 两段测试对话含附件导出导入 | 原版 Web 两个 .cshare 包导入，4 条消息、5 个附件；5/5 字节与 SHA-256 一致；工程师原版真实浏览器/SeaweedFS 证据：`ui-final-result.json` | 通过 |
| 按词查找并跨用户隔离 | owner 可搜索两段 NOTE-A；guest 命中 0、跨账号导出 NOT_FOUND；工程师原版真实浏览器/SeaweedFS 证据：`ui-search.json` | 通过 |
| 失败、重复、并发导入及撤权 | 关联失败/重试/重复/并发和撤权证据；所有被审计 linked 媒体均有消息引用，孤儿数 0；工程师原版真实浏览器/SeaweedFS 证据：`g2-orphan-final.json、link-retry-orphans.json、revoke-import-orphans.json` | 通过 |

## 总控独立复核与集成回归

- 使用工程师同款 Node v24.23.0，独立执行 `node --import tsx --test apps/host/src/web-shim.test.mjs apps/host/src/server.test.mjs apps/host/src/selfhost-web-history.test.mjs`：64/64，exit 0。
- 在正式基线与候选的隔离合并树执行 `node --test apps/host/src/selfhost-web-history.test.mjs`：9/9，exit 0，包含最后一次异步关联后撤权、已有计划重复导入、late-plan 反例。
- 在合并树执行 `python selfhost/tests/media_link.py`：错误 operation 409、owner 200、outsider 403，linked=1，exit 0。
- 合并涉及 13 个任务范围文件，逐文件比较与候选一致，未回退正式耐久修复、模型适配或离线附包校验。
- 独立回读并校验原版 Web 浏览器及 SeaweedFS 证据：PDF 实际文件哈希、撤权 HTTP 状态、媒体浏览器 passed、孤儿审计；非伪 UI。

独立日志：`/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/controller-review-03/followups-20261202/close-partials-20261203-0940/takeover-20261203-v11/history-independent.log`、`history-integrated-tests.log`、`media-link-integrated.log`。原始真实浏览器证据目录：`/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/jobs/task-ui/turn-024-media`。

## 总体验收结论

本行原始功能验收条件通过；随本次非强制合并提交进入权威 selfhost 源码分支。原版浏览器端到端证据来自同代码候选，总控未重复启动全套 SeaweedFS 原版浏览器旅程；总控独立复验范围为真实证据、字节核对、权限/事务回归及合并差异。此结论不代表新版本制品已发布、原生桌面完整对标或物理跨机通过。
