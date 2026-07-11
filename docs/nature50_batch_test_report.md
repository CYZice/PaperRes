# Nature 50 篇批量导入测试记录

测试来源：`D:\BaiduNetdiskDownload\Nature论文50篇`

批次 ID：`batch_ba0ccbd600ae4627`
输入规模：50 个 PDF，246.44 MB，最大单篇 12.45 MB。

## 已验证路径

- 本地目录枚举、PDF 校验、SHA 去重、Paper/Asset/task 创建。
- MinerU 解析、canonical content、Evidence 构建、embedding、论文搜索索引。
- `POST /api/v1/papers/search`（lexical）、`GET /papers/{paper_id}/content`、`POST /evidence/search`。
- Evidence Pack 与 Citation Grounding：
  - claim：`SnS/MWCNT nanocomposites are investigated for visible-light photocatalytic degradation of methylene blue.`
  - Pack：`run_09761adcc4ab4071`，成功。
  - Ground：`run_2877b458921944af`，成功生成一个带 `[1]` 的引用。

## 运行时问题与结论

1. `/papers/search` 首次真实调用出现 500。
   - 原因：metrics 初始化误放在 `PaperSearchIndexService`，请求使用的是 `PaperSearchService`。
   - 处理：已修复并重启 API；真实请求复测通过。

2. 批量导入与 Pack/Ground 共用 FIFO `literature` 队列。
   - 现象：长批量任务在队首时，交互式 workflow 一直保持 `queued`。
   - 影响：前台 Agent 的 Pack/Ground 延迟不可接受。
   - 建议：后续拆分 `ingest` 与 `interactive` RQ 队列，或至少给 workflow 配置优先队列。

3. 并发 3 时出现外部 embedding 限流和超时。
   - 已观察：`PROVIDER_RATE_LIMITED`（HTTP 429）和 `PROVIDER_TIMEOUT`（180 秒）。
   - 正确行为：task 保持 `queued/retrying`，保存 `attempt`、`next_retry_at`、`last_error`，batch `failed_items` 不增加。
   - 处理：测试并发已降为 2 worker；建议为生产环境设置 provider 并发上限。

4. 强制停止 worker 会造成 RQ job 与数据库 task 状态短暂不一致。
   - 现象：RQ job 为 `FINISHED`，数据库 task 仍为 `running`。
   - 本次处理：对该任务执行幂等恢复，未重复建库。
   - 建议：补充 worker 启动时的孤儿 task 回收/watchdog，而不是依赖人工恢复。

5. Evidence 检索可能召回 `reference_list` 条目。
   - 影响：结果中可混入参考文献，降低正文证据精度。
   - 建议：默认在 Evidence 召回过滤 references；仅在显式 `section_type=references` 时放开。

6. RQ 延迟重试未被调度。
   - 原因：Windows `SimpleWorker` 未使用 `with_scheduler=True`，重试 job 停留在 `ScheduledJobRegistry`，不会回到执行队列。
   - 处理：worker 已启用 scheduler 并重启；验证显示 scheduled job 已被重新投递。
   - 建议：开发者后台应显示 queued/started/scheduled/failed 数量和最早 `next_retry_at`，将这种配置问题直接暴露出来。

## 建议测试输入

### Paper search

- `photocatalytic heterostructures supercapacitors`
- `visible light methylene blue degradation`
- `photovoltaic water pumping PSO MPPT`
- `grid-forming inverter frequency stability reinforcement learning`
- `wide-bandgap perovskite TOPCon tandem`

### Evidence search / content question

- `What light source and dye concentration were used for the photocatalytic degradation experiment?`
- `Which evidence supports the visible-light photocatalytic activity of SnS/MWCNT?`
- `What supercapacitance values are reported for the SnS/MWCNT composites?`

### Evidence Pack claims

- `SnS/MWCNT nanocomposites are investigated for visible-light photocatalytic degradation of methylene blue.`
- `The SnS/MWCNT work reports enhanced visible-light absorption after SnS loading.`
- `The study reports supercapacitance values above 1400 F/g for composite samples.`

### Citation Grounding drafts

- `SnS/MWCNT nanocomposites were investigated for visible-light photocatalytic degradation of methylene blue.`
- `The composite material showed enhanced visible-light absorption and was evaluated in photocatalytic and electrochemical applications.`

Use a completed paper ID as `scope.paper_ids`; never expect a queued paper to return content or evidence.

## 可靠性与控制面修复复测（2026-07-11）

- 队列已拆为 `literature-interactive`、`literature-ingest`、`literature-maintenance`。批量重试期间 Evidence Pack 提交后 0.33 秒进入 running，交互任务未被导入阻塞。
- RQ scheduler 已实际验证 scheduled job 到期后进入 started；watchdog 可校正 orphan、逾期 scheduled、batch 汇总及 task/batch item 状态漂移。
- Provider 事件已记录 429、timeout、成功调用、latency、attempt、task/run ID；Admin Token 与普通 Agent Token 已验证隔离。
- 实测修复了 commit-before-enqueue 竞态、env fallback 缺失 `tpm_limit`、手工重试累计 `max_attempts` 错误、Pack 图像 quote 泄露 MinerU JSON、health scheduler detail schema 不兼容等问题。
- Pack 批量 judge 已验证每个 claim 一次请求；Ground 复用 `evidence_judgements`，支持 claim 正确生成 `[1]`，citation 关联原 Evidence ID。

## MinerU 原生增强替代 GROBID

GROBID 已从运行时、health、环境配置、artifact manifest、Docker Compose 和开发文档中移除。历史数据库迁移不回滚，但新流程不再读取或生成 GROBID 产物。

当前 MinerU 原生增强提供：

- canonical text、稳定 char/page/bbox anchor 与原始解析块映射；
- 章节标题和 `abstract/introduction/method/result/discussion/conclusion/references` 分类；
- 参考文献列表、参考文献 DOI、正文引用上下文；
- 图、表、公式 callout、caption、panel label、figure group 和邻近正文；
- 规范化多模态 Evidence representation，Agent 返回不再包含 MinerU 原始 JSON；
- 首页 title、authors、abstract、year、DOI、venue、language 元数据派生，并记录 `mineru_native` provenance。

Nature 50 已使用本地 `content_map.json` 回填并重建 PaperSearch 索引：title、authors、year、DOI、abstract、venue、language 均为 50/50。manifest 字段保持最高优先级。

## 当前批次状态

最新观测为 48 succeeded、2 failed。两项均已完成 MinerU 解析和 Evidence 构建，只在 embedding 阶段受到外部 provider 429 影响，并具有明确的 `PROVIDER_RATE_LIMITED` 终态；不存在 running orphan 或逾期 scheduled。该状态不影响 50 篇 metadata、canonical content、Evidence 和 lexical PaperSearch；当前语义检索就绪为 49/51（包含批次外已有论文）。

Provider 控制面表结构、管理 API 与前端已经实现，但当前 `provider_configs` 和数据库 credential 数量均为 0，尚未完成真实多 key 轮换验收；运行环境仍使用 `.env` 中的单个只读 key。
