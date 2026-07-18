# Rootless Docker 部署

本项目的生产 Compose 只向宿主机开放 `127.0.0.1:3000`。PostgreSQL 和 Redis 位于 Docker 内网，论文原文件及解析结果保存在仓库下的 `storage/`。

## 首次部署

在服务器上克隆仓库后，创建仅保存在服务器上的环境文件：

```bash
cd ~/apps/paper_res
cp .env.example .env
chmod 600 .env
```

编辑 `.env`，至少替换 `POSTGRES_PASSWORD`、`API_AUTH_TOKEN`、`ADMIN_API_TOKEN` 和 `ADMIN_SECRETS_MASTER_KEY`。`POSTGRES_PASSWORD` 请使用字母数字或其他 URL-safe 字符；推荐命令：

```bash
openssl rand -hex 32
```

确认当前 Docker context 是 rootless，并启动全部服务：

```bash
docker context show
docker compose -f docker-compose.prod.yml config
docker compose -f docker-compose.prod.yml up -d --build --remove-orphans
```

`docker context show` 应输出 `rootless`。启动时 API 会自动执行数据库迁移；各角色 worker
会等 API 健康后再启动，`worker-remote` 默认启动两个副本。

## 验证与日常更新

```bash
curl -I http://127.0.0.1:3000/health
docker compose -f docker-compose.prod.yml ps
docker compose -f docker-compose.prod.yml logs --tail=100 api worker-interactive worker-ingest worker-maintenance worker-remote web
```

本机健康检查正常后，使用 `https://friend.chatghx.com` 访问前端。更新采用停机窗口，
先记录当前发布 commit 和容器状态，再停止旧服务：

```bash
git rev-parse HEAD
docker compose -f docker-compose.prod.yml ps
docker compose -f docker-compose.prod.yml config
docker compose -f docker-compose.prod.yml down --remove-orphans
git pull --ff-only
docker compose -f docker-compose.prod.yml up -d --build --remove-orphans
```

`down` 命令禁止附加 `-v`，否则会删除 PostgreSQL 和 Redis 数据卷。启动后再次执行
`ps` 和日志命令，确认没有旧 `worker` 容器，并且 interactive、ingest、maintenance
各一个，remote 两个。健康检查或 smoke 失败时，执行不带 `-v` 的 `down`，切回记录的
上一发布 commit，再使用相同的 `up -d --build --remove-orphans` 命令恢复；本次没有数据库迁移。

不要提交 `.env`、`storage/`、`backend/storage/` 或 Docker 数据卷，也不要将端口改为
`0.0.0.0`、`80`、`443`。
