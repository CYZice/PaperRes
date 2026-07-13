# 腾讯云 COS 论文下载暂存配置

本文说明如何配置腾讯云 COS，使外部论文发现接口下载的 PDF 暂存到对象存储。

## 适用范围

配置只影响 `POST /api/v1/discovery/downloads`：通过 OpenAlex/Unpaywall 发现并通过许可证策略的
PDF 会写入 COS。现有 Paper 上传、MinerU 解析和 assets 仍使用本地 `STORAGE_ROOT`。

对象默认使用以下键：

```text
literature-kb/downloads/{sha256}.pdf
literature-kb/downloads/{sha256}.json
```

JSON sidecar 保存论文来源、许可证、SHA-256 和大小，不保存下载 URL 的查询参数或临时签名。

## 配置步骤

进入后端目录：

```sh
cd code/Literature_KB/backend
```

首次配置时，从模板创建本机配置文件：

```sh
cp .env.example .env
```

在 `.env` 中填写以下内容：

```dotenv
DISCOVERY_STORAGE_PROVIDER=cos

COS_BUCKET=gibbs-papers-1334037784
COS_REGION=ap-shanghai
COS_ENDPOINT=gibbs-papers-1334037784.cos.ap-shanghai.myqcloud.com
COS_PREFIX=literature-kb

COS_SECRET_ID=从管理员处通过安全渠道获取
COS_SECRET_KEY=从管理员处通过安全渠道获取
```

`COS_ENDPOINT` 可以直接使用桶的请求域名。后端会为腾讯 SDK 自动规范化为地域端点。

同步依赖：

```sh
uv sync
```

然后按项目既有方式重启 API 和 worker。

## 密钥安全

- `.env` 不提交 Git，也不通过群聊、Issue、PR 或仓库传递。
- `COS_SECRET_ID` 和 `COS_SECRET_KEY` 应通过密码管理器、加密文件或其他私密渠道分发。
- 子账号只授予该桶所需的对象读取、写入权限，不使用主账号密钥。
- 若部署到服务器或 CI，使用部署平台的密钥管理功能注入同名环境变量。

## 验证

调用 `POST /api/v1/discovery/downloads` 成功后，响应中的 `storage_key` 形如：

```json
{
  "storage_key": "downloads/{sha256}.pdf",
  "metadata_key": "downloads/{sha256}.json",
  "duplicate": false
}
```

在 COS 控制台中对应为 `{COS_PREFIX}/downloads/...`。同一 PDF 再次下载时按 SHA-256 去重，响应会
返回 `duplicate: true`，但 sidecar 元数据会更新。

## 本地网络说明

若本机使用 Clash 等 Fake-IP 代理，公网论文站点可能解析到 `198.18.0.0/15`。仅在确认该网段由
受控本机代理接管时，才额外设置：

```dotenv
DISCOVERY_ALLOW_FAKE_IP_DNS=true
```

生产环境默认保持 `false`。
