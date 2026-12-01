# 从群聊交付实际项目文件

项目管理员可以给一个群开通文件交付。Codex 负责人通过现有招募流程挑选角色。获准的 Claude Code 伙伴可以读取指定文件、写下一版或运行固定验收。群外的项目负责人使用项目读者凭据即可取回文件、旧版本和操作记录。

| 角色 | 示例权限 |
| --- | --- |
| 产品经理 | 阅读项目文件，写需求文档 |
| 实施工程师 | 阅读项目文件，写网页 |
| UI 设计师 | 阅读项目文件，写样式表 |
| 独立审核员 | 阅读产物、运行固定检查、写审核记录。不能改网页或样式表 |
| 群外负责人 | 读取当前文件、指定版本、每次工具调用及检查结果 |

## 复用的部分

继续使用现有的角色模板、按项目和群授权的执行凭据、任务租约、跨机出站接单、每群独立的助手会话和群外项目授权。Cindy 桌面端已经会给项目记录工作目录，也能把回复中引用的授权文件交给原有附件上传流程。自建版补上的是跨主机角色共同编辑时的文件授权、版本和审计。聊天附件可以继续使用现有的自有对象存储。[上游工作目录](https://github.com/makecindy/cindy/blob/v0.1.150/apps/desktop/src/main/maker-ipc/chatServerWorkspaces.ts) · [上游回复文件](https://github.com/makecindy/cindy/blob/v0.1.150/apps/desktop/src/main/maker-ipc/chatServerReplyFiles.ts)

Claude Code 通过原生 MCP 接入文件工具。MCP 是让模型客户端调用外部工具的公开协议。程序使用一个任务专属的本机通道，只连接该次任务的四个文件动作。原生 shell、内置文件工具和其他 MCP 保持关闭。项目凭据由执行器持有。上游 Claude 适配器支持查询原生 MCP 工具状态。[上游适配器](https://github.com/makecindy/cindy/blob/v0.1.150/packages/maker-core/src/agents/claude-code/native-tool-catalog.ts) · [Claude Code 命令行](https://code.claude.com/docs/en/cli-reference) · [MCP 工具协议](https://modelcontextprotocol.io/specification/2025-06-18/server/tools)

## 给一个群开通

先用现有控制接口创建项目、群和可招募的 Claude Code 角色模板。在服务端为该群新建一个空目录，要求 Linux/POSIX、服务账号所有、权限为 `0700`，并确保它和数据库都在项目磁盘上。不同群使用不同目录。

以下示例允许实施工程师读写交接记录，审核员只读并检查。角色键要对应管理员事先登记的招募模板。

```json
{
  "files": ["handoff.md"],
  "roles": {
    "engineering": {"read": ["handoff.md"], "write": ["handoff.md"], "check": false},
    "review": {"read": ["handoff.md"], "write": [], "check": true}
  },
  "checks": [{"name": "含下一步", "file": "handoff.md", "contains": "下一步"}]
}
```

在 fork 根目录运行本地管理命令。路径、项目 ID 和群 ID 来自自己的部署。

```sh
python selfhost/chat/delivery.py --db "$DB" --project "$PROJECT_ID" --room "$ROOM_ID" \
  --directory "$EMPTY_PRIVATE_DIRECTORY" --manifest "$MANIFEST_JSON"
```

在允许操作文件的每个执行主机本地角色配置中设置 `"project_files": true`。省略时仍走文字执行。群聊内容不能开启此开关、修改根目录、增加模型地址或授予可执行命令。撤销主机/模板或移出群后，原凭据/租约不能再操作文件。

## 使用和复核

- **查看范围**。伙伴可调用 `list_files`，返回它在该群能看到哪些文件、能否写入及文件是否存在。
- **保存修改**。`read_file` 返回文本和 SHA-256 内容校验值。`write_file` 需要传入实际读取的上一版校验值。新建文件使用 `null`。如果另一位伙伴已改动，客户端必须重读。成功回执含新校验值与版本号。
- **运行固定检查**。`check_delivery` 按群管理员登记的规则逐项返回结果、被检查的文件版本和失败原因。提供必含内容、必须包含与禁止出现的文本组合（`mustContain` / `mustOmit`，每组最多 16 条）、受限静态 HTML 和本地 CSS 检查。它们在服务器上读取内容，不执行工程文件、脚本、构建命令或模型生成的测试。
- **取回交付物**。使用具备项目权限的 `reader`、`reviewer` 或 `manager` 凭据。将其保存在只允许本地当前账号读取的文件。导出目录须是新的路径。文件校验值核对完成后，导出器写入 `.delivery/receipt.json`，包含当时的版本和操作顺序。

```sh
python selfhost/runner/export_delivery.py --url "$SERVICE_URL" --project "$PROJECT_ID" \
  --room "$ROOM_ID" --token-file "$PRIVATE_READER_TOKEN_FILE" --out "$NEW_DESTINATION"
```

群外程序可以直接使用带 Bearer 凭据的 `GET /selfhost/v1/projects/{project}/rooms/{room}/delivery`。每页附最多 100 条回执，通过 `?after={nextAfter}` 翻页。每条回执对应具体任务、伙伴和动作。给定该群实际已写入过的文件名及校验值，可通过 `GET /selfhost/v1/projects/{project}/rooms/{room}/delivery/{name}/{sha256}` 取回那个版本。HTTP 返回 JSON；文件会在操作员显式导出后写到本地。

## 适用范围

该版本支持每群最多 16 个列名的 UTF-8 文件，每个不超过 32 KiB，每个最多 64 个不同版本更新，每群最多 4,096 条工具回执。文件名限小写英文、数字、连字符、下划线及 `.txt`、`.md`、`.html`、`.css`、`.json` 后缀。模型调用、角色的读写范围和检查权限由不同环节独立校验。文件和 SQLite 数据库须一同备份。服务进程崩溃时可能留下尚未被数据库引用的临时文件。

这里交付小型网页和文字项目。读取任意已有源码库、编译代码、执行工程自定义测试、下载依赖、更改 Windows 主机文件，以及在原生桌面或手机内浏览新增审计页面均不在这次切片内。现有队列的单条自动转交链上限为 12；实际项目耗时和链深分别记录。

## 验收用例

在隔离的 Linux 项目目录中提供两种经授权的原生 CLI 路径和自有模型设置。下面的命令会实际调用模型，并在新目录中写出值班交接网页及验收回执。

```sh
python selfhost/tests/harness/delivery_e2e.py --dir "$PRIVATE_TEST_DIR" \
  --output "$NEW_DELIVERY_DIR" --claude "$CLAUDE_BINARY" --codex "$CODEX_BINARY" \
  --settings "$APPROVED_SETTINGS_FILE" --model "$APPROVED_MODEL"
```

该用例有意让工程师先交两个班次，以观察审核员能否通过真实文件发现缺少第三班、退回修改、再验收。真实模型的写作、工具调用、文件字节和校验值来自实际执行。无模型环境可以在 `selfhost/chat` 目录运行 `python -m unittest -v test_delivery`，验证两个版本、一致性、路径和角色限制、过期租约、群外读取及内容校验；这组测试不代表真实模型验收。

本次 Linux 自有模型验收完成 11 次真实模型任务，群外程序导出 4 份文件。第一次耗时 194.3 秒，第二次耗时 144.9 秒。第二轮共 26 次文件工具调用，首次审核 7/8，工程师补上待命班次后审核 8/8。Windows Chrome 以 1280 和 390 像素宽打开导出网页，三个班次均可见，全程没有 HTTP 请求。本例所有角色运行于 Linux。上述耗时包含等待和存储时间。

[导出文件与证据](../tests/harness/shift-board/) · [审核记录与文件校验值](../tests/harness/shift-board/acceptance.json) · [宽屏截图](../tests/harness/shift-board/desktop.png) · [窄屏截图](../tests/harness/shift-board/narrow.png)
