# 群聊附件保存在自己的对象存储

原版手机聊天模块可以发文件、发送带附件的消息、生成下载地址和读取文件。群服务验证身份和成员资格，字节由自有的 S3 兼容存储保管。已在 Windows 的独立环境里与 Apache-2.0 的 SeaweedFS 4.56 实际互通。[上游上传调用](https://github.com/makecindy/cindy/blob/v0.1.150/apps/mobile/src/chat/chatServerUpload.ts) · [SeaweedFS 的 S3 接口](https://github.com/seaweedfs/seaweedfs/wiki/Amazon-S3-API)

## 配置

在自有存储中创建一个专用私有桶，启用对象版本控制，保留已发群消息所引用的版本。群服务使用独立存储身份，限定在该桶的 `cindy-chat/v1/` 前缀。上传使用 PutObject，读取使用 HeadObject/GetObject/GetObjectVersion。要清理旧版本还需 ListBucketVersions 和 DeleteObjectVersion。存储侧应设置实际磁盘容量限制。[S3 版本控制](https://docs.aws.amazon.com/AmazonS3/latest/userguide/Versioning.html)

安装 `python -m pip install -r selfhost/chat/requirements-media.txt`，将下表的变量交给运行群服务的进程。管理凭据仅在服务端使用。

| 变量 | 用途 |
| --- | --- |
| `OPEN_CINDY_S3_ENDPOINT` | 客户端和群服务都能到达的自有 HTTPS 存储入口。 |
| `OPEN_CINDY_S3_BUCKET` | 已启用版本控制的私有桶名。 |
| `OPEN_CINDY_S3_ACCESS_KEY`、`OPEN_CINDY_S3_SECRET_KEY` | 专用存储身份的一对凭据。 |
| `OPEN_CINDY_S3_REGION` | S3 签名区域，默认 `us-east-1`。 |
| `OPEN_CINDY_MEDIA_BASE` | 客户端可访问的自有群服务 HTTPS 基址，允许部署路径前缀。 |
| `OPEN_CINDY_S3_CA_FILE` | 可选，自有证书颁发机构的 PEM 文件。 |
| `OPEN_CINDY_MEDIA_QUOTA_BYTES` | 已发和有效预留附件的逻辑容量，默认 2 GiB。 |

单个附件最多 100 MiB，与上游移动上传器相同。预留上传地址在 15 分钟内有效，已上传的附件须在预留后的 24 小时内首次发到群里。服务记录封存时的 S3 版本号，随后对同一预留上传地址的重复写入不会更改已发出的文件。下载链接有效期 60 秒，每次打开都核查原成员仍在群内。图片预览对受支持的栅格格式返回原图，其他类型作为文件下载。专用缩略图、移动系统缓存和真机预览仍待验。

定期用服务配置和同一个数据库执行 `python selfhost/chat/media.py --db /path/to/chat.sqlite` 查看可回收的版本数。确认配置后加 `--apply` 可清理过期未关联的版本及已关联对象的非封存版本。首次运行可先在隔离桶复核统计。清理保留小型数据库记录以处理迟到的上传。

## 实测范围

测试启动独立的 SeaweedFS、群服务、自签回环 HTTPS 证书及真实的上游移动上传和消息模块。合成附件 41 字节，下载 SHA-256 为 `32261210727e426fecb9d6c65b9486e005fa1ddcdae3290a3ccc5bdb089a199a`。第二个成员下载原件成功，范围读取返回 206，用同一预留链接覆盖存储后仍读回原件。移除成员后，其原有下载链接返回 403。清理时实际删除一个多余版本，并保留封存版本。上游模块运行于 Node，移动 UI 和缓存有独立的验收项。

在安装了 Node、esbuild、OpenSSL 与上述 Python 依赖后，从 fork 根目录执行。传入已存在的专用临时目录。Windows 可使用 `--openssl` 和 `--esbuild` 传入各自可执行文件的绝对路径。[SeaweedFS 4.56 发布页](https://github.com/seaweedfs/seaweedfs/releases/tag/4.56)

```sh
python selfhost/tests/upstream_media.py --upstream . --scratch /path/to/test-dir --weed /path/to/weed
```

## 2026-12-01 C05 双独立真人账号验收

固定原版 v0.1.150 移动上传、发送、媒体和邀请模块接入真实隔离 HTTPS、SQLite 和 SeaweedFS 4.56。两个独立合成真人账号、两个群；原版客户端发送 41 字节文本与 75 字节有效 2×2 RGB PNG，另一账号通过真实邀请入群后下载，两者字节及 SHA-256 均匹配。图片为 inline 原图，文件为 attachment；范围下载 206。入群前拒绝；移除后旧下载链接及新取链接请求均拒绝，跨群媒体 ID 拒绝，原上传者仍可读取。重复写入不改变已封存版本；真实清理一个多余版本，两个封存对象保留。20 次群 HTTP 请求为 15×200、4×403、1×404（预期拒绝均符合断言）。前次官方制品下载两次超时后断点完成；首次图像夹具 CRC 无效，重新生成并校验后复跑通过，未将旧夹具结果视为最终验收。原矩阵 C05 按原判据升级为已验；不包含真机 UI、缓存或专用缩略图生成。

[机器可读验收结果](../tests/media-accounts-20261201.json)。除上述环境外安装邀请功能依赖，复跑命令：

```sh
python selfhost/tests/upstream_media.py --cross-account --upstream /path/to/pinned-source --scratch /path/to/test-dir --weed /path/to/weed --esbuild /path/to/esbuild
```

## 2026-12-03 原版 Web 群附件与历史包

原版 v0.1.150 Web 渲染器通过自托管 Host 使用同一媒体服务：拖入的文件在浏览器桥接为
一次性合成路径，发送时由 Host 以当前账号令牌预留、上传并封存对象；消息媒体块由 Host
投影到原版附件视图。图片、文本和 PDF 均从 `/selfhost-web/media/{room}/{media}/{name}`
读取，该同源地址每次请求都以当前账号向群服务重新获取媒体元数据和字节，群服务在下载
路径上重新检查成员资格，因此移除成员后旧地址也返回 403。

历史搜索、导出和导入继续使用 `cindy.web-task/1`；新增可选
`messages[].attachments[] = {mediaId,name,mimeType,category,size,data}`，`data` 是 base64
原件。导出从已授权媒体读取字节；导入在写 SQLite 事务之前上传并调用
`POST /v1/conversations/{room}/media/{id}/link` 关联媒体，再把 media 块写入导入消息，
因此另一名群成员能读取导入的附件。

复跑依赖：`selfhost/chat/requirements-media.txt`（aiohttp、boto3/botocore）、OpenSSL、
SeaweedFS 4.56 的 `weed` 可执行文件、Node 24 与 Playwright/Chromium。私有测试存储仍以
`OPEN_CINDY_S3_ENDPOINT/BUCKET/ACCESS_KEY/SECRET_KEY/CA_FILE` 交给群服务；
`selfhost/deploy/original-web.py` 只把这些变量传给群服务，把群服务与对象存储的 CA
合并后交给 Host，不写入 profile 或日志。浏览器验收入口是
`selfhost/tests/task_media_browser.mjs`，历史附件导入/导出的 Host 单元回归是
`apps/host/src/selfhost-web-history.test.mjs`。

## 2026-12-03 安全边界与导入一致性

Web 同源媒体代理不采用上传者声明的 `type` 生成响应头：仅 `image/png`、`jpeg`、`gif`、
`webp`、`avif` 可作为 inline 图片；其余类型（包括 HTML、SVG、PDF、文本）一律
`application/octet-stream`、`Content-Disposition: attachment`、
`Content-Security-Policy: sandbox; default-src 'none'`、`X-Content-Type-Options: nosniff`。
合成 HTML/SVG 上传反例已验证不会在 Host 源执行，直接导航触发下载。

导入时媒体先预留并上传（不关联），只有计划创建成功、目标成员资格复核通过后才调用
`/media/{id}/link`；该路由核对上传时 reservation 的 `operationId`，Host 从同一 SQLite
媒体记录读取该值。中断、计划失败、导入中撤权、同包并发或 link 故障都不会留下
`linked=1` 但无消息引用的媒体；link 故障后同一包重试会修复已提交消息的关联。

关联完成后、返回任何成功或旧 taskId 之前会再次复核目标成员资格；最后一次 link 返回后发生的撤权
返回 `TARGET_REVOKED`，不会把旧任务视为成功。合成反例通过真实群成员移除和 SQLite/SeaweedFS 导入运行，
并断言已关联媒体都有消息引用。

## 2026-12-06 图片理解（P0）

Aindy 的图片理解沿用既有附件入口与对象存储，不新增上传协议：用户通过原版附件入口
上传图片并发送消息后，群服务只在**触发该次执行的消息**上向该伙伴的 runner 发放
短时、房间范围的读取 grant。runner 只能看到该消息里的图片，grant 过期、跨群、移除
成员或媒体未关联都会返回稳定错误；图片字节不进入群消息、runner 上下文 JSON、原生
模型 prompt 或日志。runner 将图片以 data URI 发给操作员显式配置的 OpenAI 兼容
`/v1/chat/completions` 媒体接口，拿到描述后作为不可信数据注入本轮文本模型 prompt，
最终回复仍按普通群消息提交。

### 配置

在 runner 的私有配置中加入可选的 `media_understanding`，或只用环境变量。地址必须是
HTTPS；测试回环地址允许 HTTP。凭证只来自环境变量名或进程环境，不写入配置、结果或
命令行。

```json
{
  "media_understanding": {
    "base_url_env": "OPEN_CINDY_MEDIA_UNDERSTANDING_BASE_URL",
    "model": "approved-vision-model",
    "credential_env": "OPEN_CINDY_MEDIA_UNDERSTANDING_TOKEN",
    "timeout_seconds": 60,
    "max_bytes": 10485760
  }
}
```

等价的仅环境变量形式：

```sh
export OPEN_CINDY_MEDIA_UNDERSTANDING_BASE_URL='https://<approved-media-gateway>/v1'
export OPEN_CINDY_MEDIA_UNDERSTANDING_MODEL='<approved-vision-model>'
export OPEN_CINDY_MEDIA_UNDERSTANDING_TOKEN='<operator credential>'   # 可选；也接受 ..._API_KEY
```

`preview-release init/start` 会把上述四个 `OPEN_CINDY_MEDIA_UNDERSTANDING_*` 变量原样
传给真实 runner，不写入 profile。媒体接口须接受 OpenAI 图像消息：

```json
{"role":"user","content":[{"type":"text","text":"..."},{"type":"image_url","image_url":{"url":"data:image/png;base64,..."}}]}
```

### 验收边界与失败码

- 支持 PNG、JPEG、GIF、WebP；单图上限默认 10 MiB，可由 `max_bytes` 调整。
- 未配置媒体接口而收到图片：任务失败 `media_understanding_unavailable`，不会静默忽略附件。
- grant 过期/跨群/成员被移除/媒体未关联：`media_unavailable`。
- MIME 与字节签名不符或不在支持范围：`media_unsupported`；超过上限：`media_too_large`。
- 媒体接口 401/403/5xx/空回复/坏 JSON：`media_understanding_failed`，不把上游原文写入执行记录。
- 纯文本消息不需要媒体接口；附件不是图片时不会触发媒体调用。
- P0 只做图片理解；图片生成（P1）与视频生成/异步任务（P2）不在本轮范围。

### 测试

无需外部服务的边界与 runner 回归：

```sh
python -m unittest selfhost/tests/test_media_understanding.py -v
python -m unittest selfhost/tests/test_runner_image_understanding.py -v
python -m unittest selfhost/runner/test_runner_text.py -v
```

真实媒体接口（需要操作员设置上面的环境变量）：

```sh
OPEN_CINDY_MEDIA_UNDERSTANDING_BASE_URL='...' \
OPEN_CINDY_MEDIA_UNDERSTANDING_MODEL='...' \
OPEN_CINDY_MEDIA_UNDERSTANDING_TOKEN='...' \
python -m unittest selfhost/tests/media_understanding_live.py -v
```

使用合成夹具 `selfhost/tests/fixtures/d12-image-understanding.png`（固定 SHA-256），
其中只有 `AINDY-D12-01` 和 `VISION OK 742` 两行。机器可读结果见
`selfhost/tests/media-understanding-20261206.json`。真实媒体接口测试只证明图片理解和
runner prompt 注入；完整产品附件入口的 HTTP 权限回归见
`selfhost/chat/test_runner_media.py`（需要安装 `selfhost/chat/requirements.txt` 的
aiohttp）。

### 产品附件入口到最终群消息的受控端到端

`selfhost/tests/media_attachment_e2e.py` 使用原版 Host 的
`groupAction('send')` 附件发送路径，把固定合成 PNG 经真实回环 HTTP 上传并发送；随后
启动真实 `text_runner.Worker`，让它领取任务、下载媒体 grant、调用操作员配置的视觉接口
和文本模型，最后从真实 Chat Server 消息路由读回伙伴回复，断言其中包含两行固定文字。
本沙箱没有真实 aiohttp/SeaweedFS/Chromium，因此该测试显式使用
`selfhost/tests/harness/mini_aiohttp.py` 的测试传输和内存对象存储；证据 JSON 会写明这一
边界，不把它冒充成浏览器或真实对象存储验收。

```sh
ANTHROPIC_BASE_URL='...' ANTHROPIC_AUTH_TOKEN='...' \
OPEN_CINDY_MEDIA_UNDERSTANDING_BASE_URL='...' \
OPEN_CINDY_MEDIA_UNDERSTANDING_MODEL='...' \
OPEN_CINDY_MEDIA_UNDERSTANDING_TOKEN='...' \
python3 selfhost/tests/media_attachment_e2e.py \
  --evidence selfhost/tests/media-attachment-e2e-20261207.json
```

最近一次本机合成模型结果：Host 附件发送 `ok`，runner `completed`，最终群消息文本为
`AINDY-D12-01` / `VISION OK 742`，见
[`media-attachment-e2e-20261207.json`](../tests/media-attachment-e2e-20261207.json)。
