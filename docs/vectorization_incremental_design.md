# 向量化增量更新设计方案

## 背景

当前系统已经完成了 `EvidenceUnit -> EvidenceRepresentation -> EvidenceEmbedding` 的分层：

- `EvidenceUnit` 表示 MinerU / GROBID / fusion 后的论文证据块。
- `EvidenceRepresentation` 表示可检索文本表达，例如 weak representation、table enriched representation、figure vision representation。
- `EvidenceEmbedding` 表示某个 representation 在某个 embedding model 下的向量结果。

这个分层方向是正确的，但当前 embedding 构建仍然偏“任务式全量重建”：

- `POST /papers/{paper_id}/evidence/build` 会删除该论文已有的 `evidence_units`、`evidence_representations` 和 `evidence_embeddings`。
- `POST /papers/{paper_id}/embeddings/build` 会对当前 paper 下所有 active/indexable representations 重新计算 embedding。
- 数据库中虽然已经存储 `text_hash`，但 paper 级 embedding 构建流程没有用它判断“文本未变化则复用旧向量”。

因此，即使 MinerU 解析出的 block 文本没有变化，只是 section、metadata、bbox、retrieval policy 等非向量文本字段变化，也会导致重新 embedding。

本文档给出从设计层面修复该问题的方案，不以短期补丁为目标，而是为后续产品化上线建立稳定、可审计、可恢复、可扩展的向量化架构。

---

## 核心设计目标

### 1. 向量化只由“可检索文本变化”驱动

Embedding 的输入本质上是：

```text
embedding_model + normalized_representation_text + embedding_config
```

只有这些输入变化时，才需要重新计算 embedding。

以下变化原则上不应触发 re-embedding：

- `EvidenceUnit.section`
- `EvidenceUnit.bbox`
- `EvidenceUnit.block_order`
- `EvidenceUnit.evidence_metadata`
- `retrieval_policy`
- `render_policy`
- citation context 更新
- GROBID 对齐字段更新
- asset path 修正

除非这些字段被明确纳入 representation text 的生成逻辑。

### 2. Evidence 构建和 Embedding 构建解耦

`evidence/build` 的职责应该是同步论文结构证据，不应该直接让所有 embedding 失效。

理想关系：

```text
MinerU / GROBID / Fusion
        |
        v
Evidence Sync
        |
        v
Representation Sync
        |
        v
Embedding Reconciliation
```

其中：

- Evidence Sync 负责 block 身份、内容、结构字段的增量同步。
- Representation Sync 负责生成或更新可检索文本表达。
- Embedding Reconciliation 负责比较 hash，只对缺失或失效的 representation 建向量。

### 3. 向量结果应成为可复用缓存，而不是临时产物

`EvidenceEmbedding` 不应被视为每次 pipeline 的一次性输出，而应被视为：

```text
某段 normalized text 在某个 embedding model/config 下的稳定缓存
```

只要文本和模型配置没变，就应该复用。

### 4. 产品化要求可恢复、可审计、可重放

上线后 embedding 会消耗真实 API 成本和时间，因此必须具备：

- 可知道哪些 block 需要 re-embed。
- 可知道为什么某个 block 被 re-embed。
- 可从失败点继续。
- 可批量限速。
- 可后台异步执行。
- 可在模型升级时有计划地重建。

---

## 当前问题归因

### 问题一：`evidence/build` 使用删除重建模型

当前逻辑是：

```text
delete old embeddings
delete old representations
delete old evidence units
insert new evidence units
insert new weak representations
```

这使得系统无法区分：

- block 消失了
- block 文本变了
- block metadata 变了
- block 只是重新同步了一遍

从产品化角度看，这是最大的问题。

### 问题二：paper 级 embedding build 不做 hash reconciliation

当前 `build_for_paper` 的语义更接近：

```text
rebuild all embeddings for this paper
```

而产品化后更合理的默认语义应该是：

```text
ensure embeddings are up to date for this paper
```

也就是：

- 已存在且 hash 匹配：跳过
- 不存在：新增
- hash 不匹配：更新
- representation 不再 active/indexable：从检索索引中移除或标记 inactive

### 问题三：`text_hash` 是字段，但还不是缓存键

目前 `EvidenceRepresentation.text_hash` 和 `EvidenceEmbedding.text_hash` 都存在，但没有形成完整约束：

```text
representation_id + embedding_model + embedding_config_hash + text_hash
```

也没有形成 upsert / skip / stale 标记机制。

### 问题四：没有稳定的 block identity 设计

当前 evidence id 主要来自：

```text
{paper_id}_p{page}_b{index}
```

这个 id 在 MinerU block 顺序稳定时够用，但产品化后仍然偏脆弱：

- block 插入会影响后续 index。
- 解析器版本变化可能导致 block order 变化。
- GROBID fusion 可能改变结构归属。

如果 identity 不稳定，就很难判断“这是同一个 block 的字段变化”还是“一个新 block”。

### 问题五：enrichment 的增量能力没有上升为统一机制

当前 multimodal enrichment 中已经有局部能力：

```text
build_for_representation_ids([representation_id])
```

但它只服务于 enriched candidate 激活流程，没有成为所有向量化的统一调度层。

---

## 推荐的目标架构

## 1. 引入四层状态模型

建议把系统内部状态明确拆成四层：

```text
Raw Parse Artifact
    原始 MinerU / GROBID / PDF 解析产物

Evidence Unit
    稳定证据块，描述论文结构和原始内容

Representation
    面向检索的文本表达

Embedding Index
    面向向量检索的模型结果
```

每一层都有自己的 identity、hash 和生命周期。

---

## 2. Evidence Sync：从“删除重建”改为“增量同步”

### 设计原则

`evidence/build` 不应默认删除整篇论文的 evidence。

它应该执行 reconciliation：

```text
new_blocks = parse current artifact
old_units = load existing evidence units

for each new block:
    compute block_identity
    compute content_hash
    if not exists:
        insert evidence unit
    elif content_hash changed:
        update content and mark downstream representations stale
    else:
        update non-text metadata only

for each old unit not in new blocks:
    mark deleted / inactive
    mark downstream representations inactive
```

### 建议字段

在 `EvidenceUnit` 层增加或明确以下概念：

| 字段 | 含义 |
|---|---|
| `source_block_id` | 来自 MinerU / fusion 的稳定 block id，如果没有则由规则生成 |
| `block_fingerprint` | 用 page、bbox、type、normalized text 等生成的弱稳定身份 |
| `content_hash` | 原始内容 hash |
| `structure_hash` | section、bbox、metadata 等结构字段 hash |
| `sync_status` | active / deleted / stale |
| `parser_version` | MinerU / fusion 版本 |

如果短期不想改太多表结构，也至少需要在 metadata 中保留这些值。

### block identity 生成建议

优先级：

1. MinerU / fusion 原生 block id
2. `paper_id + parser + page + normalized_bbox + block_type + text_hash_prefix`
3. `paper_id + page + block_order + text_hash_prefix`

不要只依赖 `page + block_order`。

---

## 3. Representation Sync：把 representation 当成稳定对象

### 设计原则

Representation 是 embedding 的直接输入，应该围绕文本 hash 管理。

对于 weak representation：

```text
representation_key = evidence_id + repr_type + representation_version
text_hash = sha256(normalized_text)
```

对于 enriched representation：

```text
representation_key = evidence_id + repr_type + model_name + prompt_version + text_hash
```

### 同步逻辑

```text
for each active evidence unit:
    desired_text = representation_builder(evidence)
    desired_hash = hash(desired_text)

    existing = find representation by stable key

    if not exists:
        insert representation(status=success, embedding_state=missing)
    elif existing.text_hash != desired_hash:
        update representation text/hash
        mark embedding_state=stale
    else:
        update metadata if needed
        keep embedding_state unchanged
```

### active 切换原则

同一个 evidence 可以有多个 representation：

- weak
- table_enriched
- formula_enriched
- figure_caption
- figure_vision

但检索时应该只选择 active/indexable 的 representation。

激活新 representation 时，应遵循：

```text
new representation embedding success
    -> activate new representation
    -> deactivate old representation
```

不要先 deactivate 再 embed，否则失败时会导致检索断档。

当前 enrichment 里这点已经做得比较接近，应该抽象成统一机制。

---

## 4. Embedding Reconciliation：从 build 改为 ensure

### 推荐语义

把 paper 级接口从“重建”语义改成“确保最新”语义：

```text
ensure_embeddings(paper_id)
```

它做的是 reconciliation，而不是 rebuild。

### 核心判断

对每个 active/indexable representation：

```text
expected_key = (
    representation_id,
    embedding_model,
    embedding_dimension,
    embedding_config_hash,
    representation.text_hash
)

if success embedding exists with same expected_key:
    skip
else:
    embed
```

### 状态分类

每个 representation 的 embedding 状态可以分成：

| 状态 | 含义 |
|---|---|
| `missing` | 没有 embedding |
| `fresh` | embedding 存在且 text_hash/model/config 匹配 |
| `stale_text` | text_hash 不一致 |
| `stale_model` | embedding model 或 dimension 不一致 |
| `stale_config` | embedding 配置变化 |
| `inactive` | representation 不再参与检索 |
| `failed` | 最近一次 embedding 失败 |

### 默认行为

默认只处理：

- missing
- stale_text
- stale_model
- stale_config
- retryable failed

默认跳过：

- fresh
- inactive
- non-indexable

---

## 5. Embedding 表的产品化约束

### 推荐唯一键

当前有 `representation_id + embedding_model` 的唯一约束倾向，但产品化后建议升级为：

```text
representation_id
embedding_model
embedding_dim
embedding_config_hash
```

并存储：

```text
text_hash
status
error_message
created_at
updated_at
last_checked_at
```

如果允许保留历史 embedding，则可以使用：

```text
representation_id
embedding_model
embedding_dim
embedding_config_hash
text_hash
```

作为唯一键，并用 `is_current` 标记当前版本。

### 是否保留历史 embedding

产品化建议分两阶段：

#### 阶段一：只保留当前 embedding

优点：

- 简单
- 查询快
- 存储省

适合当前项目阶段。

#### 阶段二：保留 embedding 历史

优点：

- 可审计
- 可回滚
- 支持 A/B 模型切换
- 支持离线评测

适合上线后做模型升级、检索质量评估时引入。

---

## 6. API 语义调整

### 当前接口

```text
POST /papers/{paper_id}/embeddings/build
```

当前含义实际是：

```text
rebuild all embeddings
```

### 推荐接口语义

保留原接口兼容，但内部语义调整为：

```text
ensure embeddings for this paper
```

返回时明确区分：

```json
{
  "paper_id": "xxx",
  "embedding_model": "text-embedding-v4",
  "embedding_dimension": 1024,
  "embedded_count": 12,
  "skipped_count": 230,
  "skipped_unchanged_count": 228,
  "skipped_not_indexable_count": 2,
  "deleted_stale_count": 3
}
```

### 推荐新增参数

```text
mode=ensure | rebuild | dry_run
scope=active | all | representation_ids
force=false
batch_size=...
```

含义：

- `ensure`：默认，只补缺失和过期。
- `rebuild`：强制重建当前 scope。
- `dry_run`：只返回需要处理哪些 representation，不调用模型。
- `force=true`：忽略 fresh 状态，全部重算。

### 推荐新增诊断接口

```text
GET /papers/{paper_id}/embeddings/status
```

返回：

- 当前 fresh 数量
- missing 数量
- stale 数量
- failed 数量
- 按 modality / repr_type 聚合统计
- 最近一次 embedding job 状态

这对产品化非常重要，因为上线后用户需要知道“为什么检索不到”。

---

## 7. Job 化与异步化

当前 embedding build 是同步 API 调用，产品化后建议 job 化。

### 推荐流程

```text
POST /papers/{paper_id}/embeddings/ensure
    -> create EmbeddingJob
    -> enqueue tasks
    -> return job_id

GET /embedding_jobs/{job_id}
    -> progress / counts / errors
```

### Job 表建议

`embedding_jobs`：

| 字段 | 含义 |
|---|---|
| `job_id` | job id |
| `paper_id` | paper id |
| `mode` | ensure / rebuild / dry_run |
| `embedding_model` | 模型 |
| `embedding_config_hash` | 配置 hash |
| `status` | queued / running / completed / failed / canceled |
| `total_count` | 待检查数量 |
| `embedded_count` | 实际重算数量 |
| `skipped_count` | 跳过数量 |
| `failed_count` | 失败数量 |
| `created_at` | 创建时间 |
| `started_at` | 开始时间 |
| `finished_at` | 结束时间 |

`embedding_job_items`：

| 字段 | 含义 |
|---|---|
| `job_item_id` | item id |
| `job_id` | job id |
| `representation_id` | representation id |
| `reason` | missing / stale_text / stale_model / forced |
| `status` | pending / running / success / failed / skipped |
| `error_message` | 错误 |

这样可以支持：

- 断点续跑
- 失败重试
- 批量限速
- 后台执行
- 前端进度显示

---

## 8. 检索层只读 fresh active embedding

Retrieval query 应该只检索：

```text
representation.is_active = true
representation.indexable = true
representation.status = success
embedding.status = success
embedding text_hash == representation.text_hash
embedding_model == current model
embedding_config_hash == current config
```

这样可以避免旧向量误召回。

如果为了兼容历史数据，短期可以不强制全部条件，但产品化前应该收敛到这个规则。

---

## 9. 模型升级设计

Embedding 模型升级是产品化必遇到的问题。

例如：

```text
text-embedding-3-small -> text-embedding-v4
1024 dim -> 1536 dim
```

模型升级不应该覆盖旧 embedding，而应该支持并行存在。

推荐策略：

1. 新模型产生新的 `embedding_model + embedding_dim + embedding_config_hash`。
2. `ensure_embeddings` 自动判断旧模型 embedding 不满足当前模型，标记为 `stale_model`。
3. 后台逐步补齐新模型 embedding。
4. 检索层通过配置选择当前 active embedding profile。
5. 旧模型 embedding 可在稳定后清理。

建议引入概念：

```text
EmbeddingProfile
```

字段：

| 字段 | 含义 |
|---|---|
| `profile_name` | default / experiment_x |
| `embedding_model` | 模型名 |
| `embedding_dim` | 维度 |
| `embedding_config_hash` | 配置 hash |
| `is_active` | 是否检索默认使用 |

---

## 10. 推荐迁移路线

### P0：明确语义，不改大结构

目标：先让系统停止无意义全量 embedding。

当前实现状态：已完成。

已落地动作：

1. `build_for_paper` 内部改为 ensure 语义。
2. 对每个 representation 查询已有 embedding。
3. 如果 `embedding_model`、`embedding_dim`、`status=success` 和 `text_hash` 一致，则跳过。
4. 返回 `embedded_count`、`skipped_count`、`skipped_unchanged_count`、`skipped_not_indexable_count`、`deleted_stale_count`。
5. 保留 `force_rebuild` 入口用于手动全量重建。
6. `build_for_representation_ids` 使用同一 ensure 逻辑，支持 enrichment 后只处理变化项。
7. RetrievalService 只读取 fresh active/indexable embedding。

这一步不要求重做 evidence sync，但可以立刻降低 API 成本。

### P1：Representation 级别增量同步

目标：让 representation 成为稳定对象。

设计动作：

1. evidence build 不再无条件删除 representations。
2. 根据 `representation_id/repr_type/text_hash` 更新 representation。
3. text 未变化时只更新 metadata，不动 embedding。
4. text 变化时标记 embedding stale。

### P2：Evidence 级别增量同步

目标：让 MinerU block 的非文本字段变化不影响向量。

设计动作：

1. 引入 block identity / content_hash / structure_hash。
2. evidence build 从 delete-insert 改为 upsert。
3. block 删除时 soft delete，而不是立即硬删。
4. downstream representation 根据 content_hash 判断是否需要更新。

### P3：Job 化和可观测性

目标：满足真实上线。

设计动作：

1. 引入 embedding_jobs。
2. 支持后台队列。
3. 支持 dry_run。
4. 支持失败重试。
5. 支持前端展示 embedding 状态。

### P4：EmbeddingProfile 和模型升级

目标：支持多模型、多版本、A/B 测试。

设计动作：

1. 引入 embedding profile。
2. 检索层按 profile 选择向量。
3. 允许同一 representation 存多套 embedding。
4. 支持旧 profile 下线清理。

---

## 推荐的最终工作流

### 初次入库

```text
upload PDF
    -> MinerU parse
    -> evidence sync
    -> representation sync
    -> embedding ensure
    -> searchable
```

### 重新解析或结构增强后

```text
MinerU / GROBID / fusion updated
    -> evidence sync
        - text unchanged: update metadata only
        - text changed: mark representation stale
        - block added: create representation missing
        - block removed: deactivate representation
    -> embedding ensure
        - fresh: skip
        - missing/stale: embed
```

### multimodal enrichment 后

```text
create enriched candidate representation
    -> embed candidate
    -> if success:
           activate candidate
           deactivate old active representation
       else:
           keep old active representation
```

这条路径当前已经有雏形，应抽象为通用 active representation promotion 机制。

---

## 关键原则总结

1. **不要用删除重建表达同步。**
2. **不要让非文本字段变化触发 embedding。**
3. **Embedding 的缓存键必须包含 text_hash、model 和 config。**
4. **paper 级 embedding build 默认应是 ensure，不是 rebuild。**
5. **新 representation 先 embed 成功，再激活。**
6. **检索只使用 fresh active embedding。**
7. **所有重算都要有 reason。**
8. **产品化必须 job 化、可观测、可重试。**

---

## 判断标准

完成设计改造后，应满足以下验收条件：

1. 对同一篇论文连续调用两次 embedding ensure，第二次 `embedded_count = 0`，大部分进入 `skipped_unchanged_count`。
2. 修改 evidence 的 metadata / bbox / section 后，不触发 re-embedding。
3. 修改 representation text 后，只重算对应 representation。
4. 新增一个 block 后，只为新增 block 生成 embedding。
5. 删除一个 block 后，不影响其他 block 的 embedding。
6. multimodal enriched representation embedding 失败时，旧 active representation 仍可检索。
7. 切换 embedding model 后，可以逐步补新模型 embedding，而不是破坏旧索引。
8. 每次 embedding job 都能解释每个 representation 的处理原因。

P0 已验证：

- 连续 ensure 的第二次 `embedded_count = 0` 且进入 `skipped_unchanged_count`。
- 修改 representation `text_hash` 后只重建对应 embedding。
- inactive / non-indexable / failed / empty text representation 会清理当前模型旧 embedding。
- multimodal enrichment 可复用已有 fresh candidate，并保持失败时旧 active representation 可用。
- 本地验证：`ruff check .` 通过，`pytest` 为 `144 passed, 1 skipped`。真实 PostgreSQL/pgvector 集成测试依赖 `TEST_DATABASE_URL`。
