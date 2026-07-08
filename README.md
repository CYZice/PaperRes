# Literature KB

面向 AI Scientist 的多模态文献证据库。当前已完成 Phase 0-4 的主体闭环，并提前接入了部分 MinerU 解析能力；Phase 5 证据检索尚未完成。

## 当前能力

- FastAPI 后端应用。
- `GET /health` 健康检查。
- `POST /papers/ingest` 上传 PDF 并创建 paper/task 记录。
- `GET /tasks/{task_id}` 查询入库任务状态。
- PostgreSQL + pgvector + Redis 的 `docker-compose` 依赖服务。
- SQLAlchemy、Alembic、Pydantic Settings、pytest 基础结构。
- 统一模型接入层 `ModelGateway`，默认 fake provider，不产生真实模型调用。
- `POST /papers/{paper_id}/embeddings/build` 为 evidence 写入 1024 维 embedding。
- `POST /evidence/search` 基于 dense vector search 返回相关 evidence。
- 预留 evidence、citations、references 路由。

## 启动依赖服务

```powershell
docker compose up -d postgres redis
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

查看某篇论文的 evidence：

```powershell
Invoke-RestMethod -Uri "http://127.0.0.1:8000/papers/{paper_id}/evidence?limit=50&offset=0"
```

查看单条 evidence：

```powershell
Invoke-RestMethod -Uri "http://127.0.0.1:8000/evidence/{evidence_id}"
```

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

返回结果包含 `evidence_id`、`page`、`section`、`content`、`text_proxy` 和 `score`。当前只实现 dense vector search，hybrid search、rerank 和 context pack 在后续阶段实现。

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

## 真实论文冒烟测试

脚本不会保存密钥，只读取当前 PowerShell 进程里的环境变量。先启动 PostgreSQL 并完成迁移：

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

脚本会自动执行：上传 PDF -> MinerU 解析轮询 -> 构建 evidence -> 构建 embedding -> `/evidence/search` 检索。
