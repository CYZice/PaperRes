import { useCallback, useEffect, useState } from "react";

type Props = { base: string };
type Tab = "overview" | "queues" | "batches" | "providers" | "keys" | "attempts";

export default function AdminView({ base }: Props) {
  const [token, setToken] = useState("");
  const [tab, setTab] = useState<Tab>("overview");
  const [data, setData] = useState<any>({});
  const [role, setRole] = useState("embedding");
  const [keys, setKeys] = useState<any[]>([]);
  const [selectedBatch, setSelectedBatch] = useState("");
  const [batchItems, setBatchItems] = useState<any[]>([]);
  const [notice, setNotice] = useState("Enter the admin token to load operational data.");
  const [keyForm, setKeyForm] = useState({ alias: "", api_key: "", weight: 1 });
  const [providerForm, setProviderForm] = useState<any>({ base_url: "", model: "", timeout_seconds: 60, max_concurrency: 1, provider: "dashscope", enabled: true, rpm_limit: null, tpm_limit: null, breaker_threshold: 5, breaker_cooldown_seconds: 60 });

  const call = useCallback(async (path: string, method = "GET", body?: unknown) => {
    const response = await fetch(`${base.replace(/\/$/, "")}/api/v1/admin${path}`, {
      method,
      headers: { Authorization: `Bearer ${token}`, ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok || result.error) throw new Error(result.error?.message || result.detail || result.error || `HTTP ${response.status}`);
    return result;
  }, [base, token]);

  const refresh = useCallback(async () => {
    if (!token) return;
    try {
      const [overview, queues, providers, events, attempts] = await Promise.all([
        call("/overview"), call("/queues"), call("/providers"), call("/provider-events?page_size=30"), call("/attempts?page_size=30"),
      ]);
      setData({ overview, queues: queues.items || [], providers: providers.items || [], events: events.items || [], attempts: attempts.items || [], batches: overview.recent_batches || [] });
      if (!selectedBatch && overview.recent_batches?.length) setSelectedBatch(overview.recent_batches[0].batch_id);
      setNotice("Operational data is current.");
    } catch (error: any) { setNotice(error?.message || "Admin request failed."); }
  }, [call, selectedBatch, token]);

  const loadKeys = useCallback(async () => {
    if (!token) return;
    try { setKeys((await call(`/providers/${role}/keys`)).items || []); }
    catch (error: any) { setNotice(error?.message || "Key list failed."); }
  }, [call, role, token]);

  const loadBatch = useCallback(async () => {
    if (!token || !selectedBatch) return;
    try { setBatchItems((await call(`/import-batches/${selectedBatch}/items?page_size=100`)).items || []); }
    catch (error: any) { setNotice(error?.message || "Batch items failed."); }
  }, [call, selectedBatch, token]);

  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => { void loadKeys(); }, [loadKeys]);
  useEffect(() => { void loadBatch(); }, [loadBatch]);
  useEffect(() => { const current = (data.providers || []).find((item: any) => item.role === role); if (current) setProviderForm((value: any) => ({ ...value, ...current })); }, [data.providers, role]);

  const queueAction = async (name: string, action: "pause" | "resume") => { if (action === "pause" && !window.confirm(`Pause queued work in ${name}? Running jobs will continue.`)) return; await call(`/queues/${name}/${action}`, "POST"); await refresh(); };
  const toggleKey = async (id: string, enabled: boolean) => { if (!enabled && !window.confirm("Disable this provider credential?")) return; await call(`/provider-keys/${id}/${enabled ? "enable" : "disable"}`, "POST"); await loadKeys(); };
  const testKey = async (id: string) => { const result = await call(`/provider-keys/${id}/test`, "POST"); setNotice(result.healthy ? `Credential test passed in ${result.latency_ms} ms.` : `Credential test failed${result.status_code ? ` (HTTP ${result.status_code})` : ""}.`); };
  const taskAction = async (id: string, action: "retry" | "cancel" | "reconcile") => { if (action === "cancel" && !window.confirm(`Cancel task ${id}?`)) return; await call(`/tasks/${id}/${action}`, "POST"); await loadBatch(); await refresh(); };
  const addKey = async () => { await call(`/providers/${role}/keys`, "POST", keyForm); setKeyForm({ alias: "", api_key: "", weight: 1 }); await loadKeys(); };
  const saveProvider = async () => { const body = { provider: providerForm.provider, base_url: providerForm.base_url, model: providerForm.model, enabled: providerForm.enabled, timeout_seconds: Number(providerForm.timeout_seconds), max_concurrency: Number(providerForm.max_concurrency), rpm_limit: providerForm.rpm_limit ? Number(providerForm.rpm_limit) : null, tpm_limit: providerForm.tpm_limit ? Number(providerForm.tpm_limit) : null, breaker_threshold: Number(providerForm.breaker_threshold || 5), breaker_cooldown_seconds: Number(providerForm.breaker_cooldown_seconds || 60) }; await call(`/providers/${role}`, "PATCH", body); await refresh(); };
  const metrics = data.overview?.provider_24h || {};

  return <section className="page admin-page">
    <div className="admin-heading"><div><p className="eyebrow">OPERATIONS CONTROL</p><h2>Developer administration</h2></div><div className="admin-auth"><input type="password" value={token} onChange={(event) => setToken(event.target.value)} placeholder="Admin token" /><button className="primary" onClick={refresh}>Refresh</button></div></div>
    <div className="admin-notice">{notice}</div>
    <nav className="admin-tabs">{(["overview", "queues", "batches", "providers", "keys", "attempts"] as Tab[]).map((item) => <button key={item} className={tab === item ? "active" : ""} onClick={() => setTab(item)}>{item}</button>)}</nav>
    {tab === "overview" && <div className="admin-stack"><div className="admin-metrics"><Metric label="Provider calls / 24h" value={metrics.calls || 0} /><Metric label="Successful" value={metrics.success || 0} /><Metric label="p95 latency" value={`${metrics.p95_ms || 0} ms`} /><Metric label="Healthy workers" value={(data.overview?.workers || []).filter((item: any) => item.healthy).length} /></div><Band title="Provider errors"><div className="admin-bars">{Object.entries(metrics.errors || {}).map(([name, count]: any) => <div key={name}><span>{name}</span><i style={{ width: `${Math.min(100, Number(count) * 8)}%` }} /><b>{count}</b></div>)}{!Object.keys(metrics.errors || {}).length && <p>No provider errors in the current window.</p>}</div></Band><Band title="Workers"><Table headers={["Worker", "Health", "State", "Queues", "Heartbeat"]} rows={(data.overview?.workers || []).map((item: any) => [item.name, item.healthy ? "healthy" : "stale", item.state, item.queues?.join(", "), item.last_heartbeat || "-"])} /></Band></div>}
    {tab === "queues" && <Band title="Queue state"><Table headers={["Queue", "Queued", "Started", "Scheduled", "Failed", "Control"]} rows={(data.queues || []).map((item: any) => [item.name, item.queued, item.started, item.scheduled, item.failed, <button className="secondary" onClick={() => queueAction(item.name, item.paused ? "resume" : "pause")}>{item.paused ? "Resume" : "Pause"}</button>])} /></Band>}
    {tab === "batches" && <div className="admin-stack"><Band title="Import batches"><Table headers={["Batch", "State", "Progress", "Failed", "Updated", "Inspect"]} rows={(data.batches || []).map((item: any) => [item.batch_id, item.status, `${item.completed_items}/${item.total_items}`, item.failed_items, item.updated_at, <button className="secondary" onClick={() => setSelectedBatch(item.batch_id)}>Open</button>])} /></Band>{selectedBatch && <Band title={`Batch items · ${selectedBatch}`}><Table headers={["Source", "State", "Stage", "Attempt", "Next retry", "Error", "Actions"]} rows={batchItems.map((item: any) => [item.source_key, item.status, item.stage || "-", item.queue?.attempt ?? item.attempts, item.queue?.next_retry_at || "-", item.queue?.error_code || item.error_message || "-", item.task_id ? <TaskActions item={item} run={taskAction} /> : "-"])} /></Band>}</div>}
    {tab === "providers" && <div className="admin-stack"><Band title="Provider configuration"><Table headers={["Role", "Source", "Provider", "Model", "Timeout", "Concurrency", "Circuit"]} rows={(data.providers || []).map((item: any) => [item.role, item.source, item.provider, item.model, `${item.timeout_seconds}s`, item.max_concurrency, item.breaker_open ? "open" : "closed"])} /></Band><section className="admin-band provider-form"><h3>Edit provider</h3><select value={role} onChange={(event) => setRole(event.target.value)}>{["embedding", "structured", "llm", "vision", "rerank"].map((item) => <option key={item}>{item}</option>)}</select><input value={providerForm.base_url || ""} onChange={(event) => setProviderForm({ ...providerForm, base_url: event.target.value })} placeholder="Base URL" /><input value={providerForm.model || ""} onChange={(event) => setProviderForm({ ...providerForm, model: event.target.value })} placeholder="Model" /><input type="number" value={providerForm.timeout_seconds} onChange={(event) => setProviderForm({ ...providerForm, timeout_seconds: event.target.value })} title="Timeout seconds" /><input type="number" value={providerForm.max_concurrency} onChange={(event) => setProviderForm({ ...providerForm, max_concurrency: event.target.value })} title="Concurrency" /><input type="number" value={providerForm.rpm_limit || ""} onChange={(event) => setProviderForm({ ...providerForm, rpm_limit: event.target.value })} placeholder="RPM optional" /><input type="number" value={providerForm.tpm_limit || ""} onChange={(event) => setProviderForm({ ...providerForm, tpm_limit: event.target.value })} placeholder="TPM optional" /><input type="number" value={providerForm.breaker_threshold || 5} onChange={(event) => setProviderForm({ ...providerForm, breaker_threshold: event.target.value })} title="Breaker threshold" /><input type="number" value={providerForm.breaker_cooldown_seconds || 60} onChange={(event) => setProviderForm({ ...providerForm, breaker_cooldown_seconds: event.target.value })} title="Breaker cooldown" /><button className="primary" disabled={!providerForm.base_url || !providerForm.model} onClick={saveProvider}>Save provider</button></section></div>}
    {tab === "keys" && <div className="admin-stack"><Band title="API key pool"><div className="admin-row"><select value={role} onChange={(event) => setRole(event.target.value)}>{["embedding", "structured", "llm", "vision", "rerank"].map((item) => <option key={item}>{item}</option>)}</select></div><Table headers={["Alias", "Key", "State", "Failures", "Cooldown", "Actions"]} rows={keys.map((item) => [item.alias, `••••${item.key_suffix}`, item.status, item.consecutive_failures, item.cooldown_until || "-", <span className="admin-actions"><button className="secondary" onClick={() => testKey(item.credential_id)}>Test</button><button className="secondary" onClick={() => toggleKey(item.credential_id, item.status !== "active")}>{item.status === "active" ? "Disable" : "Enable"}</button></span>])} /></Band><section className="admin-band key-form"><h3>Add credential</h3><input value={keyForm.alias} onChange={(event) => setKeyForm({ ...keyForm, alias: event.target.value })} placeholder="Alias" /><input type="password" value={keyForm.api_key} onChange={(event) => setKeyForm({ ...keyForm, api_key: event.target.value })} placeholder="API key" /><input type="number" min="0.1" step="0.1" value={keyForm.weight} onChange={(event) => setKeyForm({ ...keyForm, weight: Number(event.target.value) })} /><button className="primary" disabled={!keyForm.alias || !keyForm.api_key} onClick={addKey}>Add key</button></section></div>}
    {tab === "attempts" && <div className="admin-stack"><Band title="Execution attempts"><Table headers={["Owner", "Attempt", "Stage", "State", "Error", "Started"]} rows={(data.attempts || []).map((item: any) => [item.owner_id, item.attempt, item.stage, item.status, item.error_code || "-", item.started_at])} /></Band><Band title="Provider events"><Table headers={["Role", "Operation", "State", "Error", "Latency", "Time"]} rows={(data.events || []).map((item: any) => [item.role, item.operation, item.status, item.error_code || "-", `${item.latency_ms} ms`, item.created_at])} /></Band></div>}
  </section>;
}

function Metric({ label, value }: { label: string; value: string | number }) { return <div><span>{label}</span><strong>{value}</strong></div>; }
function Band({ title, children }: { title: string; children: any }) { return <section className="admin-band"><h3>{title}</h3>{children}</section>; }
function Table({ headers, rows }: { headers: string[]; rows: any[][] }) { return <div className="admin-table" style={{ "--cols": headers.length } as any}><div className="admin-tr admin-th">{headers.map((header) => <b key={header}>{header}</b>)}</div>{rows.map((row, index) => <div className="admin-tr" key={index}>{row.map((value, cell) => <span key={cell}>{value ?? "-"}</span>)}</div>)}</div>; }
function TaskActions({ item, run }: { item: any; run: (id: string, action: "retry" | "cancel" | "reconcile") => Promise<void> }) {
  if (item.status === "succeeded") return <>-</>;
  return <span className="admin-actions"><button className="secondary" onClick={() => run(item.task_id, "reconcile")}>Reconcile</button>{item.status === "failed" ? <button className="secondary" onClick={() => run(item.task_id, "retry")}>Retry</button> : <button className="danger" onClick={() => run(item.task_id, "cancel")}>Cancel</button>}</span>;
}
