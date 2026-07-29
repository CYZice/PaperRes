# Harvest 文献迁移与下载优化报告

日期：2026-07-27

## 1. 当前结论

本轮已完成既有 COS 暂存文献向 Samsung T7 的无损迁移，并部署下载优化。
生产 Harvest 已于 `2026-07-27 18:43:25 +08:00` 开始恢复免费来源下载；
付费 OpenAlex Content 保持关闭，新文件只写 Samsung T7。

迁移结果：

- 数据库迁移前：`cos=2723`，逻辑大小 `7,802,673,178 bytes`
- 数据库迁移后：`local=2723`，`cos=0`
- T7 文件：`2723 PDF + 2723 metadata JSON`
- T7 `.part` 残留：0
- finalize 失败：0
- 随机回读：PDF magic bytes、大小和 SHA256 全部通过
- T7 目录：`/mnt/T7-Data/literature-kb/downloads`
- 迁移 manifest：T7 的 `_migration-manifests/`

迁移采用：

```text
COS
  -> 容器内 staging 下载并校验
  -> 宿主机复制到 T7
  -> 容器从 T7 只读复验
  -> 单篇事务把 StagedArtifact.storage_provider 改为 local
```

COS 源对象没有删除。服务器项目盘还保留约 `7.4 GiB`
`storage/cos-migration-staging`，在稳定观察和备份确认前不清理。

## 2. 迁移性能与资源

| 阶段 | 并发 | 结果 | 实测吞吐 |
| --- | ---: | ---: | ---: |
| COS 到 staging | 8 | 2713/2713，0 失败 | 约 11.1 篇/秒 |
| T7 全量 SHA256 finalize | 8 | 2713/2713，0 失败 | 约 16.1 篇/秒 |

COS 复制阶段迁移容器约占 `221 MiB`，CPU 约 `16%`；finalize 阶段约
`82 MiB`，CPU 约 `6%`。迁移不是当前主机的 CPU 或内存瓶颈。

## 3. 当前下载流水线的确认事实

### 3.1 队列与并发

生产安装的是 RQ `2.10.0`。一个 RQ Worker 同一时间只处理一个 job，
所以 Harvest 并发基本等于 Harvest Worker 数量。

截至 `2026-07-27 19:01 +08:00`，当前生产为：

- `HARVEST_ENABLED=true`
- `HARVEST_ALLOW_OPENALEX_CONTENT=false`
- `DISCOVERY_STORAGE_PROVIDER=local`
- `DISCOVERY_DOWNLOAD_HOST_PATH=/home/friend/apps/paper_res/.t7-downloads`
- 仅恢复两个枚举已完成、已有免费下载请求的 Job
- 另外两个仍在枚举中的重复 Job 保持暂停
- Harvest Worker 已从 4 个基线扩至 8 个

### 3.2 当前语料与下载状态

| 分类 | 数量 |
| --- | ---: |
| `free_candidate` | 70,232 |
| `no_pdf_candidate` | 206,005 |
| 已请求、仍为 `pending` | 60,072 |
| `no_source` | 5,917 |
| `staged` | 2,727 |
| `failed` | 18 |
| `resolving` | 13 |

已有成功暂存件的来源：

| 来源 | 成功篇数 |
| --- | ---: |
| OpenAlex location URL | 2,450 |
| CORE | 267 |
| arXiv | 6 |

历史错误中数量较高的是：

- `PDF_UPSTREAM_ERROR=3645`
- `INVALID_PDF=823`
- `PDF_FORBIDDEN=566`
- `UNSAFE_PDF_URL=397`
- `PDF_UPSTREAM_UNAVAILABLE=201`
- `PDF_HOST_UNRESOLVED=152`
- `PDF_RATE_LIMITED=28`

候选 URL 最集中的域名包括 MDPI、Wiley、PMC、RSC、Nature、ACS、
Springer、IOP、OSTI 和 IEEE。不能把 16 个甚至更多 Worker 无差别地同时压向同一域名。

### 3.3 已定位的代码浪费

修复前 `download_item()` 会先同步获取 Unpaywall、arXiv/CORE 后备候选，
然后才尝试 OpenAlex 已提供的 PDF URL。即使第一个 OpenAlex URL 成功，也会产生
不必要的后备元数据请求。

修复前每个候选 URL 都新建一个 `PdfDownloadService` 和
`requests.Session`，同一篇论文的多个候选不能复用连接池。

## 4. 已实施的下载优化

当前生产优化镜像：

`sha256:2df6ce0d4de7b1dfaeae17e053ff0e3b23266579eec6ef616f293e700d7f38c3`

已实施：

1. 候选来源改为懒加载：
   - 先尝试 OpenAlex 自带 location URL
   - 全部失败后才查询 Unpaywall
   - 再失败才解析 arXiv/CORE
2. 同一篇论文的所有候选共享 `HarvestService.session`。
3. URL 仍按去掉 query string 后去重，避免相同对象重复尝试。
4. 修复重复 Job 共用同一文档时，快速 `staged` 路径没有提交事务、导致
   Item 假卡在 `resolving` 的问题。
5. 本地存储改为先复制到 T7 目标目录内的唯一 `.part`，再执行同盘原子
   rename，解决容器 `/tmp` 到 T7 跨文件系统 `EXDEV`。
6. 使用用户级 `bindfs` 服务把 T7 映射为 rootless Docker 可写视图；
   服务以 `friend` 为主组、`t7data` 为附加组，不修改整盘权限。

验证：

- 聚焦回归：`65 passed`
- 完整非集成回归：`239 passed, 5 deselected`
- API 健康与鉴权业务接口：200
- T7 普通文件、目录创建、跨盘 PDF/JSON 原子保存和清理探针：通过
- 实际免费 PDF 成功写入 T7，`.part=0`
- `staged_artifacts.storage_provider=cos` 总数：0

## 5. 官方批量能力和硬限制

### OpenAlex

- API 单次列表最大 `per_page=100`，支持一次 OR 查询最多 100 个 ID。
- API 超过 100 请求/秒会返回 429；应读取 rate-limit headers 并退避。
- 免费 API key 每日约 `$1`，Content PDF 为 `$0.01/篇`，约 100 篇/日。
- 官方 OpenAlex CLI 支持最多约 200 并发、checkpoint、resume、自适应限流，
  但 PDF 仍按 `$0.01/篇` 计费。
- 60 万篇若全部走 Content 计价路径，标价约 `$6,000`，不能默认启用。
- 免费 OpenAlex Snapshot 约 `330 GB` 压缩、约 `1.6 TB` 解压，适合替代大规模
  元数据 REST 枚举，但不包含可直接免费取得的 60 万 PDF。
- 官方完整 PDF 归档约 250 TB，需要时限 R2 凭据或企业服务；这才是百万级文件最接近
  对象存储同步的路径。

官方资料：

- [OpenAlex Authentication & Pricing](https://developers.openalex.org/api-reference/authentication)
- [OpenAlex CLI](https://developers.openalex.org/download/openalex-cli)
- [OpenAlex Full-text PDFs](https://developers.openalex.org/download/full-text-pdfs)
- [OpenAlex Snapshot](https://developers.openalex.org/download/download-to-machine)

### Unpaywall

Unpaywall REST API 官方建议限制为每天 100,000 次。60 万篇/3 天意味着平均每天
20 万篇，不能为每篇都调用一次 Unpaywall REST。Unpaywall 已停止旧的半年快照，
官方建议使用 OpenAlex snapshot 获取相应数据。

- [Unpaywall REST API](https://data.unpaywall.org/products/api)
- [Unpaywall Database Snapshot](https://unpaywall.org/products/snapshot)

### RQ 与 Requests

- RQ 官方确认一个 Worker 内没有 job 并发；要并行需多个 Worker 或 WorkerPool。
- RQ `2.11` 才提供官方 concurrency rate limit；当前生产是 `2.10.0`，不能直接假设该能力可用。
- Requests 的 `HTTPAdapter` 支持配置 `pool_connections`、`pool_maxsize`
  和连接级 retry。

- [RQ Workers](https://python-rq.org/docs/workers/)
- [RQ Rate Limits](https://python-rq.org/docs/)
- [Requests HTTPAdapter](https://requests.readthedocs.io/en/stable/api/)

## 6. 下一轮优化优先级

### P0：先补可观测性和域名保护

在恢复真实下载前增加：

- 每域名 active、success、403、404、410、429、5xx、timeout
- DNS、connect、首字节、总下载时长
- 每分钟成功篇数和字节数
- p50/p95 文件大小与耗时
- Worker busy/idle、RQ queued/started/scheduled/failed
- T7 剩余空间、最近成功写入、`.part` 数量

并实现 Redis 域名并发门：

- 初始全局 Harvest 并发：8
- 单域名默认并发：2
- arXiv、PMC 等已验证稳定来源可以单独提高
- 429 或连续 5xx 时降低该域并发并按 `Retry-After`/指数退避
- 不让一个慢域名占满全部 Worker

### P1：受控扩 Worker

得到真实下载授权后，使用固定样本执行：

```text
4 Worker -> 8 Worker -> 12 Worker -> 16 Worker
```

每档至少 20 分钟，记录同一组指标。任一条件满足就停止升档：

- 主机可用内存低于 3 GiB
- 1 分钟 load average 持续高于 10
- CPU 持续高于 75%
- T7 写入错误或 `.part` 持续增长
- 429 比例超过 2%
- 5xx/timeout 比例超过 5%
- 成功率相对上一档下降超过 20%

按已观察的约 `175 MiB/Worker`，16 个 Worker 约需要 `2.8 GiB`，
当前 15 GiB 主机可以试到这一档，但不应直接跳到 24 或 80。

当 Worker 增加到 12～16 时，再把
`HARVEST_EXPAND_BUFFER_ITEMS` 从 32 试调到 64，避免队列供给不足。

### P2：减少 RQ fork 和连接重建

当前一个 RQ job 只处理一篇，Worker 默认 fork 每个 job。后续可改为每个 job
领取 5～10 篇同域或同来源文献：

- 一个子进程内复用 HTTP Session 和 DNS/TLS 连接
- 批量提交状态，减少 PostgreSQL/RQ 往返
- 每篇仍保持独立幂等 key、独立结果和失败记录
- 单批设总时限，避免一个慢源拖住过多条目

这是比单纯把 Worker 从 16 增到 80 更值得做的结构优化。

### P3：决定免费抓取还是官方批量内容

60 万篇/72 小时要求约 `2.31 篇/秒` 持续成功，而不是仅完成请求。
免费来源的实际可得率、源站限流和版权许可决定最终上限。

需要在两条路线中明确选择：

1. 免费来源优先：低成本，但不能承诺 60 万篇均可取得，必须按域名治理。
2. OpenAlex Content/官方归档：吞吐更可控，但需要费用、授权与许可策略。

在这项决策完成前，不应把“增加 Worker 数”当作 60 万篇目标的确定解。

## 7. 下一步执行顺序

1. 保持 8 Worker 连续运行并记录至少 20 分钟稳定窗口。
2. 增加后端下载指标和简单前端监控。
3. 实现 Redis 域名并发门与 `Retry-After` 退避。
4. 当 429 比例低于 2%、可用内存高于 3 GiB、T7 无写入错误时，
   再试 `8 -> 12 -> 16`。
5. 按来源域名分析成功率，优先提高 PMC、arXiv、CORE 等稳定免费来源吞吐。
6. 继续保持 OpenAlex Content 关闭；免费来源路线不承诺 60 万篇均可取得。

## 8. 首次生产恢复记录

恢复过程中现场定位并修复了两个此前测试未覆盖的问题：

1. 重复论文快速路径未提交，造成 RQ 成功但 Item 假卡 `resolving`。
2. 本地存储使用跨文件系统 `Path.replace()`，导致真实 PDF 已下载但无法从
   容器 `/tmp` 移到 T7。

修复后：

- `63` 个首轮假活跃 Item 被精准恢复；第二次部署窗口另恢复 `62` 个失去投递的 Item。
- 因存储失败的 `4` 个 Item 已重新进入免费下载。
- T7 PDF 从 `2723` 增至 `2740`（`19:03` 快照，下载仍在继续），
  JSON 同为 `2740`，`.part=0`。
- 8 Worker 首个约 71 秒窗口新增 `7` 篇，短时折算约 `350` 篇/小时。
- 8 Worker 累计约 3 分 12 秒新增 `14` 篇（OpenAlex 12、CORE 2），
  折算约 `260` 篇/小时；以更长稳定窗口为准。
- 该窗口来源为 OpenAlex 免费 location URL；此前 4 Worker 窗口还成功写入
  OpenAlex 2 篇、CORE 1 篇。
- 8 Worker 合计约 `1 GiB` 内存；主机可用内存约 `8.2 GiB`，
  load average `0.61/0.66/0.85`。
- 观察到 1 次 `PDF_RATE_LIMITED`，未观察到新的 `PDF_STORAGE_FAILED`。
- 公网健康检查为 200，COS 没有新增对象记录。

## 9. `PDF_STORAGE_FAILED` 真实根因与修复

生产恢复后曾观察到一批 `PDF_STORAGE_FAILED`。最初从结果码看像是
“PDF 已完整下载但无法写入 T7”，但对真实失败条目重新访问原免费 URL并保留完整
异常链后，确认主要根因是：

```text
requests.exceptions.ChunkedEncodingError
  -> IncompleteRead(81913 bytes read, 15963 more expected)
```

即源站在响应体传输中途断开，PDF 实际没有完整下载。之所以被记成存储失败，是因为
`requests` 的 `ChunkedEncodingError` 继承 `OSError`，而旧代码用
`except (DiscoveryStorageError, OSError, ValueError)` 同时包住了响应流读取和
T7 保存，导致网络断流被误分类。

现场排除项：

- T7 没有掉盘或只读重挂载，剩余约 `3.6 TB`
- bindfs 进程身份为 `friend:friend`，附加组包含 `t7data`
- 内核日志没有 exFAT/FUSE I/O 错误
- 8 线程、200 次同路径并发创建/复制/原子 rename：`200/200` 成功
- 失败论文的 OpenAlex 元数据都能正常序列化为 UTF-8 JSON
- 同批真实 URL 重放中，一篇 `3,056,946 bytes` PDF 成功写入 T7 诊断目录

已部署修复：

1. 响应体中断单独捕获为可重试的 `PDF_UPSTREAM_ERROR`。
2. 只有临时文件写入或 `DiscoveryDownloadStorage.store()` 失败才记为
   `PDF_STORAGE_FAILED`。
3. 真正的存储错误在临时 PDF 尚存在时原地重试 3 次，不重新访问源站。
4. `source_attempts` 记录 `retryable`、`cause_type` 和可用的 `cause_errno`。
5. Harvest 不再维护容易遗漏的错误码白名单，直接使用 `PdfDownloadError.retryable`；
   同时修复了 `PDF_HOST_UNRESOLVED` 未进入退避的问题。

生产恢复：

- 两个活动 Job 中 `85` 条历史 `PDF_STORAGE_FAILED` 全部改回 `pending`
- 对达到最大次数的条目保留至少一次纠正后的重试机会
- 部署期间失去 RQ 投递的 `56` 条 Item 已恢复，`2` 条有效投递保持不动
- 截至 `19:37`，85 条中 `7` 条已成功 `staged`，一条中断流已正确改判为
  `PDF_UPSTREAM_ERROR` 并进入 pending，其余条目正在排队或下载
- 修复后没有新增 `PDF_STORAGE_FAILED`
- 为验证稳定性，Harvest 暂时保持 `4 Worker`；待 85 条完成一轮后再评估恢复 8
