# Sciverse-style Agent API 参考路线图

> 更新时间：2026-07-09  
> 目标：把当前项目从“PDF 文献库 / 向量检索库”继续升级为“给科研智能体使用的本地文献证据 API 层”。

## 1. 结论

当前项目已经越过最小 RAG 闭环，并且 Phase 9.5.1 Agent API Contract Freeze 已落地，正处在：

```text
结构化 Evidence IR 已经落地
→ Representation 重构已落地
→ retrieval_scope / retrieval_policy 已开始生效
→ /api/v1 Agent-facing API 契约已冻结
→ 下一步进入 Agent 检索/上下文/证据包 hardening
```

因此下一阶段不应该直接把主线放到“完整 GROBID P2 bbox overlap 对齐”或“完整 P3 hybrid/rerank”，而应该按四条并行但有优先级的主线推进：

```text
1. Agent API hardening：Search、Content、Evidence Pack、Citation Grounding。
2. 导入解析增强：MinerU/GROBID、P2-L1/L2、解析质量和 artifact 管理。
3. 向量化增量更新：按 representation/text_hash 判断是否重建 embedding。
4. Resource 多模态实体化：asset registry、安全下载、page image、figure/table/formula 资源。
```

一句话：

> P2、P3 和 Resource 都还需要做，但“完整 P2-L3 bbox overlap”不应该成为 Agent API hardening 的前置条件。

## 2. Sciverse 公开文档里最值得参考的模式

Sciverse 把自己定位成面向 Agent 的科学文献检索与元数据 API。公开文档中明确展示了几类能力：

- `agentic-search`：返回文献片段、分数和可回链定位。
- `content`：根据 `doc_id + offset + limit` 读取原文上下文。
- `meta-search`：论文级元数据检索，支持字段过滤、排序、分面和新鲜度加权。
- `content / resource`：读取原文、Figure、Table 等附件资源。

相关公开入口：

- [Sciverse 总览](https://sciverse.opendatalab.com/docs)
- [用 Sciverse 构建科研文献综述 Agent](https://sciverse.opendatalab.com/docs/cookbook/literature-review-agent)
- [用 Sciverse 查找论文全文证据](https://sciverse.opendatalab.com/docs/cookbook/fulltext-evidence)
- [用 Sciverse 做科学 RAG 数据源](https://sciverse.opendatalab.com/docs/cookbook/scientific-rag)

它的核心不是“一个更大的向量库”，而是：

```text
Search 找 evidence anchor
Content 读完整上下文
Evidence markdown / evidence pack 喂给 LLM
最终回答必须绑定 doc_id、offset、quote 等来源
```

对应到本项目，应改成：

```text
Search 找 evidence_id / representation_id / page / bbox
Content 读 block 前后文、section、caption、引用句、图表资源
Evidence Pack 组织成 Agent 可直接消费的证据包
Source / Resource API 支持回源 PDF 页码、bbox、图片、表格、公式
```

## 3. 当前项目实际阶段

### 3.1 已经具备的能力

当前代码和文档显示，项目已经具备以下底座：

1. PDF 入库、任务状态、鉴权开关、上传限制。
2. MinerU 提交、轮询、下载和解压。
3. MinerU `content_list` 到 `EvidenceUnit` 的构建。
4. GROBID TEI 保存、元数据、references、citation contexts。
5. `DocumentIR` / `DocumentStructureFusionService`：已能把 MinerU blocks 与 GROBID section/callout 做轻量融合。
6. `EvidenceUnit` 已有：
   - `block_order`
   - `exclude_from_retrieval`
   - `render_policy`
   - `bbox`
   - `asset_path`
   - `metadata.retrieval_scope`
   - `metadata.retrieval_policy`
   - `metadata.semantic_role`
7. `EvidenceRepresentation` 已独立成表：
   - `repr_type`
   - `text`
   - `text_hash`
   - `is_active`
   - `indexable`
8. `EvidenceEmbedding` 已绑定 `representation_id`，而不是直接绑定可变 `text_proxy`。
9. `/evidence/search` 已支持：
   - active/indexable representation 检索
   - `scope`
   - `intent`
   - scientific 默认过滤
   - references / author_contributions / funding / metadata / supplementary 等范围
10. `/evidence/{evidence_id}/context` 已能返回：
    - 前后 block
    - 正文引用句
    - spatial neighbors
    - `context_text`
11. `/evidence/context_pack` 已能返回：
    - `citation_key`
    - `quote`
    - `usable_summary`
    - `support_type`
    - `references`
12. `/citations/{evidence_id}` 已能回到 PDF 路径、页码、bbox 和 quote。

这说明项目已经不是“Phase 5 dense search 阶段”，而是：

```text
MVP 后期 / Agent Evidence API 前夜
```

更具体地说：

```text
旧路线 Phase 0-9：大多已经完成或完成最小可用版
当前主线：Sciverse-style Agent API + P2-L1/L2 结构增强
下一主线：P3 检索质量增强
```

### 3.2 当前还不是完整 Sciverse-style Agent API

目前缺的不是底层证据对象，而是产品化 API 边界：

```text
现在：
  /evidence/search
  /evidence/{id}/context
  /evidence/context_pack
  /citations/{id}

目标：
  /agent/evidence/search
  /agent/content
  /agent/evidence_pack
  /agent/source/{evidence_id}
  /agent/resources/{asset_id}
  /papers/meta_search
```

也就是说，当前能力“零散地存在于 evidence 路由和服务中”，但还没有收敛成给 Agent 稳定调用的一组工具。

## 4. 可以直接照抄的 Sciverse 实现方案

这里的“抄”指抄架构边界和交互协议，不是抄外部闭源排序实现。

### 4.1 Search / Content 分离

可以直接采用：

```text
search 只返回短片段和 source anchor
content 根据 anchor 读取更完整上下文
```

本项目对应：

```http
POST /agent/evidence/search
GET  /agent/content?evidence_id=...&before=2&after=2
```

不要让 search 一次返回大段全文，也不要让 content 重新做检索。

### 4.2 每个 hit 都返回 source location

Sciverse 的 `doc_id + offset` 对本项目不够，因为本项目是 PDF-first、多模态-first。建议 source anchor 为：

```json
{
  "paper_id": "paper_001",
  "evidence_id": "paper_001_p5_b128",
  "representation_id": "paper_001_p5_b128_weak",
  "page": 5,
  "bbox": [80, 120, 520, 300],
  "block_order": 128,
  "char_start": null,
  "char_end": null,
  "asset_path": "figures/fig_3.png"
}
```

短期必须有：

```text
paper_id
evidence_id
representation_id
page
bbox
block_order
```

中期再补：

```text
char_start
char_end
covered_evidence_ids
```

### 4.3 Evidence Pack，而不是直接回答

可以照抄 Sciverse cookbook 的工作流思想：

```text
agentic-search
→ content
→ evidence markdown
→ final answer with citations
```

本项目对应：

```text
/agent/evidence/search
→ /agent/content
→ /agent/evidence_pack
→ 主 LLM 只基于 evidence_pack 回答
```

### 4.4 论文级 meta-search 与证据级 search 分开

可以照抄 Sciverse 的边界：

```text
meta-search：找论文
agentic-search：找论文中的证据片段
```

本项目不要让 `/papers/meta_search` 回答“这篇论文的主结果是什么”。它只负责论文级检索、过滤、排序和 facets。

### 4.5 Resource API

Sciverse 提到 content / resource 接口可读取原文和附件。本项目更应该显式做 resource，因为我们有 PDF、page image、figure crop、table、formula：

```http
GET /agent/source/{evidence_id}
GET /agent/resources/{asset_id}
GET /papers/{paper_id}/pdf
GET /papers/{paper_id}/figures
GET /papers/{paper_id}/tables
GET /papers/{paper_id}/formulas
```

### 4.6 Agent prompt 约束

可以直接采用这种约束：

```text
1. 回答科研问题前先检索 evidence。
2. 对高分 evidence 读取 content。
3. 只基于 evidence_pack 回答。
4. 每个关键 claim 必须绑定 citation_key / evidence_id。
5. evidence 不足时说明证据不足。
6. 不引用 evidence_pack 外的论文、结果或数字。
```

## 5. 不应该照抄的地方

1. 不要只用 `doc_id + offset` 做定位。PDF 证据库必须保留 `page + bbox + asset_path`。
2. 不要把外部 `content` 的连续文本模型直接作为唯一上下文模型。本项目的 block-level context 更适合 PDF 和多模态。
3. 不要让 rerank 解决结构污染。References、funding、author contribution 等应该先由 `retrieval_scope` 过滤。
4. 不要把 `meta-search` 和 evidence search 合并成一个接口。
5. 不要让 evidence pack 输出无来源摘要；每条摘要必须可回到 evidence_id。

## 6. 建议新增的 Agent API

### 6.1 `POST /agent/evidence/search`

用途：给 Agent 找证据锚点。

请求：

```json
{
  "query": "What is the main result?",
  "paper_ids": ["paper_001"],
  "scope": "scientific",
  "intent": "main_result",
  "top_k": 10,
  "filters": {
    "section_types": ["abstract", "results", "discussion", "conclusion"],
    "modalities": ["text", "figure", "table", "formula"],
    "exclude_section_types": [
      "references",
      "author_contributions",
      "acknowledgements",
      "funding",
      "competing_interests"
    ]
  }
}
```

返回重点字段：

```json
{
  "query": "What is the main result?",
  "resolved_intent": "main_result",
  "scope": "scientific",
  "hits": [
    {
      "paper_id": "paper_001",
      "paper_title": "...",
      "evidence_id": "paper_001_p5_b128",
      "representation_id": "paper_001_p5_b128_weak",
      "repr_type": "weak",
      "chunk": "...",
      "quote": "...",
      "score": 0.87,
      "section_type": "results",
      "section_title": "Results",
      "semantic_role": "main_body",
      "retrieval_scope": "scientific",
      "modality": "text",
      "page": 5,
      "bbox": [80, 120, 520, 300],
      "source_location": {
        "paper_id": "paper_001",
        "evidence_id": "paper_001_p5_b128",
        "page": 5,
        "bbox": [80, 120, 520, 300]
      },
      "content_api": "/agent/content?evidence_id=paper_001_p5_b128&before=2&after=2"
    }
  ]
}
```

### 6.2 `GET /agent/content`

用途：根据 evidence anchor 读取上下文。

```http
GET /agent/content?evidence_id=paper_001_p5_b128&before=2&after=2
```

返回：

```json
{
  "paper_id": "paper_001",
  "evidence_id": "paper_001_p5_b128",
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
  "assets": [],
  "context_text": "..."
}
```

这可以先封装现有 `/evidence/{evidence_id}/context`，不用重写底层。

### 6.3 `POST /agent/evidence_pack`

用途：给 Agent 返回可直接注入 prompt 的证据包。

```json
{
  "query": "What is the main result?",
  "paper_ids": ["paper_001"],
  "intent": "main_result",
  "top_k": 8,
  "context_before": 1,
  "context_after": 1,
  "max_tokens": 6000
}
```

返回：

```json
{
  "query": "What is the main result?",
  "intent": "main_result",
  "evidence_pack": [
    {
      "citation_key": "[E1]",
      "paper_id": "paper_001",
      "evidence_id": "paper_001_p5_b128",
      "representation_id": "paper_001_p5_b128_weak",
      "section_type": "results",
      "modality": "text",
      "quote": "...",
      "context": "...",
      "usable_summary": "...",
      "support_type": "direct",
      "page": 5,
      "bbox": [80, 120, 520, 300],
      "source_location": "paper_001 p.5 bbox=[80,120,520,300]"
    }
  ],
  "evidence_markdown": "### [E1] ...",
  "references": []
}
```

### 6.4 `GET /agent/source/{evidence_id}`

用途：点击引用时回源。

```json
{
  "paper_id": "paper_001",
  "evidence_id": "paper_001_p5_b128",
  "page": 5,
  "bbox": [80, 120, 520, 300],
  "bbox_normalized": [0.08, 0.12, 0.52, 0.3],
  "pdf_url": "/files/pdfs/paper_001.pdf",
  "page_image_url": "/papers/paper_001/pages/5.png",
  "asset_path": "figures/fig_3.png",
  "quote": "..."
}
```

可以先复用现有 `/citations/{evidence_id}`。

### 6.5 `POST /papers/meta_search`

用途：论文级检索。

```json
{
  "query": "ToF LiDAR ambient light APD",
  "filters": {
    "year_from": 2020,
    "year_to": 2026,
    "venues": ["Optics Express", "Nature Photonics"]
  },
  "sort": "relevance"
}
```

短期可以只支持本地库 metadata；以后再接 Crossref / OpenAlex / Semantic Scholar。

## 7. P2 怎么继续做

这里的 P2 指 GROBID / MinerU 结构融合，不是 LightRead 商业功能优先级。

建议拆成四级：

```text
P2-L0：rule-only section propagation
    当前基本已具备：section aliases、retrieval_policy、retrieval_scope、header/footer 排除。

P2-L1：GROBID coarse fusion
    当前已有雏形：TEI sections/callouts 传播到 MinerU block metadata。
    下一步要加强 body/back/listBibl 边界，修正 references、acknowledgements、funding、competing interests。

P2-L2：text fuzzy alignment
    用 exact / substring / fuzzy text match 对齐 GROBID paragraph/sentence 与 MinerU text block。
    目标是更稳定传播 section_path、citation markers、reference links。

P2-L3：bbox overlap alignment
    用 page + bbox overlap 对齐 GROBID TEI block 与 MinerU block。
    这是精确 source/citation/link 的增强项，但不阻塞 Agent API。
```

当前应做：

```text
P2-L1 + Agent API
```

不要卡在：

```text
完整 P2-L3
```

## 8. P3 怎么继续做

P3 仍然要做，但目标是“提升召回和排序质量”，不是“修污染”。

正确顺序：

```text
结构过滤
→ dense / BM25 / hybrid
→ rerank
→ figure/table/formula/panel 专项检索
```

P3 包括：

1. PostgreSQL FTS / BM25。
2. dense + keyword 分数融合。
3. 只对结构过滤后的 candidates rerank。
4. section boost / modality boost。
5. figure-level retrieval。
6. panel-level retrieval。
7. query intent 扩展：
   - `main_result`
   - `method`
   - `dataset`
   - `metric`
   - `limitation`
   - `reference_query`
   - `author_contribution_query`
   - `figure_query`
   - `table_query`
   - `formula_query`

## 9. 当前还差什么

### 9.1 数据层

还缺：

- `char_start` / `char_end` 或 `PaperContentSpan`。
- `section_path` 强字段或稳定 metadata 约定。
- `source_location` 标准响应对象。
- `EvidenceRelation`：
  - evidence ↔ caption
  - evidence ↔ figure/table/formula
  - citation marker ↔ reference item
  - paragraph ↔ cited figure/table
- `asset_id` / resource registry。
- 解析缓存 `parsed_artifacts`。
- `pdf_sha256` 去重。
- 更稳定的 parse quality / OCR fallback 标记。

### 9.2 服务层

还缺：

- `AgentEvidenceSearchService`
- `AgentContentService`
- `EvidencePackService` 的 Agent 版封装
- `SourceResolveService`
- `ResourceService`
- `PaperMetaSearchService`
- `HybridRetrievalService`
- `RerankService`
- `EvaluationService`

这些服务可以先做薄封装，不要为了形式拆太碎。

### 9.3 API 层

还缺：

```http
POST /agent/evidence/search
GET  /agent/content
POST /agent/evidence_pack
GET  /agent/source/{evidence_id}
GET  /agent/resources/{asset_id}
POST /papers/meta_search
```

### 9.4 检索质量

还缺：

- hybrid search。
- rerank。
- evidence 去重。
- 论文内分散召回。
- query intent 更细化。
- section boost。
- modality boost。
- score threshold 建议。
- 小型评测集。

### 9.5 多模态

还缺：

- figure enhanced representation 稳定化。
- figure crop resource API。
- panel-level 证据。
- table structure summary。
- table cell 二阶段证据。
- formula 变量解释、用途、关键词。

### 9.6 Agent 使用约束

还缺稳定说明：

- Agent 何时调 search。
- 何时调 content。
- 如何使用 evidence_pack。
- 引用格式。
- 证据不足时的回答规则。
- 不允许编造 evidence_pack 外引用。

## 10. 推荐实施顺序

### Stage A：Agent API 薄封装

目标：不大改底层，把现有能力产品化。

交付：

- `/agent/evidence/search`
- `/agent/content`
- `/agent/evidence_pack`
- `/agent/source/{evidence_id}`
- API 文档与示例 prompt

验收：

- Agent 可以只靠 `/agent/*` 完成 search → content → evidence_pack → source resolve。

### Stage B：P2-L1/L2 结构对齐

目标：让 scientific search 默认干净。

交付：

- GROBID body/back/listBibl 粗粒度边界。
- `section_path` 传播。
- citation marker 与 reference item 关系。
- fuzzy text alignment。

验收：

- 普通科学问题不召回 References / Funding / Author contribution。
- reference query 能进入 references scope。

### Stage C：Content API 完整化

目标：Search / Content 分离真正成立。

交付：

- block-level content。
- before/after blocks。
- current evidence。
- reference_sentences。
- assets。
- 可选 offset content。

验收：

- 对 search hit 调 content 能拿到足够上下文验证 claim。

### Stage D：P3 检索增强

目标：提升召回和排序。

交付：

- hybrid。
- rerank。
- section / modality boost。
- evidence dedup。
- query intent 扩展。

验收：

- 主结果、方法、指标、限制、图表问题 top_k 更稳定。

### Stage E：多模态资源化

目标：图、表、公式成为一等资源。

交付：

- `/agent/resources/{asset_id}`
- figure/table/formula list API。
- figure-level / panel-level evidence。
- table summary / formula explanation。

验收：

- Agent 能引用图、表、公式，并能回到 PDF 和资源文件。

## 11. 最终 Agent 工作流

```text
用户问题
↓
Agent 判断需要文献证据
↓
POST /agent/evidence/search
↓
拿到 evidence_id / representation_id / quote / score / source_location
↓
GET /agent/content
↓
拿到前后文、section、caption、引用句、assets
↓
POST /agent/evidence_pack
↓
主 LLM 只基于 evidence_pack 回答
↓
每个关键 claim 标注 [E1] [E2]
↓
GET /agent/source/{evidence_id}
↓
点击引用回到 PDF page / bbox / asset
```

## 12. 一句话定位

本项目下一步应明确定位为：

> 科研智能体的本地文献证据 API 层，负责 search、content、resource、evidence_pack、citation source resolve，而不是直接负责最终回答生成。

Sciverse 最值得参考的就是这个边界：让文献库成为 Agent 的可信证据后端，而不是普通向量库。

## 13. 指定 Sciverse 能力深度调研与本项目映射

本节基于以下 Sciverse 公开页面整理：

- [agentic-search API](https://sciverse.opendatalab.com/docs/sciverse/api/agentic-search)
- [content API](https://sciverse.opendatalab.com/docs/sciverse/api/content)
- [resource API](https://sciverse.opendatalab.com/docs/sciverse/api/resource)
- [Evidence Pack cookbook](https://sciverse.opendatalab.com/docs/cookbook/evidence-pack)
- [Citation Grounding cookbook](https://sciverse.opendatalab.com/docs/cookbook/citation-grounding)
- [Scientific RAG cookbook](https://sciverse.opendatalab.com/docs/cookbook/scientific-rag)
- [Full-text Evidence cookbook](https://sciverse.opendatalab.com/docs/cookbook/fulltext-evidence)
- [Multimodal Figure Retrieval cookbook](https://sciverse.opendatalab.com/docs/cookbook/multimodal-figure-retrieval)

### 13.1 agentic-search：RAG 数据源入口

Sciverse 的 `POST /agentic-search` 定位很清楚：

```text
自然语言问题
→ 返回可引用文献段落
→ 每条 hit 带 doc_id / chunk_id / offset / page_no / metadata
→ 不生成最终回答
→ 需要更多上下文时继续调用 content
→ 需要图表资源时继续调用 resource
```

公开文档中的核心请求字段：

```json
{
  "query": "graphene battery cycle stability",
  "top_k": 10,
  "sub_queries": 0,
  "filters": {
    "lang": "en",
    "publication_published_year": {"gte": 2020},
    "topics": {
      "logic": "and",
      "dimensions": {
        "primary_topic_domain": "Physical Sciences"
      }
    }
  }
}
```

核心响应字段：

```text
chunk_id
chunk
doc_id
title
abstract
score
source_type
offset
page_no
model_name
model_version
lang
metadata_type
author
publication_venue_name_unified
publication_venue_type
publication_published_date
publication_published_year
citation_count
influential_citation_count
primary_topic
primary_topic_domain
```

对本项目的映射：

| Sciverse 字段 | 本项目字段 |
| --- | --- |
| `doc_id` | `paper_id` |
| `chunk_id` | `evidence_id` 或 `representation_id` |
| `chunk` | `representation_text` / `quote` |
| `offset` | 短期无；中期补 `char_start` / `char_end` 或 `PaperContentSpan` |
| `page_no` | `page` |
| `title` | `paper.title` |
| `author` | `paper.authors` |
| `publication_published_year` | `paper.year` |
| `score` | dense/hybrid/rerank 后得分 |
| `source_type` | `pdf` / `local_pdf` / `asset` |
| `model_name` / `model_version` | `embedding_model` / `rerank_model` / `repr.model_name` |

本项目应该实现的 Agent 搜索响应，必须比 Sciverse 更适合 PDF：

```json
{
  "hits": [
    {
      "evidence_id": "paper_xxx_p5_b128",
      "representation_id": "paper_xxx_p5_b128_weak",
      "paper_id": "paper_xxx",
      "chunk": "...",
      "quote": "...",
      "score": 0.87,
      "page": 5,
      "bbox": [80, 120, 520, 300],
      "block_order": 128,
      "section_type": "results",
      "retrieval_scope": "scientific",
      "semantic_role": "main_body",
      "source_location": {
        "paper_id": "paper_xxx",
        "evidence_id": "paper_xxx_p5_b128",
        "page": 5,
        "bbox": [80, 120, 520, 300]
      },
      "content_api": "/agent/content?evidence_id=paper_xxx_p5_b128"
    }
  ]
}
```

关键原则：

```text
/agent/evidence/search 只做证据召回，不写答案。
低分证据要按阈值过滤，默认建议 0.6-0.7。
医学等高风险场景可提高到 0.8+。
返回字段要容忍缺失，但 evidence_id / paper_id / quote / score / source_location 必须稳定。
```

### 13.2 content：全文证据与上下文核验

Sciverse 的 `GET /content` 用 `doc_id + offset + limit` 分段读取全文，响应包含：

```text
text
chars_returned
next_offset
more
```

典型调用链：

```text
agentic-search
→ doc_id + offset
→ content(offset, limit)
→ 读取 quote 前后文
→ 判断证据是否真的支持 claim
```

Sciverse 文档强调：

```text
content 不用于主题搜索；
content 不用于下载图片；
content 不生成最终答案；
返回文本应作为引用核验来源；
长文建议用 next_offset / more 分段读取。
```

本项目应该同时提供两类 content：

#### A. block-level content：优先实现

适合 PDF evidence、图表、公式、表格：

```http
GET /agent/content?evidence_id=paper_xxx_p5_b128&before=2&after=2
```

返回：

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
  "assets": [],
  "context_text": "..."
}
```

当前已有 `/evidence/{evidence_id}/context`，可以直接作为 `/agent/content` 的底座。

#### B. offset-level content：中期补齐

用于模仿 Sciverse 的全文读取和长上下文分页：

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
  "covered_evidence_ids": ["paper_xxx_p5_b128", "paper_xxx_p5_b129"]
}
```

需要新增或补强：

```text
PaperContentSpan:
  paper_id
  offset_start
  offset_end
  evidence_id
  text
  section_type
  page
  bbox
```

短期不必阻塞 Agent API；先用 block-level content。

### 13.3 Evidence Pack：主 Agent 的核心输入格式

Sciverse 的 Evidence Pack cookbook 把它定义成所有 RAG/Agent 案例的底层模板。核心思想：

```text
claim 列表
→ agentic-search 逐条检索
→ content 定位原文 quote
→ 标准化 evidence_pack
```

Sciverse 标准字段包括：

```text
claim
quote
doc_id
chunk_id
offset
page_no
title
venue
year
confidence
```

关键规则：

```text
quote 应从 content 返回的 text 中截取，不应由 LLM 改写。
confidence 可基于 search score、语义匹配度、来源权威性计算。
Evidence Pack 是可追溯、可复核、可复用的引用包。
生产环境应支持对多个 claim 并发构建。
```

本项目的 Evidence Pack 应该更强，字段分三层：

#### 1）最小必需字段

```json
{
  "citation_key": "[E1]",
  "claim": "论文主结果是什么",
  "quote": "原文 quote，不能由 LLM 改写",
  "paper_id": "paper_xxx",
  "evidence_id": "paper_xxx_p5_b128",
  "representation_id": "paper_xxx_p5_b128_weak",
  "page": 5,
  "bbox": [80, 120, 520, 300],
  "title": "Paper Title",
  "year": 2024,
  "confidence": 0.86
}
```

#### 2）科研 Agent 推荐字段

```json
{
  "section_type": "results",
  "section_title": "Results",
  "retrieval_scope": "scientific",
  "semantic_role": "main_body",
  "modality": "text",
  "support_type": "direct",
  "verified": true,
  "verification_method": "content_context",
  "usable_summary": "这段结果说明...",
  "context": "...",
  "source_location": {
    "paper_id": "paper_xxx",
    "evidence_id": "paper_xxx_p5_b128",
    "page": 5,
    "bbox": [80, 120, 520, 300]
  }
}
```

#### 3）多模态推荐字段

```json
{
  "asset_refs": [
    {
      "asset_id": "asset_fig3",
      "asset_type": "figure",
      "label": "Figure 3",
      "file_name": "figures/fig3.png",
      "resource_api": "/agent/resources/asset_fig3"
    }
  ],
  "figure_analysis": {
    "figure_type": "line_chart",
    "key_observations": [],
    "limitations": "部分坐标轴文字不清晰"
  }
}
```

建议支持两种 Evidence Pack 构建模式：

```text
query 模式：
  用户问题 → search → content → pack

claims 模式：
  claim 列表 → 每条 claim search/content/verify → pack
```

接口建议：

```http
POST /agent/evidence_pack
```

请求：

```json
{
  "mode": "query",
  "query": "What is the main result?",
  "claims": [],
  "top_k": 8,
  "score_threshold": 0.65,
  "need_content": true,
  "need_verification": true,
  "need_multimodal_assets": true,
  "max_tokens": 6000
}
```

响应：

```json
{
  "query": "What is the main result?",
  "evidence_pack": [],
  "evidence_markdown": "### [E1] ...",
  "citations": [],
  "unverified_claims": [],
  "insufficient_evidence": false
}
```

### 13.4 Citation Grounding：逐句引用来源能力

Sciverse 的 Citation Grounding cookbook 流程：

```text
LLM 生成草稿
→ 拆成独立 claim / sentence
→ 每个 claim 调 agentic-search
→ 对高分 hit 调 content
→ 验证原文是否支持 claim
→ 给每句话标注引用
→ 无法验证则标记 unverified
```

它特别强调：

```text
不能只靠 score 判定 verified。
需要 content 原文验证。
关键词 match_ratio 只是示例。
生产环境建议使用 LLM/NLI 判断原文是否支持论点。
不支持的 claim 应标记 unverified，而不是强行附会引用。
```

本项目应该新增一个 Citation Grounding 能力，既可作为独立接口，也可作为 Evidence Pack 的内部步骤。

接口建议：

```http
POST /agent/citation_grounding
```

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

返回：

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

实现优先级：

```text
第一版：
  句号/分号拆 claim
  search top_k_per_claim
  content 读取上下文
  support_type 使用现有 ContextPackService 标注

第二版：
  LLM/NLI 判断 claim 是否被 quote/context 支持
  输出 direct / inferred / background / contradictory / unsupported

第三版：
  claim-level citation graph
  多证据合并支持一个 claim
  一个证据支持多个 claim
```

### 13.5 Scientific RAG：把文献库作为主 Agent 的 RAG 数据源

Sciverse Scientific RAG cookbook 的模式：

```text
用户问题
→ agentic-search
→ chunks + scores
→ score 阈值过滤
→ LLM grounded answer
```

关键规则：

```text
Sciverse 负责可信科学证据检索和全文上下文。
Sciverse 不负责编排向量库或最终回答生成。
证据不足时要明确说“当前检索结果不足以回答该问题”。
RAG 输出要保留 doc_id、title、quote、offset、year 和 retrieval query。
```

本项目对应定位：

```text
主 Agent = 负责理解用户任务、规划、最终回答
Literature KB = 负责 RAG 数据源、证据检索、上下文、回源、证据包
```

主 Agent 调用流程应该固定为：

```text
1. /agent/evidence/search
2. 根据 score_threshold 过滤
3. 对 top evidence 调 /agent/content
4. /agent/evidence_pack 生成 evidence_markdown
5. 主 Agent 只基于 evidence_pack 写回答
6. 引用必须来自 evidence_pack.citation_key
7. 证据不足时返回 insufficient_evidence
```

主 Agent prompt 约束：

```text
你只能基于 evidence_pack 回答科研事实问题。
每个关键结论必须带 citation_key。
不得引用 evidence_pack 外的论文、数字、方法或实验结果。
如果 evidence_pack.insufficient_evidence=true，必须说明证据不足并建议下一步检索。
quote 是原文，不允许改写后当作 quote。
```

### 13.6 Full-text Evidence：从片段到全文证据

Sciverse Full-text Evidence cookbook 的本质是解决“检索片段不够判断”的问题：

```text
agentic-search 找到 chunk
→ 用 doc_id + offset 调 content
→ 向前偏移 300-500 字符获取前文
→ limit 2000-4000 减少调用次数
→ 如需更多，用 next_offset 循环
```

本项目实现时要避免照搬纯 offset 逻辑，应该以 block 为主、offset 为辅：

```text
短期：
  evidence_id -> 当前 block + before/after blocks + reference_sentences

中期：
  paper_id + offset + limit -> 连续全文

长期：
  claim verification 同时使用 block context + offset text span
```

推荐字段：

```json
{
  "context_window": {
    "strategy": "block",
    "before": 2,
    "after": 2
  },
  "offset_window": {
    "char_start": 23800,
    "char_end": 26200,
    "next_offset": 26200,
    "more": true
  }
}
```

### 13.7 Resource 与多模态 Figure Retrieval

Sciverse 的 `GET /resource` 很克制：

```text
只按相对 file_name 下载资源。
不接受完整 URL、绝对路径、.. 或反斜杠。
不解释图片。
上层多模态模型负责理解。
```

Multimodal Figure Retrieval cookbook 的调用链：

```text
agentic-search(论文主题)
→ content(读取全文 Markdown，提取 ![](...) 图表路径)
→ resource(file_name=path) 下载图片
→ 多模态 LLM 分析
→ 返回结构化图表信息
```

它明确说明：

```text
这不是“按视觉内容直接检索图表”；
而是先找论文，再定位图表路径，再下载和分析。
```

本项目更适合做两阶段多模态能力：

#### 第一阶段：Sciverse-style 资源定位

```text
通过 text/caption/section 搜索找到论文或 figure evidence
→ /agent/content 返回 asset_refs
→ /agent/resources/{asset_id} 返回图片/table/formula/PDF page
→ 上层 VLM 或 EnrichmentService 分析
```

接口：

```http
GET /agent/resources/{asset_id}
GET /papers/{paper_id}/figures
GET /papers/{paper_id}/tables
GET /papers/{paper_id}/formulas
```

资源安全规则参考 Sciverse：

```text
asset_id 或 file_name 必须来自系统记录；
不接受任意绝对路径；
不接受 ..；
不接受反斜杠；
不接受外部 URL；
校验 MIME type；
404 时允许降级为 PDF page/bbox 回源。
```

#### 第二阶段：本项目增强版多模态检索

因为我们本地有 MinerU 的 figure/table/formula evidence，可以比 Sciverse cookbook 更进一步：

```text
figure caption weak representation
figure VLM enriched representation
table summary representation
formula explanation representation
panel-level evidence
```

也就是说，Sciverse cookbook 是：

```text
先找论文 → 找图路径 → 下载 → VLM 分析
```

本项目最终应支持：

```text
直接检索 figure/table/formula evidence
→ 返回原始 asset + VLM enriched representation + source_location
```

但实现顺序仍建议：

```text
1. 先做 resource API 和 asset_refs
2. 再做 figure/table/formula enhanced representation
3. 最后做 panel-level retrieval
```

## 14. 推荐的最终 Agent 工具清单

主 Agent 最终只需要记住以下工具，而不需要理解数据库内部结构：

```text
POST /agent/evidence/search
    用自然语言召回 evidence hits。

GET /agent/content
    根据 evidence_id 读取前后文、引用句、assets。

POST /agent/evidence_pack
    把 query 或 claims 标准化为 evidence pack。

POST /agent/citation_grounding
    给草稿答案逐句补引用，无法验证则标 unverified。

GET /agent/source/{evidence_id}
    将 evidence_id 解析回 PDF page/bbox/quote。

GET /agent/resources/{asset_id}
    下载 figure/table/formula/page image 等资源。

POST /papers/meta_search
    找论文，不回答论文内容。
```

## 15. 分阶段落地计划：按 Sciverse 能力拆 PR

### PR-A：RAG 数据源接口

目标：

```text
让主 Agent 可以把文献库当作 RAG retriever。
```

交付：

```text
/agent/evidence/search
score_threshold
source_location
paper metadata fields
```

### PR-B：全文证据接口

目标：

```text
让主 Agent 能对 search hit 读上下文核验。
```

交付：

```text
/agent/content
current / before_blocks / after_blocks
reference_sentences
context_text
asset_refs
```

### PR-C：Evidence Pack

目标：

```text
让主 Agent 得到标准化 evidence_pack，而不是散乱 hits。
```

交付：

```text
/agent/evidence_pack
query mode
claims mode
evidence_markdown
confidence
insufficient_evidence
```

### PR-D：Citation Grounding

目标：

```text
让草稿答案逐句绑定来源。
```

交付：

```text
/agent/citation_grounding
claim splitting
claim -> evidence search
content verification
verified / unverified
```

### PR-E：Resource 与多模态

目标：

```text
让图、表、公式资源可被 Agent 获取和引用。
```

交付：

```text
/agent/resources/{asset_id}
/papers/{paper_id}/figures
/papers/{paper_id}/tables
/papers/{paper_id}/formulas
asset_refs in content/evidence_pack
figure/table/formula enriched representation
```

### PR-F：多模态检索增强

目标：

```text
让 figure/table/formula 不只是资源，而是可检索证据。
```

交付：

```text
figure VLM representation
table structured summary
formula variable/role summary
panel-level evidence
modality intent routing
```

## 16. Phase 9.5 当前落地状态

更新时间：2026-07-09。

### 16.1 已完成

Phase 9.5.1 已经按“直接替换旧 Agent 路径 + 冻结稳定契约 + 后续能力预留”的方式落地：

```text
POST /api/v1/agent/evidence/search
GET  /api/v1/agent/content
POST /api/v1/agent/evidence_pack
POST /api/v1/agent/citation_grounding
GET  /api/v1/agent/source/{evidence_id}
GET  /api/v1/agent/resources/{asset_id}
POST /api/v1/papers/meta_search
GET  /api/v1/papers/{paper_id}/content
GET  /api/v1/papers/{paper_id}/figures
GET  /api/v1/papers/{paper_id}/tables
GET  /api/v1/papers/{paper_id}/formulas
```

新增实现文件：

```text
backend/app/api/routes/agent.py
backend/app/schemas/agent.py
backend/app/services/agent_api_service.py
backend/app/services/paper_agent_service.py
backend/tests/test_agent_api.py
backend/tests/test_agent_reserved_routes.py
```

Agent 层现在已能完成：

```text
search
→ content
→ evidence_pack
→ source resolve
```

并且每个 Agent-facing evidence hit / pack item 都有稳定的 `source_location`，可回到 `paper_id`、`evidence_id`、`page`、`bbox`、`block_order` 和 `asset_path`。

Phase 9.5.1 已冻结的契约包括：

```text
schema_version
request_id
统一 Agent-facing 业务错误格式
paper / source_location / asset_refs
content_url / source_url 使用 /api/v1 路径
Evidence Pack 主字段 items
Citation Grounding 主字段 claims
Source highlight
Resource metadata + download_url 预留
```

旧的 `/agent/*` 不再注册为稳定入口；旧的 `/papers/meta_search` 也不再作为 Agent-facing 稳定路径。

### 16.2 已预留但仍是 partial 的能力

- `/api/v1/agent/evidence/search`：已有 `score_threshold`、去重、`max_per_paper` 和 `confidence`；`diversify_by_paper` 仍是协议字段，后续需要做真正的多论文 round-robin / quota 分散召回。
- `/api/v1/agent/content`：当前仍复用 `EvidenceContextBuilder` 的默认 block window；`before/after` 参数已保留但底层尚未完全按请求窗口裁剪。
- `/api/v1/agent/evidence_pack`：已切换为 `items`、`pack_id`、`coverage`；quote/content 原文核验、多证据支持一个 claim 仍需增强。
- `/api/v1/agent/citation_grounding`：当前使用规则拆句和 `score_threshold` 验证；后续接入 LLM/NLI、rerank 和 claim graph。
- `/api/v1/agent/resources/{asset_id}`：当前返回 evidence asset 定位信息和预留 `download_url`，不直接传输二进制资源；安全下载、MIME 校验、page image、panel crop 后续实现。
- `/api/v1/papers/{paper_id}/content`：当前用 evidence block 拼接近似全文 offset；后续替换为 `PaperContentSpan` 或稳定 char span。
- `/api/v1/papers/meta_search`：当前只做本地 metadata 检索；facets、freshness、Crossref/OpenAlex/Semantic Scholar 接入后续实现。
- `claims` 模式 evidence pack：当前按 claim 逐条检索聚合；后续可升级为并发构建、多证据合并和 claim-level citation graph。
- Embedding 增量更新：Phase 9.7 P0 已落地，当前支持按 paper / `representation_ids` ensure，fresh embedding 会按模型、维度、状态和 `text_hash` 跳过；`force_rebuild` 可显式重建；后续仍需 evidence / representation 增量同步、job 化和 profile 化。
- 导入解析链路：MinerU zip 已有安全解压，GROBID fusion 已有轻量传播；后续需要补 parse quality、artifact registry、失败恢复和 P2-L1/L2 对齐。

### 16.3 验证状态

已新增测试覆盖主闭环和预留接口：

```text
backend/tests/test_agent_api.py
backend/tests/test_agent_reserved_routes.py
backend/tests/test_embedding_index_service.py
backend/tests/test_retrieval_service.py
backend/tests/test_enrichment_service.py
```

当前后端验证结果：

```text
ruff check .        passed
pytest              144 passed, 1 skipped
```

### 16.4 下一步建议

Phase 9.5.1-9.5.4 和 Phase 9.7 P0 已可作为 Agent 工具层与增量向量化底座使用。下一步建议进入：

```text
1. Phase 9.6：导入解析增强，补 P2-L1/L2、parse quality、artifact registry。
2. Phase 9.5.6：Resource API 实体化，安全读取 figure/table/formula/page image 二进制资源。
3. Phase 9.5.5：Citation Grounding v2，在 Search/Content/Evidence Pack 更稳后再增强逐句引用。
4. Phase 10：Hybrid Search + Rerank。
5. Phase 10.5：Evidence Evaluation。
6. Phase 11：Resource + Multimodal Evidence。
7. Phase 12：Scientific Semantic Layer。
```

## 17. 后续 Phase 总计划

### Phase 9.5.2：Agent Evidence Search Hardening

目标：把 `/api/v1/agent/evidence/search` 从“契约稳定”升级为“主 Agent 可稳定依赖的检索入口”。

当前实现：

```text
1. score_threshold 默认 0.0，仅用于 search hit filtering。
2. confidence high / medium / low 阈值固定为 0.8 / 0.5。
3. 默认 evidence_id 去重；同一 evidence 多 representation 只保留最高分结果。
4. max_per_paper 在最终 hits enforce。
5. diversify_by_paper=true 时做 paper bucket round-robin。
6. scientific scope 默认强过滤 references、author_contributions、acknowledgements、funding、competing_interests、additional_information、header_footer。
7. paper metadata、source_location、content_url、source_url 稳定返回。
8. warnings 规范化：LOW_CONFIDENCE_RESULTS、EMPTY_RESULTS_AFTER_FILTERING、PARTIAL_DIVERSITY。
9. include.score_breakdown=true 时返回 dense_score/final_score/confidence/representation_id。
```

验收：

```text
What is the main result? 不返回 references / author contributions。
同一个 evidence_id 不重复出现。
max_per_paper=1 时每篇论文最多 1 条。
diversify_by_paper=true 时结果不会被单篇论文刷屏。
每个 hit 都有 paper、source_location、content_url、source_url。
```

### Phase 9.5.3：Agent Content Hardening

目标：让 search hit 可以被上下文核验。

当前实现：

```text
1. current.quote 使用 build_source_quote(evidence)，按 modality 避免 figure/table 裸 JSON。
2. before_blocks / after_blocks 严格按请求 before/after 返回；before 输出按 block_order 升序。
3. context_text 必须包含完整 quote；预算优先裁剪邻近上下文。
4. asset_refs 从 asset_path 生成临时 metadata resource，download_available=false。
5. caption / figure / table / formula quote fallback 稳定。
6. section_path fallback：section_path -> section_title -> section_type -> section -> []。
7. 不引入 PaperContentSpan，保留后续 offset-level 替换空间。
```

验收：

```text
每个 search hit 的 content_url 都能成功返回。
current.quote 必须来自 EvidenceUnit.content。
before_blocks / after_blocks 顺序稳定。
figure/table/formula evidence 能返回 asset_refs。
context_text 必须包含 current.quote。
```

### Phase 9.5.4：Evidence Pack v2

目标：让主 Agent 拿到标准证据包，而不是散乱 hits。

当前实现：

```text
1. schema_version=evidence_pack.v2。
2. query mode 输出 claim_id=query_001、claim=null、query=<原问题>。
3. claims mode 每个 claim 独立检索，一个 claim 可有多条 evidence。
4. citation_key 在最终裁剪后重编号，evidence_markdown 与 JSON items 一致。
5. quote 使用 source quote helper，不信任 LLM 生成 quote。
6. support_type 归一化为 direct / background / unsupported。
7. verified=true 仅限 direct 且 score 达到 verification threshold。
8. coverage 区分 unsupported_claims 与 weakly_supported_claims。
9. Context Pack LLM JSON 输出采用 response_format={"type":"json_object"}、items 示例 prompt、Pydantic 校验，并兼容顶层 array/evidence/results。
```

### Phase 9.7：向量化增量更新优化

目标：避免每次 evidence rebuild 后无差别重算 embedding。

当前状态：

```text
EvidenceRepresentation 已有 text_hash。
EvidenceEmbedding 已记录 representation_id、embedding_model、text_hash。
EmbeddingIndexService 支持按 paper ensure 和按 representation_ids ensure。
默认跳过 fresh embedding；force_rebuild=true 时显式重建目标 scope。
```

当前实现：

```text
1. build_for_paper 默认跳过 embedding_model + embedding_dim + status + representation.text_hash 未变化的 embedding。
2. /papers/{paper_id}/embeddings/build?force_rebuild=true 支持显式重建。
3. 清理 inactive/indexable=false/failed/empty text 或 text_hash/dim/status 已变化的当前模型 embedding。
4. 返回 embedded_count、skipped_count、skipped_unchanged_count、skipped_not_indexable_count、deleted_stale_count。
5. representation_ids 增量入口用于 enrichment 后只重建变化项，已有 fresh candidate 可直接 promotion。
6. RetrievalService 只读取 fresh active/indexable embedding。
7. 已补充单元测试和 PostgreSQL/pgvector 集成测试用例；真实数据库测试依赖 TEST_DATABASE_URL。
```

### Phase 9.6：导入解析与 P2-L1/L2 Structure Fusion

目标：提升解析可复现性和结构干净度。

要做：

```text
1. MinerU parsed artifact registry：记录 content_list、layout、zip、assets、mineru_result。
2. parse quality 标记：pages、evidence_count、asset_count、ocr_enabled、fallback_reason。
3. pdf_sha256 去重和重复入库处理。
4. 解析失败恢复：保留 task error、允许 poll/resume/rebuild。
5. GROBID body / back / listBibl 粗边界增强。
6. references / acknowledgements / funding / competing interests / author contributions 修正。
7. section_path 稳定化。
8. citation marker 与 reference item 对齐。
9. exact / substring / fuzzy text alignment。
```

暂时不做完整 P2-L3 bbox overlap alignment。

### Phase 9.5.6：Source / Resource 实体化

目标：让 PDF、图、表、公式资源真正可下载、可引用、可回源。

要做：

```text
1. asset registry 正式化。
2. GET /api/v1/agent/resources/{asset_id}/download。
3. MIME 白名单。
4. storage root 内安全路径校验。
5. page image 支持。
6. figure crop 支持。
7. table html / markdown 支持。
8. formula latex / crop 支持。
9. source.highlight 与前端 PDF 高亮对齐。
```

### Phase 9.5.5：Citation Grounding v2

目标：给草稿答案逐 claim 补引用，无法验证的内容明确标 `unverified`。

要做：

```text
claim splitter 可替换。
claim -> search -> content。
verdict 支持 verified / partially_supported / contradicted / unverified。
一个 claim 支持多个 evidence。
grounded_answer 引用插入稳定。
unsupported claim 不强行贴引用。
```

### Phase 10：Hybrid Search + Rerank

目标：提升 evidence search 召回和排序质量。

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

### Phase 10.5：Evidence Evaluation

目标：建立小型评测集，让检索质量可测。

指标：

```text
Recall@5 / Recall@10 / MRR
references pollution rate
back matter pollution rate
citation grounding verified rate
EvidencePack quote hit rate
multi-paper diversity
```

### Phase 11：Resource + Multimodal Evidence

目标：让图、表、公式成为一等 evidence。

要做：

```text
Figure：caption weak representation、VLM representation、figure_type、key_observations、axis_info。
Table：markdown/html、structured summary、metrics、methods、datasets、best_results。
Formula：latex、formula_type、variables、role_in_paper、keywords。
预留：panel-level evidence、table-cell evidence、formula sub-expression evidence。
```

### Phase 12：Scientific Semantic Layer

目标：支持 AI Scientist 的高阶科研任务。

要做：

```text
limitation / future_work / research_gap
method / dataset / metric / baseline
多论文对比矩阵
evidence-backed hypothesis candidates
```
