# API 草案

## 已实现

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

基于当前 `EMBEDDING_MODEL` 做 dense vector search。

请求：

```json
{
  "query": "What is the main limitation?",
  "top_k": 5
}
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
      "text_proxy": "...",
      "score": 0.86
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
