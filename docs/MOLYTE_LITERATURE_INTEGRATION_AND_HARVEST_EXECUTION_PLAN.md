# Molyte 文献库融合与 Harvest 恢复执行计划

更新时间：2026-07-27

## 1. 决策摘要

后续工作拆成两个独立工作流，分别开发、验证和上线：

1. **工作流 A：Harvest 恢复、继续下载与 T7 迁移**
2. **工作流 B：Molyte 智能研发与 Literature KB 融合**

两条工作流共享 `paper_res` 的论文、Evidence、向量和引用能力，但不共享 Git 历史，
也不在同一个开发目录中混合修改。

Molyte 融合应另开一个独立 Codex workspace。原因不是要建立第二套文献系统，而是两个
项目本来就是不同仓库、不同发布单元和不同回滚边界。不要把 Molyte 仓库作为
`paper_res` 的 Git worktree，也不要把两个仓库直接做 Git merge。

当前本地目录：

| 工作区 | 目录 | 当前基线 |
| --- | --- | --- |
| Literature KB | `D:\Microsoft VS Code\paper_res` | `main` / `5df1f27`，比 `origin/main` 领先 2 个提交 |
| Molyte | `D:\Microsoft VS Code\molyte_web_v2.0_resnet` | `feat/literature-kb-integration-v0`，起点为 `v0.3.0-warroom.20260725` / `dd770732` |

Molyte 当前 `main` 只比该 tag 多 3 个上游同步相关提交，没有智能研发业务变更。融合分支
先固定在 tag，待第一条竖向链路完成后再评估是否合入最新 `main` 的同步脚本变更。

## 2. 目标架构

`paper_res` 继续作为唯一的文献证据服务：

```text
外部检索 / Harvest
  -> PDF 暂存与去重
  -> register / parse / evidence / resource_context / vectorize / index
  -> Evidence Search / Content / Source / Evidence Pack / Citation Grounding
  -> Molyte 文献工作台与智能研发 Agent
```

Molyte 负责：

- 用户、项目、会话和 Campaign；
- 智能研发研讨室；
- 文献工作台产品界面；
- 用户选中的证据卡和研究笔记；
- EvidenceRef、Evidence Matrix 和 Conclusion 的研究治理。

Molyte 不复制整篇 PDF、全量向量和全部 Evidence。它只持久化稳定外部引用、必要快照、
用户动作和研究语义。

## 3. 工作流 A：Harvest 恢复、下载与迁移

### A0. 当前状态

已经完成：

- 受控 OpenAlex 采集提交：`3ad7bbc`
- `resolving` 投递循环修复：`5df1f27`
- 完整非集成回归：`229 passed, 5 deselected`
- 真实 PostgreSQL/Redis 集成回归：`5 passed`
- 生产安全部署标识：`20260727-153855`
- API、维护、导入、远程 Worker 和停止态 Harvest Worker 已统一镜像
- 4 个 Harvest 任务已暂停，生产 `HARVEST_ENABLED=false`
- 已知任务共有 2,727 条 `staged`；对应的 2,723 个暂存对象均已迁移到 T7
- Samsung T7 已挂载到 `/mnt/T7-Data`，`friend` 用户具有读写权限
- `/mnt/T7-Data/literature-kb/downloads` 已映射为容器
  `/storage/downloads`，后续新下载默认写入 T7
- 注册流程按暂存件自身的 `storage_provider` 读取，迁移或回滚期间支持
  COS 与 T7 文件并存
- 2,723 个 COS 暂存件已复制并逐篇校验到 T7，数据库已全部切换为
  `storage_provider=local`；COS 源对象和 staging 均保留
- 已部署 OpenAlex 优先、Unpaywall/arXiv/CORE 懒加载和同篇 Session 复用优化

尚未闭环：

- 两提交尚未推送到 `origin/main`
- 按本轮要求尚未执行真实下载和双 Harvest Worker 小批量验证
- 维护恢复周期未观察
- 线上目标任务尚未恢复
- 当前下载接口没有吞吐、域名和延迟指标

### A1. 部署与恢复门禁

已完成：

1. 真实 PostgreSQL 锁竞争测试：
   - 会话 A 锁定目标 `HarvestJobItem`
   - 会话 B 执行 `run_harvest_download`
   - 证明 B 等待而不是返回 `missing_or_busy`
   - A 提交后，B 实际进入下载流程并增加 `attempts`
2. 完整后端非集成回归与隔离基础设施集成回归。
3. 禁用 Harvest 的生产部署、T7 写权限与容器挂载验证。

真实下载恢复前仍需：

1. 使用 Redis、PostgreSQL 和至少两个 Harvest Worker 跑小批量任务。
2. 验证：
   - 同一条目不会重复下载
   - 成功进入 `staged`
   - `403/404/410` 进入 `no_source`
   - `429/5xx` 按策略重试
   - `INVALID_PDF` 不重复占用队列
3. 推送准确提交并记录可追溯 Git SHA。

### A2. 修复部署与恢复

部署必须让以下服务使用同一镜像和同一代码：

- API
- `worker-harvest`
- `worker-maintenance`

安全部署已完成，当前状态：

1. 已记录容器、镜像、任务状态和数据库计数。
2. 已部署离线覆盖镜像并保留 `backup-20260727-153855` 回滚标签。
3. API 健康，维护、导入和远程 Worker 正常运行。
4. Harvest Worker 仅创建为停止态，运行中 Harvest 进程数为 0。
5. 未删除或迁移 COS 对象，未重新枚举 OpenAlex 元数据。

获得真实下载授权后的恢复顺序：

1. 仅启用小批量目标记录，并确认新文件写入 T7。
2. 观察至少一个维护恢复周期。
3. 确认：
   - `attempts` 开始增长
   - 不再出现 0.26～0.30 秒空任务循环
   - `staged/no_source/failed` 状态继续变化
   - RQ 队列和数据库状态一致

### A3. T7 存储设计

T7 用于大文件：

- PDF
- metadata JSON
- MinerU 解析产物
- figure、table、formula 等资源
- 迁移清单和校验报告

不要把以下内容放到 exFAT T7：

- PostgreSQL 数据目录
- pgvector 数据目录
- Redis 数据目录
- 运行中的数据库 WAL

建议目录：

```text
/mnt/T7-Data/literature-kb/
  downloads/
  corpus/
  parsed/
  resources/
  migration-manifests/
  quarantine/
```

Docker 最终将 `/mnt/T7-Data/literature-kb` 映射到统一容器存储路径。切换前必须验证：

- 容器运行用户的读写权限
- T7 断开时服务失败方式
- 同盘临时文件与最终文件的原子替换
- 文件名和路径兼容性
- 剩余空间、inode/目录规模和健康监控

### A4. 已下载文件迁移

迁移采用“复制、验证、切换引用、保留回滚”，禁止直接移动或删除：

1. 导出 `CorpusDocument`、`StagedArtifact`、COS key、SHA256、大小和任务归属清单。
2. 从 COS 流式复制到 T7 临时路径。
3. 校验 PDF magic bytes、大小和 SHA256。
4. 对重复 SHA256 只保留一份物理文件，但保留所有逻辑来源。
5. 写入迁移 manifest。
6. 小批量更新存储引用。
7. 通过 Import Pipeline 实际读取 T7 文件并完成一批解析入库。
8. 验证回源、PDF 预览和失败重试。
9. COS 保留为回滚源，稳定观察期结束前不删除。

现有 metadata transfer 脚本不能替代 PDF 对象迁移，需要新增带校验和断点续传的存储迁移工具。

### A5. 已下载论文入库和向量化

原始 PDF 不直接写向量表，统一走：

```text
StagedArtifact
  -> ImportBatch
  -> register
  -> parse
  -> evidence
  -> resource_context
  -> vectorize
  -> index
```

先选择 20～100 篇完成融合验收，再扩大到 500～5,000 篇批次。向量化继续使用增量
ensure 语义，已经满足 `model + dim + status + text_hash` 的向量跳过重建。

### A6. 下载监控和提速

第一版监控增加：

- 每分钟、每小时成功篇数
- 下载字节速率
- 活动/空闲 Harvest Worker
- pending、resolving、downloading、staged、no_source、failed 数量
- p50/p95 下载耗时
- 403、404、410、429、5xx、超时、无效 PDF 分布
- 按来源域名统计成功率、并发和退避
- Redis 队列、started/failed registry
- T7 剩余空间和最近写入时间
- 预计完成时间

监控可用后再按 `4 -> 8 -> 16 -> 24` 做递增压测。每档保持 15～30 分钟，记录成功
吞吐、错误率、出站流量、内存和源站限流。没有接近线性增长时，不继续增加 Worker。

## 4. 工作流 B：Molyte 文献库融合

### B0. 工作区规则

融合开发在独立 workspace：

```text
D:\Microsoft VS Code\molyte_web_v2.0_resnet
```

当前本地分支：

```text
feat/literature-kb-integration-v0
```

`paper_res` 的变更继续在原仓库完成。跨仓库需求通过版本化 HTTP 合同协作，不复制源码。

### B1. 第一条竖向链路

第一阶段只做最小闭环：

```text
智能研发提问
  -> Molyte 服务端 LiteratureKbClient
  -> paper_res /literature/search 或 /papers/search
  -> /evidence/search
  -> /evidence/{id}/content 与 /source
  -> 压缩证据包
  -> 智能研发回复和可回源证据卡
```

完成标准：

- 使用真实 `paper_res` 数据，不使用 mock
- Agent 不接收整篇 PDF
- 每条关键结论包含 DOI、论文、原文片段和位置
- 检索不到时明确报告证据缺口
- 浏览器不持有 `paper_res` 服务凭据
- 原 Molyte Crossref 工具保留为降级发现能力，不再作为正式全文证据

### B2. 跨仓库合同

在 Molyte 后端增加服务端客户端和配置：

- Literature KB base URL
- 服务端 token
- 超时、重试和熔断
- request ID / trace ID
- 健康检查

初始只接：

- `POST /api/v1/literature/search`
- `POST /api/v1/papers/search`
- `GET /api/v1/papers/{paper_id}`
- `POST /api/v1/evidence/search`
- `GET /api/v1/evidence/{evidence_id}/content`
- `GET /api/v1/evidence/{evidence_id}/source`
- `POST /api/v1/evidence/packs`
- `GET /api/v1/workflows/{run_id}`

正式接入前应在 `paper_res` 为这些响应建立明确 response schema 和合同测试，不能只依赖
人工阅读 Swagger。

### B3. EvidenceRef 和研究账本映射

不能把 `paper_res` evidence 强塞进当前仅支持 Crossref 元数据的文献 EvidenceRef。
需要新增版本化来源合同，至少保存：

- Literature KB instance ID
- `paper_id`
- `evidence_id`
- DOI
- Evidence quote
- page、section、bbox
- EvidenceRepresentation 版本或 text hash
- 检索/核验时间
- Pack verdict 和置信度
- source 回链

论文原文证据可以进入 EvidenceRef 和 Evidence Matrix。AI 对话答案只能作为研究笔记，
并附带它使用的 EvidenceRef，不能伪装成论文事实。

### B4. 研讨室引用卡

增加统一动作：

```text
论文 / 段落 / AI 回答
  -> 引用到研讨室
  -> 作为证据 / 作为研究笔记
  -> 选择现有会话或新建研究
  -> 输入框显示可删除引用卡
  -> 用户补充问题后发送
```

消息合同需要保存结构化引用附件，不能只把引用文本拼接到 prompt。

### B5. 独立文献工作台

文献工作台放在 Molyte 产品入口中，`paper_res` 现有前端继续作为内部运维和接口验证控制台。

布局：

- 左侧：检索结果、收藏、项目文献集
- 中间：阅读、比较、图谱视图，默认阅读
- 右侧：论文详情、当前论文问答、选中文段问答

第一版范围：

- 本地与外部联合检索
- 论文导入状态
- PDF/正文阅读和 evidence 高亮
- 当前论文问答
- 多篇选中文献比较
- 主张核查
- 引用到研讨室
- 项目归档和收藏

图谱可视化不进入第一版。先定义和提取：

```text
论文 -> 材料/体系 -> 性质 -> 方法 -> 数值结果 -> 结论主张
```

待实体、关系、证据回链和冲突语义稳定后，再建设图谱视图。

## 5. 两条工作流的协作点

| 里程碑 | 工作流 A 交付 | 工作流 B 使用 |
| --- | --- | --- |
| M0 | 现有 ready 论文清单 | 选择 20～100 篇融合样本 |
| M1 | 修复部署并恢复下载 | 不阻塞第一条 Agent 竖向链路 |
| M2 | T7 小批量迁移和入库成功 | 验证 PDF 回源和证据卡 |
| M3 | 500～5,000 篇入库 | 多论文比较和覆盖率测试 |
| M4 | 下载监控和扩 Worker | 扩大试点语料范围 |
| M5 | 稳定 Evidence API | 文献工作台和研讨室正式接入 |

两条线可以并行，但 B 线第一阶段只使用已经 ready 的论文，不能等待 60 万篇下载完成后再开始。

## 6. 建议执行顺序

1. 推送 `paper_res` 的本地提交及本次迁移/下载优化。
2. 增加下载吞吐、域名、延迟、错误和 T7 空间监控。
3. 实现 Redis 域名并发门与 `Retry-After` 退避。
4. 在 Molyte 分支实现 LiteratureKbClient 和第一条 Agent 竖向链路。
5. 得到授权后执行 Harvest 小批量真实下载，确认只写 T7。
6. 按 `4 -> 8 -> 12 -> 16` Worker 递增压测。
7. 恢复目标 Harvest 任务并观察一个维护周期。
8. 把 20～100 篇处理到 ready，在研讨室展示 Literature KB 证据卡。
9. 建设文献工作台 MVP 和引用到研讨室。
10. 最后建设知识图谱实体抽取和可视化。

## 7. 当前立即可执行的下一步

### `paper_res` workspace

- 提交并推送 T7/混合存储修复及真实锁集成测试
- 开发 COS 到 T7 的只复制迁移工具与 manifest
- 增加下载吞吐、错误分布和 T7 空间监控
- 保持真实下载关闭，等待小批量验证授权

### Molyte workspace

- 阅读现有 Agent tool、EvidenceRef 和研究账本合同
- 定义 `LiteratureKbClient` 配置和错误模型
- 为第一条竖向链路写失败测试
- 实现只读检索、content/source 回源和压缩证据包

### 服务器

- 保持 4 个 Harvest 任务为 `paused`
- 保持 `HARVEST_ENABLED=false` 和 Harvest Worker 停止
- 新下载目录固定为 `/mnt/T7-Data/literature-kb/downloads`
- 不移动或删除 COS/T7 文件
- 未经授权不恢复小批量或大批量任务
