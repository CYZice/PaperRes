# Sciverse-style Agent API 参考路线图

> 更新时间：2026-07-09  
> 目标：把当前项目从“PDF 文献库 / 向量检索库”继续升级为“给科研智能体使用的本地文献证据 API 层”。

## 1. 结论

当前项目已经越过最小 RAG 闭环，正处在：

```text
结构化 Evidence IR 已经落地
→ Representation 重构已落地
→ retrieval_scope / retrieval_policy 已开始生效
→ 还缺 Sciverse-style Agent API 产品化封装
```

因此下一阶段不应该直接把主线放到“完整 GROBID P2 bbox overlap 对齐”或“完整 P3 hybrid/rerank”，而应该先做：

```text
1. 稳定新 IR / EvidenceUnit / Representation / retrieval_scope
2. 把现有 /evidence/search、/evidence/{id}/context、/evidence/context_pack 封装成 /agent/* API
3. 并行推进 GROBID P2-L1/L2 结构增强
4. 再进入 P3 hybrid/rerank、figure-level/panel-level 和 query intent 扩展
```

一句话：

> P2 和 P3 都还需要做，但“完整 P2”不应该成为模仿 Sciverse Agent API 的前置条件。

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
