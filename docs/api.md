# API 草案

## 已实现

当前已实现 Evidence API 底座，并已新增 Phase 9.5 Agent API 第一版。Evidence 内部调试链路为：

```text
/evidence/search
→ /evidence/{evidence_id}/context
→ /evidence/context_pack
→ /citations/{evidence_id}
```

Phase 9.5 已参考 Sciverse 的 `agentic-search -> content -> evidence markdown/resource` 形态，在不破坏现有接口的前提下新增 `/agent/*` 薄封装。详见本文末尾“Sciverse-style Agent API”。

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

为某篇论文的 evidence_units 构建 1024 维 embedding。该接口会先删除同一 `embedding_model` 下旧 embedding，再重新写入，适合重复调试。

返回：

```json
{
  "paper_id": "paper_xxxxxxxxxxxxxxxx",
  "embedding_model": "fake-embedding-1024",
  "embedding_dimension": 1024,
  "embedded_count": 42,
  "skipped_count": 0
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

以下接口已在 Phase 9.5 注册；其中 evidence search、content、evidence pack、citation grounding、source resolve 已可用，resource、offset content、meta search 和多模态枚举为第一版 partial 实现。设计原则参考 Sciverse 公开文档中的 `agentic-search -> content -> evidence markdown/resource` 工作流：Search 只找证据锚点，Content 负责读上下文，Evidence Pack 负责给 Agent 组织可引用证据，Source/Resource 负责回源。

### POST /agent/evidence/search

Agent 专用证据检索接口。它可以先薄封装当前 `/evidence/search`，但返回字段必须显式包含 source location。参考 Sciverse `agentic-search`，它只返回可引用证据片段和定位线索，不生成最终回答。

请求：

```json
{
  "query": "What is the main result?",
  "paper_ids": ["paper_xxx"],
  "scope": "scientific",
  "intent": "main_result",
  "top_k": 10,
  "sub_queries": 0,
  "score_threshold": 0.65,
  "filters": {
    "section_types": ["abstract", "results", "discussion", "conclusion"],
    "modalities": ["text", "figure", "table", "formula"],
    "year_from": 2020,
    "year_to": 2026,
    "lang": "en"
  }
}
```

返回重点：

```json
{
  "query": "What is the main result?",
  "resolved_intent": "main_result",
  "scope": "scientific",
  "hits": [
    {
      "paper_id": "paper_xxx",
      "paper_title": "Paper Title",
      "evidence_id": "paper_xxx_p5_b128",
      "representation_id": "paper_xxx_p5_b128_weak",
      "chunk": "...",
      "quote": "...",
      "score": 0.87,
      "section_type": "results",
      "semantic_role": "main_body",
      "retrieval_scope": "scientific",
      "modality": "text",
      "page": 5,
      "bbox": [80, 120, 520, 300],
      "source_location": {
        "paper_id": "paper_xxx",
        "evidence_id": "paper_xxx_p5_b128",
        "page": 5,
        "bbox": [80, 120, 520, 300]
      },
      "content_api": "/agent/content?evidence_id=paper_xxx_p5_b128&before=2&after=2"
    }
  ]
}
```

### GET /agent/content

根据 evidence anchor 读取上下文。短期可封装 `/evidence/{evidence_id}/context`。参考 Sciverse `content(doc_id, offset, limit)` 的理念：Search 不返回大段全文，Content 专门用于核验与扩展上下文。

```http
GET /agent/content?evidence_id=paper_xxx_p5_b128&before=2&after=2
```

返回建议：

```json
{
  "paper_id": "paper_xxx",
  "evidence_id": "paper_xxx_p5_b128",
  "current": {
    "quote": "...",
    "representation_text": "...",
    "section_type": "results",
    "page": 5,
    "bbox": [80, 120, 520, 300]
  },
  "before_blocks": [],
  "after_blocks": [],
  "reference_sentences": [],
  "asset_refs": [
    {
      "asset_id": "asset_fig3",
      "asset_type": "figure",
      "label": "Figure 3",
      "resource_api": "/agent/resources/asset_fig3"
    }
  ],
  "context_text": "...",
  "context_hash": "sha256..."
}
```

中期可新增 Sciverse-style offset 版本：

```http
GET /papers/{paper_id}/content?offset=24000&limit=2000
```

返回：

```json
{
  "paper_id": "paper_xxx",
  "offset": 24000,
  "text": "...",
  "chars_returned": 2000,
  "next_offset": 26000,
  "more": true,
  "covered_evidence_ids": ["paper_xxx_p5_b128"]
}
```

### POST /agent/evidence_pack

生成 Agent 可直接注入 prompt 的证据包。短期可封装 `/evidence/context_pack` 并补充 `claim`、`confidence`、`verified`、`evidence_markdown`、`source_location`、`context`。

参考 Sciverse Evidence Pack cookbook，Evidence Pack 至少要标准化：

```text
claim
quote
doc_id/paper_id
chunk_id/evidence_id
offset 或 page/bbox
title
year
confidence
```

请求：

```json
{
  "mode": "query",
  "query": "What is the main result?",
  "claims": [],
  "paper_ids": ["paper_xxx"],
  "top_k": 8,
  "score_threshold": 0.65,
  "need_content": true,
  "need_verification": true,
  "need_multimodal_assets": true,
  "max_tokens": 6000
}
```

`mode` 支持：

```text
query   先按问题检索，再打包 top evidence。
claims  对 claims 中每条 claim 分别检索、核验、打包。
```

返回建议：

```json
{
  "query": "What is the main result?",
  "evidence_pack": [
    {
      "citation_key": "[E1]",
      "claim": "What is the main result?",
      "quote": "...",
      "paper_id": "paper_xxx",
      "evidence_id": "paper_xxx_p5_b128",
      "representation_id": "paper_xxx_p5_b128_weak",
      "title": "Paper Title",
      "year": 2024,
      "section_type": "results",
      "modality": "text",
      "support_type": "direct",
      "verified": true,
      "confidence": 0.86,
      "usable_summary": "...",
      "context": "...",
      "page": 5,
      "bbox": [80, 120, 520, 300],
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
  "citations": [],
  "unverified_claims": [],
  "insufficient_evidence": false
}
```

约束：

- `quote` 必须来自原文 evidence/content，不允许由 LLM 改写。
- `confidence` 可先用 search score，后续叠加来源权威性、content 验证、NLI 支持度。
- 证据不足时设置 `insufficient_evidence=true`，不要强行拼 evidence。

### POST /agent/citation_grounding

给主 Agent 草稿答案逐句补引用。参考 Sciverse Citation Grounding cookbook：草稿拆 claim，逐条 search，读取 content 验证，无法验证标 `unverified`。

请求：

```json
{
  "draft_answer": "本文方法在强光下误差显著下降。该方法使用 APD 接收器。",
  "paper_ids": ["paper_xxx"],
  "top_k_per_claim": 5,
  "score_threshold": 0.65,
  "verification": {
    "method": "llm_nli",
    "strictness": "normal"
  }
}
```

返回建议：

```json
{
  "grounded_answer": "本文方法在强光下误差显著下降 [E1]。该方法使用 APD 接收器 [unverified]。",
  "citations": [
    {
      "citation_key": "[E1]",
      "claim": "本文方法在强光下误差显著下降",
      "evidence_id": "paper_xxx_p6_b18",
      "quote": "...",
      "verified": true,
      "support_type": "direct",
      "confidence": 0.82,
      "source_location": {
        "paper_id": "paper_xxx",
        "page": 6,
        "bbox": [100, 200, 500, 260]
      }
    }
  ],
  "unverified_claims": [
    {
      "claim": "该方法使用 APD 接收器",
      "reason": "No supporting evidence above threshold."
    }
  ]
}
```

### GET /agent/source/{evidence_id}

根据 evidence_id 回源 PDF、页码、bbox、quote、page image 和 asset。短期可封装 `/citations/{evidence_id}`。

### GET /agent/resources/{asset_id}

读取 figure/table/formula/PDF page image 等资源。参考 Sciverse `resource(file_name=...)`：该接口只返回二进制资源，不负责解释图片；图表理解由上层多模态模型或 EnrichmentService 完成。

安全规则：

```text
asset_id 必须来自系统记录；
不接受任意绝对路径；
不接受 ..；
不接受反斜杠；
不接受外部 URL；
校验 MIME type；
404 时允许降级为 PDF page/bbox 回源。
```

响应：

```text
Content-Type: image/png | image/jpeg | application/pdf
Content-Disposition: inline; filename="fig3.png"
body: binary
```

### GET /papers/{paper_id}/figures

列出论文图资源和对应 evidence。

### GET /papers/{paper_id}/tables

列出论文表格资源和对应 evidence。

### GET /papers/{paper_id}/formulas

列出论文公式资源和对应 evidence。

### POST /papers/meta_search

论文级检索接口，只用于找论文，不用于回答论文内容。内容型问题必须继续走 `/agent/evidence/search` 和 `/agent/evidence_pack`。

## Phase 9.5 当前实现状态

更新时间：2026-07-09。

当前 Agent API 已完成第一版注册与实现：

- `/agent/evidence/search`：可用，封装 dense evidence search，并补 `source_location`、`content_api`、`asset_refs`。
- `/agent/content`：可用，封装 block-level evidence context，并返回 current、before/after blocks、reference_sentences、spatial_neighbors、context_text。
- `/agent/evidence_pack`：可用，支持 `query` 模式；`claims` 模式已预留并以逐 claim 聚合方式实现。
- `/agent/citation_grounding`：可用，当前为规则版 claim splitting + search + score threshold 验证。
- `/agent/source/{evidence_id}`：可用，封装 citation resolve，并补标准 `source_location`。
- `/agent/resources/{asset_id}`：已注册，当前返回已登记 `asset_path` 的资源定位信息，不直接传输二进制。
- `/papers/meta_search`：已注册，当前为本地 metadata 检索。
- `/papers/{paper_id}/content`：已注册，当前用 evidence block 拼接近似全文 offset。
- `/papers/{paper_id}/figures`、`/tables`、`/formulas`：已注册，当前按 `EvidenceUnit.modality` 枚举资源 evidence。

后端验证：

```text
ruff check .        passed
pytest              119 passed, 1 skipped
```
