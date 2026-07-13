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
docker compose -f docker-compose.prod.yml up -d --build
```

`docker context show` 应输出 `rootless`。启动时 API 会自动执行数据库迁移；worker 会等 API 健康后再启动。

## 验证与日常更新

```bash
curl -I http://127.0.0.1:3000/health
docker compose -f docker-compose.prod.yml ps
docker compose -f docker-compose.prod.yml logs --tail=100 api worker web
```

本机健康检查正常后，使用 `https://friend.chatghx.com` 访问前端。更新代码时执行：

```bash
git pull --ff-only
docker compose -f docker-compose.prod.yml up -d --build
```

不要提交 `.env`、`storage/` 或 Docker 数据卷，也不要将端口改为 `0.0.0.0`、`80`、`443`。
