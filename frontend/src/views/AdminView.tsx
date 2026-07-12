import { useCallback, useEffect, useState } from "react";

type Props = { base: string };
type Tab = "overview" | "processing" | "queues" | "batches" | "models" | "attempts";
type Role = "embedding" | "structured" | "llm" | "vision" | "rerank";
const ROLES: Role[] = ["embedding", "structured", "llm", "vision", "rerank"];
const DEFAULT_MODELS: Record<Role, string> = {
  embedding: "text-embedding-v4", structured: "qwen-plus", llm: "qwen-plus",
  vision: "qwen-vl-plus", rerank: "qwen3-rerank",
};

export default function AdminView({ base }: Props) {
  const [token, setToken] = useState("");
  const [tab, setTab] = useState<Tab>("overview");
  const [data, setData] = useState<any>({});
  const [selectedBatch, setSelectedBatch] = useState("");
  const [batchItems, setBatchItems] = useState<any[]>([]);
  const [selectedProvider, setSelectedProvider] = useState<any>(null);
  const [keys, setKeys] = useState<any[]>([]);
  const [showProvider, setShowProvider] = useState(false);
  const [retryPreview, setRetryPreview] = useState<any>(null);
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("输入 Admin Token 后连接运维后台。");
  const [form, setForm] = useState({
    role: "embedding" as Role, base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1",
    model: DEFAULT_MODELS.embedding, keys: "",
  });

  const call = useCallback(async (path: string, method = "GET", body?: unknown) => {
    const response = await fetch(`${base.replace(/\/$/, "")}/api/v1/admin${path}`, {
      method,
      headers: { Authorization: `Bearer ${token}`, ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok || result.error) {
      const detail = result.error?.message || result.detail?.message || result.detail || result.error;
      throw new Error(typeof detail === "string" ? detail : `HTTP ${response.status}`);
    }
    return result;
  }, [base, token]);

  const refresh = useCallback(async () => {
    if (!token) return setNotice("请先输入 Admin Token。");
    setBusy("refresh");
    try {
      const [overview, processing, queues, providers, events, attempts] = await Promise.all([
        call("/overview"), call("/processing?page_size=100"), call("/queues"), call("/providers"),
        call("/provider-events?page_size=30"), call("/attempts?page_size=30"),
      ]);
      setData({ overview, processing, queues: queues.items || [], providers: providers.items || [], secretsReady: true, events: events.items || [], attempts: attempts.items || [], batches: overview.recent_batches || [] });
      setNotice("运维数据已更新。");
    } catch (error: any) { setNotice(error.message || "Admin 请求失败。"); }
    finally { setBusy(""); }
  }, [call, token]);

  useEffect(() => {
    if (!token) return;
    void refresh();
    const id = window.setInterval(() => { if (!document.hidden) void refresh(); }, 15000);
    return () => window.clearInterval(id);
  }, [refresh, token]);

  const loadBatch = async (batchId: string) => {
    setSelectedBatch(batchId);
    try { setBatchItems((await call(`/import-batches/${batchId}/items?page_size=100`)).items || []); }
    catch (error: any) { setNotice(error.message); }
  };

  const openProvider = async (provider: any) => {
    setSelectedProvider(provider);
    try { setKeys((await call(`/providers/${provider.role}/keys`)).items || []); }
    catch (error: any) { setNotice(error.message); }
  };

  const manageProvider = async (provider: any) => {
    await openProvider(provider);
    setForm({ role: provider.role, base_url: provider.base_url, model: provider.model, keys: "" });
    setShowProvider(true);
  };

  const saveProvider = async () => {
    const keyLines = form.keys.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
    const submittedKeys = keyLines.map((line, index) => {
      const comma = line.indexOf(",");
      return comma > 0
        ? { alias: line.slice(0, comma).trim(), api_key: line.slice(comma + 1).trim(), weight: 1 }
        : { alias: `key-${index + 1}`, api_key: line, weight: 1 };
    });
    setBusy("provider");
    try {
      await call(`/providers/${form.role}/setup`, "PUT", { provider: "dashscope", base_url: form.base_url, model: form.model, enabled: true, timeout_seconds: form.role === "rerank" ? 2 : 60, max_concurrency: ["embedding", "rerank"].includes(form.role) ? 2 : 1, breaker_threshold: 5, breaker_cooldown_seconds: 60, keys: submittedKeys });
      setShowProvider(false); setForm((value) => ({ ...value, keys: "" }));
      await refresh(); setTab("models"); setNotice(submittedKeys.length ? `模型配置已保存，已接管 ${submittedKeys.length} 把密钥。` : "模型配置已保存。");
    } catch (error: any) { setNotice(error.message); }
    finally { setBusy(""); }
  };

  const testKey = async (credentialId: string) => {
    setBusy(`test-${credentialId}`);
    try {
      const result = await call(`/provider-keys/${credentialId}/test`, "POST");
      setNotice(result.healthy ? `测试通过，耗时 ${result.latency_ms} ms。` : `测试失败${result.status_code ? `，HTTP ${result.status_code}` : ""}。`);
      if (selectedProvider) await openProvider(selectedProvider);
    } catch (error: any) { setNotice(error.message); }
    finally { setBusy(""); }
  };

  const addProviderKey = async (alias: string, apiKey: string) => {
    if (!selectedProvider) return;
    setBusy("keys");
    try {
      await call(`/providers/${selectedProvider.role}/keys`, "POST", { alias, api_key: apiKey, weight: 1 });
      await openProvider(selectedProvider);
      await refresh();
      setNotice("密钥已加入控制台密钥池。");
    } catch (error: any) { setNotice(error.message); }
    finally { setBusy(""); }
  };

  const toggleKey = async (item: any) => {
    try { await call(`/provider-keys/${item.credential_id}/${item.status === "active" ? "disable" : "enable"}`, "POST"); await openProvider(selectedProvider); await refresh(); }
    catch (error: any) { setNotice(error.message); }
  };

  const queueAction = async (name: string, paused: boolean) => {
    if (!paused && !window.confirm(`暂停 ${name} 的新任务？运行中的任务会继续。`)) return;
    try { await call(`/queues/${name}/${paused ? "resume" : "pause"}`, "POST"); await refresh(); }
    catch (error: any) { setNotice(error.message); }
  };

  const taskAction = async (id: string, action: "retry" | "cancel" | "reconcile") => {
    if (action === "cancel" && !window.confirm(`取消任务 ${id}？`)) return;
    setBusy(`${action}-${id}`);
    try {
      const result = await call(`/tasks/${id}/${action}`, "POST");
      setNotice(action === "reconcile" ? `已完成任务核对：恢复 ${result.recovered?.length || 0} 个失联任务。` : `任务 ${id} 已${action === "retry" ? "创建新的完整处理流程" : "取消"}。`);
      if (selectedBatch) await loadBatch(selectedBatch);
      await refresh();
    }
    catch (error: any) { setNotice(error.message); }
    finally { setBusy(""); }
  };

  const retryInterrupted = async (dryRun: boolean, includeNonRetryable = false) => {
    if (!dryRun && !window.confirm(`重试 ${retryPreview?.retry_count || 0} 个失败或中断任务？运行中的任务不会受影响。`)) return;
    setBusy("bulk-retry");
    try {
      const result = await call("/tasks/retry-failed", "POST", { dry_run: dryRun, include_non_retryable: includeNonRetryable, confirm: !dryRun && includeNonRetryable });
      setRetryPreview(result);
      setNotice(dryRun
        ? `可重试 ${result.retry_count} 个任务；跳过 ${result.skipped_active_count} 个已有活跃任务。`
        : `已创建 ${result.retry_count} 个完整处理流程；恢复 ${result.recovered_task_ids?.length || 0} 个失联任务。`);
      if (!dryRun) await refresh();
    } catch (error: any) { setNotice(error.message); }
    finally { setBusy(""); }
  };

  const metrics = data.overview?.provider_24h || {};
  const tabLabels: Record<Tab, string> = { overview: "总览", processing: "处理任务", queues: "队列与 Worker", batches: "导入记录", models: "模型与密钥", attempts: "调用审计" };
  return <section className="page admin-page">
    <div className="admin-heading"><div><p className="eyebrow">OPERATIONS CONTROL</p><h2>开发者管理后台</h2></div><div className="admin-auth"><input type="password" value={token} onChange={(event) => setToken(event.target.value)} placeholder="管理员令牌" /><button className="primary" disabled={!token || busy === "refresh"} onClick={refresh}>{busy === "refresh" ? "连接中…" : "连接并刷新"}</button></div></div>
    <div className={`admin-notice ${data.secretsReady === false ? "warning" : ""}`}>{notice}</div>
    <nav className="admin-tabs">{(["overview", "processing", "models", "queues", "batches", "attempts"] as Tab[]).map((item) => <button key={item} className={tab === item ? "active" : ""} onClick={() => setTab(item)}>{tabLabels[item]}</button>)}</nav>
    {tab === "overview" && <div className="admin-stack"><div className="admin-metrics"><Metric label="AI Ready" value={data.processing?.counts?.succeeded || 0} /><Metric label="处理中" value={(data.processing?.counts?.queued || 0) + (data.processing?.counts?.running || 0)} /><Metric label="失败" value={(data.processing?.counts?.failed || 0) + (data.processing?.counts?.interrupted || 0)} /><Metric label="健康 Worker" value={(data.overview?.workers || []).filter((item: any) => item.healthy).length} /></div><Band title="失败流程重试"><div className="admin-row"><p>{retryPreview ? `当前失败 ${retryPreview.candidate_count} 篇；本次可重试 ${retryPreview.retry_count} 篇；历史任务已排除 ${retryPreview.historical_task_count} 条。` : "外部暂态错误可一键重试；数据或配置错误需修复原因后，再确认全部重试。"}</p><span className="admin-actions"><button className="secondary" disabled={busy === "bulk-retry"} onClick={() => retryInterrupted(true)}>预览外部失败</button>{retryPreview?.retry_count > 0 && !retryPreview.include_non_retryable && <button className="primary" disabled={busy === "bulk-retry"} onClick={() => retryInterrupted(false)}>重试外部失败</button>}<button className="secondary" disabled={busy === "bulk-retry"} onClick={() => retryInterrupted(true, true)}>预览全部失败</button></span></div>{retryPreview && <Table headers={["论文", "阶段", "错误", "可重试", "原因"]} rows={(retryPreview.items || []).map((item: any) => [item.title || item.paper_id, processStage(item.stage), item.error_code || "-", item.selected ? "是" : "否", item.reason])} />}</Band><Band title="Provider 错误统计"><div className="admin-bars">{Object.entries(metrics.errors || {}).map(([name, count]: any) => <div key={name}><span>{name}</span><i style={{ width: `${Math.min(100, Number(count) * 8)}%` }} /><b>{count}</b></div>)}</div></Band></div>}
    {tab === "processing" && <div className="admin-stack"><Band title="当前论文处理"><div className="admin-row"><p>每篇论文只显示最新完整流程。失败项保留错误与重试入口；批次导入历史不会覆盖这里的状态。</p><span className="admin-actions">{retryPreview?.include_non_retryable && retryPreview.retry_count > 0 && <button className="primary" disabled={busy === "bulk-retry"} onClick={() => retryInterrupted(false, true)}>重试全部失败</button>}<button className="secondary" disabled={busy === "bulk-retry"} onClick={() => retryInterrupted(true, true)}>刷新失败预览</button></span></div><Table headers={["论文", "状态", "阶段", "进度", "尝试", "错误", "更新时间", "操作"]} rows={(data.processing?.items || []).map((item: any) => [<span><b>{item.title || item.paper_id}</b><small>{item.paper_id}</small></span>, processStatus(item.status), processStage(item.stage), `${Math.round((item.progress || 0) * 100)}%`, `${item.attempt || 0}/${item.max_attempts || "-"}`, item.error_code || (item.error_message ? item.error_message.slice(0, 90) : "-"), item.updated_at, item.manual_retryable ? <button className="secondary" disabled={busy === `retry-${item.task_id}`} onClick={() => taskAction(item.task_id, "retry")}>重新处理</button> : "-"])} /></Band></div>}
    {tab === "models" && <div className="admin-stack"><div className="admin-row"><div><h3>模型类型与密钥</h3><p className="muted">每个类型独立配置 Base URL、模型和控制台密钥池。接管后只使用控制台可见密钥；环境变量密钥仅作为未接管类型的单把配置。</p></div><button className="primary" onClick={() => { setSelectedProvider(null); setKeys([]); setForm({ role: "embedding", base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1", model: DEFAULT_MODELS.embedding, keys: "" }); setShowProvider(true); }}>+ 配置类型</button></div><Table headers={["类型", "模型", "Base URL", "密钥来源", "密钥数量", "状态", "操作"]} rows={(data.providers || []).map((item: any) => [item.role, item.model, item.base_url, item.source === "env" ? "环境变量单密钥（不可查看）" : "控制台密钥池", item.source === "env" ? (item.env_key_configured ? "1 把" : "未配置") : `${item.key_count} 把`, item.enabled ? "已启用" : "已停用", <button className="secondary" onClick={() => manageProvider(item)}>管理</button>])} /></div>}
    {tab === "queues" && <div className="admin-stack"><Band title="队列状态"><Table headers={["队列", "用途", "排队", "执行中", "延迟重试", "失败作业", "控制"]} rows={(data.queues || []).map((item: any) => [item.name, item.name === "literature-ingest" ? "论文自动处理" : item.name === "literature-interactive" ? "检索与引用工作流" : "系统维护", item.queued, item.started, item.scheduled, item.failed, <button className="secondary" onClick={() => queueAction(item.name, item.paused)}>{item.paused ? "恢复" : "暂停"}</button>])} /></Band><Band title="Worker"><p className="muted">仅展示有近期心跳的 worker；stale 记录是重启后遗留的 Redis 心跳，不代表正在运行的任务。</p><Table headers={["角色", "状态", "队列", "最后心跳"]} rows={(data.overview?.workers || []).filter((item: any) => item.healthy).map((item: any) => [item.queues?.includes("literature-ingest") ? "论文处理" : item.queues?.includes("literature-interactive") ? "交互工作流" : "系统维护", item.state === "idle" ? "空闲" : item.state, item.queues?.join(", "), item.last_heartbeat || "-"])} /></Band></div>}
    {tab === "batches" && <div className="admin-stack"><Band title="导入记录"><Table headers={["批次", "状态", "导入进度", "失败数", "更新时间", "查看"]} rows={(data.batches || []).map((item: any) => [item.batch_id, processStatus(item.status), `${item.completed_items}/${item.total_items}`, item.failed_items, item.updated_at, <button className="secondary" onClick={() => loadBatch(item.batch_id)}>打开</button>])} /></Band>{selectedBatch && <Band title={`批次项目 · ${selectedBatch}`}><Table headers={["来源", "状态", "阶段", "尝试", "错误", "操作"]} rows={batchItems.map((item: any) => [item.source_key, processStatus(item.status), processStage(item.stage), item.queue?.attempt ?? item.attempts, item.queue?.error_code || item.error_message || "-", item.task_id ? <TaskActions item={item} run={taskAction} /> : "-"])} /></Band>}</div>}
    {tab === "attempts" && <div className="admin-stack"><Band title="处理尝试审计"><Table headers={["对象", "次数", "阶段", "状态", "错误", "开始时间"]} rows={(data.attempts || []).map((item: any) => [item.owner_id, item.attempt, item.stage, item.status, item.error_code || "-", item.started_at])} /></Band><Band title="Provider 调用审计"><Table headers={["类型", "操作", "状态", "错误", "耗时", "时间"]} rows={(data.events || []).map((item: any) => [item.role, item.operation, item.status, item.error_code || "-", `${item.latency_ms} ms`, item.created_at])} /></Band></div>}
    {showProvider && <ProviderModal form={form} setForm={setForm} provider={selectedProvider} keys={keys} busy={busy} close={() => setShowProvider(false)} save={saveProvider} addKey={addProviderKey} testKey={testKey} toggleKey={toggleKey} />}
  </section>;
}

function ProviderModal({ form, setForm, provider, keys, busy, close, save, addKey, testKey, toggleKey }: any) {
  const requiresInitialKey = !provider || provider.source === "env";
  return <div className="modal-layer"><section className="channel-modal"><header><div><p className="eyebrow">模型配置</p><h2>{provider ? `管理 ${provider.role}` : "配置模型类型"}</h2></div><button className="icon" onClick={close}>×</button></header><div className="channel-grid"><label>类型<select disabled={Boolean(provider)} value={form.role} onChange={(event) => { const role = event.target.value as Role; setForm({ ...form, role, model: DEFAULT_MODELS[role] }); }}>{ROLES.map((role) => <option key={role}>{role}</option>)}</select></label><label className="wide">Base URL<input value={form.base_url} onChange={(event) => setForm({ ...form, base_url: event.target.value })} /></label><label className="wide">模型<input value={form.model} onChange={(event) => setForm({ ...form, model: event.target.value })} /></label></div>{provider?.source === "env" && <p className="inline-note">当前是环境变量单密钥：无法查看、统计或逐把检测。保存至少一把密钥后，将由控制台独占接管此类型。</p>}{requiresInitialKey && <label className="field">接管 API 密钥（每行一个；也可使用“别名,key”）<textarea rows={4} value={form.keys} onChange={(event) => setForm({ ...form, keys: event.target.value })} placeholder={'primary,sk-key-one\nbackup,sk-key-two'} /></label>}{provider?.source === "database" && <ProviderKeys provider={provider} keys={keys} busy={busy} add={addKey} test={testKey} toggle={toggleKey} />}<footer><button className="secondary" onClick={close}>取消</button><button className="primary" disabled={busy === "provider" || !form.base_url || !form.model || (requiresInitialKey && !form.keys.trim())} onClick={save}>{busy === "provider" ? "保存中…" : requiresInitialKey ? "接管并保存" : "保存配置"}</button></footer></section></div>;
}

function ProviderKeys({ provider, keys, busy, add, test, toggle }: any) {
  const [adding, setAdding] = useState(false);
  const [alias, setAlias] = useState("");
  const [apiKey, setApiKey] = useState("");
  const submit = async () => { if (!alias.trim() || !apiKey.trim()) return; await add(alias.trim(), apiKey.trim()); setAlias(""); setApiKey(""); setAdding(false); };
  return <section className="admin-band"><div className="key-pool-heading"><h3>{provider.role} · 控制台密钥池</h3><button className="icon" title="添加密钥" onClick={() => setAdding((value) => !value)}>+</button></div><Table headers={["别名", "密钥后缀", "状态", "健康", "调用成功/总数", "最近成功", "最近错误", "冷却至", "操作"]} rows={keys.map((item: any) => [item.alias, `••••${item.key_suffix}`, item.status === "active" ? "启用" : "停用", healthLabel(item.health), `${item.calls?.success || 0}/${item.calls?.total || 0}`, formatTime(item.last_success_at), item.last_error_code || "-", formatTime(item.cooldown_until), <span className="admin-actions"><button className="secondary" disabled={busy === `test-${item.credential_id}`} onClick={() => test(item.credential_id)}>检测</button><button className="secondary" onClick={() => toggle(item)}>{item.status === "active" ? "停用" : "启用"}</button></span>])} />{adding && <div className="key-pool-add"><input autoFocus placeholder="密钥别名" value={alias} onChange={(event) => setAlias(event.target.value)} /><input type="password" placeholder="API key" value={apiKey} onChange={(event) => setApiKey(event.target.value)} /><button className="secondary" onClick={() => setAdding(false)}>取消</button><button className="primary" disabled={!alias.trim() || !apiKey.trim() || busy === "keys"} onClick={submit}>{busy === "keys" ? "添加中…" : "添加"}</button></div>}</section>;
}

function ChannelModal({ form, setForm, busy, close, save }: any) {
  const toggleRole = (role: Role) => setForm({ ...form, roles: form.roles.includes(role) ? form.roles.filter((item: Role) => item !== role) : [...form.roles, role] });
  return <div className="modal-layer"><section className="channel-modal"><header><div><p className="eyebrow">NEW PROVIDER CHANNEL</p><h2>添加渠道</h2></div><button className="icon" onClick={close}>×</button></header><div className="channel-grid"><label>渠道名称<input value={form.name} onChange={(event) => setForm({ ...form, name: event.target.value })} /></label><label>Provider<select value={form.provider} onChange={(event) => setForm({ ...form, provider: event.target.value })}><option value="dashscope">DashScope</option></select></label><label className="wide">Base URL<input value={form.base_url} onChange={(event) => setForm({ ...form, base_url: event.target.value })} /></label></div><div className="role-editor"><h3>能力与模型</h3>{ROLES.map((role) => <div key={role}><label><input type="checkbox" checked={form.roles.includes(role)} onChange={() => toggleRole(role)} />{role}</label><input disabled={!form.roles.includes(role)} value={form.models[role]} onChange={(event) => setForm({ ...form, models: { ...form.models, [role]: event.target.value } })} /></div>)}</div><label className="field">API key（每行一个；也可使用“别名,key”）<textarea rows={6} value={form.keys} onChange={(event) => setForm({ ...form, keys: event.target.value })} placeholder={'sk-key-one\nbackup,sk-key-two'} /></label><footer><button className="secondary" onClick={close}>取消</button><button className="primary" disabled={busy || !form.name || !form.base_url || !form.roles.length || !form.keys.trim()} onClick={save}>{busy ? "保存中…" : "创建渠道"}</button></footer></section></div>;
}

function ChannelKeys({ channel, keys, busy, add, test, toggle }: any) {
  const [text, setText] = useState("");
  const [role, setRole] = useState(channel.roles.find((item: any) => item.role !== "vision")?.role || "embedding");
  return <Band title={`${channel.name} · API key 池`}><Table headers={["Alias", "Key", "State", "Failures", "Cooldown", "Actions"]} rows={keys.map((item: any) => [item.alias, `••••${item.key_suffix}`, item.status, item.consecutive_failures, item.cooldown_until || "-", <span className="admin-actions"><select value={role} onChange={(event) => setRole(event.target.value)}>{channel.roles.filter((entry: any) => entry.role !== "vision").map((entry: any) => <option key={entry.role}>{entry.role}</option>)}</select><button className="secondary" disabled={busy === `test-${item.credential_id}`} onClick={() => test(item.credential_id, role)}>Test</button><button className="secondary" onClick={() => toggle(item)}>{item.status === "active" ? "Disable" : "Enable"}</button></span>])} /><div className="inline-key-add"><textarea rows={3} value={text} onChange={(event) => setText(event.target.value)} placeholder="每行一个 key；可写 别名,key" /><button className="primary" disabled={!text.trim() || busy === "keys"} onClick={async () => { await add(text); setText(""); }}>添加 key</button></div></Band>;
}

function Metric({ label, value }: { label: string; value: string | number }) { return <div><span>{label}</span><strong>{value}</strong></div>; }
function Band({ title, children }: { title: string; children: any }) { return <section className="admin-band"><h3>{title}</h3>{children}</section>; }
function Table({ headers, rows }: { headers: string[]; rows: any[][] }) { return <div className="admin-table" style={{ "--cols": headers.length } as any}><div className="admin-tr admin-th">{headers.map((header) => <b key={header}>{header}</b>)}</div>{rows.map((row, index) => <div className="admin-tr" key={index}>{row.map((value, cell) => <span key={cell}>{value ?? "-"}</span>)}</div>)}</div>; }
function healthLabel(value: string | undefined) { return ({ healthy: "健康", unverified: "未检测", unhealthy: "异常", cooldown: "冷却中", disabled: "已停用" } as Record<string, string>)[value || ""] || value || "-"; }
function formatTime(value: string | undefined) { return value ? new Date(value).toLocaleString() : "-"; }
function processStatus(value: string | undefined) { return ({ queued: "排队中", running: "处理中", retrying: "等待重试", succeeded: "已完成", failed: "失败", interrupted: "已中断", superseded: "已替代", cancelled: "已取消" } as Record<string, string>)[value || ""] || value || "-"; }
function processStage(value: string | undefined) { return ({ parsing: "解析", evidence: "构建证据", multimodal: "资源上下文", embedding: "向量化", indexing: "建立索引", queued: "等待", succeeded: "完成", failed: "失败", interrupted: "已中断", superseded: "已替代" } as Record<string, string>)[value || ""] || value || "-"; }
function TaskActions({ item, run }: { item: any; run: (id: string, action: "retry" | "cancel" | "reconcile") => Promise<void> }) { if (item.status === "succeeded") return <>-</>; return <span className="admin-actions"><button className="secondary" onClick={() => run(item.task_id, "reconcile")}>核对状态</button>{item.status === "failed" ? <button className="secondary" onClick={() => run(item.task_id, "retry")}>重新处理</button> : <button className="danger" onClick={() => run(item.task_id, "cancel")}>取消</button>}</span>; }
