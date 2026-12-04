# 本地服务 API v1 契约

本地服务（`src/server.py`）默认监听 `127.0.0.1:8765`，对外提供 `/api/v1/*` 版本化接口，同时保持 `/api/*` 旧路径向后兼容。

## 公共约定与安全边界

- **Host 校验**：所有接口仅接受 `localhost:<port>`、`127.0.0.1:<port>`（或显式绑定的本机地址）；非法 `Host` 返回 `403`。
- **Origin 校验**：`POST` / `DELETE` 请求若携带 `Origin` 头，必须与允许的本机 `http://<host>:<port>` 匹配；跨站请求返回 `403`。
- **版本响应头**：所有 `/api/v1/*` 响应（成功与错误）均附带 `X-API-Version: 1` 与 `Cache-Control: no-store`。
- **请求体限制**：JSON 请求上限 `64 KB`（`VCA_MAX_JSON_BYTES`）；视频上传上限 `2 GB`（`VCA_MAX_UPLOAD_BYTES`）；反馈附件图片 `20 MB`、视频 `300 MB`。所有写请求必须携带 `Content-Length`（缺失返回 `411`）。

## 接口清单（`/api/v1/*`）

| # | 方法 | 路径 | 请求头 / 参数 / 请求体 | 状态码 | 响应格式 |
|---|------|------|------------------------|--------|----------|
| 1 | `GET` | `/api/v1/health` | 无 | `200` | `{"ok": true, "tools": {"yt_dlp": str\|null, "ffmpeg": bool}, "analyzers": {"agent": bool, "gemini": bool, "frames": bool}, "agent_clis": [str], "cookies_browser": str\|null}` |
| 2 | `GET` | `/api/v1/jobs` | 无 | `200` | `{"jobs": [Job, ...]}`（按最新倒序，最多保留 `KEEP_JOBS` 条） |
| 3 | `POST` | `/api/v1/jobs` | JSON：`{"input": str, "analyzer"?: "agent"\|"gemini"\|"frames", "style_hint"?: str}` | `201` / `400` / `403` / `411` / `413` | `Job` 对象（22 个字段） |
| 4 | `GET` | `/api/v1/jobs/{id}` | 路径参数 `id`（12 位十六进制） | `200` / `404` | `Job` 对象 |
| 5 | `DELETE` | `/api/v1/jobs/{id}` | 路径参数 `id`（仅移除任务记录，不删案例产物） | `200` / `404` / `409` | `{"removed": "{id}"}` |
| 6 | `POST` | `/api/v1/jobs/{id}/retry` | 无（仅 `failed` / `needs_upload` / `ready_for_agent` 可重试） | `200` / `404` / `409` | 重置阶段并重新排队后的 `Job` 对象 |
| 7 | `POST` | `/api/v1/jobs/{id}/upload` | Query：`filename`（必填，`.mp4`/`.mov`/`.webm`/`.mkv`/`.m4v`）；Body：原始视频字节（仅 `needs_upload` 状态） | `200` / `400` / `404` / `409` / `411` / `413` | 接片并重新排队后的 `Job` 对象 |
| 8 | `POST` | `/api/v1/upload` | Query：`filename`（必填）、`analyzer`（可选）、`style_hint`（可选）；Body：原始视频字节 | `201` / `400` / `411` / `413` | 新建并入队的 `Job` 对象 |
| 9 | `POST` | `/api/v1/cases/{case_id}/feedback-files` | Header：`X-Filename`（URL 编码，jpg/jpeg/png/webp 或 mp4/mov/webm）；Body：原始文件字节 | `201` / `400` / `404` / `411` / `413` | `{"file": "revisions/files/...", "kind": "image"\|"video", "bytes": int}` |
| 10 | `GET` | `/api/v1/cases/{case_id}/revisions` | 路径参数 `case_id` | `200` / `404` | `{"revisions": [Revision, ...]}` |
| 11 | `POST` | `/api/v1/cases/{case_id}/revisions` | JSON：`{"text": str, "targets"?: [str], "files"?: [str]}` | `202` / `400` / `404` / `409` / `411` / `413` | `{"job": Job, "revision": Revision}` |
| 12 | `POST` | `/api/v1/cases/{case_id}/revisions/{rev_id}/restore` | 路径参数 `case_id`、`rev_id`（如 `r1`） | `200` / `400` / `404` / `409` / `500` | `{"revision": Revision}`（新增一条 `kind="restore"` 记录） |

## 统一错误信封与 `/api/*` 兼容策略

### `/api/v1/*`（结构化错误信封）

```json
{
  "error": {
    "code": "case_busy",
    "message": "该案例已有排队或运行中的任务，请等它结束",
    "hint": ""
  }
}
```

- 所有 `/api/v1/*` 错误响应均携带 `X-API-Version: 1`，且 `error` 固定为 `{code, message, hint}` 对象。

### `/api/*`（旧版兼容格式）

```json
{
  "error": "该案例已有排队或运行中的任务，请等它结束",
  "code": "case_busy"
}
```

- 旧版 `/api/*` 路径全部继续可用，不返回 `X-API-Version` 头。
- `error` 字段保持**字符串**（确保现有前端与脚本读取 `body.error` 不受破坏），同时补充顶层 `code`（有建议时附带 `hint`）。
- `GET /api/health` 顶层键严格保持 `{"ok", "tools", "analyzers", "agent_clis", "cookies_browser"}`；`Job` 顶层键保持 22 个字段不变。

## `ErrorCode` 速查表

枚举定义位于 `src/domain.py`（`ErrorCode`），同时用于 HTTP 错误信封与 `Job.error.code`：

| 分类 | ErrorCode | 典型 HTTP | 说明 |
|------|-----------|-----------|------|
| HTTP 通用 | `bad_request` | 400 | 请求体格式或参数不合法 |
| | `forbidden` | 403 | 非法 `Host` 或跨站 `Origin` |
| | `not_found` | 404 | 接口、任务或案例不存在 |
| | `conflict` | 409 | 任务状态不允许当前操作（删除运行中任务、非待上传接片、不可重试状态） |
| | `length_required` | 411 | 缺少 `Content-Length` 请求头 |
| | `payload_too_large` | 413 | 请求体或上传文件超过上限 |
| | `internal_error` | 500 | 未分类内部错误 |
| 下载阶段 | `download_disabled` | — | `VCA_ENABLE_DOWNLOAD=false` 禁用外链自动下载，需手动上传 |
| | `invalid_url` / `unsafe_url` | 400 | 未识别到合法链接，或链接指向内网/本机地址 |
| | `download_cookies_required` / `download_xhs_expired` / `download_login_required` | — | 平台鉴权限制或分享链接过期 |
| | `download_no_video` / `download_unsupported` / `download_forbidden` / `download_no_formats` / `download_gone` | — | 图文笔记无视频、平台不支持、403 拒绝、无可用格式或已下架 |
| | `download_timeout` / `download_failed` | — | 下载超时或下载失败 |
| 分析与报告 | `invalid_video` | 400 / — | 文件扩展名不支持、为空或无法识别为视频流 |
| | `transcode_failed` | — | `ffmpeg` 转封装 / 转码 MP4 失败 |
| | `analyze_timeout` / `analyze_failed` | — | 分析子进程超时或失败 |
| | `agent_unavailable` / `agent_failed` | — | 无可用 Agent CLI 或全部 CLI 均失败 |
| | `report_failed` | 500 / — | `report_builder.py` 生成报告或对账失败 |
| 修改意见 | `revision_not_found` | 404 / — | 指定修改记录不存在 |
| | `revision_no_snapshot` | 400 | 目标轮次无可用快照 |
| | `revision_unchanged` / `revision_failed` | — | 修改后无变更或按意见修改失败（已自动回滚快照） |
| | `case_busy` | 409 | 该案例已有排队、运行或恢复中的任务 |
| | `invalid_attachment` | 400 | 附件扩展名、大小或文件头校验不通过 |
| 生命周期 | `server_restarted` | — | 服务重启导致运行中任务中断（已标记失败并支持重试） |
| | `job_cancelled` | — | 任务被主动取消（修订任务同时回滚快照） |
