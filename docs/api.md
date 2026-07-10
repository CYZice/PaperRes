# Literature KB v1 API Reference

`/openapi.json` 是外部 Agent、SDK 生成器和契约测试的唯一机器可读事实来源。本文是与该运行时 OpenAPI 对应的集成指南，不描述已移除的 legacy 或 `/agent/*` 路由。

## 发现、版本与鉴权

- 正式 API 前缀：`/api/v1`。
- 匿名可发现入口：`GET /openapi.json`、`GET /docs`、`GET /health`。
- 当设置 `API_AUTH_TOKEN` 后，所有业务 API（包括 `/api/v1/system/health`）都要求：

```http
Authorization: Bearer <token>
```

认证失败返回 `401`：

```json
{
  "error": {
    "code": "UNAUTHORIZED",
    "message": "Missing or invalid API token.",
    "details": {},
    "request_id": "req_..."
  }
}
```

Swagger/OpenAPI 中每个 endpoint 都声明了输入、成功响应、适用错误码和 Bearer security scheme。请以 `/openapi.json` 的字段约束、枚举和示例为准。

## Agent 最短工作流

```text
GET /papers/meta-catalog
  -> 可选：POST /papers/search
  -> POST /evidence/search (scope.paper_ids=[...])
  -> GET /evidence/{evidence_id}/content
  -> GET /evidence/{evidence_id}/source
  -> 可选：POST /evidence/packs 或 POST /citations/ground
```

1. 调用 `GET /api/v1/papers/meta-catalog` 发现可搜索字段、支持的运算符、排序字段及可选的样例值。
2. 需要先缩小论文集时，调用 `POST /api/v1/papers/search`，从响应 `items[].paper_id` 收集范围。
3. 调用 `POST /api/v1/evidence/search` 检索可引用证据。它返回 `items[].evidence_id`、论文信息、引用片段、位置和关联资源。
4. 必须对将要引用的结果调用 `GET /api/v1/evidence/{evidence_id}/content` 核验正文窗口；需要 PDF 页码、bbox 或 PDF asset 时调用 `GET /api/v1/evidence/{evidence_id}/source`。
5. `POST /api/v1/evidence/packs` 与 `POST /api/v1/citations/ground` 仅处理调用方显式传入的 `evidence_ids`，不会自行扩大范围或再次检索。

`/papers/{paper_id}/content` 与 `/evidence/{evidence_id}/content` 是已知身份后的定位读取接口，不能替代搜索。

## 检索与分页语义

### Catalog

- `POST /papers/search` 仅做论文级发现；内容型问题应继续使用 `POST /evidence/search`。
- 可用 filters、operators、sort fields 由 `meta-catalog` 返回。
- 同一 list filter 中多个值为 **OR**；不同 filter 字段之间为 **AND**。
- `has_fulltext` 表示论文存在可读正文；`ai_ready` 表示 evidence 与 embedding 状态均为 `ready`；`has_assets` 表示 evidence 关联至少一个资源。

### Evidence Search

```json
{
  "query": "What limitation was reported?",
  "scope": {"paper_ids": ["paper_..."]},
  "filters": {"section_type": ["limitation"]},
  "top_k": 50,
  "page": 1,
  "page_size": 10
}
```

- `scope` 可省略；空 scope 在本地满足可检索状态的 evidence 中搜索。
- `scope.paper_ids` 在候选生成前限制论文；`scope.evidence_ids` 在候选生成前限制已知 evidence。
- 同时给出两类 ID 时，`evidence_ids` 必须归属给列出的 `paper_ids`；不匹配或不存在 ID 返回 `400 INVALID_ARGUMENT`。
- filters 与 scope 都在候选生成前生效。
- `top_k` 是过滤后候选池的最大大小；`page/page_size` 只对该候选池分页。
- `pagination.total` 是候选池大小，不是全库语义命中总数。

## 领域入口

| Domain | Endpoints | 用途 |
| --- | --- | --- |
| Catalog | `/papers/meta-catalog`, `/papers/search`, `/papers/{paper_id}` | 元数据能力发现、论文发现与论文状态读取。 |
| Evidence Retrieval | `/evidence/search`, `/papers/{paper_id}/evidence` | 语义证据检索或已知论文的 evidence 浏览。 |
| Read & Verify | `.../content`, `/evidence/{evidence_id}/source` | 内容窗口、证据核验与 PDF 回源。 |
| Assets & Relations | `/assets`, `/relations`, `/citation-contexts` | 附件、参考关系和文内引用上下文。 |
| Workflow | 上传、`operations`、`tasks`、`evidence/packs`、`citations/ground` | 导入/处理任务与显式证据驱动的工作流。 |
| Bibliography | `/bibliography/format` | 将显式 paper/reference ID 格式化为引文。 |
| System | `/health`, `/api/v1/system/health` | liveness 与依赖就绪状态。 |

完整路径、参数范围、JSON shape、枚举值和成功响应实例均见 Swagger UI 或 `/openapi.json`。

## 错误与恢复

所有 JSON 错误响应采用统一结构：

```json
{
  "error": {
    "code": "INVALID_ARGUMENT",
    "message": "Request validation failed.",
    "details": {"errors": []},
    "request_id": "req_..."
  }
}
```

| HTTP | 常见含义 | Agent 建议 |
| --- | --- | --- |
| `400` | 请求、filter、scope、分页或 operation 参数无效 | 不要盲目重试；修正请求、ID 或 filter。 |
| `401` | 缺少或错误的 Bearer token | 更新凭据后重试。 |
| `404` | paper、evidence、asset、task 或 reference 不存在 | 停止使用该 ID；必要时重新发现资源。 |
| `409` | 内容/representation 尚未就绪，或 operation 当前不允许 | 查询/触发相应 operation，等待状态推进后再读取。 |
| `503` | 检索 embedding 或 grounding model backend 不可用 | 使用退避重试；不要改写原始 evidence scope。 |

运行时校验失败为 `400 INVALID_ARGUMENT`，不是 FastAPI 默认的 `422`。

## Workflow 边界

API 可发现、可调用不等于底层处理流水线已经生产可用。`/operations`、MinerU、GROBID、Evidence Builder、Embedding 及状态回写仍需分别配置和验证。调用方应依据 Paper `processing_status` / `capabilities` 和 Task `status` 判断是否可继续读内容或检索证据。
