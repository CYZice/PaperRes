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

## 已完成的本地修复

本地代码已把下载任务的行锁改为普通 `FOR UPDATE`：

```python
select(HarvestJobItem).where(
    HarvestJobItem.item_id == item_id
).with_for_update()
```

这样当下载任务与调度提交发生竞争时，worker 会短暂等待事务结束，而不会把“暂时被锁定”误判为“任务不存在”。该修改目前仅在本地工作区，尚未提交、尚未部署。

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

## 后续上线前要求

本次修复上线时，应确保 API、`worker-harvest`、`worker-maintenance` 使用同一版本代码后再恢复任务。排查中发现 API 容器与 worker 容器的任务文件表现不完全一致，后续不能只更新其中一个服务。

上线后只恢复目标任务中停留在 `resolving` 的记录，由调度器重新投递；无需删除已写入 COS 的 PDF 或元数据，也不应重新抓取全部元数据。

## 本次不处理的事项

- 不启用 OpenAlex Content 额度下载。
- 不因本问题盲目缩短全局 PDF 超时。
- 不增加更多 worker 作为本问题的首要修复手段。
- 不删除 COS 对象、任务记录或 RQ 数据。
