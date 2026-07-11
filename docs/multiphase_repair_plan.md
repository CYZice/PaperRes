# 真实处理链路与增量 Evidence

## 运行方式

开发库必须从空 schema 初始化：先备份 PostgreSQL 和 `storage/`，然后执行 `python -m alembic upgrade head`。旧 `ingestion_tasks`、旧解析产物和 fake embedding 不迁移。启动 API 与 worker：

```powershell
cd backend
uvicorn app.main:app --reload
python -m app.worker
```

`.env` 必须使用角色化的 `EMBEDDING_*`、`STRUCTURED_*`、`LLM_*`、`VISION_*`、`RERANK_*` 和 `MINERU_*` 字段；旧 `MODEL_*` 字段会被配置校验拒绝。应用运行时只接受真实 DashScope-compatible provider；缺少任一已启用角色配置会阻止启动。

## 流水线

`POST /api/v1/papers/{paper_id}/operations/{operation}` 只接受 `parse`、`build_evidence`、`embed`。请求入 RQ 队列后，worker 用 task ID 精确执行并回写 `queued/running/succeeded/failed/stale`。

GROBID enrichment 已显式禁用，直到其旧 ORM 写入完成 v1 迁移；前端不会暴露该操作。

Parse 通过真实 MinerU 的 `DocumentIR` 生成 `PaperContent` 和 `parsed/{paper_id}/content_map.json`（v2）。Evidence 只从这两个 canonical 输入建立，字符偏移采用 0-based `[start, end)`；bbox 对外始终是页码 1-based、左上原点的 normalized `[left, top, right, bottom]`。content map 同时保留 MinerU 原始 0–1000 bbox、typed block、caption、布局 metadata 与资产路径。

Evidence 使用 source block ID 和 fingerprint 做 diff：完全未变时跳过；位置变化更新 Evidence 但保留向量；文本变化仅失效对应 representation 的 embedding。`force=true` 强制重新比较；`options.full_rebuild=true` 才会删除整篇派生 Evidence。

Embedding worker 只为 text hash 或模型不匹配的 representation 调用真实 `/embeddings`，按 32 条分批。成功才将论文置为 `embedding_status=ready`。页眉、页脚、页码等版面噪声不会进入 embedding；图、表、公式会注册标准 ResourceAsset 并关联到 Evidence。

## 后续 MinerU-native Structure Enhancer

GROBID 继续禁用。后续结构增强只能消费 MinerU canonical text、content map、MinerU artifacts 与 ResourceAsset，并通过 `MinerUStructureEnhancer` 契约产出 metadata/reference/citation/section/callout/relation 候选。`DocumentIRFusionHook` 只允许补充 metadata，禁止改写任何文本、字符偏移、页码或 bbox。

当前实现采用 MinerU-native 的确定性结构增强：heading/section、References 区域、reference candidate、正文 citation marker 与 figure/table/equation callout 只写入 content-map v2 的结构 metadata，所有结果均保留 canonical anchor。`enrich_multimodal` 是 RQ 任务：figure 只由 MinerU caption、figure label、章节和附近正文形成 representation；table/formula 仅将 MinerU 文本发送到 structured endpoint，禁止 Vision 调用。Agent 调用必须遵循 `evidence/search -> evidence/{id}/content -> packs|citations/ground`，并显式提交 `evidence_ids`。

## 验收

1. 真实 MinerU 与模型后台均出现请求，任务最终为 `succeeded`。
2. `evidence_embeddings` 中仅存在真实模型生成的 1024 维向量。
3. 未变化 Evidence 重跑时无向量请求；文本变化时只为受影响 representation 请求。
4. 前端只在 worker 成功后显示完成，且拒绝非 normalized bbox 的 PDF 高亮。
