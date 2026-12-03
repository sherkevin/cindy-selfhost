# D03-05｜验收报告

功能：模型目录、价格、上下文规格及辅助模型健康（M08）。

[PRD 和验收文档](https://ucnik4pxez5h.feishu.cn/docx/Ms7hdsP3Xoqympx2d50c7yNmnZg)

验收负责人：Aindy Chat 总控；日期：2026-12-03；候选 2488504bc91d0a849fe93d55f47e56de0034e56f；正式基线 517bc0f8。

## 原始验收标准及独立结果

| 验收条件 | 独立实际结果 | 结论 |
|---|---|---|
| 同名模型、覆盖优先级、价格来源 | 正常 preview-release init/start，经 Chromium 从可见 /models 入口登录，provider-one 同名模型显示 1.25/2.5 per_mtok、USD、user-override；provider-two 显示 3/4 per_mtok、currency unknown、upstream-provider-catalog；未知价格明确 unknown。 | 通过 |
| 上下文限制 | 同名两模型目录分别展示 1000/100 与 2000/200 上下文/输出；独立 metadata 38/38、engine 25/25 回归通过，含非法 effort 拒绝。 | 通过 |
| 辅助失败回退、适配动作 | 批准的显式链首个候选 MODEL_UNAVAILABLE，真实 DeepSeek 回退成功返回 M08_UI_OK，effort=low、fallback-lightest；独立 auxiliary 10/10。 | 通过 |
| 正常启动与权限 | 8 个浏览器步骤均通过，未配对 catalog/execute 两接口均返回403，无配置启动有明确引导；启动投影单测2/2。 | 通过 |

包兼容合同独立2/2通过，总控独立测试77/77，真实 Chromium 旅程 exit0。工程师候选包验证已提供，原版 preview.1 外部归档迁移跳过一项，未冒称完成独立更新功能。候选与正式 D04 基线祖先一致，快进整合不覆盖 D04。

独立证据：`/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/controller-review-03/followups-20261202/close-partials-20261203-0940/takeover-20261203-v11/parallel-review/model-checks.log`、`model-browser.json`、`model-browser.png`，各测试日志见同目录。实际模型及账号仅批准网关与合成测试配置。

## 结论

原矩阵 M08 明确的模型信息、路由健康入口及覆盖优先级、上下文限制、辅助回退、适配动作完整通过；随本次提交合入权威 selfhost 源码分支。专用产品 /models 页面是正常安装启动后可见入口；其他原版 Desktop 设置、插件、冷却提示、跨设备与多引擎、订阅池、正式安装制品发布等相邻功能不计入本次完成。
