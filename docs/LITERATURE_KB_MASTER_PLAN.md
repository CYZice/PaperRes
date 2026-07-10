# 多模态文献知识库总计划

## 1. 项目定位

本项目从零实现一个面向 AI Scientist 的强大文献知识库系统。它不是普通文献管理器，也不是简单 RAG 问答系统，而是科研智能体的证据底座。

核心目标：

从论文、报告、数据说明文档等科研材料中抽取可追溯、可检索、可引用的 evidence_unit，并为上层科研智能体提供可靠的 evidence_pack，使系统能够基于真实文献生成科学假设、研究计划、实验设计和引用列表。

一句话定义：

构建一个支持 PDF 入库、学术解析、多模态证据单元构建、混合检索、引用回源、证据包输出和智能体调用的 Literature Evidence Base。

## 2. 设计原则

1. 证据优先，不以摘要代替原文。
2. 所有回答必须能回到 paper_id、page、bbox、quote。
3. 文献不是普通 chunk，而是结构化 evidence_unit。
4. 先实现稳定闭环，再增强多模态和智能体能力。
5. 后端能力优先，前端演示服务于可验证性。
6. 核心流程可复现，避免黑箱式 Agent。
7. 外部工具可替换，内部数据结构保持稳定。

## 3. 总体架构

系统分为 10 个核心模块：

1. Ingestion Service
   - 接收 PDF 文件、PDF URL、DOI、arXiv ID。
   - 创建 paper_id、task_id。
   - 保存原始文件。
   - 管理入库任务状态。

2. Metadata Service
   - 提取标题、作者、年份、摘要、DOI、arXiv ID、期刊/会议。
   - 后期接入 GROBID、Crossref、OpenAlex。

3. Parsing Service
   - 第一阶段使用 PyMuPDF 跑通文本、页码、bbox 抽取。
   - 第二阶段接入 MinerU 作为主解析器。
   - 第三阶段接入 GROBID 补全学术结构和 references。

4. Evidence Builder
   - 将解析结果转为统一 evidence_unit。
   - 支持 paragraph、heading、table、formula、figure、caption、reference、table_cell。
   - 维护 section、page、bbox、modality、text_proxy。

5. Enrichment Service
   - 为表格、公式、图片生成可检索 text_proxy。
   - 后续接 Qwen-VL 生成图像/图表解释。
   - 抽取 limitation、future_work、method、result、dataset 等科研语义标签。

6. Index Service
   - 写入 PostgreSQL。
   - 使用 pgvector 建立向量索引。
   - 使用 PostgreSQL Full Text Search 建立关键词索引。
   - 后续可扩展 Elasticsearch / OpenSearch。

7. Retrieval Service
   - 支持 dense vector search。
   - 支持 keyword search。
   - 支持 hybrid search。
   - 支持 rerank。
   - 支持 paper、year、section、modality、field 等过滤。

8. Context Pack Service
   - 面向科研智能体输出 evidence_pack。
   - 每条证据带 citation_key、evidence_id、quote、usable_summary、support_type。
   - 区分 direct、inferred、background、contradictory、unsupported。

9. Citation Service
   - 根据 evidence_id 回源到 PDF。
   - 返回 paper_id、pdf_url、page、bbox、quote。
   - 支持前端 PDF.js 页码跳转和高亮。

10. Agent Tool Layer
    - 将知识库能力包装为智能体工具。
    - 提供 search_literature_evidence、ingest_paper、resolve_citation、format_references。
    - 后续接入 Qwen-Agent、LangGraph 或自研多智能体编排。

## 4. 推荐技术栈

### 4.1 后端

- Python 3.11+
- FastAPI
- Pydantic v2
- SQLAlchemy 2.x
- Alembic
- PostgreSQL
- pgvector
- Redis
- RQ 或 Celery

MVP 推荐先使用 RQ + Redis，原因是任务模型简单、调试方便。后期任务复杂后再切 Celery。

### 4.2 文档解析

- PyMuPDF：第一阶段基础 PDF 文本、页码、bbox。
- MinerU：主解析器，用于复杂版面、表格、公式、图片、OCR。
- GROBID：学术元数据、参考文献、引用上下文、TEI XML。

### 4.3 检索与模型

- Embedding：bge-m3、Qwen text embedding、DashScope embedding。
- Reranker：bge-reranker、Qwen rerank、DashScope rerank。
- LLM：Qwen / 阿里云百炼。
- 多模态：Qwen-VL。

### 4.3.1 统一模型接入层

所有模型调用必须先经过后端统一的 `ModelGateway`，业务服务不直接绑定具体厂商 API。

第一版只提供轻量统一入口和 fake provider：

- `embed_texts`：向量化 evidence 的 `text_proxy` 和检索 query。
- `rerank`：对 dense / keyword 初筛候选证据重排。
- `complete_text` / `complete_json`：用于关键证据提取、元数据补全、章节识别、chunk 优化和 context_pack 摘要。
- `describe_image`：用于图片、图表、公式、表格截图的多模态 text_proxy 生成。

真实模型 provider 后续优先接入 DashScope/Qwen/bge/Qwen-VL；本地开发和测试默认使用 `MODEL_PROVIDER=fake`，不调用外部 API。

### 4.4 前端

- React + TypeScript + Vite。
- PDF.js。
- 基础页面包括：上传、任务状态、文献详情、证据检索、PDF 引用回源高亮。

### 4.5 部署

- docker-compose 管理 PostgreSQL、pgvector、Redis、后端服务。
- 本地 storage 目录存储 PDF、解析结果、图片资产。
- 后期可替换为 MinIO / OSS。

## 5. 目录结构

建议仓库结构：

```text
literature-kb/
  backend/
    app/
      main.py
      core/
        config.py
        logging.py
        ids.py
      api/
        routes/
          health.py
          papers.py
          tasks.py
          evidence.py
          citations.py
          references.py
      schemas/
        papers.py
        tasks.py
        evidence.py
        citations.py
      models/
        paper.py
        ingestion_task.py
        evidence_unit.py
        evidence_embedding.py
        qa_log.py
      db/
        session.py
        base.py
        migrations/
      services/
        ingestion_service.py
        metadata_service.py
        parsing_service.py
        evidence_builder.py
        embedding_service.py
        retrieval_service.py
        context_pack_service.py
        citation_service.py
        reference_service.py
      parsers/
        pymupdf_parser.py
        mineru_parser.py
        grobid_parser.py
      tasks/
        worker.py
        ingestion_tasks.py
      tests/
    pyproject.toml
    alembic.ini
  frontend/
    src/
      pages/
      components/
      api/
      styles/
    package.json
  storage/
    pdfs/
    parsed/
    assets/
  docs/
    api.md
    data_model.md
    agent_tools.md
  docker-compose.yml
  README.md
```

第一阶段可以只创建 backend、storage、docs 和 docker-compose，前端在引用回源阶段再开始。

## 6. 数据模型

### 6.1 papers

保存论文级元数据。

字段：

- paper_id: 主键。
- title: 标题。
- authors: 作者 JSON。
- year: 年份。
- doi: DOI。
- arxiv_id: arXiv ID。
- venue: 期刊/会议。
- abstract: 摘要。
- source_type: upload / pdf_url / doi / arxiv。
- source_url: 来源链接。
- pdf_path: 本地 PDF 路径。
- metadata: 扩展元数据 JSON。
- created_at。
- updated_at。

### 6.2 ingestion_tasks

保存入库任务状态。

状态：

- pending
- downloading
- saved
- parsing
- building_evidence
- embedding
- indexing
- completed
- failed

字段：

- task_id: 主键。
- paper_id。
- status。
- stage。
- progress。
- error_message。
- created_at。
- updated_at。

### 6.3 evidence_units

系统最核心的表。

字段：

- evidence_id: 主键。
- paper_id。
- page。
- section。
- modality: text / table / table_cell / formula / figure / caption / reference。
- block_type: paragraph / heading / abstract / method / result / limitation / future_work / table / equation / chart。
- content: 原始内容。
- text_proxy: 可检索文本代理。
- bbox: 页面坐标 JSON。
- asset_path: 图片、表格截图等资源路径。
- parser: pymupdf / mineru / grobid。
- confidence。
- metadata。
- created_at。

### 6.4 evidence_embeddings

保存 evidence_unit 的向量。

字段：

- id。
- evidence_id。
- embedding_model。
- embedding vector。
- created_at。

向量维度根据模型确定。MVP 可先用 1024 维，后续迁移时通过 embedding_model 区分版本。

### 6.5 qa_logs

保存问答与证据调用记录，便于答辩展示和调参。

字段：

- qa_id。
- query。
- filters。
- retrieved_evidence_ids。
- context_pack。
- answer。
- citations。
- created_at。

## 7. Evidence Unit 设计

### 7.1 文本段落

```json
{
  "evidence_id": "paper001_p3_b12",
  "paper_id": "paper001",
  "page": 3,
  "section": "Methods",
  "modality": "text",
  "block_type": "paragraph",
  "content": "The proposed system uses ...",
  "text_proxy": "The proposed system uses ...",
  "bbox": [72, 180, 520, 236]
}
```

### 7.2 表格

表格不能只存 HTML，还需要面向检索的 text_proxy。

```json
{
  "evidence_id": "paper001_p6_table2",
  "paper_id": "paper001",
  "page": 6,
  "section": "Experiments",
  "modality": "table",
  "block_type": "table",
  "content": "<table>...</table>",
  "text_proxy": "Table 2 compares baseline methods and the proposed method on accuracy, latency, and robustness.",
  "bbox": [50, 230, 540, 620]
}
```

### 7.3 表格单元格

第二阶段支持，用于实现精确来源追溯。

```json
{
  "evidence_id": "paper001_p6_table2_r3_c4",
  "paper_id": "paper001",
  "page": 6,
  "section": "Experiments",
  "modality": "table_cell",
  "block_type": "cell",
  "content": "92.3%",
  "text_proxy": "In Table 2, method Ours achieves accuracy 92.3%.",
  "bbox": [310, 421, 360, 438],
  "metadata": {
    "table_id": "table2",
    "row_header": "Ours",
    "col_header": "Accuracy"
  }
}
```

### 7.4 公式

```json
{
  "evidence_id": "paper001_p4_eq2",
  "paper_id": "paper001",
  "page": 4,
  "section": "Model",
  "modality": "formula",
  "block_type": "equation",
  "content": "SNR = \\frac{P_s}{P_n}",
  "text_proxy": "Equation 2 defines signal-to-noise ratio as signal power divided by noise power.",
  "bbox": [120, 330, 480, 370]
}
```

### 7.5 图像/图表

```json
{
  "evidence_id": "paper001_p5_fig3",
  "paper_id": "paper001",
  "page": 5,
  "section": "Results",
  "modality": "figure",
  "block_type": "chart",
  "content": "Figure 3",
  "text_proxy": "Figure 3 shows the error trend under different ambient light levels.",
  "asset_path": "storage/assets/paper001/fig3.png",
  "bbox": [80, 120, 520, 460]
}
```

## 8. API 设计

### 8.1 健康检查

GET /health

返回：

```json
{
  "status": "ok"
}
```

### 8.2 PDF 入库

POST /papers/ingest

支持 multipart 上传和 JSON 输入。

请求字段：

- source_type: upload / pdf_url / doi / arxiv。
- file: PDF 文件。
- url: PDF URL。
- doi。
- arxiv_id。
- metadata。
- options。

返回：

```json
{
  "paper_id": "paper_001",
  "task_id": "task_001",
  "status": "processing"
}
```

### 8.3 批量入库

POST /papers/batch_ingest

给后续文献检索 Agent 使用。

返回：

```json
{
  "tasks": [
    {
      "paper_id": "paper_001",
      "task_id": "task_001"
    }
  ]
}
```

### 8.4 任务状态

GET /tasks/{task_id}

返回：

```json
{
  "task_id": "task_001",
  "paper_id": "paper_001",
  "status": "parsing",
  "stage": "pymupdf_parsing",
  "progress": 0.45
}
```

### 8.5 文献详情

GET /papers/{paper_id}

返回：

```json
{
  "paper_id": "paper_001",
  "title": "...",
  "authors": ["..."],
  "year": 2025,
  "doi": "...",
  "abstract": "...",
  "pdf_url": "/files/paper_001.pdf",
  "evidence_count": 248
}
```

### 8.6 证据检索

POST /evidence/search

请求：

```json
{
  "query": "某技术路线的主要限制是什么？",
  "top_k": 10,
  "filters": {
    "paper_ids": ["paper_001"],
    "modality": ["text", "table", "figure", "formula"],
    "section": ["Methods", "Results"]
  }
}
```

返回：

```json
{
  "evidence": [
    {
      "evidence_id": "paper001_p4_b08",
      "paper_id": "paper_001",
      "title": "...",
      "page": 4,
      "section": "Results",
      "modality": "text",
      "content": "...",
      "score": 0.86
    }
  ]
}
```

### 8.7 智能体证据包

POST /evidence/context_pack

这是主智能体最重要的调用接口。

请求：

```json
{
  "query": "这个方向有哪些可验证的研究假设？",
  "top_k": 12,
  "need_summary": true,
  "need_references": true,
  "filters": {
    "field": "AI for Science",
    "year_from": 2020
  }
}
```

返回：

```json
{
  "query": "这个方向有哪些可验证的研究假设？",
  "context_pack": [
    {
      "evidence_id": "paper001_p4_b08",
      "citation_key": "[1]",
      "paper_id": "paper_001",
      "paper_title": "...",
      "page": 4,
      "section": "Results",
      "modality": "text",
      "quote": "...",
      "usable_summary": "该证据说明某方法在特定条件下存在性能瓶颈。",
      "support_type": "direct"
    }
  ],
  "references": [
    {
      "citation_key": "[1]",
      "paper_id": "paper_001",
      "title": "...",
      "authors": ["..."],
      "year": 2024,
      "doi": "..."
    }
  ]
}
```

### 8.8 引用回源

GET /citations/{evidence_id}

返回：

```json
{
  "evidence_id": "paper001_p4_b08",
  "paper_id": "paper_001",
  "title": "...",
  "page": 4,
  "bbox": [80, 210, 520, 260],
  "quote": "...",
  "pdf_url": "/files/paper_001.pdf",
  "page_image_url": "/files/paper_001/pages/4.png"
}
```

### 8.9 References 格式化

POST /references/format

请求：

```json
{
  "evidence_ids": [
    "paper001_p4_b08",
    "paper002_p7_table1"
  ],
  "style": "gbt7714"
}
```

返回：

```json
{
  "references": [
    "[1] Author. Paper Title[J]. Journal, 2024. DOI: ...",
    "[2] Author. Paper Title[J]. Journal, 2023. DOI: ..."
  ]
}
```

## 9. 检索策略

### 9.1 第一阶段

只做向量检索。

流程：

query -> query embedding -> pgvector top_k -> metadata filter -> evidence list

### 9.2 第二阶段

增加关键词检索。

流程：

query -> dense search top 30
query -> PostgreSQL FTS top 30
merge -> deduplicate -> score fusion -> top_k

### 9.3 第三阶段

增加 rerank 和证据压缩。

流程：

query -> hybrid search top 50 -> reranker top 12 -> evidence summarization -> context_pack

### 9.4 第四阶段

增加科研语义检索。

支持查询：

- 只查 limitation。
- 只查 future_work。
- 查 datasets。
- 查 baselines。
- 查 methods。
- 查 negative results。
- 查 contradictory evidence。
- 查支持某假设的 direct evidence。

## 10. 主智能体接入方式

主智能体不直接读数据库，只调用工具。

工具 1：

search_literature_evidence(query, filters)

底层调用：

POST /evidence/context_pack

工具 2：

ingest_paper(source)

底层调用：

POST /papers/ingest

工具 3：

resolve_citation(evidence_id)

底层调用：

GET /citations/{evidence_id}

工具 4：

format_references(evidence_ids, style)

底层调用：

POST /references/format

主智能体提示词硬约束：

```text
你必须只根据 context_pack 回答。
每个关键结论必须引用 evidence_id。
如果证据不足，必须明确说“当前文献库未找到直接证据”。
不要编造参考文献。
区分 direct evidence 和 inferred evidence。
```

## 11. 前端演示目标

前端不追求大而全，优先服务答辩展示和系统验证。

页面 1：文献上传

- 上传 PDF。
- 展示 task_id。
- 展示任务状态和进度。

页面 2：文献详情

- 展示标题、作者、摘要、年份、DOI。
- 展示 evidence_count。
- 展示解析状态。

页面 3：证据检索

- 输入问题。
- 展示 evidence list。
- 展示 page、section、quote、score。
- 点击 evidence_id 跳转 PDF。

页面 4：PDF 引用回源

- 使用 PDF.js 加载 PDF。
- 跳转到指定 page。
- 根据 bbox 高亮原文区域。

页面 5：Context Pack 调试

- 输入科研问题。
- 查看 context_pack。
- 查看 references。
- 查看 support_type。

## 12. 迭代路线

### Phase 0：工程骨架

目标：

项目能启动，后端服务、数据库、Redis、目录结构完整。

任务：

1. 创建 backend FastAPI 项目。
2. 创建 docker-compose。
3. 创建 PostgreSQL + pgvector。
4. 创建 Redis。
5. 创建配置系统。
6. 创建健康检查接口。
7. 创建基础测试。

验收：

- docker-compose up 可启动依赖。
- FastAPI /health 返回 ok。
- 测试可运行。

### Phase 1：PDF 入库

目标：

上传一篇 PDF，系统能保存文件并生成 paper_id / task_id。

任务：

1. 实现 /papers/ingest。
2. 保存 PDF 到 storage/pdfs/{paper_id}.pdf。
3. 写入 papers。
4. 写入 ingestion_tasks。
5. 实现 /tasks/{task_id}。

验收：

- 可以上传 PDF。
- 可以查询任务状态。
- 文件路径正确保存。

### Phase 2：基础解析

目标：

用 PyMuPDF 抽取文本、页码、bbox，跑通最小解析链路。

任务：

1. 实现 pymupdf_parser。
2. 按页抽取 text blocks。
3. 保存 parsed JSON。
4. 更新任务状态。

验收：

- 一篇论文能产生 parsed_result.json。
- 每个 block 有 page、text、bbox。

### Phase 3：Evidence Builder

目标：

将 parsed blocks 转成 evidence_units。

任务：

1. 设计 EvidenceUnit schema。
2. 生成 evidence_id。
3. 初步识别 heading / paragraph。
4. 写入 evidence_units。
5. 实现 GET /papers/{paper_id} 返回 evidence_count。

验收：

- 每篇论文产生 evidence_units。
- 每个 evidence_unit 可回源页码。

### Phase 3.5：Model Gateway 基础层

目标：

在进入向量化和检索前，先建立统一模型接入层，保证后续 embedding、rerank、LLM、多模态调用都有稳定入口。

任务：

1. 新增 `ModelGateway`。
2. 实现 fake provider。
3. 增加模型配置项。
4. 增加最小单元测试。
5. 文档中明确所有模型调用点。

验收：

- 无 API key 时测试可运行。
- fake embedding 维度与配置一致。
- 未实现 provider 返回清晰错误。

### Phase 4：Embedding 与向量索引

目标：

evidence_units 可以被语义检索。

任务：

1. 通过 `ModelGateway.embed_texts` 接入 embedding。
2. 首先实现 fake/local embedding 方便测试。
3. 再实现 DashScope/Qwen embedding。
4. 写入 evidence_embeddings。
5. 提供按 paper 重建 embedding 的 API。

验收：

- 每个 text_proxy 有 embedding。
- 数据库里能执行向量近邻查询。
- `POST /papers/{paper_id}/embeddings/build` 可重复运行且不产生重复 embedding。
- 真实 DashScope/Qwen embedding 必须输出 1024 维，匹配当前 pgvector 表结构。

### Phase 5：基础证据检索

目标：

实现 /evidence/search。

任务：

1. 查询文本通过 `ModelGateway.embed_texts` 生成 embedding。
2. 使用 pgvector dense search 获取 top_k。
3. 返回 evidence list。
4. 支持 paper_ids / modality / section 过滤作为后续小迭代。

验收：

- 输入问题能返回相关 evidence。
- 返回值包含 evidence_id、page、section、content、score。
- 当前阶段只做 dense vector search；hybrid search 和 rerank 放到 Phase 10。

### Phase 6：Context Pack

目标：

主智能体可以直接使用证据包。

任务：

1. 实现 /evidence/context_pack。
2. 为证据分配 citation_key。
3. 生成 quote。
4. 生成 usable_summary。
5. 生成 references。
6. 区分 support_type。

验收：

- 返回结构稳定。
- 可以直接喂给主智能体。
- 不返回无来源结论。

### Phase 7：引用回源

目标：

实现 evidence_id 到 PDF 原文位置的跳转能力。

任务：

1. 实现 /citations/{evidence_id}。
2. 返回 pdf_url、page、bbox、quote。
3. 生成或提供 page_image_url。
4. 前端用 PDF.js 高亮。

验收：

- 点击 evidence_id 能定位原文页。
- bbox 高亮位置基本准确。

### Phase 8：MinerU 接入

目标：

提高解析能力，支持复杂版面、表格、公式、图片。

任务：

1. 封装 mineru_parser。
2. 支持 CLI / REST / SDK 中至少一种集成方式。
3. 保存 MinerU 输出 Markdown / JSON / assets。
4. 将 MinerU blocks 适配成 evidence_units。

验收：

- 复杂 PDF 解析质量明显高于 PyMuPDF。
- 表格、公式、图片能生成 evidence_unit。

### Phase 9：GROBID 接入

目标：

补全学术元数据和 references。

任务：

1. 封装 grobid_parser。
2. 解析 title、authors、abstract。
3. 解析 references。
4. 解析 citation context。
5. 合并到 papers.metadata。

验收：

- papers 元数据更准确。
- references 可格式化输出。

GROBID P2：还没完全做完，但已经不再是 Sciverse-style Agent API 的前置阻塞。

当前已经有 `DocumentIR`、GROBID section/callout 轻量融合、`section_path` metadata 传播、`retrieval_scope`、`retrieval_policy` 和 `semantic_role`。计划里的“page/bbox overlap → exact/substring → fuzzy text match”目前还没有完整实现，尤其没有做 MinerU block 与 GROBID TEI block 的系统性 bbox overlap 对齐。

建议把 P2 拆成四级：

```text
P2-L0：rule-only section propagation
    当前基本具备：section aliases、retrieval_policy、retrieval_scope、header/footer 排除。

P2-L1：GROBID coarse fusion
    当前已有雏形：TEI sections/callouts 传播到 MinerU block metadata。
    下一步加强 body/back/listBibl 边界。

P2-L2：text fuzzy alignment
    用 exact / substring / fuzzy text match 对齐 GROBID paragraph/sentence 与 MinerU text block。

P2-L3：bbox overlap alignment
    用 page + bbox overlap 对齐 GROBID TEI block 与 MinerU block。
```

当前应优先做：

```text
P2-L1 + Sciverse-style Agent API
```

而不是等待完整 P2-L3。

P3：仍然要做，但应该基于新 IR 做。

Hybrid/rerank、figure-level/panel-level 检索、query intent 扩展仍有价值。它们的目标是提升召回和排序质量，不是修复 references/back matter 污染。References、Funding、Author contribution 等应先在结构过滤层被排除或按 scope 显式召回。

### Phase 9.5：Sciverse-style Agent API

目标：

把当前 Evidence API 底座产品化为科研智能体可稳定调用的本地文献证据 API 层。

参考 Sciverse 的核心模式：

```text
agentic-search
→ content(doc_id, offset, limit)
→ evidence markdown
→ final answer with citations
```

本项目对应：

```text
/api/v1/agent/evidence/search
→ /api/v1/agent/content
→ /api/v1/agent/evidence_pack
→ /api/v1/agent/source/{evidence_id}
→ /api/v1/agent/resources/{asset_id}
```

任务：

1. 新增 `/api/v1/agent/evidence/search`，薄封装现有 `/evidence/search`，但返回稳定的 `source_location`。
2. 新增 `/api/v1/agent/content`，薄封装现有 `/evidence/{evidence_id}/context`，返回 current、before/after blocks、reference_sentences、assets、context_text。
3. 新增 `/api/v1/agent/evidence_pack`，薄封装 `/evidence/context_pack`，补充 `items`、`confidence`、`coverage`、`evidence_markdown`、`source_location`、可压缩上下文。
4. 新增 `/api/v1/agent/citation_grounding`，支持草稿答案拆 claim、逐条检索、content 核验、claims/verdict 标注。
5. 新增 `/api/v1/agent/source/{evidence_id}`，薄封装 `/citations/{evidence_id}`。
6. 预留 `/api/v1/agent/resources/{asset_id}`，对 figure/table/formula/PDF page image 资源做统一回源。
7. 新增或预留 `/api/v1/papers/meta_search`，把论文级检索和证据级检索分开。
8. 新增或预留 `/api/v1/papers/{paper_id}/content?offset=&limit=`，中期支持 Sciverse-style 全文 offset 分段读取。
9. 新增或预留 `/api/v1/papers/{paper_id}/figures`、`/tables`、`/formulas`，让多模态资源可枚举。
10. 编写 Agent 使用约束：回答科研问题前先 search，高分证据再 content，最终只基于 evidence_pack 回答，每个 claim 必须绑定 evidence_id。

验收：

- Agent 只调用 `/api/v1/agent/*` 和 `/api/v1/papers/*` 就能完成 `meta_search -> search -> content -> evidence_pack -> source resolve`。
- 每个 search hit 至少包含 `paper_id`、`evidence_id`、`representation_id`、`page`、`bbox`、`score`、`retrieval_scope`。
- 每个 evidence pack item 至少包含 `claim`、`citation_key`、`quote`、`usable_summary`、`support_type`、`confidence`、`source_location`。
- Citation Grounding 对无法验证的 claim 输出 `claims[].verdict=unverified`，不能强行附会引用。
- 引用点击可回到 PDF page/bbox 或 asset。
- 多模态 evidence pack item 可带 `asset_refs`，资源通过 `/api/v1/agent/resources/{asset_id}` 获取。

当前实现状态（2026-07-09）：

- Phase 9.5.1 Agent API Contract Freeze 已落地，新增稳定 `/api/v1` Agent-facing 契约。
- 已注册并实现 `/api/v1/agent/evidence/search`、`/api/v1/agent/content`、`/api/v1/agent/evidence_pack`、`/api/v1/agent/citation_grounding`、`/api/v1/agent/source/{evidence_id}`。
- 已注册 `/api/v1/agent/resources/{asset_id}`，第一版返回已登记 `asset_path` 的资源定位信息和预留 `download_url`；正式安全下载、MIME 校验、page image / panel crop 后续补齐。
- 已注册并部分实现 `/api/v1/papers/meta_search`、`/api/v1/papers/{paper_id}/content`、`/api/v1/papers/{paper_id}/figures`、`/api/v1/papers/{paper_id}/tables`、`/api/v1/papers/{paper_id}/formulas`。
- 旧 `/agent/*` 不再注册为稳定入口；旧 `/papers/meta_search` 不再作为 Agent-facing 稳定路径。
- 所有 Agent-facing 成功响应包含 `schema_version`、`request_id`、`warnings`；业务错误统一返回 `error.code/message/details/request_id`。
- Evidence Pack 主字段已改为 `items`，Citation Grounding 主字段已改为 `claims`。
- 当前 `/api/v1/papers/{paper_id}/content` 使用 evidence block 拼接近似全文 offset，后续可替换为 `PaperContentSpan`。
- Citation Grounding 当前为规则版：拆 claim、检索、读取 content、按 `score_threshold` 标注 verdict；LLM/NLI 验证后续接入。
- Phase 9.5.2-9.5.4 已落地：Agent search 支持 evidence-level 去重、paper diversity、back matter 过滤和 warnings；Agent content 支持 before/after 实际窗口、source quote 和临时 asset refs；Evidence Pack 已升级为 `evidence_pack.v2`。
- Phase 9.7 P0 已落地：paper 级 embedding build 默认改为 ensure 语义，按 `embedding_model + embedding_dim + status + text_hash` 跳过 fresh embedding；支持 `force_rebuild`；会清理 stale / non-vectorizable 当前模型 embedding；检索层只读取 fresh active embedding。
- Context Pack 的模型 JSON 输出已强化：提示词要求顶层 `items` 并提供 EXAMPLE INPUT / EXAMPLE JSON OUTPUT；网关保留 `response_format={"type":"json_object"}`，后端兼容顶层 array、`evidence`、`results` 并用 Pydantic 校验。
- 已新增和扩展 `test_agent_api.py`、`test_agent_reserved_routes.py`、`test_context_pack_service.py`、`test_model_gateway.py`、`test_embedding_index_service.py`、`test_retrieval_service.py`、`test_enrichment_service.py`；后端全量测试通过：`144 passed, 1 skipped`。

详细路线见 [`sciverse_inspired_agent_api_plan.md`](sciverse_inspired_agent_api_plan.md)。

### Phase 9.5.2：Agent Evidence Search Hardening

目标：

把 `/api/v1/agent/evidence/search` 从“契约稳定”升级为“主 Agent 可稳定依赖的检索入口”。

当前实现：

1. `score_threshold=null` 默认按 0.0 过滤；confidence 阈值为 high >= 0.8、medium >= 0.5、否则 low。
2. Agent-facing search 默认按 `evidence_id` 去重，同一 evidence 多个 representation 只保留最高分结果。
3. `max_per_paper` 在最终输出层 enforce。
4. `diversify_by_paper=true` 时按 paper bucket 做 round-robin。
5. scientific scope 在 Agent 层额外过滤 references、author_contributions、acknowledgements、funding、competing_interests、additional_information、header_footer。
6. 每个 hit 返回 paper metadata、source_location、content_url、source_url；`include.score_breakdown=true` 时返回 dense/final score 预留。
7. warnings 支持 `LOW_CONFIDENCE_RESULTS`、`EMPTY_RESULTS_AFTER_FILTERING`、`PARTIAL_DIVERSITY`。

验收：

- 主结果类 query 不返回 references / author contributions。
- `max_per_paper=1` 时每篇论文最多返回 1 条。
- 多论文结果不会被单篇论文刷屏。
- 每个 hit 都有 paper、source_location、content_url、source_url。

### Phase 9.5.3：Agent Content Hardening

目标：

让 search hit 可以被上下文核验。

当前实现：

1. `current.quote` 通过 modality-aware source quote 生成：text 用原文，figure/table 避免裸 JSON，formula 优先 LaTeX/content。
2. `before_blocks` / `after_blocks` 严格按请求 before/after 返回；before 先取最近 N 个，再按阅读顺序输出。
3. `context_text` 必须包含完整 quote，预算不足时裁剪邻近上下文而不是截断 quote。
4. `asset_refs` 使用现有 `asset_path` 生成临时资源引用，`download_available=false`。
5. caption / label / section_path 已稳定 fallback。
6. 仍不引入 `PaperContentSpan` 表，保留后续 offset-level content 对齐空间。

验收：

- 每个 search hit 的 content_url 都能成功返回。
- current.quote 必须来自 EvidenceUnit.content。
- context_text 必须包含 current.quote。
- figure/table/formula evidence 能返回 asset_refs。

### Phase 9.5.4：Evidence Pack v2

目标：

让主 Agent 拿到标准证据包，而不是散乱 hits。

当前实现：

1. 响应升级为 `schema_version=evidence_pack.v2`。
2. query mode 使用 `claim_id=query_001`、`claim=null`、`query=<原问题>`；claims mode 每个 claim 独立检索。
3. `citation_key` 在 max_tokens item 级裁剪后重新编号，`evidence_markdown` 只由最终 JSON items 生成。
4. quote 统一使用 source quote helper，不信任模型生成 quote。
5. `support_type` 归一化为 direct / background / unsupported；direct 且分数达到 verification threshold 才 `verified=true`。
6. coverage 增加 `weakly_supported_claims`，background 不等同于强支持。
7. Context Pack LLM 输出通过 JSON object prompt + Pydantic 校验 + array/evidence/results 兼容，减少无意义 fallback。

### Phase 9.7：向量化增量更新优化

目标：

避免每次 evidence rebuild 后无差别重算 embedding。

当前状态：

```text
EvidenceRepresentation 已有 text_hash。
EvidenceEmbedding 已记录 representation_id、embedding_model、text_hash。
EmbeddingIndexService 支持按 paper ensure 和按 representation_ids ensure。
默认跳过 fresh embedding；force_rebuild=true 时显式重建目标 scope。
```

当前实现：

1. `build_for_paper` 默认跳过 `embedding_model + embedding_dim + status + representation.text_hash` 未变化的 embedding。
2. `/papers/{paper_id}/embeddings/build?force_rebuild=true` 支持显式重建目标 paper 的可向量化 representation。
3. stale / failed / wrong_dim embedding 会删除后重建；inactive / indexable=false / failed / empty text representation 会清理当前模型旧 embedding。
4. 返回 `embedded_count`、`skipped_count`、`skipped_unchanged_count`、`skipped_not_indexable_count`、`deleted_stale_count`。
5. `representation_ids` 增量入口用于 enrichment 后只重建变化项，已有 fresh candidate 可直接 promotion。
6. RetrievalService 只读取 `status=success`、维度匹配且 `embedding.text_hash == representation.text_hash` 的 active/indexable representation。
7. PostgreSQL/pgvector 集成测试已补充连续 ensure 和 text_hash 变化重建场景；本地未设置 `TEST_DATABASE_URL` 时仍跳过真实数据库验证。

### Phase 9.6：导入解析与 P2-L1/L2 Structure Fusion

目标：

提升解析可复现性和结构干净度。

任务：

1. MinerU parsed artifact registry：记录 content_list、layout、zip、assets、mineru_result。
2. parse quality 标记：pages、evidence_count、asset_count、ocr_enabled、fallback_reason。
3. pdf_sha256 去重和重复入库处理。
4. 解析失败恢复：保留 task error、允许 poll/resume/rebuild。
5. GROBID body / back / listBibl 粗边界增强。
6. references / acknowledgements / funding / competing interests / author contributions 修正。
7. section_path 稳定化。
8. citation marker 与 reference item 对齐。
9. exact / substring / fuzzy text alignment。

暂时不做完整 P2-L3 bbox overlap alignment。

### Phase 9.5.6：Source / Resource 实体化

目标：

让 PDF、图、表、公式资源真正可下载、可引用、可回源。

任务：

1. asset registry 正式化。
2. `GET /api/v1/agent/resources/{asset_id}/download`。
3. MIME 白名单。
4. storage root 内安全路径校验。
5. page image 支持。
6. figure crop 支持。
7. table html / markdown 支持。
8. formula latex / crop 支持。
9. source.highlight 与前端 PDF 高亮对齐。

### Phase 9.5.5：Citation Grounding v2

目标：

给草稿答案逐 claim 补引用，无法验证的内容明确标 `unverified`。

任务：

1. claim splitter 可替换。
2. claim -> search -> content。
3. verdict 支持 verified / partially_supported / contradicted / unverified。
4. 一个 claim 支持多个 evidence。
5. grounded_answer 引用插入稳定。
6. unsupported claim 不强行贴引用。

### Phase 10：混合检索与 Rerank

目标：

提升查准率和证据质量。

任务：

1. PostgreSQL FTS / BM25。
2. dense vector search。
3. keyword search。
4. dense + keyword 分数融合。
5. 接入 reranker。
6. section boost。
7. modality boost。
8. evidence dedup。
9. query intent 扩展。
10. score_breakdown 预留。

推荐流程：

```text
query
→ intent detection
→ scope / section / modality filter
→ dense top N
→ BM25/FTS top N
→ RRF fusion
→ rerank
→ dedup
→ max_per_paper / diversify_by_paper
→ top_k
```

query intent 扩展：

```text
main_result
method
dataset
metric
limitation
future_work
reference_query
author_contribution_query
funding_query
figure_query
table_query
formula_query
general
```

验收：

- 搜索结果更稳定。
- 复杂问题 top_k 证据更准确。
- main_result query 优先返回 abstract/results/discussion/conclusion。
- figure/table/formula query 能返回对应 modality evidence。
- 同一 evidence 不重复，同一 paper 不刷屏。

### Phase 10.5：Evidence Evaluation

目标：

建立小型评测集，让检索质量可测。

任务：

1. 构建 20～50 个 query 的人工评测集。
2. 标注正确 paper_id。
3. 标注正确 evidence_id。
4. 标注允许 section_type。
5. 标注禁止 section_type。
6. 标注是否需要 figure/table/formula。
7. 自动计算指标。

指标：

```text
Recall@5
Recall@10
MRR
references pollution rate
back matter pollution rate
citation grounding verified rate
EvidencePack quote hit rate
multi-paper diversity
```

验收：

- 每次检索改动后能跑 eval。
- 能看到 hybrid/rerank 是否真正提升。
- scientific search 的 references pollution rate 接近 0。
- EvidencePack quote hit rate 可统计。

### Phase 11：Resource + Multimodal Evidence

目标：

让图、表、公式成为一等 evidence，而不是附件。

任务：

1. Figure：caption weak representation、VLM representation、figure_type、summary_zh/summary_en、key_observations、axis_info、related_claim、limitations。
2. Table：markdown/html、structured summary、metrics、methods、datasets、key_findings、best_results。
3. Formula：latex、formula_type、summary_zh/summary_en、variables、role_in_paper、keywords。
4. 预留 panel-level evidence。
5. 预留 table-cell evidence。
6. 预留 formula sub-expression evidence。

验收：

- figure_query 能返回图像 evidence + asset。
- table_query 能返回表格 evidence + table html/markdown。
- formula_query 能返回公式 latex + 解释。
- EvidencePack item 支持 asset_refs。
- source resolve 能跳回 PDF page/bbox。

### Phase 12：科研语义层

目标：

支持 AI Scientist 假设生成。

任务：

1. 抽取 research gap。
2. 抽取 limitation。
3. 抽取 future work。
4. 抽取 method / dataset / metric / baseline。
5. 生成多论文对比矩阵。
6. 生成 evidence-backed hypothesis candidates。

验收：

- 系统能输出有证据支撑的研究缺口。
- 系统能为假设生成提供 evidence_pack。

## 13. MVP 范围

第一版必须完成：

1. FastAPI 工程骨架。
2. PostgreSQL + pgvector。
3. PDF 上传入库。
4. PyMuPDF 基础解析。
5. evidence_units 构建。
6. embedding 写入。
7. /evidence/search。
8. /evidence/context_pack。
9. /citations/{evidence_id}。

第一版暂不强制：

- 完整 MinerU。
- 完整 GROBID。
- 完整前端。
- 自动文献检索 Agent。
- 表格单元格级追溯。
- Qwen-VL 图像理解。

## 14. 第二版增强

1. MinerU 替换/增强 PyMuPDF。
2. GROBID 元数据和 references。
3. 表格 text_proxy。
4. 公式 text_proxy。
5. PDF.js 高亮前端。
6. BM25 / FTS + 向量混合检索。
7. Reranker。
8. References 格式化。

## 15. 第三版亮点

1. 表格单元格级引用。
2. 句子级 citation。
3. direct / inference / unsupported 证据分类。
4. limitation / future_work 自动提取。
5. research gap cards。
6. 多论文方法对比矩阵。
7. 自动生成 Evidence Pack 支撑科学假设。
8. 接入文献检索 Agent。
9. 接入主科研智能体。

## 16. 质量标准

### 16.1 数据质量

- 每个 evidence_unit 必须有 paper_id。
- 当前 representation 重构后，文本类 evidence_unit 必须有 `content`，可检索文本必须存在于 active/indexable `EvidenceRepresentation.text`；兼容期才保留 `text_proxy` 说法。
- PDF 来源 evidence_unit 必须有 page。
- bbox 可为空，但如果存在必须能用于前端高亮。
- parser 和 confidence 必须记录。

### 16.2 检索质量

- 查询结果应返回可读 quote。
- top_k 不应大量重复。
- 结果应支持按 paper 和 modality 过滤。
- context_pack 不应返回无来源总结。

### 16.3 引用质量

- References 禁止虚构。
- DOI、arXiv ID、title、authors 尽量保留原始来源。
- citation_key 必须能映射到 evidence_id。
- citation resolve 必须能回到 PDF。

### 16.4 系统质量

- 入库任务失败必须记录 error_message。
- 长任务必须可查询状态。
- 解析结果必须落盘，便于 debug。
- API schema 必须稳定。
- 每个阶段有最小测试。

## 17. 测试计划

### 17.1 单元测试

- ID 生成。
- 文件保存。
- PyMuPDF parser。
- Evidence Builder。
- Embedding provider mock。
- Retrieval filter。
- Citation resolve。

### 17.2 集成测试

- 上传 PDF -> 解析 -> evidence_units -> embedding -> search。
- search -> context_pack -> references。
- evidence_id -> citation resolve。

### 17.3 样例数据

准备 3 类 PDF：

1. 普通英文论文。
2. 中文论文/报告。
3. 含表格、公式、图片的复杂论文。

### 17.4 答辩演示测试

演示脚本：

1. 上传论文。
2. 查看入库状态。
3. 提问。
4. 返回证据包。
5. 点击引用跳转原文。
6. 展示 references。

## 18. 风险与应对

风险 1：MinerU 部署复杂。

应对：

第一阶段用 PyMuPDF 跑通架构，MinerU 作为可插拔 parser 接入。

风险 2：embedding API 不稳定或费用高。

应对：

实现 EmbeddingProvider 抽象，提供 fake provider 和本地模型 provider。

风险 3：bbox 不准。

应对：

MVP 只保证页码回源，bbox 高亮作为增强项逐步校准。

风险 4：复杂表格解析质量不稳定。

应对：

先做 table-level evidence，再做 cell-level evidence。

风险 5：Agent 幻觉引用。

应对：

上层智能体必须只使用 context_pack，引用必须绑定 evidence_id。

风险 6：项目过早膨胀。

应对：

严格先完成 MVP 的闭环，再接入自动检索、多智能体和多模态增强。

## 19. 近期执行计划

当前实际进度：

1. Phase 0 工程骨架已基本完成。
2. Phase 1 PDF 上传入库已完成。
3. Phase 2 基础解析未按 PyMuPDF 路线实现，实际已提前接入 MinerU 提交、轮询、下载和解压。
4. Phase 3 Evidence Builder 已实现 MinerU `content_list` 到 `evidence_units` 的转换。
5. Representation 正式化已落地：`evidence_representations` 独立成表，embedding 绑定 `representation_id`。
6. Phase 4 已实现最小闭环：fake/DashScope embedding provider、按 paper 构建 embedding API、写入 `evidence_embeddings`。
7. Phase 5 已实现最小 dense vector search：query embedding、pgvector 距离排序、active/indexable representation、`scope` / `intent` 和结构过滤。
8. Phase 6 已实现最小 `/evidence/context_pack`：citation_key、quote、usable_summary、references 和 support_type。
9. Phase 7 已实现最小 citation resolve：evidence_id 可回到 PDF 路径、页码、bbox 和 quote，前端已有 Citation Debugger。
10. Phase 8/9 已实现 MinerU 和 GROBID 的最小可用集成，并有 `DocumentIR` / 轻量 GROBID fusion。
11. 已实现 `/evidence/{evidence_id}/context`，可返回前后 block、正文引用句、空间邻近块和 `context_text`。
12. Phase 9.5.1 已完成 Agent API Contract Freeze：稳定入口迁移到 `/api/v1/agent/*` 和 `/api/v1/papers/*`，旧 `/agent/*` 不再注册为稳定入口。
13. Agent-facing 响应已包含 `schema_version`、`request_id`、`warnings`；业务错误已统一为 `error.code/message/details/request_id`。
14. Evidence Pack 主字段已改为 `items`，Citation Grounding 主字段已改为 `claims`。
15. Phase 9.5.2-9.5.4 已完成 Agent Search / Content / Evidence Pack v2 hardening。
16. Phase 9.7 P0 已完成 embedding ensure、fresh skip、stale 清理、`force_rebuild` 和检索 fresh 过滤。

下一步：

1. Phase 9.6：导入解析增强，重点是 parsed artifact registry、parse quality、pdf_sha256、P2-L1/L2 结构融合。
2. Phase 9.5.6：Resource API 实体化，重点是 asset registry、安全下载、MIME 校验、page image 和 figure/table/formula 资源。
3. Phase 9.5.5：Citation Grounding v2，在 Search、Content、Evidence Pack 和结构过滤更稳后再做逐 claim 引用增强。
4. Phase 10：Hybrid Search + Rerank，重点是 FTS/BM25、score fusion、rerank、section/modality boost、query intent 扩展。
5. Phase 10.5：Evidence Evaluation，建立小型评测集，跟踪污染率、Recall/MRR、EvidencePack quote hit rate。
6. Phase 11：Resource + Multimodal Evidence，让 figure/table/formula 成为一等 evidence。
7. Phase 12：Scientific Semantic Layer，最后推进 research gap、limitation、hypothesis candidates 等高阶科研语义能力。

## 20. 最终交付形态

比赛/项目最终应交付：

1. 可运行源码。
2. docker-compose 一键启动。
3. 技术方案文档。
4. API 文档。
5. 示例 PDF 数据。
6. 演示前端。
7. 演示视频脚本。
8. 一组真实案例：
   - 入库论文。
   - 提问。
   - context_pack。
   - 带引用回答。
   - PDF 原文回源。
   - References。

## 21. 项目成功标准

最低成功：

上传 PDF 后，可以检索相关原文证据，并通过 evidence_id 回到 PDF 页码。

可展示成功：

用户提问后，系统返回 context_pack，主智能体基于这些证据生成带真实引用的回答，点击引用可以打开 PDF 原文位置。

高质量成功：

系统能跨多篇论文发现 limitation、future_work 和 research_gap，并为科学假设生成提供可验证 evidence_pack。


下面这版可以直接放进计划文档里，作为 **Phase 9.5.7** 的简洁版说明。它不要求现在就定死所有字段，而是让 Codex 先基于现有代码做接口梳理，再给出最小改造方案。

---

# Phase 9.5.7：Agent API Response Contract Slimming

## Summary

在 Phase 9.5.6 完成 Source / Resource 实体化之后，对 Agent API 的返回字段做一次收敛与分层，避免 `search / content / source / evidence_pack / resource` 返回过多重复字段、内部字段和调试字段。

本阶段不新增核心能力，只做 **接口契约瘦身、字段分层、命名统一、默认返回轻量化**，让外部 Agent 更容易调用文献库。

---

## Goal

让 Agent API 形成清晰的三层返回结构：

```text
search：轻量证据线索
content：展开上下文
source：PDF 回源与高亮
resource：资源元数据与下载
evidence_pack：可直接用于回答的证据包
```

Agent 默认只拿到做下一步决策必需的字段；调试字段、内部字段、前端专用字段默认不返回。

---

## Key Principles

### 1. Search 返回轻量 EvidenceHit

`/agent/evidence/search` 默认只返回 Agent 做决策需要的字段。

建议默认字段：

```json
{
  "evidence_id": "ev_xxx",
  "modality": "text | figure | table | formula",
  "snippet": "...",
  "score": 0.84,
  "source": {
    "paper_id": "paper_xxx",
    "page": 6
  },
  "asset_refs": [
    {
      "asset_id": "asset_xxx",
      "asset_type": "figure | table | formula | pdf",
      "variant": "original | markdown | html | latex",
      "mime_type": "image/png"
    }
  ]
}
```

默认不返回：

```text
representation_id
bbox
bbox_format
page_size
sha256
relative_path
resource_key
storage_mode
score_breakdown
section_path_key
parser metadata
```

这些字段后续只在 `debug=true` 或专门调试接口中返回。

---

### 2. Content 返回上下文，不承担资源下载细节

`/agent/content` 用于读取 evidence 周围上下文。

建议返回：

```json
{
  "evidence_id": "ev_xxx",
  "modality": "figure",
  "quote": "...",
  "context_text": "...",
  "before_blocks": [],
  "after_blocks": [],
  "related_evidence_refs": [],
  "asset_refs": []
}
```

职责：

```text
给 Agent 提供上下文、引用句、相关图表公式线索。
```

不建议塞入：

```text
完整 PDF bbox 细节
内部 representation 调试信息
资源 relative_path
过多 paper metadata
```

---

### 3. Source 返回 PDF 回源信息

`/agent/source/{evidence_id}` 专门用于点击引用后回到 PDF 原文。

建议返回：

```json
{
  "evidence_id": "ev_xxx",
  "paper_id": "paper_xxx",
  "quote": "...",
  "highlight": {
    "page": 6,
    "page_index": 5,
    "bbox_normalized": [0.12, 0.20, 0.65, 0.42]
  },
  "asset_refs": []
}
```

第一版只要求前端稳定使用：

```text
highlight.bbox_normalized
```

`bbox / bbox_format / page_size` 可放到 `include_source_detail=true` 后再返回。

---

### 4. Resource 返回资源元数据，download 返回实际内容

`GET /agent/resources/{asset_id}` 只返回资源说明：

```json
{
  "asset_id": "asset_xxx",
  "paper_id": "paper_xxx",
  "evidence_id": "ev_xxx",
  "asset_type": "figure",
  "variant": "original",
  "mime_type": "image/png",
  "download_available": true
}
```

`GET /agent/resources/{asset_id}/download` 返回真实内容：

```text
image/png
text/markdown
text/x-latex
application/pdf
```

默认不返回内部字段：

```text
relative_path
content_text
storage_root
sha256
resource_key
```

---

### 5. EvidencePack 返回可回答证据，不做调试输出

`/agent/evidence_pack` 面向主 Agent 最终回答。

建议 item 结构：

```json
{
  "citation_key": "[E1]",
  "evidence_id": "ev_xxx",
  "modality": "figure",
  "quote": "...",
  "usable_summary": "...",
  "support_type": "direct | background | unsupported",
  "source": {
    "paper_id": "paper_xxx",
    "page": 6
  },
  "asset_refs": []
}
```

EvidencePack 不应该默认返回：

```text
embedding representation 细节
score_breakdown
parser metadata
完整 bbox 坐标
内部资源路径
```

---

## Main Cleanup Targets

Codex 需要基于现有代码检查以下问题，并给出最小改造计划。

### 1. 字段重复

重点检查：

```text
quote vs chunk vs snippet
source_location vs source vs highlight
page vs page_index
asset_id vs download_url
content_url/source_url vs evidence_id
paper metadata 是否每条 hit 重复返回
```

目标：

```text
search 用 snippet
content/evidence_pack 用 quote
source 用 highlight
resource 用 asset_id
```

---

### 2. 内部字段泄露

检查这些字段是否在 Agent 默认响应中出现：

```text
relative_path
asset_path
storage path
sha256
representation_id
resource_key
section_path_key
bbox_format
page_size
score_breakdown
parser raw metadata
```

处理原则：

```text
默认隐藏。
debug=true 时再返回。
```

---

### 3. `asset_refs` 统一

所有接口里的 `asset_refs` 使用同一结构：

```json
{
  "asset_id": "asset_xxx",
  "asset_type": "figure | table | formula | pdf",
  "variant": "original | markdown | html | latex",
  "mime_type": "image/png"
}
```

不要在不同接口里出现不同字段名，例如：

```text
assets
resource_refs
asset_urls
virtual_asset_id
file_name
```

新响应统一返回正式 `asset_id`。
旧 `virtual_asset_{evidence_id}` 只做输入兼容，不作为新输出。

---

### 4. Debug 字段分层

新增或统一可选参数：

```text
debug=true
include_source_detail=true
include_internal=true
```

建议含义：

```text
debug=true：
  返回 representation_id、score_breakdown、section_path_key 等调试信息。

include_source_detail=true：
  返回 bbox、bbox_format、page_size 等详细 PDF 坐标信息。

include_internal=true：
  仅内部开发使用，返回 resource_key、sha256、parser metadata 等。
```

第一版可以只设计参数，不一定全部实现。

---

## Non-goals

本阶段不做：

```text
不新增 resource asset 能力
不做 VLM 图像理解
不做 table / formula enriched representation
不做 panel-level evidence
不做新的检索算法
不重构数据库主模型
不改变 Phase 9.5.6 的资源注册逻辑
```

---

## Suggested Codex Workflow

### Step 1：扫描现有 API 响应模型

让 Codex 先检查：

```text
AgentEvidenceSearchResponse
AgentContentResponse
AgentSourceResponse
AgentResourceResponse
EvidencePackResponse
AssetRef
SourceLocation
EvidenceHit
```

找出：

```text
哪些字段重复
哪些字段是内部字段
哪些字段当前 Agent 实际不需要
哪些字段前端依赖
哪些字段测试已经依赖
```

---

### Step 2：输出字段对照表

要求 Codex 生成一张表：

```text
字段名
当前出现在哪些接口
实际用途
是否 Agent 默认需要
是否应移动到 debug/source/resource
是否保留
```

---

### Step 3：提出最小改造方案

优先做兼容性改造：

```text
新增轻量字段
保留旧字段一段时间
标记 deprecated
不要一次性破坏前端和测试
```

---

### Step 4：更新接口测试

至少覆盖：

```text
search 默认返回轻量 EvidenceHit
source 返回 highlight.bbox_normalized
resource metadata 不暴露 relative_path
asset_refs 结构一致
debug=true 时可返回调试字段
```

---

## Acceptance Criteria

完成后应满足：

```text
1. /agent/evidence/search 默认响应明显变轻。
2. Agent 不需要理解 representation_id、bbox_format、relative_path 等内部字段。
3. 图、表、公式 evidence 都能通过 asset_refs 找到资源。
4. /agent/source/{evidence_id} 是唯一负责 PDF 高亮细节的接口。
5. /agent/resources/{asset_id} 不泄露内部存储路径。
6. EvidencePack item 只包含回答和引用需要的字段。
7. 旧字段若仍保留，需要标记 deprecated 或仅在 debug 模式下返回。
```

---

## Final Scope

本阶段的核心不是“删字段”，而是：

```text
默认返回轻量化；
展开信息放 content/source/resource；
内部调试信息放 debug。
```

最终目标：

```text
Agent 看到的是 evidence 线索，不是后端数据库结构。
前端拿到的是 highlight 信息，不是坐标转换细节。
Resource API 暴露 asset_id，不暴露文件路径。
```





# Phase 10：Hybrid Search + Rerank

## Summary

Phase 10 的目标是提升 `/agent/evidence/search` 的查准率、召回稳定性和证据质量。

当前系统已经有 evidence、representation、embedding、retrieval_scope、section_type、modality、asset_refs 等基础能力。Phase 10 不改变 evidence 数据模型，不改变 Source / Resource 机制，只优化 **Agentic Search 返回哪些 evidence、以什么顺序返回、如何去重和过滤**。

最终目标：

```text
让 Agent 搜到的是干净、相关、不重复、可回源、可继续下载资源的 EvidenceHit。
```

---

## Core Goal

把原来的单一路径搜索升级为：

```text
dense semantic search
+ keyword / PostgreSQL FTS search
+ fusion
+ optional rerank
+ section / modality boost
+ dedup
+ lightweight EvidenceHit response
```

Phase 10 只负责“搜索质量”。
返回字段结构遵守 Phase 9.5.7 的轻量 Agent API contract。

---

# Key Principles

## 1. Intent 是可选增强，不是必填参数

Agent 调用 search 时可以不传 `intent`。

默认搜索应支持 broad scientific search：

```json
{
  "query": "How does the paper prove robustness?",
  "paper_ids": ["paper_001"],
  "top_k": 10
}
```

系统内部可以自动判断 intent，但不能要求外部 Agent 必须传。

默认应搜索：

```text
text
figure weak representation
table markdown representation
formula latex representation
```

只有用户明确问图、表、公式，或者 Agent 第二轮定向追搜时，才使用：

```json
{
  "intent": "figure_query",
  "filters": {
    "modalities": ["figure"]
  }
}
```

---

## 2. 结构过滤先于检索和 rerank

默认 `scope=scientific` 时，必须排除：

```text
references
author_contributions
funding
competing_interests
acknowledgements
header/footer
noise
```

不能依赖 reranker 去修复结构污染。

References、funding、author contributions 等内容仍然可以被检索，但必须通过明确 scope 或 intent 触发：

```text
reference_query
funding_query
author_contribution_query
```

---

## 3. Search 默认返回轻量 EvidenceHit

Search 返回给 Agent 的结果不应包含内部调试字段。

默认 EvidenceHit 建议结构：

```json
{
  "evidence_id": "ev_xxx",
  "modality": "text | figure | table | formula",
  "snippet": "...",
  "score": 0.84,
  "source": {
    "paper_id": "paper_xxx",
    "page": 6
  },
  "asset_refs": [
    {
      "asset_id": "asset_xxx",
      "asset_type": "figure | table | formula | pdf",
      "variant": "original | markdown | html | latex",
      "mime_type": "image/png"
    }
  ]
}
```

默认不返回：

```text
representation_id
score_breakdown
raw dense score
raw BM25 score
bbox
bbox_format
page_size
relative_path
resource_key
section_path_key
parser metadata
```

这些只能在 `debug=true` 时返回。

---

# Recommended Search Pipeline

Phase 10 的完整目标流程是：

```text
query
→ normalize query
→ optional intent detection
→ scope / section / modality filtering
→ dense top N
→ FTS / BM25 top N
→ RRF fusion
→ optional rerank
→ section boost
→ modality boost
→ evidence dedup
→ max_per_paper / diversify_by_paper
→ assemble lightweight EvidenceHit
→ return top_k
```

Codex 不要一开始强行完成全部流程。
推荐分成 Phase 10.1 和 Phase 10.2。

---

# Phase 10.1：Minimal Hybrid Search

## Goal

先做一个稳定、可测的混合检索版本。

## Tasks

### 1. 保留现有 dense vector search

继续使用现有 embedding / representation 检索逻辑。

Dense search 负责语义召回，适合：

```text
main result
method
limitation
contribution
general scientific question
```

---

### 2. 新增 PostgreSQL FTS / keyword search

新增基于 representation text 的关键词检索。

优先使用 PostgreSQL FTS；如果现有表结构暂时不方便，可先做简单 keyword / ilike fallback，但接口设计要保留 FTS 位置。

Keyword search 负责精确召回，适合：

```text
dataset name
metric name
method name
Fig. 6
Table 2
Equation
abbreviation
chemical symbol
variable name
```

---

### 3. 做 dense + keyword 结果融合

第一版推荐使用 RRF：

```text
RRF = Reciprocal Rank Fusion
```

目的：

```text
把 dense search 的语义召回和 keyword search 的精确召回合并。
```

第一版不需要暴露 RRF 细节给 Agent。

---

### 4. 做 evidence dedup

必须按 `evidence_id` 去重。

原因：

```text
同一个 evidence 可能有 weak representation、context representation、enriched representation 多个检索表达。
```

返回给 Agent 时，同一个 `evidence_id` 只出现一次。

去重策略：

```text
同一 evidence 多个 representation 命中：
保留融合分数最高的一条。
```

---

### 5. 做 section boost

根据自动识别或显式传入的 intent，对 section 做轻量加权。

第一版只做几个核心 intent：

```text
main_result
method
dataset
metric
limitation
general
```

建议加权规则：

```text
main_result:
  abstract / results / discussion / conclusion 加权

method:
  method / approach / model / experiment_setup 加权

dataset:
  dataset / experiment / setup 加权

metric:
  experiment / results / table / formula 适当加权

limitation:
  limitation / discussion / conclusion 加权

general:
  不额外加权或弱加权
```

注意：boost 是排序加权，不是硬过滤。

---

### 6. 做 modality boost

默认不强制筛 modality。

但当 query 或 intent 明显指向图、表、公式时，进行轻量加权：

```text
figure_query → figure boost
table_query → table boost
formula_query → formula boost
metric query → table / formula 轻微 boost
```

默认 broad search 仍然应检索：

```text
text
figure
table
formula
```

---

### 7. 返回轻量 EvidenceHit

Phase 10.1 的 search response 必须遵守 Phase 9.5.7 contract。

不要因为加了 hybrid search，就把 dense_score、bm25_score、rrf_score 都默认塞给 Agent。

---

## Phase 10.1 Non-goals

第一版不做：

```text
不接复杂 reranker
不做 LLM query rewrite
不做复杂 intent classifier
不做 full score_breakdown 默认返回
不做多轮 agent search planning
不做 panel-level / table-cell / formula sub-expression 检索
不重构 EvidenceRepresentation 数据模型
```

---

# Phase 10.2：Rerank + Quality Optimization

Phase 10.1 稳定后，再做 10.2。

## Tasks

### 1. 接入 reranker

对 fusion 后的候选 evidence 做 rerank。

流程：

```text
dense top N + FTS top N
→ fusion candidates
→ reranker top M
→ final top_k
```

Reranker 只负责重排候选，不负责原始召回。

---

### 2. 扩展 query intent

扩展到：

```text
main_result
method
dataset
metric
limitation
future_work
reference_query
author_contribution_query
funding_query
figure_query
table_query
formula_query
general
```

Intent detection 可以先用规则，不必第一版上 LLM。

示例规则：

```text
包含 "main result", "主要结果", "contribution", "贡献" → main_result
包含 "method", "approach", "how", "方法" → method
包含 "dataset", "data", "数据集" → dataset
包含 "metric", "指标", "RMSE", "accuracy" → metric
包含 "limitation", "局限", "不足" → limitation
包含 "future work", "未来工作" → future_work
包含 "figure", "fig.", "图" → figure_query
包含 "table", "表" → table_query
包含 "equation", "formula", "公式" → formula_query
```

---

### 3. max_per_paper / diversify_by_paper

多论文搜索时，避免单篇论文刷屏。

默认建议：

```text
max_per_paper = 3
diversify_by_paper = true
```

单篇论文内搜索时可以关闭或弱化。

---

### 4. score_breakdown debug 预留

只在 `debug=true` 时返回：

```json
{
  "score_breakdown": {
    "dense_rank": 4,
    "fts_rank": 2,
    "rrf_score": 0.031,
    "rerank_score": 0.86,
    "section_boost": 1.1,
    "modality_boost": 1.05,
    "final_score": 0.84
  }
}
```

默认响应只返回：

```json
{
  "score": 0.84
}
```

---

# Implementation Notes for Codex

Codex 执行前先分析现有代码，不要直接重写搜索系统。

## Step 1：扫描当前搜索链路

检查：

```text
EvidenceSearchService
EmbeddingIndexService
EvidenceRepresentation
EvidenceEmbedding
Agent evidence search endpoint
retrieval_scope / retrieval_policy filter
modality / section_type filter
EvidenceHit response model
```

输出当前链路：

```text
query 如何 embedding
搜索哪些 representation
过滤在哪里做
score 如何计算
返回字段在哪里组装
是否已有 dedup
是否已有 section/modality filter
```

---

## Step 2：增加 keyword / FTS search

优先寻找现有 representation text 字段。

需要明确：

```text
FTS 建在哪张表
搜索 active/indexable representation 还是 evidence content
如何复用 retrieval_scope / retrieval_policy filter
如何按 paper_ids 限制范围
```

第一版可以先做简单 FTS，不要过早优化索引。

---

## Step 3：实现 fusion

新增内部候选对象：

```text
candidate:
  evidence_id
  representation_id
  modality
  section_type
  dense_rank
  fts_rank
  fused_score
```

fusion 后再 dedup。

---

## Step 4：实现 boost + dedup

先做简单规则：

```text
final_score = fused_score * section_boost * modality_boost
```

然后按 `evidence_id` 去重。

---

## Step 5：组装轻量 EvidenceHit

最终 response 不暴露内部候选对象。

只返回 Agent 需要的字段：

```text
evidence_id
modality
snippet
score
source.paper_id
source.page
asset_refs
```

debug 字段通过 `debug=true` 返回。

---

# Acceptance Criteria

Phase 10.1 完成后：

```text
1. /agent/evidence/search 支持 dense + keyword / FTS 混合召回。
2. 默认 scientific search 不返回 references / funding / author_contributions 等污染内容。
3. main_result 类问题优先返回 abstract / results / discussion / conclusion。
4. 指标名、数据集名、Fig./Table/Eq. 编号类 query 比纯 dense 更稳定。
5. 同一个 evidence 不重复出现。
6. figure / table / formula evidence 可以通过 weak representation 被召回。
7. 返回结果包含 asset_refs，但不暴露内部资源路径。
8. 默认响应保持轻量，不返回 score_breakdown。
```

Phase 10.2 完成后：

```text
1. reranker 能提升 top_k 排序质量。
2. debug=true 可查看 score_breakdown。
3. 多论文搜索时 max_per_paper / diversify_by_paper 生效。
4. 扩展 intent 能影响 section boost 和 modality boost。
```

---

# Final Scope

Phase 10 的本质不是让 Agent 自己处理一堆搜索中间结果。

Phase 10 应该让后端完成：

```text
召回
融合
重排
过滤
去重
加权
裁剪
```

然后只把整理好的 evidence 线索返回给 Agent。

最终 Agent 看到的是：

```text
这个 evidence 是否相关？
它是什么 modality？
它在哪篇论文第几页？
有没有 asset 可以下载？
下一步是否需要 read_content / get_resource / resolve_source？
```

这就是 Phase 10 要达到的搜索质量目标。

