# 论文批量导入流水线重构计划

状态：已确认，作为实现基线  
日期：2026-07-18  
目标版本：Pipeline V2

## 1. 背景与结论

当前系统已经将远程论文下载放入独立的 `literature-remote-import` 队列，并在生产环境配置了两个 remote worker，但下载后的处理仍由单个长时间运行的 `process` 任务完成：

```text
MinerU 解析
→ 元数据补充
→ Evidence 构建
→ Resource Context 构建
→ Embedding
→ 搜索索引
```

生产环境目前只有一个 ingest worker。任意论文在 MinerU、Embedding 或本地处理阶段耗时较长时，后续论文都会等待。特别是 MinerU 当前在 worker 内循环轮询，最长可占用 worker 20 分钟。

本次重构采用以下总体决策：

1. 保持搜索、多来源聚合、许可证、论文数据和现有导入接口的主要行为不变。
2. 将单个巨型 `process` 拆成严格有序的阶段任务。
3. 同一篇论文严格按依赖顺序处理，不允许乱序。
4. 不同论文可以位于不同阶段，形成有界流水线并行。
5. PostgreSQL 是任务事实来源，Redis/RQ 只负责有限投递。
6. 接受 at-least-once 投递，通过原子 claim、run token 和阶段幂等保证正确性。
7. 外部 API 等待期间不占用 worker，也不持有数据库事务或行锁。
8. 大型批次通过后台分块展开，不在 HTTP 请求内创建全部项目和任务。
9. 复用现有 PostgreSQL、Redis/RQ、`PaperTask`、`ExecutionAttempt`、Provider 审计和管理员后台，不引入 Kafka、Temporal、Airflow 或 Celery。

## 2. 范围

### 2.1 保持不变

- OpenAlex、CORE、arXiv 搜索与聚合行为。
- 同一论文的多来源合并和来源级故障隔离。
- 用户手选来源与自动来源回退规则。
- 许可证确认和 blocked 来源规则。
- 原 PDF 存储和 PDF SHA-256 去重规则。
- DOI、arXiv、CORE、OpenAlex、PMID、PMCID 等强标识符。
- 第一版只保存一个 `original` PDF。
- 现有普通导入请求继续兼容。
- 对外仍返回一个可轮询的 root `task_id`。

### 2.2 本次重构

- `PaperTask` 内部任务模型和状态字段。
- `process` 的执行方式。
- MinerU 提交、轮询和结果处理方式。
- Remote、Parse、Evidence、Resource Context、Vectorize、Index 阶段拆分。
- 队列和 worker 角色。
- 批次入口、分块展开、背压和公平调度。
- Watchdog、租约、重试和失联恢复。
- 管理员后台的流水线、队列、批次和故障视图。

### 2.3 暂不实施

- 通用可配置 DAG 引擎。
- 全部业务产物的双版本保存和原子切换。
- 跨论文 Embedding micro-batch。
- CORE Dataset/FastSync 自动同步。
- 多版本 PDF 资源表。
- 新消息系统或新对象存储依赖。

## 3. 当前问题

### 3.1 巨型 `process` 造成论文间阻塞

当前 `execute_task()` 在同一个 RQ job 内顺序调用 MinerU、Evidence、Resource Context、Embedding 和 Index。一个 ingest worker 同时只能处理一篇论文，导致论文之间串行。

### 3.2 MinerU 轮询占用 worker

MinerU 提交后，worker 每 5 秒查询一次状态，最长等待 20 分钟。等待外部系统期间，worker 无法执行其他论文。

### 3.3 Embedding 和 Index 边界不清

Evidence 向量化会调用 Embedding API；`PaperSearchIndexService.build_for_paper(include_embedding=True)` 又会为论文级搜索文档额外调用一次 Embedding API。Index 阶段因此不是纯本地任务。

### 3.4 批次窗口不是阶段并发

`BATCH_ACTIVE_WINDOW` 按整个 `ImportBatchItem` 生命周期统计 active 状态。论文进入 Parse、Evidence 或 Embedding 后仍占用窗口，不能形成阶段流水线；多个批次又各自拥有独立窗口，无法提供全局背压。

### 3.5 任务业务状态和投递状态混合

当前队列投递状态主要保存在 `details["queue"]` 中，业务状态、重试状态、RQ job ID 和投递状态相互耦合，不利于数据库查询、约束和可靠恢复。

### 3.6 重复投递缺少严格执行所有权

现有代码使用 RQ job ID 和数据库行锁做部分保护，但缺少显式 run token 和运行租约。重复 job、watchdog 恢复或旧 worker 晚到时，仍需要更强的原子 claim 和结果提交校验。

### 3.7 大批量入口尚未建立

现有普通导入接口最多接收 50 项，批次响应会加载全部 item。直接提高上限会造成大请求、长事务、WAL 和索引压力，不能作为万级批量导入方案。

### 3.8 自动 Embedding 修复和批次状态可能分叉

Embedding repair 成功后，原 process task 可以记录 recovered，但对应 batch item 不一定重新完成。新流水线必须统一通过 root/stage 聚合更新批次状态。

## 4. 严格阶段顺序

Pipeline V2 第一版固定为：

```text
remote_import
→ parse
→ evidence
→ resource_context
→ vectorize
→ index
→ ready
```

依赖定义：

```python
PIPELINE_V2_DEPENDENCIES = {
    "remote_import": set(),
    "parse": {"remote_import"},
    "evidence": {"parse"},
    "resource_context": {"evidence"},
    "vectorize": {"evidence", "resource_context"},
    "index": {"vectorize"},
}
```

阶段含义：

| 阶段 | 类型 | 前置条件 | 主要产物 |
| --- | --- | --- | --- |
| `remote_import` | 外部网络 | 无 | `Paper`、PDF、来源标识符 |
| `parse` | MinerU API | PDF 已注册 | `PaperContent`、`content_map`、解析资源 |
| `evidence` | 本地 CPU/DB | Parse 成功 | `EvidenceUnit`、基础 `EvidenceRepresentation` |
| `resource_context` | 本地 CPU/DB | Evidence 成功 | 图表、公式、表格上下文 Representation |
| `vectorize` | Embedding API | Evidence 和 Resource Context 成功 | Evidence 向量、论文级向量 |
| `index` | 本地 PostgreSQL | Vectorize 成功 | `tsvector`、搜索文档、标识符索引 |

当前 `resource_context` 会读取 Evidence 阶段创建的 `EvidenceUnit`，因此第一版不并行 Evidence 和 Resource Context。

本地 PDF 上传不需要 Remote Import，但仍创建或记录该阶段为 `skipped`，再进入 Parse。

如果远程导入命中一个已经完全 ready 的本地论文，后续阶段全部标记为 `skipped`，batch item 以 duplicate-success 完成并返回已有 `paper_id`。

如果命中的本地论文只完成了部分阶段，则根据输入指纹从第一个不完整或已失效阶段继续。

## 5. 系统不变量

实现和测试必须强制以下约束：

1. 后继阶段只有在所有前置阶段成功或合法 skipped 后才能创建。
2. Worker 执行前必须再次校验依赖、pipeline version 和执行所有权。
3. 同一 root pipeline、同一 pipeline version、同一 operation 只能存在一个阶段任务。
4. 阶段重试复用同一个 `PaperTask`，每次执行写入新的 `ExecutionAttempt`。
5. 上游重跑必须使所有下游任务 `superseded`，并使下游状态失效。
6. 旧 pipeline generation 或旧 run token 不能提交当前结果。
7. Redis/RQ 丢失不能丢失数据库中的业务任务。
8. 重复投递只允许一个 worker 原子 claim 成功。
9. 任何外部 HTTP、上传、下载和模型调用期间不得持有数据库事务或行锁。
10. Redis 水位只能限制投递，不得阻止符合依赖的下一业务任务写入 PostgreSQL。
11. Batch item 只有在 Index 成功后才算成功；duplicate-ready 视为成功。
12. 单篇论文失败只能阻断该论文，不能阻断其他论文或整个批次。
13. Index 阶段不得调用 Embedding API。
14. API key、签名下载 URL 和敏感 header 不得写入任务详情、日志或管理员响应。

## 6. 任务层次

### 6.1 Root task

对外保留一个 root task：

```text
operation = pipeline
pipeline_version = 2
status = running
stage = vectorize
progress = 0.78
```

现有任务查询和前端轮询继续使用 root `task_id`。

### 6.2 Stage task

内部 child tasks 通过 `root_task_id` 关联：

```text
root pipeline
├── remote_import
├── parse
├── evidence
├── resource_context
├── vectorize
└── index
```

符合依赖的直接后继任务必须在当前阶段完成事务中创建，设置为数据库 pending；Redis 水位不足时只延迟投递。

### 6.3 Root 状态聚合

Root 状态不由各分支手工维护，统一由 `PipelineService.reconcile_root()` 计算：

```text
必要阶段存在 failed       → failed
存在有效 run token        → running
存在 retry_wait           → retrying
当前阶段 waiting_external → waiting_external
所有必要阶段 succeeded    → succeeded
取消流程完成              → cancelled
```

Root progress 使用固定权重：

| 阶段 | 权重 |
| --- | ---: |
| Remote Import | 15% |
| Parse | 35% |
| Evidence | 15% |
| Resource Context | 10% |
| Vectorize | 20% |
| Index | 5% |

Skipped 阶段视为已完成其权重。

## 7. 正交状态模型

### 7.1 业务状态 `status`

继续使用 `PaperTask.status` 表示阶段业务生命周期：

```text
pending
running
waiting_external
retry_wait
succeeded
failed
cancelled
superseded
skipped
```

### 7.2 投递状态 `delivery_status`

新增独立字段：

```text
idle
pending
dispatching
enqueued
```

含义：

- `idle`：当前没有需要投递的动作，通常为正在执行、终态或等待外部状态尚未安排。
- `pending`：数据库中存在到期后需要投递的动作。
- `dispatching`：dispatcher 已领取，正在向 Redis 投递。
- `enqueued`：对应 generation 已进入 RQ。

### 7.3 `next_action`

阶段内动作使用显式字段：

```text
execute
submit
poll
finalize
```

MinerU 等待示例：

```text
status = waiting_external
delivery_status = pending
next_action = poll
available_at = 2026-07-18T12:00:15Z
```

## 8. 数据库迁移

新增迁移：`0012_pipeline_v2.py`。

### 8.1 `paper_tasks`

新增：

```text
batch_id                 nullable FK
batch_item_id            nullable FK
queue_name               nullable string
delivery_status          nullable string
delivery_generation      integer default 0
delivery_lease_until     nullable timestamptz
available_at             nullable timestamptz
next_action              nullable string
run_token                nullable string
run_lease_until          nullable timestamptz
worker_id                nullable string
heartbeat_at             nullable timestamptz
pipeline_version         integer default 1
pipeline_generation      integer default 1
idempotency_key          nullable string
priority                 integer default 50
input_fingerprint        nullable string
output_fingerprint       nullable string
```

不删除现有 `stage`、`last_completed_stage`、`root_task_id`、`attempt_count`、`next_retry_at` 和 `details`，以兼容历史任务。

索引和约束：

```sql
CREATE UNIQUE INDEX uq_pipeline_stage_per_root
ON paper_tasks (root_task_id, pipeline_version, operation)
WHERE root_task_id IS NOT NULL
  AND operation IN (
    'remote_import',
    'parse',
    'evidence',
    'resource_context',
    'vectorize',
    'index'
  );
```

```sql
CREATE UNIQUE INDEX uq_paper_tasks_idempotency
ON paper_tasks (idempotency_key)
WHERE idempotency_key IS NOT NULL;
```

```sql
CREATE INDEX ix_paper_tasks_dispatch
ON paper_tasks (
    queue_name,
    available_at,
    priority DESC,
    created_at
)
WHERE delivery_status = 'pending';
```

其他索引：

```text
(batch_id, status)
(batch_item_id, operation)
(root_task_id, pipeline_generation)
(paper_id, operation, status)
(status, run_lease_until)
```

### 8.2 `import_batches`

新增：

```text
priority                 integer default 50
intake_closed            boolean default false
manifest_storage_key     nullable text
expansion_cursor         nullable text
expanded_items           integer default 0
expansion_status         nullable string
expansion_error          nullable text
```

批次状态：

```text
draft
expanding
running
paused
cancelling
completed
completed_with_errors
cancelled
failed
```

### 8.3 `import_batch_items`

新增：

```text
pipeline_task_id         nullable string
current_stage            nullable string
pipeline_version         integer default 1
finished_at              nullable timestamptz
duplicate_of_paper_id    nullable string
idempotency_key          nullable string
```

保留现有：

```text
UNIQUE(batch_id, source_key)
```

再增加：

```text
UNIQUE(batch_id, idempotency_key) WHERE idempotency_key IS NOT NULL
```

### 8.4 `execution_attempts`

复用现有表，不新增重复的 task attempt 表。新增：

```text
run_token                nullable string
worker_id                nullable string
input_fingerprint        nullable string
output_fingerprint       nullable string
details                  nullable JSONB
```

Provider 请求级审计继续写入现有 `provider_call_events`。

### 8.5 `evidence_embeddings`

当前已经保存：

- `representation_id`
- `embedding_model`
- `text_hash`
- `embedding_dim`
- `status`

迁移前清理同一 Representation 和模型的重复记录，然后增加：

```text
UNIQUE(representation_id, embedding_model)
```

写入使用 PostgreSQL upsert，避免并发重复向量。

### 8.6 `papers`

新增：

```text
index_status
```

取值：

```text
not_started
building
ready
failed
stale
```

## 9. 可靠 Dispatcher

### 9.1 数据库领取

Dispatcher 按队列和水位查询 due tasks：

```sql
SELECT task_id
FROM paper_tasks
WHERE queue_name = :queue_name
  AND delivery_status = 'pending'
  AND available_at <= now()
ORDER BY effective_priority DESC, created_at
FOR UPDATE SKIP LOCKED
LIMIT :capacity;
```

在短事务中：

```text
delivery_status = dispatching
delivery_generation += 1
delivery_lease_until = now + delivery_lease
```

提交后再调用 Redis/RQ。

### 9.2 RQ job ID

```text
{task_id}:{delivery_generation}
```

### 9.3 投递成功

使用条件更新：

```text
WHERE task_id = ...
  AND delivery_generation = ...
  AND delivery_status = dispatching
```

更新为：

```text
delivery_status = enqueued
delivery_lease_until = null
```

### 9.4 崩溃窗口

如果 dispatcher 在 enqueue 前崩溃：

```text
dispatching lease 到期
→ watchdog 恢复为 pending
```

如果 enqueue 成功但数据库更新前崩溃：

- watchdog 可能创建新 generation 并再次投递。
- 旧 job 的 generation 已过期，worker 原子 claim 失败。
- 即使重复到达，也只有一个 generation/run token 能执行。

## 10. Worker 原子 Claim

Worker 不使用“先普通查询、再判断”的方式获得执行权。

领取必须是单条条件更新：

```sql
UPDATE paper_tasks
SET
    run_token = :run_token,
    run_lease_until = :run_lease_until,
    worker_id = :worker_id,
    heartbeat_at = now(),
    delivery_status = 'idle',
    started_at = COALESCE(started_at, now())
WHERE task_id = :task_id
  AND delivery_generation = :delivery_generation
  AND delivery_status = 'enqueued'
  AND run_token IS NULL
  AND status IN ('pending', 'waiting_external', 'retry_wait')
RETURNING *;
```

只有得到返回值的 worker 可以执行。

对于初次执行：

```text
status: pending → running
```

对于 MinerU poll：

- 业务状态可以保持 `waiting_external`。
- `run_token` 表示当前正在执行一次短 poll。
- `next_action` 表示本次动作。

### 10.1 Run lease

- 每个 stage 根据最大单次 I/O timeout 设置 run lease。
- 每次外部调用前刷新租约。
- 长本地循环和 Embedding batch 在检查点刷新 heartbeat。
- 第一版不增加独立 heartbeat 线程。
- 所有外部调用必须具有有限 timeout，run lease 必须大于该 timeout 和结果提交余量。

### 10.2 结果提交

每次结果写入和任务状态更新必须在同一事务中校验：

```text
task_id
run_token
pipeline_generation
```

校验失败则回滚，旧 worker 不得覆盖新结果。

## 11. Pipeline Orchestrator

唯一允许推进流水线的入口：

```python
PipelineService.complete_stage_and_schedule_successors(task_id, run_token, result)
```

同一事务内执行：

1. 锁定 stage task 和 root task。
2. 校验 run token、pipeline version 和 generation。
3. 校验阶段输出和 output fingerprint。
4. 将当前阶段标记 `succeeded`。
5. 清除 run token 和 run lease。
6. 查询固定依赖定义。
7. 检查后继阶段的所有依赖是否 succeeded/skipped。
8. 创建符合条件的直接后继任务，`delivery_status=pending`。
9. 更新 Paper 阶段状态。
10. 聚合 root task 和 batch item 状态。
11. 提交事务。

Redis 水位不足不能阻止第 8 步，只影响后续 Dispatcher 投递。

失败、取消、supersede 和 retry 也必须通过 `PipelineService`，禁止不同 stage handler 自行维护 root 和 batch 计数。

## 12. 异步批次入口与 Batch Expander

### 12.1 普通导入

现有最多 50 项的普通导入接口继续兼容：

- 批量写入 `ImportBatchItem`，不逐条 commit。
- 创建 root/首阶段任务后立即返回 `202`。
- 保持现有响应字段。

### 12.2 大型批次

新增：

```http
POST /api/v1/import-batches
POST /api/v1/import-batches/{batch_id}/items
POST /api/v1/import-batches/{batch_id}/finalize
GET  /api/v1/import-batches/{batch_id}
GET  /api/v1/import-batches/{batch_id}/items?cursor=...
```

支持：

- JSON item 分块追加。
- CSV/JSONL 清单上传。
- 每个 item 的 `idempotency_key`。
- Finalize 前继续追加。
- Batch summary 和 item cursor 分页。

### 12.3 Batch Expander

大型清单上传到现有 storage staging，API 只创建 `ImportBatch` 和 manifest 引用，然后返回 `202`。

后台 Expander：

1. 流式读取 CSV/JSONL。
2. 校验和规范化 item。
3. 每 500 条执行一次批量 `INSERT ... ON CONFLICT DO NOTHING`。
4. 每个分块独立事务。
5. 为新 item 创建 root 和初始 stage task。
6. 保存 expansion cursor 和 expanded count。
7. 崩溃后从 cursor 继续。

第一版不使用 PostgreSQL `COPY`，因为 item 包含 JSON、冲突处理和幂等逻辑。只有批量插入性能实测不足时再评估。

## 13. Stage 实现

### 13.1 Remote Import

队列：`literature-remote-import`

职责：

- 按来源分组和排序 options。
- 手选来源时不跨来源。
- 自动来源失败时按既定顺序回退。
- 同一来源遍历所有合规候选。
- 流式下载、SSRF、MIME、PDF 文件头、大小和完整性校验。
- DOI/arXiv/CORE/OpenAlex 等强标识符去重。
- PDF SHA-256 最终去重。
- 注册 Paper 和 original PDF。
- 记录 `source_attempts` 和 `selected_source`。

不执行：

- MinerU。
- Evidence。
- Embedding。
- Index。

### 13.2 Parse

队列：`literature-parse`

将 `MinerUService.run_task()` 拆为：

```text
submit_parse()
poll_parse_once()
finalize_parse()
```

同一个数据库 stage task 通过 `next_action` 驱动，不为每次 poll 创建新的业务任务。

Submit：

1. 短事务 claim。
2. 提交 MinerU 和上传 PDF，不持有数据库事务。
3. 短事务保存 `provider_job_id`。
4. 设置 `waiting_external`、`next_action=poll`、`available_at`。

Poll：

1. 调用一次状态查询。
2. Pending 时重新设置 `available_at` 并释放 worker。
3. Done 时设置 `next_action=finalize`。
4. Provider failed 时按错误类型重试或失败。

Finalize：

1. 下载解析 ZIP。
2. 验证和 staging。
3. 构建 `PaperContent` 和 `content_map`。
4. 原子发布解析产物。
5. 完成 Parse stage。

提交幂等：

- 使用稳定 `provider_submission_key = sha256(paper_id + pdf_sha256 + parser_version)`。
- 当前 payload 已有稳定 `data_id=paper_id`，但不能假设供应商承诺幂等。
- 如果 MinerU 支持 client idempotency key，则传递稳定键。
- 请求结果未知时记录 `SUBMISSION_UNKNOWN`。
- 如果供应商无法按稳定键查询，允许远端产生重复任务，但本地只接受当前 run token 对应结果。

### 13.3 Evidence

队列：`literature-content`

执行：

```text
MetadataEnrichmentService.enrich()
EvidenceBuilderService.build_for_paper()
```

必须保证：

- `PaperContent` 存在。
- `content_map` 版本合法。
- 输入 fingerprint 包含 PDF/Content SHA、content map SHA 和 builder version。
- Evidence 写入与 stage ownership 校验在同一事务。

### 13.4 Resource Context

队列：`literature-content`

执行：

```text
EnrichmentService.enrich_paper()
```

当前是确定性本地处理，不调用 LLM 或 Vision API。管理员后台名称使用“Resource Context/资源上下文”，避免误导为模型多模态调用。

Representation 发生变化时，相关 Embedding 必须失效。

### 13.5 Vectorize

队列：`literature-embedding`

集中执行所有 Embedding API：

- Evidence Representation embedding。
- 论文标题、摘要、关键词的论文级 embedding。

要求：

- 按 `embedding_batch_size` 分批。
- 根据 `representation_id + model + text_hash + dimension` 跳过健康向量。
- 每个 API batch 前后检查 run token 和取消状态。
- 每批结果使用 upsert 独立提交。
- 429 按 `Retry-After` 调度。
- Provider 配置错误不得热循环。
- 论文级向量写入搜索文档，但不在本阶段构建全文索引。

第一版不做跨论文 micro-batch。

### 13.6 Index

队列：`literature-index`

纯本地执行：

- PostgreSQL `tsvector`。
- 校验和关联已生成的论文级 pgvector。
- DOI/arXiv 等标识符同步。
- Search tier 和 index version。
- `paper.index_status=ready`。

删除或禁止 `include_embedding=True` 路径。Index 阶段发生任何模型 API 调用都视为测试失败。

## 14. 队列和 Worker

新增：

```text
literature-parse
literature-content
literature-embedding
literature-index
```

保留：

```text
literature-remote-import
literature-interactive
literature-maintenance
literature-ingest     # 仅兼容 Pipeline V1，清理版本删除
```

Worker CLI：

```text
--role interactive
--role remote
--role parse
--role content
--role embedding
--role index
--role maintenance
--role ingest         # V1 兼容期
--role all            # 仅开发
```

初始生产数量：

| Worker | 数量 |
| --- | ---: |
| Interactive | 1 |
| Remote | 2 |
| Parse | 2 |
| Content | 2 |
| Embedding | 2 |
| Index | 1 |
| Maintenance | 1 |
| Ingest V1 | 1，兼容期结束删除 |

增加 worker 不能绕过 CORE、MinerU 或 Embedding Provider 的分布式限流。

## 15. 背压和公平调度

### 15.1 PostgreSQL backlog 与 Redis buffer

所有符合依赖的直接后继任务进入 PostgreSQL。Redis 只保存 worker 数量 2～3 倍的短执行缓冲。

初始水位：

```text
REMOTE Redis buffer    = remote workers × 3
PARSE Redis buffer     = parse workers × 3
CONTENT Redis buffer   = content workers × 3
EMBEDDING Redis buffer = embedding workers × 3
INDEX Redis buffer     = index workers × 3
```

水位统计包括：

- RQ queued。
- RQ started。
- 对应 generation 的 dispatching。

### 15.2 优先级

默认基础优先级：

```text
interactive import = 100
admin retry        = 80
normal batch       = 50
maintenance        = 10
```

### 15.3 防止饥饿

Dispatcher 每轮按任务类别使用加权配额：

```text
interactive : normal batch : maintenance = 5 : 3 : 1
```

如果某类别无任务，剩余额度可被其他类别使用。

增加最大等待兜底：任务等待超过配置阈值后进入 overdue 类别，每轮至少保留一个槽位。避免持续交互流量永久压制普通批次。

### 15.4 跨批次公平

同一优先级类别内：

1. 每个 batch 先选择一个 due task。
2. 再进入下一轮选择。
3. batch 内按 item 创建时间。

单个十万篇批次不能淹没其他普通批次。

## 16. Provider 限流

Redis 中分别维护共享限流和并发租约：

```text
core:search
core:resolve
core:download
arxiv:query
mineru:submit
mineru:poll
mineru:result
embedding:{provider}:{model}
download-host:{hostname}
```

Worker 数表示本地执行能力，不表示可以突破 Provider quota。

CORE key、MinerU token 和模型 key 不写入 Git。已经出现在聊天、日志或截图中的 key 必须轮换。

## 17. 幂等、去重与重新处理

### 17.1 已有约束继续使用

- `paper_identifiers(identifier_type, normalized_value)` 唯一。
- `papers.pdf_sha256` 唯一。
- `import_batch_items(batch_id, source_key)` 唯一。

并发写入使用 upsert/冲突处理，不能只依赖“先查询再插入”。

### 17.2 阶段输入指纹

| 阶段 | 输入 fingerprint |
| --- | --- |
| Remote Import | 来源、external ID、选择模式、候选版本 |
| Parse | PDF SHA、MinerU model/version 和参数 |
| Evidence | Content SHA、content map SHA、builder version |
| Resource Context | Evidence fingerprint、context builder version |
| Vectorize | active Representation hashes、model、dimension |
| Index | metadata/content/vector fingerprints、index version |

指纹与成功产物一致时阶段可以 `skipped`。

### 17.3 上游重跑

重跑规则：

| 重跑阶段 | 失效下游 |
| --- | --- |
| Parse | Evidence、Resource Context、Vectorize、Index |
| Evidence | Resource Context、Vectorize、Index |
| Resource Context | Vectorize、Index |
| Vectorize | Index |
| Index | Index |

新重跑创建新的 `pipeline_generation`。旧 generation 的 stage tasks 标记 `superseded`，旧 worker 的结果提交因 generation/run token 不匹配而回滚。

第一版不为所有 Evidence/Embedding 产物增加独立 generation 列。阶段 service 必须将 ownership 校验和写入放在同一事务中；Embedding 每批写入前重新校验。未来只有在需要“新版本构建失败时继续完整提供旧版本并原子切换”时，再增加全产物双版本。

## 18. 重试与错误分类

错误域：

```text
external
configuration
data
storage
database
internal
cancelled
```

建议策略：

| 阶段 | 策略 |
| --- | --- |
| Remote Import | 429/timeout/5xx 重试；候选 URL 和自动来源回退 |
| Parse Submit | 429/timeout/5xx 指数退避；提交未知单独记录 |
| Parse Poll | Pending 不是失败；按 `available_at` 调度 |
| Parse Result | ZIP 下载错误重试；无效产物按数据错误处理 |
| Evidence | 确定性本地错误最多自动重试 1 次 |
| Resource Context | 确定性本地错误最多自动重试 1 次 |
| Vectorize | 429/timeout/5xx 按 Retry-After；配置错误等待人工 |
| Index | DB deadlock/连接失败短退避；约束错误人工处理 |

重试只能从失败阶段开始。Vectorize 失败不能重新执行 Parse 或 Evidence。

现有独立 Embedding repair 旁路在 V2 中删除，改为重试 Vectorize stage。全库 reembed maintenance 可以继续作为 parent maintenance task，但每篇论文的执行复用 Vectorize handler。

## 19. Watchdog 与 Reconcile

Watchdog 定期处理：

1. `dispatching` 且 delivery lease 已过期。
2. `enqueued` 但 RQ job 不存在。
3. run lease 已过期且 worker/RQ job 不再健康。
4. `waiting_external` 已到期但未处于 pending delivery。
5. root 状态与 stage 聚合不一致。
6. batch item 状态与 root 不一致。
7. batch counters 与 item 聚合不一致。
8. Pipeline 前置阶段成功但符合条件的直接后继任务缺失。
9. V1/V2 任务同时处理同一论文。

Reconcile 必须幂等，并使用 `FOR UPDATE SKIP LOCKED` 分块处理。

## 20. 管理员后台

### 20.1 信息架构

管理员后台从“完整 process 任务”调整为：

```text
Batch
→ Root Pipeline
→ Stage Task
→ Execution Attempt
→ Provider Call Event
```

### 20.2 流水线总览

展示：

- 各阶段 pending/running/waiting/retry/failed。
- 每阶段最近 1h/24h 吞吐。
- P50/P95 阶段耗时。
- 最老等待任务年龄。
- 到期 delivery lease/run lease。
- CORE/MinerU/Embedding Provider 健康。
- PostgreSQL、Redis、存储空间和 worker 心跳。

### 20.3 批次列表

字段：

- 批次 ID、来源、优先级。
- expansion 状态和展开进度。
- 总数、成功、失败、重复、取消。
- 各阶段分布。
- 创建时间、更新时间、预计完成时间。

操作：

- 暂停 dispatch。
- 恢复。
- 平滑取消。
- 调整优先级。
- 重试失败阶段。
- 导出失败项。

### 20.4 批次详情

使用 cursor 分页和筛选：

- stage/status/error code。
- 来源。
- DOI/arXiv/CORE ID。
- duplicate。
- waiting external。
- overdue。

单项时间线展示：

```text
来源尝试
→ PDF 下载
→ MinerU submit/poll/finalize
→ Evidence
→ Resource Context
→ Vectorize batches
→ Index
```

不得展示签名下载 URL、API key 或敏感 header。

### 20.5 队列和 Worker

展示：

- PostgreSQL backlog。
- Redis queued/started/scheduled。
- dispatching/enqueued 数。
- 最老任务。
- Worker 数和 heartbeat。
- Provider 限流占用。

控制分为：

- Pause intake：停止接收新大型批次。
- Pause dispatch：停止某阶段新投递。
- Drain：完成运行任务，不再领取新任务。
- Emergency stop：显式确认后停止和取消。

禁止在一个 HTTP 请求中遍历并搬运数万 Redis jobs。暂停应通过控制标志阻止 Dispatcher 新投递。

### 20.6 Provider

分别展示：

- CORE。
- arXiv。
- OpenAlex。
- MinerU。
- Embedding Provider。

指标：

- configured/unconfigured。
- key suffix。
- 最近成功/失败。
- RPM/TPM 和并发利用率。
- 429、timeout、5xx。
- P95 延迟。
- 熔断和 cooldown。

第一版 CORE key 仍通过部署 secret/environment 注入，后台只读显示配置和健康；需要在线轮换时再复用现有加密 credential 能力。

### 20.7 任务操作

提供：

- 从失败阶段重试。
- 取消 root pipeline。
- Reconcile。
- 重建当前阶段及下游。
- 从 Parse/Evidence/Vectorize 指定阶段重跑。

默认不再提供模糊的“重新处理全文”。越昂贵的操作需要越明确的确认和审计。

### 20.8 前端结构

适度拆分当前 AdminView：

```text
frontend/src/views/admin/
├── AdminView.tsx
├── PipelineOverview.tsx
├── BatchPanel.tsx
├── PipelineDetail.tsx
├── QueuePanel.tsx
├── ProviderPanel.tsx
├── api.ts
└── types.ts
```

第一版继续 5～10 秒轮询，不增加 WebSocket 和图表依赖。

## 21. 公共接口

### 21.1 保持兼容

- 现有搜索接口不变。
- 现有普通远程导入请求不变。
- `source_attempts`、`selected_source` 不变。
- 现有 root task 查询继续返回 `task_id/status/stage/progress`。
- 现有最多 50 项普通导入保留。

### 21.2 新增

```http
GET /api/v1/tasks/{root_task_id}/stages
```

大型批次：

```http
POST /api/v1/import-batches
POST /api/v1/import-batches/{batch_id}/items
POST /api/v1/import-batches/{batch_id}/finalize
GET  /api/v1/import-batches/{batch_id}
GET  /api/v1/import-batches/{batch_id}/items?cursor=...
```

管理员：

```http
GET  /api/v1/admin/pipeline/overview
GET  /api/v1/admin/pipelines
GET  /api/v1/admin/pipelines/{root_task_id}
GET  /api/v1/admin/pipelines/{root_task_id}/stages
POST /api/v1/admin/pipeline-stages/{task_id}/retry
POST /api/v1/admin/pipelines/{root_task_id}/cancel
POST /api/v1/admin/pipelines/{root_task_id}/reconcile
POST /api/v1/admin/import-batches/{batch_id}/pause
POST /api/v1/admin/import-batches/{batch_id}/resume
POST /api/v1/admin/import-batches/{batch_id}/cancel
POST /api/v1/admin/import-batches/{batch_id}/retry
```

## 22. 代码结构

建议新增：

```text
backend/app/services/pipeline_service.py
backend/app/services/pipeline_dispatcher.py
backend/app/services/pipeline_tasks.py
backend/app/services/pipeline_stages/
```

Stage handler 较短时可以合并在 `pipeline_tasks.py`，避免为了形式拆分过多文件。

现有 service 继续承担领域实现：

```text
RemoteImportService
MinerUService
MetadataEnrichmentService
EvidenceBuilderService
EnrichmentService
EmbeddingIndexService
PaperSearchIndexService
```

Pipeline 层只负责：

- 依赖。
- 状态。
- ownership。
- 调度。
- 错误分类。
- 后继任务。

## 23. 实施阶段

### P0-1：行为锁定

- 补齐当前导入、来源回退、许可证、去重和任务响应测试。
- 新增阶段顺序和禁止越过依赖测试。
- 新增重复投递和并发 claim 特征测试。
- 新增批次入口事务行为测试。

此阶段不改变生产执行方式。

### P0-2：数据库和状态骨架

- 新增 `0012_pipeline_v2.py`。
- 增加正交业务/投递状态字段。
- 增加 delivery lease、run token、run lease。
- 扩展 `ExecutionAttempt`。
- 增加 EvidenceEmbedding 唯一约束。
- 实现 root/stage task 和 Pipeline V2 固定依赖。

### P0-3：Dispatcher、Claim 和 Batch Expander

- 实现数据库驱动 Dispatcher。
- 实现 delivery lease 恢复。
- 实现 Worker 原子 claim 和结果校验。
- 实现异步大型批次创建。
- 实现 500 条分块 Expander。
- 实现 cursor 状态和幂等恢复。

### P1-1：非阻塞 Parse

- 拆分 MinerU submit/poll/finalize。
- 增加 `literature-parse`。
- 删除 worker 内 polling sleep。
- 增加提交未知和 provider job 恢复逻辑。

### P1-2：下游阶段

- 拆 Evidence。
- 拆 Resource Context。
- 集中所有 Embedding API 到 Vectorize。
- Index 改为纯本地。
- 增加 Content、Embedding、Index worker。
- V2 root task 聚合批次状态。

### P1-3：背压与公平调度

- 分阶段 Redis buffer。
- 加权优先级配额。
- Overdue 保留槽位。
- 跨 batch 轮询。
- Provider 分布式限流。

### P2-1：管理员后台

- 流水线总览。
- Batch Expander 状态。
- Stage 时间线。
- Lease、Worker 和队列视图。
- 阶段级重试、取消、Reconcile。
- Provider 健康和告警。

### P2-2：迁移与清理

- 新导入切换至 Pipeline V2。
- 迁移或完成遗留 V1 active tasks。
- 删除巨型 `process` 路径。
- 删除 `resume_from=embedding`。
- 删除 V2 中的 Embedding repair 旁路。
- 删除旧 `BATCH_ACTIVE_WINDOW` 语义。
- 兼容期结束后删除 ingest V1 worker。

## 24. V1/V2 迁移

### 24.1 兼容版本

第一轮发布同时理解：

```text
pipeline_version=1
pipeline_version=2
```

新功能先由配置控制：

```text
PIPELINE_V2_ENABLED=false
```

部署数据库迁移、Dispatcher 和新 worker 后再切换：

```text
PIPELINE_V2_ENABLED=true
```

### 24.2 遗留任务

- V1 succeeded：只读保留，不转换。
- V1 running：停机窗口内等待；超过窗口标记 interrupted。
- V1 queued/retrying：按 `last_completed_stage` 转换到对应 V2 阶段。
- V1 failed：保留历史，管理员可创建 V2 重试。

转换映射：

```text
无完成阶段                    → parse
parsing 完成                  → evidence
evidence 完成                 → resource_context
multimodal/resource 完成      → vectorize
embedding 完成                → index
indexing 完成                 → reconcile ready
```

### 24.3 回滚

- 数据库迁移只新增字段、索引和约束，不删除现有业务数据。
- 回滚目标必须是理解 `0012` 和 V2 task 的兼容版本。
- 不能直接回滚到完全不认识 V2 任务的旧版本。
- 回滚前暂停 intake 和 V2 dispatch。
- 不删除 PostgreSQL、Redis 和论文存储卷。

## 25. 测试计划

### 25.1 状态机与顺序

- Parse 未成功时不能创建 Evidence。
- Evidence 未成功时不能创建 Resource Context。
- Evidence/Resource Context 未全部成功时不能创建 Vectorize。
- Vectorize 未成功时不能创建 Index。
- 重复 complete 只创建一个后继任务。
- 上游重跑使所有下游 superseded。
- 旧 generation 不得提交结果。

### 25.2 投递崩溃窗口

- Dispatcher claim 后、enqueue 前崩溃。
- Enqueue 后、数据库确认前崩溃。
- 同一 generation 重复 job。
- 新旧 generation job 同时到达。
- Redis 清空。
- RQ job 丢失。

### 25.3 Worker 所有权

- 两个 worker 同时 claim，只有一个成功。
- Run lease 到期后新 worker claim。
- 旧 worker 晚到不能提交。
- Worker 在外部 API 调用时不持有数据库事务。
- Heartbeat/checkpoint 正确延长 run lease。

### 25.4 Batch Expander

- API 创建批次后快速返回 202。
- 500 条分块独立提交。
- Expander 中途崩溃后从 cursor 恢复。
- 重复 expansion 不创建重复 item/root task。
- 无效行单独失败，不回滚整个清单。
- 万级 item 查询使用 cursor，不加载全部 item。

### 25.5 MinerU

- Submit 后 worker 立即释放。
- Pending poll 不计为失败。
- Poll 到期重新投递。
- Provider job done 后 finalize。
- Submit response unknown。
- Provider job 失败。
- 无效 ZIP 和结果下载重试。

### 25.6 Evidence 与 Resource Context

- 严格顺序。
- 输入 fingerprint 未变化时跳过。
- Representation 变化使 Embedding 失效。
- 本地确定性错误不无限重试。

### 25.7 Vectorize

- 每条 Representation 按 hash/model/dimension 幂等。
- 第一个 API batch 成功、第二个失败后可断点续跑。
- 两个 worker 不产生重复 `(representation_id, model)`。
- 429 按 Retry-After。
- 模型配置错误不热循环。
- 论文级向量在 Vectorize 生成。

### 25.8 Index

- 不调用任何模型 API。
- 构建 `tsvector`、论文级向量关联和标识符。
- Index 重试不重新 Vectorize。
- 成功后 Paper、root 和 batch item 一致 ready。

### 25.9 背压与公平

- PostgreSQL pending 不受 Redis 水位限制。
- Redis job 数不超过 buffer。
- Interactive 持续流量下 normal batch 仍有吞吐。
- Maintenance 获得最低配额。
- 大 batch 不饿死小 batch。
- Embedding 停止时其他阶段运行到各自水位。

### 25.10 端到端

- 同时导入两篇慢论文，可以在不同阶段并行。
- A Vectorize 时 B Parse、C Download。
- 任一阶段失败不影响其他论文。
- 同一 DOI 并发导入只创建一个 Paper。
- Duplicate ready 直接成功。
- 管理员阶段级重试只执行失败阶段。

## 26. 上线门禁

必须通过：

- 后端相关测试。
- 后端全量 pytest。
- Ruff F/I。
- 前端生产构建。
- `docker compose config`。
- 数据库迁移升级和兼容回滚演练。
- Redis 清空恢复测试。
- Worker 强制终止恢复测试。
- 100、1000 和目标规模批次压测。
- 实际 CORE/arXiv/OpenAlex 导入 smoke。
- 实际 MinerU 非阻塞 smoke。
- 实际 Embedding 限流和恢复 smoke。

上线观察指标：

- 每阶段 queued/running/waiting/failed。
- 最老任务年龄。
- 每阶段吞吐和 P95。
- Delivery lease 和 run lease 过期数。
- Watchdog 恢复数。
- Provider 429/timeout/5xx。
- 数据库连接、慢查询、WAL 和锁等待。
- Redis 内存和各队列长度。
- 存储剩余空间。

## 27. 初始配置

建议默认值：

```text
PIPELINE_V2_ENABLED=false
PIPELINE_EXPAND_CHUNK_SIZE=500
PIPELINE_DISPATCH_INTERVAL_SECONDS=2
PIPELINE_DELIVERY_LEASE_SECONDS=60
PIPELINE_REDIS_BUFFER_MULTIPLIER=3
PIPELINE_OVERDUE_SECONDS=900
```

Run lease 根据阶段和单次 provider timeout 计算，不使用一个覆盖所有阶段的固定值。

初始优先级配额：

```text
interactive=5
normal=3
maintenance=1
```

## 28. 完成标准

只有同时满足以下条件，重构才算完成：

1. 单篇论文阶段顺序由数据库状态机强制保证。
2. 多篇论文能够在不同阶段并行。
3. MinerU 等待不占用 worker。
4. Embedding 阻塞不阻塞 Parse、Evidence 或交互任务。
5. Redis 只保存有限执行缓冲。
6. 大型批次 API 不创建长事务。
7. 重复投递、worker 崩溃和 Redis 丢失均可恢复。
8. 旧 worker 不能覆盖新 generation 结果。
9. Index 阶段完全本地。
10. 管理员可以看清每篇论文、每个阶段和每次尝试，并执行阶段级恢复。
11. Pipeline V1 遗留任务已迁移、完成或保留为只读历史。
12. 旧巨型 `process` 和冗余 repair 路径已删除。

