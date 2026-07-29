# OpenAlex 免费 PDF 下载 `resolving` 循环故障记录

记录日期：2026-07-27

## 影响范围

当前受影响的是两个 OpenAlex 免费下载采集任务：

| 任务 | 主题 | 线上现象 |
| --- | --- | --- |
| `harvest_9c7f9115445e4dce` | 电池材料与储能 | 有部分 PDF 已入库，但 32 条记录长期停留在 `resolving` |
| `harvest_3d0e7282f7e14b24` | 电池安全、老化与 BMS | 有部分 PDF 已入库，但 32 条记录长期停留在 `resolving` |

截至排查时，两任务合计已有 2,725 条 `staged`。成功文件已确认写入腾讯云 COS，而非仅保存在 worker 本地磁盘：

- Bucket：`gibbs-papers-1334037784`
- Region：`ap-shanghai`
- PDF 对象路径：`corpus/openalex/<OpenAlex Work ID>/paper.pdf`
- 元数据对象路径：`corpus/openalex/<OpenAlex Work ID>/metadata.json`

## 线上症状与证据

1. 两个任务各有 32 条记录反复处于 `resolving`，但其 `attempts=0`、`error_code` 为空、`error_message` 为空。
2. 这些记录的 `delivery_recovery_count` 已达到约 101 至 133，说明维护任务已反复将其重新投递。
3. 相应稳定 RQ job 已不存在于队列、started registry、failed registry 或 job key 中，不能归因于旧 job 卡死。
4. worker 日志持续出现约 0.26 至 0.30 秒即完成的 `run_harvest_download` job，但近一小时没有新的 `staged`、`no_source`、`failed` 等状态变化。
5. 队列和 started registry 均为空，说明 worker 并非没有运行，而是这些任务在进入实际下载前就被当作成功结束。

## 根因判断

这是一个高置信度的投递竞争问题，不是单纯的下载超时、worker 数量不足或 COS 写入故障。

`run_harvest_download()` 之前通过以下方式读取任务记录：

```python
select(HarvestJobItem).where(
    HarvestJobItem.item_id == item_id
).with_for_update(skip_locked=True)
```

调度器将记录更新为 `resolving` 并提交的短暂窗口内，下载 worker 可能无法获得该行锁。由于使用了 `skip_locked=True`，查询会直接返回空，任务随后以 `missing_or_busy` 正常结束；RQ 因此不会重试。记录仍保留在 `resolving`，约 600 秒后维护任务把它恢复为 `pending`，调度器再次投递，形成循环。

该判断与以下组合证据一致：`attempts=0`、极高的恢复次数、下载 job 极短成功结束、没有遗留 RQ job。

## 已完成的修复

本地代码已把下载任务的行锁改为普通 `FOR UPDATE`：

```python
select(HarvestJobItem).where(
    HarvestJobItem.item_id == item_id
).with_for_update()
```

这样当下载任务与调度提交发生竞争时，worker 会短暂等待事务结束，而不会把“暂时被锁定”误判为“任务不存在”。该修改已随提交
`5df1f27 fix(harvest): prevent resolving delivery loop` 进入本地 `main`；截至
2026-07-27，本地 `main` 比 `origin/main` 领先 2 个提交，修复尚未推送，但已通过离线覆盖镜像部署到生产服务器。

同时，本地工作区还包含前一轮下载调度改进：

- `403`、`404`、`410` 归为不可重试，直接结束为无可用免费来源。
- `429`、`5xx` 仍保留为可重试错误。
- `INVALID_PDF`、`UNSAFE_PDF_URL` 保持不可重试。
- 候选来源顺序调整为 OpenAlex 优先、arXiv 补充、CORE 最后。

## 本地测试计划

1. 运行现有后端测试，确认错误分类、来源排序和正常下载路径未回归。
2. 增加或执行并发场景测试：一个数据库会话锁定 `HarvestJobItem`，另一个会话执行 `run_harvest_download()`；验证 worker 等待锁释放后实际调用下载流程，且 `attempts` 增加，不返回 `missing_or_busy`。
3. 使用本地 Redis、数据库和至少两个 harvest worker，创建小批量免费 PDF 任务；验证同一条目不会重复下载，成功项进入 `staged`，不可下载项进入 `no_source`。
4. 对超时、`403/404/410`、`429/5xx`、`INVALID_PDF` 分别验证状态流转与重试次数，确认失败条目不会阻塞后续队列。
5. 本地观察不少于一个维护恢复周期，确认没有记录在 `resolving -> pending -> resolving` 中循环且 `attempts` 始终为 0。

## 2026-07-27 本地复核状态

已完成：

- 运行 `tests/test_harvest_service.py` 与 `tests/test_discovery_service.py`，结果为
  `59 passed in 15.06s`。
- 完整非集成回归结果为 `229 passed, 5 deselected`。
- 隔离的真实 PostgreSQL、Redis 集成回归结果为 `5 passed`。
- 新增真实 PostgreSQL 双会话锁测试：会话 B 在会话 A 持有
  `HarvestJobItem` 行锁时等待；A 提交后 B 进入下载函数，`attempts` 从 0
  增加为 1，不返回 `missing_or_busy`。
- 已有单元测试覆盖 `403/404/410` 不重试、`429/5xx` 可重试、非 PDF 内容拒绝、
  arXiv 优先于 CORE，以及下载任务使用普通 `FOR UPDATE`。
- 已确认修复提交和前一轮受控采集提交均位于本地 `main`。
- 已修复混合存储读取：注册流程按每个 `StagedArtifact.storage_provider`
  选择存储后端，旧 COS 暂存件不会因默认存储切到 T7 而失去读取能力。

尚未完成：

- 按本次“先不真实下载”的要求，尚未执行双 Harvest Worker 小批量真实下载。
- 尚未观察一个完整维护恢复周期。
- 尚未在线上恢复目标任务并确认真实下载后的 `attempts` 和状态迁移。

因此当前结论是：代码修复、真实锁验证和禁用下载状态下的生产部署已经闭环；
真实下载恢复及其运行观察仍需单独授权和验收。

## 2026-07-27 安全部署记录

- 发布标识：`20260727-153855`
- 新后端镜像：`sha256:86467f4bae1b8be7b6a1f28e8a94310e1a1bbded9595d6620d50fc6aa24b0744`
- API、`worker-ingest`、`worker-maintenance`、`worker-remote` 与停止态
  `worker-harvest` 已统一为上述镜像。
- 原 API 镜像已保留为
  `paper_res-api:backup-20260727-153855`，镜像 ID 为
  `sha256:6b5abcfa2517294a615c1e4ca54015b23a5940a3268c2bd87702cd74fa66eff4`。
- 生产配置已设置 `HARVEST_ENABLED=false`、
  `DISCOVERY_STORAGE_PROVIDER=local`。
- 宿主机 `/mnt/T7-Data/literature-kb/downloads` 已映射到容器
  `/storage/downloads`；`friend` 写入探针成功。
- 部署后 T7 下载目录文件数为 0，运行中的 Harvest 进程数为 0。
- 4 个 Harvest 任务均保持 `paused`；条目计数与部署前一致：
  `staged=2727`、`pending=60072`、`resolving=13`。
- 外网 `/health` 返回 200，带有效凭据的 `/api/v1/library/overview`
  返回 200；Harvest 路由因主动禁用返回 503。
- 安全部署当时既有 COS 暂存对象未移动、未删除，数据库引用未切换。

## 2026-07-27 T7 迁移与下载优化

- 2,723 个 COS 暂存对象、共 `7,802,673,178 bytes` 已复制到
  `/mnt/T7-Data/literature-kb/downloads`。
- 每个 PDF 均已核验 magic bytes、大小和 SHA256；metadata JSON 已完成解析校验。
- finalize 结果为 2,723 成功、0 失败、0 `.part` 残留。
- 数据库 `staged_artifacts.storage_provider` 已全部由 `cos` 切换为 `local`。
- COS 源对象未删除；项目盘 staging 暂时保留作为额外回滚副本。
- 已部署 OpenAlex 主候选优先、Unpaywall/arXiv/CORE 懒加载，以及同篇候选
  共享 HTTP Session 的下载优化。
- 优化镜像：
  `sha256:8c3d474c693e50629376c795374dc2ffd86632fdd888f57eb658d43760656131`。
- Harvest 仍为禁用和暂停状态，本轮没有启动新的真实下载。

## 后续恢复下载前要求

恢复下载前，应再次确认 API、`worker-harvest`、`worker-maintenance` 使用同一版本代码。排查中发现 API 容器与 worker 容器的任务文件曾表现不完全一致，后续不能只更新其中一个服务。

得到真实下载授权后，只恢复目标任务中遗留的记录，由调度器重新投递；无需删除已写入 COS 的 PDF 或元数据，也不应重新抓取全部元数据。新下载文件必须进入 T7，不再写入 COS。

## 本次不处理的事项

- 不启用 OpenAlex Content 额度下载。
- 不因本问题盲目缩短全局 PDF 超时。
- 不增加更多 worker 作为本问题的首要修复手段。
- 不删除 COS 对象、任务记录或 RQ 数据。
