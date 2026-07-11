# Literature KB

面向科研 Agent 的可追溯文献 Evidence API。MinerU 是唯一 canonical parser：它生成 `PaperContent`、content-map v2、页码、bbox 与派生资源；GROBID 不参与主文本、字符定位、PDF 高亮或 Grounding。

## 能力边界

| 层级 | 输入 | 输出 | 职责 |
| --- | --- | --- | --- |
| Search / Content / Source / Asset | query、`evidence_id` | 候选证据、上下文、PDF 定位、资源 | Agent 可自由组合的原子能力 |
| Evidence Pack | 显式 `claims[]` | `claim → verified evidence[]` | 检索、读取 canonical context、核验证据；不拆解问题、不生成答案 |
| Citation Grounding | `draft` | 原 draft + citation、未验证/矛盾结论 | 后端确定 draft span，LLM 选择可核验 span，内部复用 Evidence Pack |

Evidence Pack 和 Citation Grounding 都是异步 workflow tool，而不是 CRUD API。它们只生成验证与引用产物，不修改 canonical paper data。

## 当前工具流

```text
上传 PDF → Parse (MinerU) → Build Evidence → Enrich MinerU assets → Embed
                                                    ↓
evidence/search → evidence/{evidence_id}/content → workflow run → source | asset
```

- `POST /api/v1/evidence/search` 返回可追溯 Evidence hit。
- `GET /api/v1/evidence/{evidence_id}/content` 返回锚点附近正文，供 Agent 核验。
- `POST /api/v1/evidence/packs` 以显式 claims 构建并核验证据包。
- `POST /api/v1/citations/ground` 从 draft 提取待核验 span、复用 Pack 并回填引用。
- 两个 workflow 均返回 `run_id`；调用 `GET /api/v1/workflows/{run_id}` 查询阶段、重试状态和最终结果。

## Citation Grounding 的定位方式

Citation Grounding **不要求 LLM 计算 Python 字符 offset**。这是故障根因：模型容易因 Unicode、标点、复述或 off-by-one 返回错误位置。

服务端先用 draft 原文生成不重叠的句子 span：

```json
{"span_id":"span_1","text":"The electrolyte is non-flammable.","start":0,"end":33}
```

LLM 只返回 `{ "span_id": "span_1", "claim": "..." }`。服务端验证 ID、排序并使用自身保存的 offset 插入 marker。因此 `grounded_answer` 除 `[1]` 或 `[unverified]` 外逐字保持原 draft。每个 span 仅选择最佳 1 条正向 evidence：优先 `supported`，再比较 confidence 和 retrieval score。矛盾证据只在 `contradictory_evidence` 返回，不会作为正向 citation。

## 配置与启动

复制 `backend/.env.example` 到 `backend/.env`，填写角色化的真实 provider 配置：

```text
EMBEDDING_PROVIDER / BASE_URL / API_KEY / MODEL / DIMENSION
STRUCTURED_PROVIDER / BASE_URL / API_KEY / MODEL
LLM_PROVIDER / BASE_URL / API_KEY / MODEL
MINERU_API_TOKEN / MINERU_BASE_URL
```

运行时不允许 fake provider。测试可通过注入 stub，真实 smoke test 使用 `.env`。

```powershell
docker compose up -d postgres redis
cd backend
python -m alembic upgrade head
uvicorn app.main:app --reload
# 另一个终端：
python -m app.worker
```

前端：

```powershell
cd frontend
npm install
npm run dev
```

## 前端真实使用

1. 在 **Paper Library** 完成 `Parse → Build evidence → Build embedding index`，确认论文可搜索。
2. 打开 **Agent Studio**，选择 Whole library、Selected paper 或 Custom papers；三个 workflow 都会传递该选择为 `scope.paper_ids`。
3. 点击 **Load real workflow sample**。它会选择当前可搜索论文，填入 non-flammable electrolyte 示例，并自动设置 Custom scope。
4. 在 **Evidence Pack** 中每行写一个明确 claim，点击 **Build pack**；界面展示 `run_id`、阶段与每条 quote 的 source metadata。
5. 在 **Citation Grounding** 中写 draft，点击 **Ground draft**；成功时显示只增加 marker 的正文、citation、未验证 claim 和矛盾证据。

若 workflow 失败，界面保留 `run_id`、workflow stage 和错误信息，便于用 API 继续诊断。

## 外部 Agent 调用

外部 Research Agent 先把研究问题规划为可核验 claims，再提交 Pack：

```json
POST /api/v1/evidence/packs
{
  "claims":[{"text":"Non-flammable electrolyte enables Li-metal batteries with aggressive cathode chemistries."}],
  "scope":{"paper_ids":["paper_..."]},
  "filters":{},
  "top_k_per_claim":5
}
```

Grounding 只接收原 draft，不接收调用方给定的 claims 或 evidence IDs：

```json
POST /api/v1/citations/ground
{
  "draft":"Non-flammable electrolyte enables Li-metal batteries with aggressive cathode chemistries.",
  "scope":{"paper_ids":["paper_..."]},
  "filters":{},
  "top_k_per_claim":5
}
```

两个提交均返回：

```json
{"run_id":"run_...","workflow":"citation_grounding","status":"queued"}
```

轮询：

```text
GET /api/v1/workflows/{run_id}
```

状态会依次经过 `queued`、`running`（`claim_extraction`、`retrieval_and_judging`、`citation_assembly`）和最终 `succeeded` 或 `failed`。临时 provider 失败会记录 `details.queue.last_error` 并保持 `queued` 以供 RQ 重试；只在重试耗尽后才进入 `failed`。

Grounding 成功结果包含：

- `grounded_answer`：只添加 marker 的原 draft。
- `draft_spans`：服务端确定的 span 与字符范围。
- `claims`：复用 Evidence Pack 得到的 claim-evidence map。
- `citations`：每个 span 的最佳正向 citation。
- `unverified_claims`：`no_evidence`、`unsupported` 或 `contradicted`。
- `contradictory_evidence`：不得作为正向引用的矛盾 evidence。

旧格式会被拒绝：Pack 不接受 `question` / draft / 顶层 `evidence_ids`；Grounding 不接受外部 `claims` 或顶层 `evidence_ids`。`scope.evidence_ids` 仍是原子 retrieval 的可选检索边界。

## 数据契约

- 字符范围：Python 0-based 半开区间 `[char_start, char_end)`。
- bbox：1-based 页码、左上原点、normalized `[left, top, right, bottom]`；非法定位不高亮。
- content-map 与 `PaperContent` 是唯一 canonical anchor；结构增强只能补充 metadata/reference/citation/callout，不能改写文本或空间锚点。
- Evidence/Representation/Embedding 采用增量刷新：仅位置变化不会重嵌入，检索文本变化才使对应向量失效。

## 验证

```powershell
cd backend
python -m pytest -q
cd ..\frontend
npm run build
```

迁移测试应使用专用、可删除的 PostgreSQL 数据库；不要让测试迁移指向开发库或生产库。

## 全流程真实冒烟

冒烟脚本只使用当前 `.env` 的真实 MinerU、Embedding、Structured 与 LLM provider；会检查上传去重、canonical IR、结构增强、多模态、向量 freshness 和 Agent 工具流。

```powershell
cd backend
# 可选：重建开发库、清 Redis 与派生 storage；必须显式确认
.\scripts\reset_development_state.ps1 -ConfirmReset

# API/Worker 已运行时：
python .\scripts\smoke_v1_real_pipeline.py --pdf-primary "C:\path\to\primary.pdf"

# 脚本自己启动当前源码 API/Worker：
python .\scripts\smoke_v1_real_pipeline.py --pdf-primary "C:\path\to\primary.pdf" --start-local

# provider 限流或终端中断后恢复：
python .\scripts\smoke_v1_real_pipeline.py --resume paper_xxx
```

主 PDF 应包含 figure/chart 和 formula；可用 `--pdf-table` 增加真实 table 覆盖。`--strict` 将 provider 限流、缺失必需 modality 或任何降级视为失败。报告写入 `storage/smoke_v1_real_pipeline_report.json`：退出码 `0` 表示通过，`2` 表示只有外部 provider 临时阻断，`1` 表示应用或数据契约失败。默认保留测试数据；传 `--cleanup-success` 仅在完全成功时删除本次测试论文及派生文件。
