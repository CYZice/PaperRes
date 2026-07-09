# Literature KB

面向 AI Scientist 的多模态文献证据库。当前闭环包括：PDF 入库、MinerU 解析、Evidence 构建、GROBID 结构增强、规则/模型多模态增强、Representation、Embedding、Dense Search、Context Pack、Evidence Context、Citation Resolve 和 References 格式化。

当前阶段已从“普通 PDF 向量检索库”推进到“科研智能体 Evidence API 底座”：`EvidenceUnit` 与 `EvidenceRepresentation` 已分离，检索已支持 `scope` / `intent` / `retrieval_policy` 过滤。下一阶段重点不是先完成所有 GROBID bbox 对齐，而是参考 Sciverse 的 `search -> content -> evidence pack -> source/resource` 模式，封装稳定的 `/agent/*` API。

## 当前能力

- FastAPI 后端应用。
- `GET /health` 健康检查。
- `POST /papers/ingest` 上传 PDF 并创建 paper/task 记录。
- `GET /tasks/{task_id}` 查询入库任务状态。
- PostgreSQL + pgvector + Redis 的 `docker-compose` 依赖服务。
- SQLAlchemy、Alembic、Pydantic Settings、pytest 基础结构。
- 统一模型接入层 `ModelGateway`，默认 fake provider，不产生真实模型调用。
- `POST /papers/{paper_id}/embeddings/build` 为 evidence 写入 1024 维 embedding。
- `POST /evidence/search` 基于 active/indexable representation 做 dense vector search，并支持 `scope` 与 `intent`。
- `GET /evidence/{evidence_id}/context` 返回 evidence 前后 block、引用句、空间邻近块和压缩上下文。
- `POST /evidence/context_pack` 输出带 citation_key 的证据包。
- `GET /citations/{evidence_id}` 解析 evidence 到 PDF 页码和 bbox。
- `POST /papers/{paper_id}/structure/enrich` 调用本地 GROBID 补元数据、references 和 citation contexts。
- `GET /papers/{paper_id}/references` / `GET /papers/{paper_id}/citation_contexts` 查看结构化引用数据。
- `POST /papers/{paper_id}/enrich_multimodal` 增强 table/formula/figure evidence 的 `text_proxy`。
- `POST /references/format` 按 evidence 所属 paper 去重输出 `gbt7714`、`apa` 或 `ieee` 参考文献。
- 预留 batch ingest。

## 当前路线判断

参考 Sciverse 公开文档后，当前最合理的后续顺序是：

```text
1. 稳定新 IR / EvidenceUnit / Representation / retrieval_scope
2. 封装 Sciverse-style Agent API：
   /agent/evidence/search
   /agent/content
   /agent/evidence_pack
   /agent/source/{evidence_id}
   /agent/resources/{asset_id}
3. 并行推进 GROBID P2-L1/L2：
   MinerU block ↔ GROBID TEI section/callout/text 的结构对齐
4. 再做 P3：
   hybrid/rerank、figure-level/panel-level、query intent 扩展
```

详细路线见 [`docs/sciverse_inspired_agent_api_plan.md`](docs/sciverse_inspired_agent_api_plan.md)。

## 启动依赖服务

```powershell
docker compose up -d postgres redis grobid
```

## 安装后端依赖

```powershell
cd backend
python -m pip install "fastapi>=0.115" "uvicorn[standard]" pydantic-settings sqlalchemy "psycopg[binary]" alembic pgvector redis rq python-multipart requests pytest "httpx>=0.27,<0.28" ruff
```

## 启动后端

```powershell
cd backend
uvicorn app.main:app --reload
```

访问：

```text
http://127.0.0.1:8000/health
```

期望返回：

```json
{"status":"ok"}
```

## API 鉴权与环境变量

本地开发默认不强制鉴权。需要保护接口时，在 `backend/.env` 或系统环境变量中设置：

```text
API_AUTH_TOKEN=换成你的本地访问 token
```

配置后，除 `GET /health` 外所有接口都需要请求头：

```text
Authorization: Bearer 你的 token
```

`backend/.env` 已被 `.gitignore` 忽略，不要提交真实密钥。可从 `backend/.env.example` 复制变量名后自行填写。PDF 上传默认限制为 `MAX_UPLOAD_BYTES=52428800`（50 MiB）。

## 初始化数据库

先启动 PostgreSQL，再运行迁移：

```powershell
cd backend
alembic upgrade head
```

如果 `alembic` 不在 PATH 中，可以使用：

```powershell
python -m alembic upgrade head
```

## 上传 PDF

```powershell
Invoke-RestMethod `
  -Uri "http://127.0.0.1:8000/papers/ingest" `
  -Method Post `
  -Form @{ title = "Sample Paper"; file = Get-Item "C:\path\to\paper.pdf" }
```

上传接口会检查文件名、Content-Type、PDF 文件头 `%PDF-`，并限制单文件大小。超过上限或内容不是 PDF 时返回 400，不会留下 paper/task 记录。

## MinerU 解析

先在 `backend/.env` 或系统环境变量中配置：

```text
MINERU_API_TOKEN=你的 MinerU Token
```

提交解析：

```powershell
Invoke-RestMethod -Uri "http://127.0.0.1:8000/papers/{paper_id}/parse" -Method Post
```

轮询结果：

```powershell
Invoke-RestMethod -Uri "http://127.0.0.1:8000/papers/{paper_id}/parse/poll" -Method Post
```

解析完成后，MinerU zip 会保存并解压到：

```text
storage/parsed/{paper_id}/
```

## 构建 Evidence Units

MinerU 解析完成并解压后，执行：

```powershell
Invoke-RestMethod -Uri "http://127.0.0.1:8000/papers/{paper_id}/evidence/build" -Method Post
```

重新构建 evidence 会清空该论文已有的旧 embeddings，避免旧向量指向被替换的 evidence。重建后需要再次执行 `POST /papers/{paper_id}/embeddings/build`。

查看某篇论文的 evidence：

```powershell
Invoke-RestMethod -Uri "http://127.0.0.1:8000/papers/{paper_id}/evidence?limit=50&offset=0"
```

查看单条 evidence：

```powershell
Invoke-RestMethod -Uri "http://127.0.0.1:8000/evidence/{evidence_id}"
```

## GROBID 学术结构增强

启动本地 GROBID：

```powershell
docker compose up -d grobid
```

默认配置：

```text
ENABLE_GROBID=true
GROBID_BASE_URL=http://localhost:8070
GROBID_TIMEOUT_SECONDS=120
```

执行结构增强：

```powershell
Invoke-RestMethod -Uri "http://127.0.0.1:8000/papers/{paper_id}/structure/enrich" -Method Post
```

增强会保存 TEI 到 `storage/parsed/{paper_id}/grobid.tei.xml`，并幂等重写该论文的 `paper_references` 与 `citation_contexts`。

查看结果：

```powershell
Invoke-RestMethod -Uri "http://127.0.0.1:8000/papers/{paper_id}/references"
Invoke-RestMethod -Uri "http://127.0.0.1:8000/papers/{paper_id}/citation_contexts"
```

## 多模态 Evidence 增强

对 `table`、`formula`、`figure` evidence 生成更适合检索的 `text_proxy`：

```powershell
Invoke-RestMethod -Uri "http://127.0.0.1:8000/papers/{paper_id}/enrich_multimodal" -Method Post
```

增强会删除被更新 evidence 的旧 embedding。需要随后重新执行 embedding 构建，或用 `reembed=true` 自动重建：

```powershell
Invoke-RestMethod -Uri "http://127.0.0.1:8000/papers/{paper_id}/enrich_multimodal?reembed=true" -Method Post
```

第一版表格使用规则 flatten，公式走 `ModelGateway.complete_json` 并失败降级为 `Equation: ...`，图表先融合 caption/同页上下文；配置视觉模型后通过 `ModelGateway.describe_image` 生成图表描述，失败不会覆盖已有 caption proxy。

## 构建 Embeddings

默认 fake provider 可直接构建本地测试 embedding：

```powershell
Invoke-RestMethod -Uri "http://127.0.0.1:8000/papers/{paper_id}/embeddings/build" -Method Post
```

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

## 证据检索

构建 embedding 后，可以用自然语言查询 evidence：

```powershell
Invoke-RestMethod `
  -Uri "http://127.0.0.1:8000/evidence/search" `
  -Method Post `
  -ContentType "application/json" `
  -Body '{"query":"What is the main limitation?","top_k":5}'
```

返回结果包含 `evidence_id`、`page`、`section`、`content`、`text_proxy` 和 `score`。当前只实现 dense vector search，hybrid search 和 rerank 在后续阶段实现。

## Context Pack

构建 embedding 后，可以为科研智能体生成证据包：

```powershell
Invoke-RestMethod `
  -Uri "http://127.0.0.1:8000/evidence/context_pack" `
  -Method Post `
  -ContentType "application/json" `
  -Body '{"query":"What evidence supports the main claim?","top_k":5}'
```

`support_type` 可能为 `direct`、`inferred`、`background`、`contradictory`、`unsupported` 或 `support_type_unverified`。当模型增强失败或返回格式不可用时，系统会保留 quote，并用 `support_type_unverified` 标记该证据尚未被模型可靠分类。

模型配置缺失会返回 503，例如缺少 `MODEL_API_KEY` 或 `MODEL_BASE_URL`；上游模型请求、HTTP 或返回解析失败会返回 502。错误信息会说明 provider 和失败阶段，但不会包含密钥。

## References 格式化

按 evidence 所属 paper 去重格式化参考文献：

```powershell
Invoke-RestMethod `
  -Uri "http://127.0.0.1:8000/references/format" `
  -Method Post `
  -ContentType "application/json" `
  -Body '{"evidence_ids":["paper_xxx_p1_b1"],"style":"gbt7714"}'
```

`style` 支持 `gbt7714`、`apa`、`ieee`。缺 DOI、年份、作者时使用降级字段，不编造。

## 模型接入配置

默认配置使用 fake provider，适合本地开发和测试，不需要 API key，也不会调用真实模型。

```text
MODEL_PROVIDER=fake
EMBEDDING_MODEL=fake-embedding-1024
EMBEDDING_DIMENSION=1024
LLM_MODEL=fake-llm
RERANK_MODEL=fake-reranker
VISION_MODEL=fake-vision
MODEL_API_KEY=
MODEL_BASE_URL=
```

后续接入 DashScope/Qwen/bge/Qwen-VL 时，业务服务应统一调用 `ModelGateway`，不要直接在解析、检索或证据包代码里散写厂商 API。

### DashScope/Qwen Embedding

真实 embedding 使用 DashScope OpenAI-compatible `/embeddings` 接口：

```text
MODEL_PROVIDER=dashscope
MODEL_API_KEY=你的 DashScope API Key
MODEL_BASE_URL=https://{WorkspaceId}.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1
EMBEDDING_MODEL=text-embedding-v4
EMBEDDING_DIMENSION=1024
```

真实测试流程：

1. 准备 2 篇小于 20 页的真实 PDF，一篇普通论文，一篇含表格、公式或图片。
2. 上传 PDF：`POST /papers/ingest`。
3. MinerU 解析：`POST /papers/{paper_id}/parse`，再轮询 `/parse/poll` 到 `mineru_state=done`。
4. 构建 evidence：`POST /papers/{paper_id}/evidence/build`。
5. 构建 embedding：`POST /papers/{paper_id}/embeddings/build`。
6. 调用 `/evidence/search` 做自然语言检索。
7. 在 PostgreSQL 中检查 `evidence_embeddings` 行数，并可用 pgvector 手动执行最近邻查询。

## 运行测试

```powershell
cd backend
pytest
```

真实 PostgreSQL/pgvector 集成测试默认跳过。要启用它，请准备一个库名包含 `test` 的专用测试库，并设置：

```powershell
$env:TEST_DATABASE_URL="postgresql+psycopg://literature:literature@localhost:5432/literature_kb_test"
pytest
```

集成测试会对该测试库执行 Alembic `downgrade base` / `upgrade head`，不要指向开发库或生产库。

## 真实论文冒烟测试

脚本不会保存密钥，会先读取 `backend/.env`，也支持当前 PowerShell 进程里的环境变量覆盖。先启动 PostgreSQL 并完成迁移：

```powershell
docker compose up -d postgres redis
cd backend
python -m alembic upgrade head
```

设置真实 API 配置后运行脚本：

```powershell
$env:MODEL_PROVIDER="dashscope"
$env:MODEL_BASE_URL="https://yunwu.ai/v1"
$env:MODEL_API_KEY="你的模型 API Key"
$env:EMBEDDING_MODEL="text-embedding-3-small"
$env:EMBEDDING_DIMENSION="1024"
$env:LLM_MODEL="qwen3.7-plus"
$env:RERANK_MODEL="qwen3-rerank"
$env:MINERU_API_TOKEN="你的 MinerU API Token"

.\scripts\smoke_real_paper.ps1 -StartServer
```

脚本会自动执行：

```text
上传 PDF
-> MinerU 解析轮询
-> 构建 evidence
-> 构建 embedding
-> /evidence/search legacy 检索
-> /api/v1/agent/evidence/search
-> /api/v1/agent/content
-> /api/v1/agent/evidence_pack
-> /api/v1/agent/source
-> 可选 resource metadata 检查
```

脚本会把每次检索限制在本次上传的 `paper_id`，并打印 Evidence Pack 的 `warnings`、`coverage`、`usable_summary` 以及模型 support_type 诊断日志，方便判断 `unsupported` 是模型原样返回还是 fallback/归一化产生。完整人工冒烟可继续执行：GROBID enrich -> multimodal enrich -> 重新构建 embedding -> search/context_pack/references。
