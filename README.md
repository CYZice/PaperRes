# Literature KB

面向 AI Scientist 的多模态文献证据库。当前处于 Phase 0：工程骨架。

## 当前能力

- FastAPI 后端应用。
- `GET /health` 健康检查。
- `POST /papers/ingest` 上传 PDF 并创建 paper/task 记录。
- `GET /tasks/{task_id}` 查询入库任务状态。
- PostgreSQL + pgvector + Redis 的 `docker-compose` 依赖服务。
- SQLAlchemy、Alembic、Pydantic Settings、pytest 基础结构。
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

## 运行测试

```powershell
cd backend
pytest
```
