import { StrictMode, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import * as pdfjsLib from "pdfjs-dist";
import pdfWorkerUrl from "pdfjs-dist/build/pdf.worker.mjs?url";
import "./styles.css";

pdfjsLib.GlobalWorkerOptions.workerSrc = pdfWorkerUrl;

const DEFAULT_API_BASE = import.meta.env.VITE_API_BASE_URL || "http://127.0.0.1:8000";
const DEFAULT_API_AUTH_TOKEN = import.meta.env.VITE_API_AUTH_TOKEN || "";

type ContextItem = {
  evidence_id: string;
  representation_id: string;
  repr_type: string;
  citation_key: string;
  paper_id: string;
  paper_title: string | null;
  page: number | null;
  section: string | null;
  modality: string;
  quote: string;
  usable_summary: string;
  support_type: string;
  score: number;
};

type ContextPackResponse = {
  query: string;
  context_pack: ContextItem[];
};

type Citation = {
  evidence_id: string;
  paper_id: string;
  pdf_url: string | null;
  page?: number | null;
  page_index?: number | null;
  quote: string;
  highlight: {
    page: number | null;
    page_index: number | null;
    bbox_normalized: number[] | null;
  };
  asset_refs: AssetRef[];
};

type AssetRef = {
  asset_id: string;
  asset_type: string;
  variant: string | null;
  mime_type: string | null;
};

type EvidenceDetail = {
  evidence_id: string;
  paper_id: string;
  page: number | null;
  modality: string;
  block_type: string | null;
  content: string;
  active_representation: EvidenceRepresentation | null;
  representations: EvidenceRepresentation[];
  asset_path: string | null;
  metadata: Record<string, unknown> | null;
};

type EvidenceRepresentation = {
  representation_id: string;
  evidence_id: string;
  repr_type: string;
  text: string;
  status: string;
  is_active: boolean;
  indexable: boolean;
  error_message: string | null;
  metadata: Record<string, unknown> | null;
};

function csv(value: string): string[] | undefined {
  const items = value
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
  return items.length ? items : undefined;
}

function App() {
  const [apiBase, setApiBase] = useState(DEFAULT_API_BASE);
  const [apiToken, setApiToken] = useState(DEFAULT_API_AUTH_TOKEN);
  const [query, setQuery] = useState("What is the main result?");
  const [topK, setTopK] = useState(5);
  const [paperIds, setPaperIds] = useState("");
  const [modality, setModality] = useState("");
  const [section, setSection] = useState("");
  const [evidenceId, setEvidenceId] = useState("");
  const [items, setItems] = useState<ContextItem[]>([]);
  const [citation, setCitation] = useState<Citation | null>(null);
  const [selectedEvidence, setSelectedEvidence] = useState<EvidenceDetail | null>(null);
  const [status, setStatus] = useState("Ready");

  async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
    const headers = new Headers(init?.headers);
    if (apiToken.trim()) {
      headers.set("Authorization", `Bearer ${apiToken.trim()}`);
    }
    const response = await fetch(`${apiBase}${path}`, { ...init, headers });
    if (!response.ok) {
      throw new Error(`${response.status} ${await response.text()}`);
    }
    return response.json() as Promise<T>;
  }

  async function searchContext() {
    setStatus("Searching");
    try {
      const filters = {
        paper_ids: csv(paperIds),
        modality: csv(modality),
        section: csv(section),
      };
      const data = await requestJson<ContextPackResponse>("/evidence/context_pack", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          query,
          top_k: topK,
          need_summary: false,
          filters,
          reference_mode: "paper",
        }),
      });
      setItems(data.context_pack);
      setStatus(`Loaded ${data.context_pack.length} evidence items`);
    } catch (error) {
      setStatus(error instanceof Error ? error.message : "Search failed");
    }
  }

  async function resolveCitation(id = evidenceId) {
    if (!id.trim()) {
      setStatus("Enter an evidence_id");
      return;
    }
    setStatus("Resolving citation");
    try {
      const safeId = encodeURIComponent(id.trim());
      const [data, detail] = await Promise.all([
        requestJson<Citation>(`/api/v1/agent/source/${safeId}`),
        requestJson<EvidenceDetail>(`/evidence/${safeId}`),
      ]);
      setCitation(data);
      setSelectedEvidence(detail);
      setEvidenceId(data.evidence_id);
      setStatus(data.highlight?.bbox_normalized ? "Citation resolved with highlight" : "Citation resolved");
    } catch (error) {
      setStatus(error instanceof Error ? error.message : "Citation resolve failed");
    }
  }

  return (
    <main className="shell">
      <header className="topbar">
        <div>
          <p className="eyebrow">Literature KB</p>
          <h1>Citation Debugger</h1>
        </div>
        <span className="status">{status}</span>
      </header>

      <section className="controls">
        <label>
          API
          <input value={apiBase} onChange={(event) => setApiBase(event.target.value)} />
        </label>
        <label>
          Token
          <input
            type="password"
            value={apiToken}
            onChange={(event) => setApiToken(event.target.value)}
          />
        </label>
        <label className="query">
          Query
          <input value={query} onChange={(event) => setQuery(event.target.value)} />
        </label>
        <label>
          Top K
          <input
            type="number"
            min="1"
            max="50"
            value={topK}
            onChange={(event) => setTopK(Number(event.target.value))}
          />
        </label>
        <button onClick={searchContext}>Search</button>
      </section>

      <section className="filters">
        <input
          placeholder="paper_ids, comma-separated"
          value={paperIds}
          onChange={(event) => setPaperIds(event.target.value)}
        />
        <input
          placeholder="modality: text, table, figure"
          value={modality}
          onChange={(event) => setModality(event.target.value)}
        />
        <input
          placeholder="section"
          value={section}
          onChange={(event) => setSection(event.target.value)}
        />
        <input
          placeholder="evidence_id"
          value={evidenceId}
          onChange={(event) => setEvidenceId(event.target.value)}
        />
        <button onClick={() => resolveCitation()}>Resolve</button>
      </section>

      <section className="workspace">
        <EvidenceList items={items} onPick={resolveCitation} />
        <PdfPane apiBase={apiBase} apiToken={apiToken} citation={citation} />
        <EvidenceInsight evidence={selectedEvidence} />
      </section>
    </main>
  );
}

function EvidenceList({
  items,
  onPick,
}: {
  items: ContextItem[];
  onPick: (id: string) => void;
}) {
  return (
    <aside className="evidence-list">
      <h2>Evidence</h2>
      {items.length === 0 ? <p className="muted">No evidence loaded.</p> : null}
      {items.map((item) => (
        <button
          className="evidence-row"
          key={item.evidence_id}
          onClick={() => onPick(item.evidence_id)}
        >
          <span>
            {item.citation_key} {item.support_type}
          </span>
          <strong>{item.evidence_id}</strong>
          <small>
            p.{item.page ?? "-"} · {item.modality} · {item.score.toFixed(3)}
          </small>
          <p>{item.usable_summary || item.quote}</p>
        </button>
      ))}
    </aside>
  );
}

function EvidenceInsight({ evidence }: { evidence: EvidenceDetail | null }) {
  if (!evidence) {
    return (
      <aside className="insight-pane">
        <h2>Block Insight</h2>
        <p className="muted">Select a figure evidence item to inspect its enhancement.</p>
      </aside>
    );
  }

  const active = preferredRepresentation(evidence);
  const enrichment = active?.metadata || {};
  const status = active?.status || "pending";
  const isFigure = evidence.modality === "figure";

  return (
    <aside className="insight-pane">
      <div className="pdf-meta">
        <h2>{isFigure ? "Figure Insight" : "Block Insight"}</h2>
        <span className={`badge ${status}`}>{status}</span>
      </div>
      <p className="muted">{evidence.evidence_id}</p>
      {!isFigure ? (
        <p>{active?.text || evidence.content}</p>
      ) : (
        <FigureInsight evidence={evidence} representation={active} enrichment={enrichment} />
      )}
    </aside>
  );
}

function FigureInsight({
  evidence,
  representation,
  enrichment,
}: {
  evidence: EvidenceDetail;
  representation: EvidenceRepresentation | null;
  enrichment: Record<string, unknown>;
}) {
  const summary =
    textValue(enrichment.summary_zh) ||
    representation?.text ||
    evidence.content;
  const observations = listValue(enrichment.key_observations);
  const axisInfo = objectValue(enrichment.axis_info);
  const error = representation?.error_message || "";

  return (
    <div className="insight-content">
      {textValue(enrichment.figure_type) ? (
        <p>
          <strong>Type</strong>
          <br />
          {textValue(enrichment.figure_type)}
        </p>
      ) : null}
      <p>
        <strong>Summary</strong>
        <br />
        {summary}
      </p>
      {observations.length ? (
        <div>
          <strong>Observations</strong>
          <ul>
            {observations.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {Object.keys(axisInfo).length ? (
        <p>
          <strong>Axis</strong>
          <br />
          {JSON.stringify(axisInfo)}
        </p>
      ) : null}
      {textValue(enrichment.related_claim) ? (
        <p>
          <strong>Related Claim</strong>
          <br />
          {textValue(enrichment.related_claim)}
        </p>
      ) : null}
      {textValue(enrichment.limitations) ? (
        <p>
          <strong>Limitations</strong>
          <br />
          {textValue(enrichment.limitations)}
        </p>
      ) : null}
      {error ? <p className="error">{error}</p> : null}
    </div>
  );
}

function preferredRepresentation(evidence: EvidenceDetail): EvidenceRepresentation | null {
  return (
    evidence.representations.find(
      (item) => item.repr_type === "figure_vision" && item.status === "success",
    ) ||
    evidence.active_representation ||
    evidence.representations.find((item) => item.status === "success") ||
    null
  );
}

function objectValue(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function textValue(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function listValue(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === "string" && item.length > 0)
    : [];
}

function PdfPane({
  apiBase,
  apiToken,
  citation,
}: {
  apiBase: string;
  apiToken: string;
  citation: Citation | null;
}) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [canvasSize, setCanvasSize] = useState({ width: 0, height: 0 });
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    async function render() {
      setError("");
      setCanvasSize({ width: 0, height: 0 });
      const canvas = canvasRef.current;
      if (!canvas || !citation?.pdf_url) {
        return;
      }
      try {
        const document = await pdfjsLib.getDocument({
          url: `${apiBase}${citation.pdf_url}`,
          httpHeaders: apiToken.trim()
            ? { Authorization: `Bearer ${apiToken.trim()}` }
            : undefined,
        }).promise;
        const pageIndex = citation.highlight?.page_index;
        const pageNumber = pageIndex !== null && pageIndex !== undefined ? pageIndex + 1 : 1;
        const page = await document.getPage(pageNumber);
        const viewport = page.getViewport({ scale: 1.35 });
        const context = canvas.getContext("2d");
        if (!context) {
          return;
        }
        canvas.width = viewport.width;
        canvas.height = viewport.height;
        await page.render({ canvas, canvasContext: context, viewport }).promise;
        if (!cancelled) {
          setCanvasSize({ width: viewport.width, height: viewport.height });
        }
      } catch (renderError) {
        if (!cancelled) {
          setError(renderError instanceof Error ? renderError.message : "PDF render failed");
        }
      }
    }
    render();
    return () => {
      cancelled = true;
    };
  }, [apiBase, apiToken, citation]);

  const highlightBox = citation?.highlight?.bbox_normalized;
  const highlight =
    highlightBox && canvasSize.width
      ? {
          left: `${highlightBox[0] * canvasSize.width}px`,
          top: `${highlightBox[1] * canvasSize.height}px`,
          width: `${(highlightBox[2] - highlightBox[0]) * canvasSize.width}px`,
          height: `${(highlightBox[3] - highlightBox[1]) * canvasSize.height}px`,
        }
      : null;

  return (
    <section className="pdf-pane">
      <div className="pdf-meta">
        <h2>PDF Source</h2>
        <p>
          {citation
            ? `${citation.evidence_id} · page ${citation.highlight?.page ?? citation.page ?? "-"}`
            : "No citation"}
        </p>
      </div>
      {citation ? <blockquote>{citation.quote}</blockquote> : null}
      {citation?.asset_refs.length ? (
        <div className="asset-actions">
          {citation.asset_refs.map((asset) => (
            <button
              key={asset.asset_id}
              onClick={() => downloadAsset(apiBase, apiToken, asset)}
            >
              {asset.asset_type}/{asset.variant || "asset"}
            </button>
          ))}
        </div>
      ) : null}
      {error ? <p className="error">{error}</p> : null}
      <div className="canvas-wrap">
        <canvas ref={canvasRef} />
        {highlight ? <div className="highlight" style={highlight} /> : null}
      </div>
    </section>
  );
}

async function downloadAsset(apiBase: string, apiToken: string, asset: AssetRef) {
  const headers = new Headers();
  if (apiToken.trim()) {
    headers.set("Authorization", `Bearer ${apiToken.trim()}`);
  }
  const response = await fetch(
    `${apiBase}/api/v1/agent/resources/${encodeURIComponent(asset.asset_id)}/download`,
    { headers },
  );
  if (!response.ok) {
    throw new Error(`${response.status} ${await response.text()}`);
  }
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = asset.asset_id;
  link.click();
  URL.revokeObjectURL(url);
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
