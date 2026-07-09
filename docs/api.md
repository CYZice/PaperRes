# API 草案

## 已实现

当前已实现 Evidence API 底座，并已完成 Phase 9.5.1 Agent API Contract Freeze。Evidence 内部调试链路为：

```text
/evidence/search
→ /evidence/{evidence_id}/context
→ /evidence/context_pack
→ /citations/{evidence_id}
```

Phase 9.5.1 已参考 Sciverse 的 `agentic-search -> content -> evidence markdown/resource` 形态，将 Agent-facing 稳定入口冻结到 `/api/v1/agent/*` 与 `/api/v1/papers/*`。详见本文末尾“Sciverse-style Agent API”。

## 鉴权

默认不启用鉴权。设置 `API_AUTH_TOKEN` 后，除 `GET /health` 外所有接口都必须携带：

```text
Authorization: Bearer <token>
```

缺失或错误时返回 `401 Unauthorized`：

```json
{
  "detail": "Missing or invalid API token."
}
```

### GET /health

返回：

```json
{
  "status": "ok"
}
```

### POST /papers/ingest

上传 PDF 文件，保存到 `storage/pdfs/{paper_id}.pdf`，并创建 paper/task 记录。

请求类型：`multipart/form-data`

字段：

- `file`: 必填，PDF 文件。
- `title`: 可选，论文标题。

校验：

- 文件名必须以 `.pdf` 结尾。
- Content-Type 允许 `application/pdf`、`application/x-pdf`、`application/octet-stream` 或空值。
- 文件头必须为 `%PDF-`。
- 默认大小上限为 50 MiB，可通过 `MAX_UPLOAD_BYTES` 调整。

返回状态：`201 Created`

返回：

```json
{
  "paper_id": "paper_xxxxxxxxxxxxxxxx",
  "task_id": "task_xxxxxxxxxxxxxxxx",
  "status": "saved"
}
```

### GET /tasks/{task_id}

查询入库任务状态。

返回：

```json
{
  "task_id": "task_xxxxxxxxxxxxxxxx",
  "paper_id": "paper_xxxxxxxxxxxxxxxx",
  "status": "saved",
  "stage": "file_saved",
  "progress": 1.0,
  "error_message": null
}
```

### GET /papers/{paper_id}

查询论文基础信息。

返回：

```json
{
  "paper_id": "paper_xxxxxxxxxxxxxxxx",
  "title": "Sample Paper",
  "authors": null,
  "year": null,
  "doi": null,
  "arxiv_id": null,
  "abstract": null,
  "pdf_path": "D:\\...",
  "evidence_count": 0
}
```

### POST /papers/{paper_id}/parse

将已入库 PDF 提交到 MinerU 精准解析 API。需要配置 `MINERU_API_TOKEN`。

返回：

```json
{
  "paper_id": "paper_xxxxxxxxxxxxxxxx",
  "task_id": "task_xxxxxxxxxxxxxxxx",
  "status": "parsing",
  "stage": "mineru_submitted",
  "mineru_batch_id": "batch_xxx",
  "mineru_state": "pending",
  "parsed_dir": null,
  "error_message": null
}
```

### POST /papers/{paper_id}/parse/poll

轮询 MinerU 批量解析结果。解析完成时会下载并解压 `full_zip_url`。

完成返回：

```json
{
  "paper_id": "paper_xxxxxxxxxxxxxxxx",
  "task_id": "task_xxxxxxxxxxxxxxxx",
  "status": "parsed",
  "stage": "mineru_done",
  "mineru_batch_id": "batch_xxx",
  "mineru_state": "done",
  "parsed_dir": "D:\\Microsoft VS Code\\paper_res\\storage\\parsed\\paper_xxxxxxxxxxxxxxxx",
  "error_message": null
}
```

### POST /papers/{paper_id}/evidence/build

从 MinerU `content_list_v2.json` 或 `content_list.json` 构建 `evidence_units`。

该接口会先清空该论文已有的旧 embeddings，再替换旧 evidence。重建 evidence 后需要重新调用 `POST /papers/{paper_id}/embeddings/build`。

返回：

```json
{
  "paper_id": "paper_xxxxxxxxxxxxxxxx",
  "evidence_count": 42,
  "source_file": "D:\\...\\content_list.json"
}
```

### GET /papers/{paper_id}/evidence

分页查看某篇论文的 evidence。

查询参数：

- `limit`: 默认 50，范围 1-200。
- `offset`: 默认 0。

返回：

```json
{
  "paper_id": "paper_xxxxxxxxxxxxxxxx",
  "total": 42,
  "limit": 50,
  "offset": 0,
  "evidence": []
}
```

### GET /evidence/{evidence_id}

查看单条 evidence。

返回字段包括 `paper_id`、`page`、`bbox`、`modality`、`content`、`text_proxy` 和 `metadata`。

### POST /evidence/search

基于当前 `EMBEDDING_MODEL` 对 active、indexable representation 做 dense vector search。默认 `scope=scientific` 时会排除 references、author contributions、funding、metadata、supplementary 等非正文科学证据；显式传入对应 `scope` 时才检索这些范围。

请求：

```json
{
  "query": "What is the main limitation?",
  "top_k": 5,
  "scope": "scientific",
  "intent": "auto",
  "filters": {
    "paper_ids": ["paper_xxx"],
    "modality": ["text", "table", "figure", "formula"],
    "section": ["results", "discussion"]
  }
}
```

`scope` 支持：

```text
scientific
references
author_contributions
funding
metadata
supplementary
all
```

`intent` 支持：

```text
auto
general
main_result
method
reference_query
author_contribution_query
funding_query
```

返回：

```json
{
  "query": "What is the main limitation?",
  "embedding_model": "fake-embedding-1024",
  "evidence": [
    {
      "evidence_id": "paper_xxx_p1_b1",
      "paper_id": "paper_xxx",
      "page": 1,
      "section": "Methods",
      "modality": "text",
      "block_type": "paragraph",
      "content": "...",
      "representation_id": "paper_xxx_p1_b1_weak",
      "representation_text": "...",
      "repr_type": "weak",
      "score": 0.86,
      "retrieval_policy": "default_include",
      "retrieval_scope": "scientific",
      "semantic_role": "main_body"
    }
  ]
}
```

### POST /papers/{paper_id}/embeddings/build

为某篇论文的 active、indexable representations 确保 1024 维 embedding 已是最新。默认是 ensure 语义：`embedding_model`、`embedding_dim`、`status` 和 `text_hash` 未变化的 embedding 会跳过；缺失、失败、维度不匹配或 `text_hash` 变化的 embedding 会删除后重建；inactive / non-indexable / failed / empty text representation 的当前模型旧 embedding 会被清理。

查询参数：

- `force_rebuild`: 默认 `false`。为 `true` 时忽略 fresh 状态，显式重建该 paper 下所有可向量化 representation。

返回：

```json
{
  "paper_id": "paper_xxxxxxxxxxxxxxxx",
  "embedding_model": "fake-embedding-1024",
  "embedding_dimension": 1024,
  "embedded_count": 12,
  "skipped_count": 30,
  "skipped_unchanged_count": 28,
  "skipped_not_indexable_count": 2,
  "deleted_stale_count": 3
}
```

### POST /papers/{paper_id}/structure/enrich

调用本地 GROBID `/api/processFulltextDocument`，保存 `grobid.tei.xml`，回填论文元数据，并幂等写入 `paper_references`、`citation_contexts`。

返回：

```json
{
  "paper_id": "paper_xxxxxxxxxxxxxxxx",
  "tei_path": "D:\\...\\storage\\parsed\\paper_xxx\\grobid.tei.xml",
  "references_count": 32,
  "citation_contexts_count": 80
}
```

GROBID 未启用或 PDF 缺失返回 `503`；GROBID 请求失败返回 `502`。

### GET /papers/{paper_id}/references

返回 GROBID 结构化参考文献列表。

### GET /papers/{paper_id}/citation_contexts

返回正文引用上下文列表。`evidence_id` 会尽量匹配到 MinerU 正文 evidence，匹配不到时为 `null`。

### POST /papers/{paper_id}/enrich_multimodal

增强该论文 `table`、`formula`、`figure` evidence 的 `text_proxy`，并删除对应旧 embedding。

查询参数：

- `reembed`: 默认 `false`。为 `true` 时增强后自动重建 embedding。

返回：

```json
{
  "paper_id": "paper_xxxxxxxxxxxxxxxx",
  "enriched_count": 5,
  "reembedded": false
}
```

### POST /evidence/context_pack

基于 dense search 返回可直接给科研智能体使用的 evidence pack。

请求：

```json
{
  "query": "What evidence supports the main claim?",
  "top_k": 5,
  "need_summary": true,
  "need_references": true,
  "reference_mode": "evidence"
}
```

返回：

```json
{
  "query": "What evidence supports the main claim?",
  "embedding_model": "fake-embedding-1024",
  "context_pack": [
    {
      "evidence_id": "paper_xxx_p1_b1",
      "citation_key": "[1]",
      "paper_id": "paper_xxx",
      "paper_title": "Paper Title",
      "page": 1,
      "section": null,
      "modality": "text",
      "quote": "...",
      "usable_summary": "...",
      "support_type": "support_type_unverified",
      "score": 0.86
    }
  ],
  "references": []
}
```

`support_type` 可能为 `direct`、`inferred`、`background`、`contradictory`、`unsupported` 或 `support_type_unverified`。模型增强失败或返回格式不可用时，系统使用 `support_type_unverified`，不默认标记为 `direct`。

模型配置缺失返回 `503 Service Unavailable`；模型上游请求、HTTP 状态或返回解析失败返回 `502 Bad Gateway`。Context Pack 的摘要增强失败时会降级为 quote 摘要和 `support_type_unverified`。

Context Pack 的 references 会优先使用 `citation_contexts -> paper_references` 能追溯到的结构化参考文献；没有匹配时降级使用 `papers` 基础元数据。

### GET /evidence/{evidence_id}/context

返回单条 evidence 的 block-level 上下文，主要给多模态增强和后续 Agent Content API 使用。

返回：

```json
{
  "evidence_id": "paper_xxx_p5_b128",
  "paper_id": "paper_xxx",
  "paper_title": "Paper Title",
  "section": "results",
  "label": "Figure 3",
  "caption": "Figure 3 ...",
  "before_blocks": [
    {
      "evidence_id": "paper_xxx_p5_b126",
      "text": "...",
      "distance": 2
    }
  ],
  "after_blocks": [],
  "reference_sentences": [
    {
      "evidence_id": "paper_xxx_p5_b120",
      "sentence": "As shown in Fig. 3, ...",
      "matched_label": "Figure 3"
    }
  ],
  "spatial_neighbors": [],
  "context_text": "Paper title: ...\nSection: results\n...",
  "context_hash": "sha256..."
}
```

### GET /citations/{evidence_id}

将 evidence 解析回 PDF 来源位置。

返回：

```json
{
  "evidence_id": "paper_xxx_p1_b1",
  "paper_id": "paper_xxx",
  "pdf_path": "D:\\...",
  "pdf_url": "/files/pdfs/paper_xxx.pdf",
  "page": 1,
  "page_index": 0,
  "bbox": [63, 903, 494, 945],
  "bbox_format": "mineru_0_1000",
  "bbox_normalized": [0.063, 0.903, 0.494, 0.945],
  "page_size": null,
  "quote": "..."
}
```

### POST /references/format

按 evidence 所属 paper 去重输出格式化参考文献。

请求：

```json
{
  "evidence_ids": ["paper_xxx_p1_b1"],
  "style": "gbt7714"
}
```

`style` 支持 `gbt7714`、`apa`、`ieee`。

返回：

```json
{
  "references": [
    "[1] Alice Zhang. Sample Paper. Journal X, 2024. DOI: 10.1000/example."
  ]
}
```

## Phase 0 预留

以下接口已预留路由结构，业务逻辑将在后续阶段实现：

- `POST /papers/batch_ingest`

## Sciverse-style Agent API

Phase 9.5.1 已冻结 Agent-facing 契约。稳定入口统一使用 `/api/v1/...`，旧 `/agent/*` 不再注册为稳定入口，旧 `/papers/meta_search` 不再作为 Agent-facing 稳定路径。

所有 Agent-facing 成功响应包含：

```json
{
  "schema_version": "xxx.v1",
  "request_id": "req_xxx",
  "warnings": []
}
```

业务错误统一为：

```json
{
  "error": {
    "code": "EVIDENCE_NOT_FOUND",
    "message": "Evidence not found.",
    "details": {},
    "request_id": "req_xxx"
  }
}
```

### POST /api/v1/agent/evidence/search

Agent 专用证据检索接口。它只返回可引用证据片段和定位线索，不生成最终回答。

请求：

```json
{
  "query": "What is the main result?",
  "paper_ids": ["paper_xxx"],
  "corpus_ids": [],
  "scope": "scientific",
  "intent": "main_result",
  "top_k": 10,
  "score_threshold": null,
  "max_per_paper": 3,
  "diversify_by_paper": true,
  "filters": {
    "paper_ids": ["paper_xxx"],
    "modality": ["text", "figure", "table", "formula"],
    "section": ["results"]
  },
  "include": {
    "paper_metadata": true,
    "score_breakdown": false,
    "assets": true
  }
}
```

返回重点：

```json
{
  "schema_version": "agent_search.v1",
  "request_id": "req_xxx",
  "query": "What is the main result?",
  "resolved_scope": "scientific",
  "resolved_intent": "main_result",
  "retrieval_mode": "dense",
  "hits": [
    {
      "paper": {
        "paper_id": "paper_xxx",
        "title": "Paper Title",
        "authors": [],
        "year": 2024,
        "doi": null,
        "venue": null
      },
      "evidence_id": "paper_xxx_p5_b128",
      "representation_id": "paper_xxx_p5_b128_weak",
      "chunk": "...",
      "quote": "...",
      "score": 0.87,
      "confidence": "high",
      "retrieval_scope": "scientific",
      "modality": "text",
      "page": 5,
      "bbox": [80, 120, 520, 300],
      "source_location": {
        "paper_id": "paper_xxx",
        "evidence_id": "paper_xxx_p5_b128",
        "representation_id": "paper_xxx_p5_b128_weak",
        "page": 5,
        "bbox": [80, 120, 520, 300],
        "block_order": 128,
        "char_start": null,
        "char_end": null,
        "asset_id": null
      },
      "content_url": "/api/v1/agent/content?evidence_id=paper_xxx_p5_b128&before=2&after=2",
      "source_url": "/api/v1/agent/source/paper_xxx_p5_b128",
      "asset_refs": []
    }
  ],
  "warnings": []
}
```

### GET /api/v1/agent/content

根据 evidence anchor 读取 block-level 上下文。

```http
GET /api/v1/agent/content?evidence_id=paper_xxx_p5_b128&before=2&after=2&include_assets=true
```

`before` / `after` 会传入 context builder 生效；`before_blocks` 先取当前块前最近的 N 个 block，再按 `block_order` 升序返回，便于 Agent 按阅读顺序拼接上下文。`current.quote` 通过 evidence modality 生成：text 使用原文，figure/table 优先 caption/表头摘要，formula 优先 LaTeX/content；`context_text` 必须包含完整 `current.quote`。

多模态 evidence 有 `asset_path` 时会返回临时 `asset_refs`。当前资源仍是 metadata resource，`download_available=false`，正式二进制下载留到 Resource API 实体化阶段。

### POST /api/v1/agent/evidence_pack

生成主 Agent 可直接使用的证据包。主数据字段是 `items`，`evidence_markdown` 只是 prompt 友好格式。

```json
{
  "schema_version": "evidence_pack.v2",
  "pack_id": "pack_xxx",
  "request_id": "req_xxx",
  "mode": "query",
  "query": "What is the main result?",
  "items": [
    {
      "citation_key": "[E1]",
      "claim_id": "query_001",
      "claim": null,
      "query": "What is the main result?",
      "quote": "...",
      "paper_id": "paper_xxx",
      "evidence_id": "paper_xxx_p5_b128",
      "representation_id": "paper_xxx_p5_b128_weak",
      "support_type": "direct",
      "confidence": 0.86,
      "source_location": {
        "paper_id": "paper_xxx",
        "evidence_id": "paper_xxx_p5_b128",
        "page": 5,
        "bbox": [80, 120, 520, 300]
      },
      "asset_refs": []
    }
  ],
  "evidence_markdown": "### [E1] ...",
  "coverage": {
    "total_hits": 8,
    "used_items": 4,
    "insufficient_evidence": false,
    "unsupported_claims": [],
    "weakly_supported_claims": []
  },
  "warnings": []
}
```

Evidence Pack v2 规则：

- query mode 使用 `claim_id=query_001`、`claim=null`、`query=<原问题>`，不把问题句伪装成 claim。
- claims mode 每个 claim 独立检索，一个 claim 可对应多条 evidence。
- `citation_key` 在 token 预算裁剪后按最终 items 重新编号，`evidence_markdown` 只从最终 JSON items 生成。
- `support_type` 在 Agent 层归一化为 `direct`、`background`、`unsupported`；`direct` 且分数不低于内部 verification threshold 时才 `verified=true`。
- Context Pack LLM 请求使用 `response_format={"type":"json_object"}`，提示词要求顶层 `items`，并给出 EXAMPLE INPUT / EXAMPLE JSON OUTPUT；后端仍兼容模型返回顶层 array、`evidence` 或 `results` key，并通过 Pydantic 校验 `items`。

### POST /api/v1/agent/citation_grounding

给主 Agent 草稿答案逐 claim 补引用。主字段是 `claims`。

```json
{
  "schema_version": "citation_grounding.v1",
  "request_id": "req_xxx",
  "grounded_answer": "本文方法在强光下误差显著下降 [E1]。",
  "claims": [
    {
      "claim_id": "claim_001",
      "claim_text": "本文方法在强光下误差显著下降",
      "verdict": "verified",
      "support_type": "direct",
      "citation_keys": ["[E1]"],
      "evidence": []
    }
  ],
  "warnings": []
}
```

`verdict` 固定为：

```text
verified
partially_supported
contradicted
unverified
```

### GET /api/v1/agent/source/{evidence_id}

根据 evidence_id 回源 PDF、页码、bbox、quote 和高亮信息。

### GET /api/v1/agent/resources/{asset_id}

当前返回 resource metadata 和预留 `download_url`，不直接传输二进制。二进制下载、安全路径校验、MIME 白名单属于后续 Source / Resource 实体化阶段。

### POST /api/v1/papers/meta_search

论文级检索接口，只用于找论文，不用于回答论文内容。内容型问题必须继续走 `/api/v1/agent/evidence/search` 和 `/api/v1/agent/evidence_pack`。

### GET /api/v1/papers/{paper_id}/content

Sciverse-style offset content 预留接口。当前使用 evidence block 拼接近似全文 offset，后续替换为 `PaperContentSpan`。

### GET /api/v1/papers/{paper_id}/figures

列出论文图资源和对应 evidence。

### GET /api/v1/papers/{paper_id}/tables

列出论文表格资源和对应 evidence。

### GET /api/v1/papers/{paper_id}/formulas

列出论文公式资源和对应 evidence。

## Phase 9.5 当前实现状态

更新时间：2026-07-09。

当前 Agent API 已完成契约冻结：

- `/api/v1/agent/evidence/search`：可用，封装 dense evidence search，并补 `source_location`、`content_url`、`source_url`、`asset_refs`。
- `/api/v1/agent/content`：可用，封装 block-level evidence context，并返回 current、before/after blocks、reference_sentences、spatial_neighbors、context_text。
- `/api/v1/agent/evidence_pack`：可用，主字段为 `items`，支持 `query` 与 `claims` 模式。
- `/api/v1/agent/citation_grounding`：可用，主字段为 `claims`，当前为规则版 claim splitting + search + score threshold 验证。
- `/api/v1/agent/source/{evidence_id}`：可用，封装 citation resolve，并补 `highlight`。
- `/api/v1/agent/resources/{asset_id}`：已注册，当前返回已登记 `asset_path` 的资源定位信息和预留 `download_url`。
- `/api/v1/papers/meta_search`：已注册，当前为本地 metadata 检索。
- `/api/v1/papers/{paper_id}/content`：已注册，当前用 evidence block 拼接近似全文 offset。
- `/api/v1/papers/{paper_id}/figures`、`/tables`、`/formulas`：已注册，当前按 `EvidenceUnit.modality` 枚举资源 evidence。

后端验证：

```text
ruff check .        passed
pytest              144 passed, 1 skipped
```
