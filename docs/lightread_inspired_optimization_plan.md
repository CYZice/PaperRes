# 基于 LightRead 思路的文献证据库整体优化计划

## 1. 结论

LightRead 对当前项目最值得参考的不是界面功能，而是它背后的文献处理策略：

- 块级多模态解析：把 PDF 拆成可追溯的 text / table / figure / formula / list / code / reference / header_footer 等证据块。
- 缓存复用：同一 PDF 或同一解析配置下的结果不要重复解析。
- 渐进式增强：弱 representation 先上线，强 representation 后台生成，成功后再切换。
- 引用回源：所有回答都能通过 evidence_id 回到 PDF 页码和 bbox。
- 字段提取：从文献中抽取 method / dataset / metric / limitation / future work 等科研事实。
- 上下文压缩：主智能体拿 Evidence Pack，而不是无限塞原文。
- 自动高亮：将关键 evidence 映射到 PDF.js 高亮，强化“可核验”的产品体验。

当前项目已经有 `EvidenceUnit -> text_proxy -> embedding -> retrieval -> context_pack -> citation resolve` 这条主链路，方向是正确的。下一步应从“普通多模态 RAG”升级为“产品级文献证据系统”。

---

## 2. 当前实现审计

### 2.1 已有基础

当前后端已有这些核心模块：

- `IngestionService`：PDF 上传与本地保存。
- `MinerUService`：提交 MinerU 解析、轮询、下载解析结果。
- `EvidenceBuilderService`：从 MinerU `content_list` 构造 `EvidenceUnit`。
- `EnrichmentService`：增强 `table` / `formula` / `figure` 的 `text_proxy`。
- `EmbeddingIndexService`：为 evidence 构建 pgvector embedding。
- `RetrievalService`：基于 embedding 做 dense search。
- `ContextPackService`：面向科研智能体返回 evidence pack。
- `CitationService`：通过 evidence_id 回到 PDF 页码、bbox、quote。
- 前端已有 PDF.js 渲染和 bbox 高亮调试页。

这些能力说明项目已经具备文献证据库的骨架，可以在现有结构上增量增强，不需要推倒重来。

### 2.2 关键问题

#### 2.2.1 重复 PDF 会重复上传和重复解析

当前 `IngestionService` 每次上传都会生成新 `paper_id`，并保存为：

```text
storage/pdfs/{paper_id}.pdf
```

后续 `MinerUService.submit_parse()` 每次都会提交 MinerU，没有：

- `file_hash`
- `content_hash`
- `parser_version`
- `parse_config_hash`
- `parsed_artifact` 缓存

这会导致产品级环境中重复上传同一 PDF 时重复消耗 MinerU / VLM / embedding 成本。

#### 2.2.2 多模态增强直接覆盖 `text_proxy`

当前 `EnrichmentService.enrich_paper()` 会直接把增强结果写回：

```text
EvidenceUnit.text_proxy
```

问题：

- 原始弱代理被覆盖，无法回滚。
- 不知道当前 `text_proxy` 是 raw / weak / enriched / fallback。
- prompt 或模型升级后，无法并行保留旧版本和新版本。
- 增强失败时没有明确版本状态。

#### 2.2.3 `reembed=false` 会造成检索空窗

当前增强后只要 changed，就会删除对应旧 embedding：

```text
delete EvidenceEmbedding where evidence_id in changed
```

如果 `reembed=false`，旧 embedding 被删，新 embedding 没有补上，多模态 evidence 会临时从检索结果中消失。

这是当前实现中优先级很高的问题。

#### 2.2.4 embedding 只能整篇重建

当前 `EmbeddingIndexService.build_for_paper()` 每次对整篇 paper 删除并重建 embedding：

```text
delete all old embeddings of this paper/model
embed all vectorizable evidence
insert new embeddings
```

缺少：

- changed-only reembed
- `build_for_evidence_ids()`
- `text_hash`
- `representation_id`
- 新 embedding 成功后再切换 active 的机制

这会放大成本，也不适合后台渐进式增强。

#### 2.2.5 图片块上下文偏弱

当前 figure 增强上下文是：

```text
figure caption + 同页前 3 个 text evidence
```

问题：

- 不保证这些 text block 与图片相关。
- 没有利用 “Fig. 3 / Figure 3 / 图 3” 正文引用句。
- 没有利用 section heading。
- 没有按 block_order 或空间距离取图前图后 block。
- VLM 输出只是自由文本，不利于后续结构化检索。

#### 2.2.6 表格和公式增强太浅

表格当前基本是 flatten JSON：

```text
table JSON -> plain text
```

公式当前基本是：

```text
equation -> 一句中文解释
```

不足：

- 表格没有结构化 rows / cells / headers。
- 没有 table summary、关键指标、最佳结果、对比关系。
- 公式没有 LaTeX 标准化、变量解释、公式用途、关键词。
- 只保留中文解释会丢失公式符号和英文术语。

#### 2.2.7 block 类型不够产品化

当前映射大致是：

```text
title -> text / heading
paragraph/text -> text / paragraph
table -> table
image/chart -> figure
equation -> formula
list/ref_text -> reference
```

问题：

- `list` 被映射成 `reference`，会误伤普通列表。
- 没有 `reference_list`。
- 没有 `header_footer`。
- 没有 `code`。
- 没有 `footnote`。
- 没有 `exclude_from_retrieval`。

页眉、页脚、页码、版权信息如果入检索，会污染召回。

#### 2.2.8 长上下文还需要压缩策略

当前 `ContextPackService` 已经有 `usable_summary` 和 `support_type`，这是很好的方向。但后续文献规模增大后，还需要进一步区分：

- raw evidence
- evidence summary
- conversation memory pack
- citation-only compact pack

否则主智能体接入大量文献时，上下文会膨胀。

---

## 3. LightRead 值得参考的功能清单

### 3.1 P0：最值得马上参考

| LightRead 思路 | 对当前项目的价值 | 建议实现 |
| --- | --- | --- |
| PDF 多模态块解析 | 文献证据库底座 | 扩展 `EvidenceUnit` block 类型 |
| 页眉页脚识别和过滤 | 避免页码、期刊名、版权污染检索 | `block_type=header_footer`，`exclude_from_retrieval=true` |
| 表格结构化识别 | 支持实验结果、指标、消融表检索 | 保存 table HTML / Markdown / rows / headers |
| 公式转 LaTeX 并解释 | 支持科研论文公式问答 | 保存 LaTeX、变量、用途、关键词 |
| 图片块 AI 识别 | 让图、流程图、实验结果图进入知识库 | figure crop + caption + 正文引用句 + VLM |
| PDF 导入解析缓存 | 降低重复上传和重复解析成本 | `content_hash + parser_version + parse_config_hash` |
| 失败任务重试 | 产品稳定性必需 | task 增加 retry_count / input_hash / output_ref |
| 减少冗余页面图像向量化 | 降低成本 | 不对整页图像盲目 embedding |
| 中文 AI 摘要 | 展示友好，适合比赛 Demo | paper summary / section summary 用中文解释 |
| 引用点击查看原文 / 自动高亮 | 对应“基于真实可靠原文依据” | `evidence_id -> page -> bbox -> PDF.js highlight` |

### 3.2 P1：第二阶段值得做

| LightRead 思路 | 对当前项目的价值 | 建议优先级 |
| --- | --- | --- |
| 文献字段提取选择 | 对应事实提取和科研智能体 | 高 |
| 长对话附件上下文压缩 | 避免主智能体上下文爆炸 | 高 |
| PDF 自动高亮 | Demo 效果强，可证明可追溯 | 高 |
| 文献质量标签 / 期刊分区 | 支持文献可信度评估 | 中 |
| websearch / cite 工具接口 | 后续外部检索增强 | 中 |
| 论文写作图片引用处理 | 对报告生成有帮助 | 中 |
| Zotero / 浏览器插件 | 后期接入外部文献源 | 低到中 |

### 3.3 P2：暂不建议投入

以下更偏商业产品体验，不是当前文献智能体 MVP 核心：

```text
资源市场
邀请好友
额度体系
侧栏动画
对话 Tab 拖拽
语音输入
套餐页
朋友圈分享
```

---

## 4. 目标架构

### 4.1 产品级 Pipeline

```text
上传 / 自动导入 PDF
↓
计算 pdf_sha256 / content_hash
↓
查 parsed_artifact 缓存
↓
命中：复用解析结果
未命中：提交 MinerU 多模态解析
↓
构造 EvidenceUnit
    text / title / section_heading / list / code
    reference_list / table / figure / formula / header_footer / footnote
↓
过滤 header_footer，不进入检索
↓
生成 weak representation
↓
快速 embedding，使论文先可检索
↓
后台 enrichment
    table -> 结构摘要 + 指标关系
    formula -> LaTeX + 变量解释 + 用途
    figure -> crop + caption + 正文引用句 + VLM 描述
↓
生成 enriched representation
↓
增量 embedding
↓
新 embedding 成功后切 active representation
↓
主智能体检索 Evidence Pack
↓
回答附 evidence_id
↓
点击引用跳转 PDF 页码与 bbox 高亮
```

### 4.2 核心设计原则

- EvidenceUnit 保存“证据对象”本身。
- Representation 保存“可检索文本表达”。
- Embedding 绑定 representation，而不是直接绑定 evidence 的可变 `text_proxy`。
- 原图、原表、原公式用于展示和回源，不直接盲目向量化。
- 弱代理快速可用，强代理后台增强。
- 增强失败不能影响已有检索。
- 新 embedding 写成功后才能切换 active。
- 所有智能体回答都必须能通过 evidence_id 回源。

---

## 5. 数据模型优化

### 5.1 `papers` 增加 PDF 指纹

建议字段：

```text
pdf_sha256
pdf_size
original_filename
duplicate_of_paper_id
```

建议约束：

```text
unique(pdf_sha256)
```

MVP 可以先在 `papers.metadata` 保存 `pdf_sha256`，但产品级建议加列和索引。

### 5.2 新增 `parsed_artifacts`

用于复用解析结果。

```text
artifact_id
content_hash
parser_name
parser_version
parse_config_hash
artifact_path
status
error_message
created_at
updated_at
```

唯一约束：

```text
unique(content_hash, parser_name, parser_version, parse_config_hash)
```

`parse_config_hash` 应包含：

```json
{
  "mineru_model_version": "vlm",
  "mineru_language": "ch",
  "enable_table": true,
  "enable_formula": true,
  "is_ocr": false
}
```

这样 MinerU 版本或配置变化后，不会错误复用旧解析。

### 5.3 `evidence_units` 增强

建议新增字段：

```text
block_order
exclude_from_retrieval
parent_evidence_id
caption
```

建议 block 类型：

```text
text
title
section_heading
list
reference_list
table
table_cell
figure
formula
code
header_footer
footnote
```

短期可先通过 `block_type` 和 `metadata` 扩展，不必一次性把所有字段加成强列。

### 5.4 新增 `evidence_representations`

这是多模态渐进式增强的核心。

```text
representation_id
evidence_id
repr_type              weak / enriched / keyword / vision / formula_explain / table_summary
text
model_name
prompt_version
text_hash
status                 pending / running / success / failed
is_active
indexable
error_message
created_at
updated_at
```

使用规则：

- weak representation：EvidenceBuilder 构建时同步生成。
- enriched representation：EnrichmentService 后台生成。
- active representation：检索默认使用。
- indexable=false：不进入 embedding，例如未增强图片、header_footer。

### 5.5 `evidence_embeddings` 增强

建议新增字段：

```text
representation_id
text_hash
embedding_dim
status
```

使用规则：

- 同一个 evidence 可存在多条历史 embedding。
- 检索只 join active representation 对应的 embedding。
- 新 embedding 成功后再清理旧 embedding。

### 5.6 任务表增强

当前 `ingestion_tasks` 可扩展为通用后台任务：

```text
task_type              ingest / parse / build_evidence / enrich / embed / reference / highlight
retry_count
max_retries
input_hash
output_ref
started_at
finished_at
```

短期不必引入复杂队列，先把状态、重试次数和错误原因记录完整。

---

## 6. EvidenceBuilder 优化

### 6.1 block 类型映射

建议从当前映射：

```text
list/ref_text -> reference
```

调整为：

```text
title -> title
section/head -> section_heading
paragraph/text -> text
list -> list
ref_text/reference -> reference_list
table -> table
image/chart -> figure
equation/equation_interline -> formula
code -> code
header/footer/page_number -> header_footer
footnote -> footnote
```

### 6.2 页眉页脚过滤

页眉页脚不应直接丢弃，而是：

```text
入库为 EvidenceUnit
block_type = header_footer
exclude_from_retrieval = true
不生成 indexable representation
```

这样既能审计解析结果，又不会污染检索。

如果 MinerU 没有明确类型，可以先做轻量启发式：

- bbox 在页面顶部 8% 或底部 8%。
- 文本在多页重复出现。
- 文本很短且像页码、期刊名、版权信息。

### 6.3 保存 block_order

Evidence ID 当前包含 `p{page}_b{index}`，但没有显式 `block_order` 字段。

建议保存：

```text
page
block_order
bbox
```

后续 figure/table/formula 增强可用 block_order 找邻近上下文。

---

## 7. 多模态 Representation 策略

### 7.1 不再反复覆盖 `text_proxy`

推荐流程：

```text
EvidenceUnit 原始证据
↓
weak representation
↓
embedding
↓
enriched representation 后台生成
↓
new embedding
↓
切换 active representation
```

兼容期可以这样处理：

```text
EvidenceUnit.text_proxy = 当前 active representation text
metadata.raw_text_proxy = 原始弱代理
metadata.enriched_text_proxy = 最新增强代理
metadata.active_repr_type = weak/enriched
```

但长期应迁移到独立 `evidence_representations` 表。

### 7.2 弱代理和强代理定义

#### text

weak:

```text
原始段落文本
```

enriched:

```text
可选；一般不需要 VLM 增强
```

#### table

weak:

```text
caption + table markdown/html flatten
```

enriched:

```text
表格主题
关键行列
指标含义
最佳/最差结果
方法对比
主要结论
```

#### formula

weak:

```text
LaTeX 或原始 equation content
```

enriched:

```text
LaTeX + 中英解释 + 变量定义 + 公式用途 + 关键词
```

#### figure

weak:

```text
caption
```

但默认 `indexable=false`，不要在未增强时建 embedding。

enriched:

```text
figure crop + caption + section + 邻近 block + 正文引用句 -> VLM 结构化描述
```

#### header_footer

weak:

```text
原始文本，仅审计
```

默认：

```text
indexable=false
exclude_from_retrieval=true
```

---

## 8. Embedding 优化

### 8.1 修复检索空窗

当前行为：

```text
enhance changed evidence
delete old embedding
if reembed=false:
    不补新 embedding
```

目标行为：

```text
reembed=false:
    不删除旧 embedding
    标记 representation / embedding dirty

reembed=true:
    只对 changed representation 做 embedding
    新 embedding 写成功
    切 active
    清理旧 embedding
```

### 8.2 新增增量构建接口

建议新增服务方法：

```python
build_for_evidence_ids(evidence_ids: list[str])
build_for_representation_ids(representation_ids: list[str])
```

接口层可新增：

```text
POST /papers/{paper_id}/embeddings/build_changed
POST /evidence/{evidence_id}/embeddings/build
```

MVP 也可以只新增 service 方法，先不暴露 HTTP。

### 8.3 跳过不该向量化的内容

不要向量化：

- 整页 PDF 渲染图。
- 未增强的 figure crop。
- header_footer。
- 页码、版权、期刊名。
- 空文本或极短无意义文本。

应该向量化：

- text 段落。
- list。
- reference_list 可选，默认不参与普通内容检索。
- table weak/enriched representation。
- formula weak/enriched representation。
- figure enriched representation。

---

## 9. 图片块增强方案

### 9.1 当前问题

当前 figure 增强：

```text
caption + 同页前 3 个 text evidence + vision
```

上下文相关性不足。

### 9.2 推荐输入上下文

每个 figure 增强时收集：

```text
figure crop
caption
section heading
figure 前 1-2 个 block
figure 后 1-2 个 block
正文引用句
paper title / abstract 可选
```

正文引用句匹配：

```text
Fig. 1
Figure 1
Fig 1
图 1
如图1
```

从 caption 中提取编号：

```text
Figure 3:
Fig. 3.
图 3
```

再到 text evidence 中检索包含该编号的句子。

### 9.3 VLM 输出结构

建议要求模型返回 JSON：

```json
{
  "figure_type": "line_chart / bar_chart / architecture_diagram / schematic / experiment_result / workflow / unknown",
  "summary_zh": "中文概述",
  "summary_en": "English summary",
  "key_observations": ["观察1", "观察2"],
  "axis_info": {
    "x": "横轴含义",
    "y": "纵轴含义"
  },
  "trend": "趋势说明",
  "related_claim": "正文引用句中该图支持的论点",
  "limitations": "看不清或无法判断的信息",
  "embedding_text": "最终用于 embedding 的文本"
}
```

### 9.4 图片 embedding 策略

不要在未增强时对图片做向量。

推荐：

```text
caption-only figure:
    indexable=false

vision enhanced figure:
    indexable=true
    embedding_text = caption + summary + observations + related_claim
```

原始图片只用于展示和回源。

---

## 10. 表格增强方案

### 10.1 当前问题

当前表格增强只是 flatten：

```text
{"caption": "...", "rows": [["A", "B"]]} -> "caption A B"
```

这对“指标查询”“方法比较”“消融结果”支持不够。

### 10.2 保存三层信息

MVP：

```text
table evidence
table markdown/html
table summary representation
```

增强版：

```text
table evidence
table row evidence
table cell evidence
```

### 10.3 table representation 输出

```json
{
  "caption": "Table 2 ...",
  "table_topic": "该表比较不同方法在多个指标上的表现。",
  "metrics": ["RMSE", "Accuracy", "F1"],
  "methods": ["Ours", "Baseline A", "Baseline B"],
  "key_findings": [
    "Ours 在 RMSE 上最低。",
    "Baseline B 在强光条件下误差最高。"
  ],
  "best_results": [
    {
      "metric": "RMSE",
      "method": "Ours",
      "value": "2.1 cm"
    }
  ],
  "embedding_text": "Table 2 compares..."
}
```

### 10.4 table_cell evidence

第二阶段再做 table_cell，避免过早复杂化。

示例：

```json
{
  "evidence_id": "paper001_p6_table2_r3_c4",
  "modality": "table_cell",
  "content": "2.1 cm",
  "text_proxy": "In Table 2, method Ours achieves RMSE 2.1 cm under strong ambient light.",
  "metadata": {
    "table_id": "table2",
    "row_header": "Ours",
    "col_header": "RMSE under strong ambient light"
  }
}
```

适合回答：

```text
这篇论文里 Ours 方法的 RMSE 是多少？
哪个方法在强光下误差最低？
baseline 和 proposed method 差多少？
```

---

## 11. 公式增强方案

### 11.1 当前问题

当前公式增强只生成一句中文解释，容易丢失：

- 公式符号
- 英文术语
- 变量定义
- 公式在论文中的作用

### 11.2 推荐输出

```json
{
  "latex": "SNR=\\frac{P_s}{P_n}",
  "summary_zh": "该公式定义信噪比 SNR，为信号功率与噪声功率之比。",
  "summary_en": "This equation defines SNR as the ratio of signal power to noise power.",
  "variables": {
    "SNR": "signal-to-noise ratio",
    "P_s": "signal power",
    "P_n": "noise power"
  },
  "role_in_paper": "用于衡量接收链路在背景光噪声下的鲁棒性。",
  "keywords": ["SNR", "signal power", "noise power", "receiver noise"],
  "embedding_text": "LaTeX + 中英解释 + 变量定义 + section 上下文"
}
```

### 11.3 embedding text

不要只 embedding 中文解释。

推荐：

```text
Equation: {latex}
中文解释: {summary_zh}
English explanation: {summary_en}
Variables: {variables}
Role in paper: {role_in_paper}
Section context: {section}
Keywords: {keywords}
```

---

## 12. 字段提取方案

LightRead 的“文献提取字段选择”很适合转化为当前项目的科研事实抽取能力。

### 12.1 推荐字段模板

```text
research_problem
method
dataset
experimental_setup
metric
baseline
main_result
ablation
limitation
future_work
application_scenario
```

### 12.2 实现方式

新增字段提取任务：

```text
POST /papers/{paper_id}/fields/extract
```

请求：

```json
{
  "fields": ["method", "dataset", "metric", "limitation"]
}
```

输出应附 evidence_id：

```json
{
  "field": "main_result",
  "value": "The proposed method reduces RMSE by 18%.",
  "evidence_ids": ["paper001_p6_b18", "paper001_p7_table2"],
  "confidence": 0.82
}
```

原则：

- 字段值必须能追溯 evidence_id。
- 不允许只保存模型生成结论。
- 字段抽取结果可用于后续对比多篇论文。

---

## 13. Context Pack 与长上下文压缩

### 13.1 当前基础

当前 `ContextPackService` 已有：

```text
quote
usable_summary
support_type
citation_key
references
```

这是正确方向。

### 13.2 建议分层

```text
Raw Evidence
    原文内容，最长，仅回源或核验时使用

Evidence Summary
    一句话可用摘要，默认给主智能体

Evidence Pack
    summary + citation_key + support_type + score + page

Conversation Memory Pack
    多轮对话中保留的压缩证据记忆
```

### 13.3 推荐返回增强

`/evidence/context_pack` 建议增加：

```text
block_type
bbox
asset_path
representation_type
support_type
source_quote
usable_summary
```

主智能体默认使用：

```text
usable_summary + citation_key + paper metadata
```

需要核验时再展开：

```text
source_quote + /citations/{evidence_id}
```

---

## 14. 引用回源与自动高亮

### 14.1 当前基础

已有：

```text
GET /citations/{evidence_id}
```

返回：

```text
pdf_url
page
page_index
bbox
bbox_normalized
quote
```

前端已有 PDF.js bbox 高亮。

### 14.2 建议增强

新增高亮记录表：

```text
pdf_highlights
```

字段：

```text
highlight_id
paper_id
evidence_id
page
bbox
color
note
created_by          ai / user
created_at
```

接口：

```text
POST /papers/{paper_id}/highlights/auto
GET /papers/{paper_id}/highlights
```

典型场景：

```text
帮我高亮这篇论文的关键假设和实验结论
```

系统流程：

```text
检索/抽取关键 evidence
↓
生成 highlight records
↓
PDF.js 展示高亮和 note
```

这对比赛 Demo 很有价值，因为能直观看到 AI 不是空口总结，而是定位到了 PDF 原文。

---

## 15. 中文 PDF 与 OCR 兜底

LightRead 提到中文学术期刊 PDF 容易遇到乱码问题，尤其是知网、万方下载论文。

当前项目建议增加乱码检测：

```text
MinerU 正常解析
↓
检测乱码率
↓
乱码率高则启用 OCR fallback
↓
重新生成 evidence
```

简单检测指标：

```text
Unicode replacement char 数量
异常字符比例
中文字符比例过低
连续坐标数字比例
平均 token 长度异常
可读文本长度过短
```

fallback 可选：

```text
MinerU OCR
PaddleOCR
其他 OCR pipeline
```

短期只需记录：

```text
metadata.parse_quality = good / suspicious / ocr_needed
metadata.garbled_score
```

---

## 16. 可靠任务与重试

### 16.1 拆分任务类型

建议拆分：

```text
parse_job
evidence_build_job
enrich_job
embedding_job
reference_job
highlight_job
field_extract_job
```

### 16.2 状态机

```text
pending
running
success
failed
retrying
cancelled
```

### 16.3 记录字段

```text
retry_count
max_retries
error_message
input_hash
output_ref
started_at
finished_at
```

短期可先在现有 `ingestion_tasks` 上加字段，不急着引入 Celery / Redis Queue。

---

## 17. 推荐实施路线

### Phase 1：修复高收益基础问题

目标：少改动，先解决成本和检索空窗。

- 上传时计算 `pdf_sha256`，重复 PDF 直接复用。
- 引入 `parsed_artifacts` 或先在 metadata 中保存 artifact 索引。
- `EnrichmentService` 不再在 `reembed=false` 时删除旧 embedding。
- `EmbeddingIndexService` 增加 `build_for_evidence_ids()`。
- `EvidenceEmbedding` 增加 `text_hash`。
- `EvidenceBuilderService` 修正 `list` / `reference_list`，增加 `header_footer` 和 `exclude_from_retrieval`。
- 未增强 figure 不做 embedding。

验收：

```text
重复上传同一 PDF 不重复解析。
多模态增强后即使 reembed=false，检索结果不消失。
header_footer 不进入检索。
list 不再被误标为 reference。
```

### Phase 2：Representation 正式化

目标：支持后台增强上线和版本回滚。

- 新增 `evidence_representations`。
- weak representation 在 evidence build 时生成。
- enriched representation 在 multimodal enrich 时生成。
- embedding 绑定 representation。
- 新 embedding 成功后切 active。
- context_pack 返回 representation_type。

验收：

```text
同一 evidence 可同时存在 weak/enriched representation。
增强失败不影响 weak 检索。
模型/prompt 升级后可生成新版本 representation。
```

### Phase 3：图片、表格、公式增强

目标：提升多模态证据质量。

- figure 增强加入 caption、section、邻近 block、正文引用句。
- figure VLM 输出结构化 JSON。
- table 生成结构摘要、关键结果、指标解释。
- formula 生成 LaTeX、变量解释、用途、关键词。
- 对增强后的多模态 representation 做增量 embedding。

验收：

```text
figure 问答能召回图片证据。
表格指标类问题能返回表格证据。
公式解释类问题能返回公式证据。
```

### Phase 4：证据产品化能力

目标：增强 Demo 和科研智能体能力。

- 自动高亮关键 evidence。
- 字段提取模板。
- 中文 paper summary / section summary。
- 中文 PDF OCR fallback。
- Evidence Pack 压缩策略。
- 文献质量标签可选接入。

验收：

```text
回答可点击回 PDF 高亮位置。
可批量抽取 method/dataset/metric/limitation。
长对话不会反复塞完整原文。
中文 PDF 乱码可被检测并兜底。
```

---

## 18. 具体文件影响范围

优先涉及：

```text
backend/app/models/evidence_unit.py
backend/app/models/evidence_embedding.py
backend/app/models/ingestion_task.py
backend/app/models/paper.py
backend/app/services/ingestion_service.py
backend/app/services/mineru_service.py
backend/app/services/evidence_builder.py
backend/app/services/enrichment_service.py
backend/app/services/embedding_index_service.py
backend/app/services/retrieval_service.py
backend/app/services/context_pack_service.py
backend/app/services/citation_service.py
backend/app/api/routes/papers.py
backend/app/api/routes/evidence.py
backend/app/db/migrations/versions/
backend/tests/
frontend/src/main.tsx
```

不要一口气全改。推荐按 Phase 分 PR 或分任务推进。

---

## 19. 需要避免的过度设计

暂时不要做：

- 复杂工作流引擎。
- 大量抽象工厂。
- 多套 parser 插件框架。
- 完整权限系统。
- 商业化额度系统。
- 资源市场和社交功能。
- 每个 table cell 都立即入库。

优先做最小可用：

```text
hash 去重
解析缓存
不覆盖 representation
不删旧 embedding
增量 reembed
figure/table/formula 结构化增强
引用回源
```

---

## 20. 最终目标描述

可以将项目亮点表述为：

```text
我们参考成熟文献阅读工具的块级多模态解析思想，将 PDF 解析为 text、table、figure、formula、list、code、reference 等可追溯证据块，并过滤页眉页脚等干扰块。系统对每个证据块生成弱代理和增强代理两类 representation：弱代理用于快速可检索，增强代理通过 Qwen/Qwen-VL 对表格、公式、图像进行语义化解释，后台增量构建向量索引。智能体回答时不直接引用生成文本，而是引用 evidence_id，并通过 page+bbox 回到 PDF 原文，从而实现可追溯、可校验的科研问答。
```

一句话总结：

```text
LightRead 真正值得参考的是“块级解析 + 缓存复用 + 渐进式增强 + 增量索引 + 证据回源”这套文献证据系统思路。
```
