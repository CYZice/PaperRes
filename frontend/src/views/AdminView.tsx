import { useCallback, useState } from "react";

type Props = { base: string };
type Tab = "overview" | "queues" | "batches" | "channels" | "attempts";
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
  const [selectedChannel, setSelectedChannel] = useState<any>(null);
  const [keys, setKeys] = useState<any[]>([]);
  const [showChannel, setShowChannel] = useState(false);
  const [repairScan, setRepairScan] = useState<any>(null);
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("输入 Admin Token 后连接运维后台。");
  const [form, setForm] = useState({
    name: "DashScope", provider: "dashscope", base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1",
    roles: ["embedding", "structured", "llm", "rerank"] as Role[], models: { ...DEFAULT_MODELS }, keys: "",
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
      const [overview, queues, channels, events, attempts] = await Promise.all([
        call("/overview"), call("/queues"), call("/provider-channels"),
        call("/provider-events?page_size=30"), call("/attempts?page_size=30"),
      ]);
      setData({ overview, queues: queues.items || [], channels: channels.items || [], secretsReady: channels.secrets_ready, events: events.items || [], attempts: attempts.items || [], batches: overview.recent_batches || [] });
      setNotice(channels.secrets_ready ? "运维数据已更新。" : "尚未配置 ADMIN_SECRETS_MASTER_KEY，当前不能保存 API key。");
    } catch (error: any) { setNotice(error.message || "Admin 请求失败。"); }
    finally { setBusy(""); }
  }, [call, token]);

  const loadBatch = async (batchId: string) => {
    setSelectedBatch(batchId);
    try { setBatchItems((await call(`/import-batches/${batchId}/items?page_size=100`)).items || []); }
    catch (error: any) { setNotice(error.message); }
  };

  const openChannel = async (channel: any) => {
    setSelectedChannel(channel);
    setKeys((await call(`/provider-channels/${channel.channel_id}/keys`)).items || []);
  };

  const createChannel = async () => {
    const keyLines = form.keys.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
    const keys = keyLines.map((line, index) => {
      const comma = line.indexOf(",");
      return comma > 0
        ? { alias: line.slice(0, comma).trim(), api_key: line.slice(comma + 1).trim(), weight: 1 }
        : { alias: `key-${index + 1}`, api_key: line, weight: 1 };
    });
    setBusy("channel");
    try {
      await call("/provider-channels", "POST", {
        name: form.name, provider: form.provider, base_url: form.base_url, enabled: true,
        roles: form.roles.map((role) => ({ role, model: form.models[role], enabled: true, timeout_seconds: role === "rerank" ? 2 : 60, max_concurrency: ["embedding", "rerank"].includes(role) ? 2 : 1 })),
        keys,
      });
      setShowChannel(false); setForm((value) => ({ ...value, keys: "" }));
      await refresh(); setTab("channels"); setNotice("渠道和 key 池已创建。");
    } catch (error: any) { setNotice(error.message); }
    finally { setBusy(""); }
  };

  const addKeys = async (text: string) => {
    if (!selectedChannel) return;
    const lines = text.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
    setBusy("keys");
    try {
      for (let index = 0; index < lines.length; index += 1) {
        const comma = lines[index].indexOf(",");
        await call(`/provider-channels/${selectedChannel.channel_id}/keys`, "POST", comma > 0
          ? { alias: lines[index].slice(0, comma).trim(), api_key: lines[index].slice(comma + 1).trim(), weight: 1 }
          : { alias: `key-${keys.length + index + 1}`, api_key: lines[index], weight: 1 });
      }
      await openChannel(selectedChannel); setNotice("API key 已加入渠道。");
    } catch (error: any) { setNotice(error.message); }
    finally { setBusy(""); }
  };

  const testKey = async (credentialId: string, role: string) => {
    setBusy(`test-${credentialId}`);
    try {
      const result = await call(`/provider-channels/${selectedChannel.channel_id}/test`, "POST", { credential_id: credentialId, role });
      setNotice(result.healthy ? `测试通过，耗时 ${result.latency_ms} ms。` : `测试失败${result.status_code ? `，HTTP ${result.status_code}` : ""}。`);
    } catch (error: any) { setNotice(error.message); }
    finally { setBusy(""); }
  };

  const toggleChannel = async (channel: any) => {
    try { await call(`/provider-channels/${channel.channel_id}`, "PATCH", { enabled: !channel.enabled }); await refresh(); }
    catch (error: any) { setNotice(error.message); }
  };

  const toggleKey = async (item: any) => {
    try { await call(`/provider-keys/${item.credential_id}/${item.status === "active" ? "disable" : "enable"}`, "POST"); await openChannel(selectedChannel); }
    catch (error: any) { setNotice(error.message); }
  };

  const queueAction = async (name: string, paused: boolean) => {
    if (!paused && !window.confirm(`暂停 ${name} 的新任务？运行中的任务会继续。`)) return;
    try { await call(`/queues/${name}/${paused ? "resume" : "pause"}`, "POST"); await refresh(); }
    catch (error: any) { setNotice(error.message); }
  };

  const repairRepresentations = async (dryRun: boolean) => {
    if (!dryRun && !window.confirm(`为 ${repairScan?.paper_count || 0} 篇论文创建 representation 修复任务？`)) return;
    setBusy("repair");
    try {
      const result = await call("/representations/repair", "POST", { dry_run: dryRun, paper_ids: [] });
      setRepairScan(result);
      setNotice(dryRun ? `发现 ${result.representation_count} 条异常 representation，涉及 ${result.paper_count} 篇论文。` : `已创建 ${result.task_ids.length} 个维护任务。`);
    } catch (error: any) { setNotice(error.message); }
    finally { setBusy(""); }
  };

  const taskAction = async (id: string, action: "retry" | "cancel" | "reconcile") => {
    if (action === "cancel" && !window.confirm(`取消任务 ${id}？`)) return;
    try { await call(`/tasks/${id}/${action}`, "POST"); if (selectedBatch) await loadBatch(selectedBatch); }
    catch (error: any) { setNotice(error.message); }
  };

  const metrics = data.overview?.provider_24h || {};
  return <section className="page admin-page">
    <div className="admin-heading"><div><p className="eyebrow">OPERATIONS CONTROL</p><h2>开发者管理后台</h2></div><div className="admin-auth"><input type="password" value={token} onChange={(event) => setToken(event.target.value)} placeholder="Admin Token" /><button className="primary" disabled={!token || busy === "refresh"} onClick={refresh}>{busy === "refresh" ? "连接中…" : "连接 / 刷新"}</button></div></div>
    <div className={`admin-notice ${data.secretsReady === false ? "warning" : ""}`}>{notice}</div>
    <nav className="admin-tabs">{(["overview", "queues", "batches", "channels", "attempts"] as Tab[]).map((item) => <button key={item} className={tab === item ? "active" : ""} onClick={() => setTab(item)}>{item}</button>)}</nav>
    {tab === "overview" && <div className="admin-stack"><div className="admin-metrics"><Metric label="Provider calls / 24h" value={metrics.calls || 0} /><Metric label="Successful" value={metrics.success || 0} /><Metric label="p95 latency" value={`${metrics.p95_ms || 0} ms`} /><Metric label="Healthy workers" value={(data.overview?.workers || []).filter((item: any) => item.healthy).length} /></div><Band title="Provider errors"><div className="admin-bars">{Object.entries(metrics.errors || {}).map(([name, count]: any) => <div key={name}><span>{name}</span><i style={{ width: `${Math.min(100, Number(count) * 8)}%` }} /><b>{count}</b></div>)}</div></Band><Band title="MinerU representation maintenance"><div className="admin-row"><p>{repairScan ? `${repairScan.representation_count} 条异常 · ${repairScan.paper_count} 篇论文` : "扫描 active representation 中残留的 MinerU JSON。"}</p><span className="admin-actions"><button className="secondary" disabled={busy === "repair"} onClick={() => repairRepresentations(true)}>Scan</button>{repairScan?.paper_count > 0 && <button className="primary" disabled={busy === "repair"} onClick={() => repairRepresentations(false)}>Repair</button>}</span></div></Band><Band title="Workers"><Table headers={["Worker", "Health", "State", "Queues", "Heartbeat"]} rows={(data.overview?.workers || []).map((item: any) => [item.name, item.healthy ? "healthy" : "stale", item.state, item.queues?.join(", "), item.last_heartbeat || "-"])} /></Band></div>}
    {tab === "queues" && <Band title="Queue state"><Table headers={["Queue", "Queued", "Started", "Scheduled", "Failed", "Control"]} rows={(data.queues || []).map((item: any) => [item.name, item.queued, item.started, item.scheduled, item.failed, <button className="secondary" onClick={() => queueAction(item.name, item.paused)}>{item.paused ? "Resume" : "Pause"}</button>])} /></Band>}
    {tab === "batches" && <div className="admin-stack"><Band title="Import batches"><Table headers={["Batch", "State", "Progress", "Failed", "Updated", "Inspect"]} rows={(data.batches || []).map((item: any) => [item.batch_id, item.status, `${item.completed_items}/${item.total_items}`, item.failed_items, item.updated_at, <button className="secondary" onClick={() => loadBatch(item.batch_id)}>Open</button>])} /></Band>{selectedBatch && <Band title={`Batch items · ${selectedBatch}`}><Table headers={["Source", "State", "Stage", "Attempt", "Error", "Actions"]} rows={batchItems.map((item: any) => [item.source_key, item.status, item.stage || "-", item.queue?.attempt ?? item.attempts, item.queue?.error_code || item.error_message || "-", item.task_id ? <TaskActions item={item} run={taskAction} /> : "-"])} /></Band>}</div>}
    {tab === "channels" && <div className="admin-stack"><div className="admin-row"><div><h3>Provider Channels</h3><p className="muted">一个渠道共享 Base URL、能力模型和 API key 池。</p></div><button className="primary" disabled={data.secretsReady === false} onClick={() => setShowChannel(true)}>+ 添加渠道</button></div><Table headers={["Name", "Provider", "Roles", "Keys", "State", "Actions"]} rows={(data.channels || []).map((item: any) => [item.name, item.provider, item.roles.map((role: any) => role.role).join(", "), item.key_count, item.enabled ? "enabled" : "disabled", <span className="admin-actions"><button className="secondary" onClick={() => openChannel(item)}>Manage</button><button className="secondary" onClick={() => toggleChannel(item)}>{item.enabled ? "Disable" : "Enable"}</button></span>])} />{selectedChannel && <ChannelKeys channel={selectedChannel} keys={keys} busy={busy} add={addKeys} test={testKey} toggle={toggleKey} />}</div>}
    {tab === "attempts" && <div className="admin-stack"><Band title="Execution attempts"><Table headers={["Owner", "Attempt", "Stage", "State", "Error", "Started"]} rows={(data.attempts || []).map((item: any) => [item.owner_id, item.attempt, item.stage, item.status, item.error_code || "-", item.started_at])} /></Band><Band title="Provider events"><Table headers={["Role", "Operation", "State", "Error", "Latency", "Time"]} rows={(data.events || []).map((item: any) => [item.role, item.operation, item.status, item.error_code || "-", `${item.latency_ms} ms`, item.created_at])} /></Band></div>}
    {showChannel && <ChannelModal form={form} setForm={setForm} busy={busy === "channel"} close={() => setShowChannel(false)} save={createChannel} />}
  </section>;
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
function TaskActions({ item, run }: { item: any; run: (id: string, action: "retry" | "cancel" | "reconcile") => Promise<void> }) { if (item.status === "succeeded") return <>-</>; return <span className="admin-actions"><button className="secondary" onClick={() => run(item.task_id, "reconcile")}>Reconcile</button>{item.status === "failed" ? <button className="secondary" onClick={() => run(item.task_id, "retry")}>Retry</button> : <button className="danger" onClick={() => run(item.task_id, "cancel")}>Cancel</button>}</span>; }
