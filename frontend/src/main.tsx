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
  page: number | null;
  page_index: number | null;
  bbox_normalized: number[] | null;
  quote: string;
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
      const data = await requestJson<Citation>(`/citations/${encodeURIComponent(id.trim())}`);
      setCitation(data);
      setEvidenceId(data.evidence_id);
      setStatus(data.bbox_normalized ? "Citation resolved with highlight" : "Citation resolved");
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
        const pageNumber = citation.page_index !== null ? citation.page_index + 1 : 1;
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

  const box = citation?.bbox_normalized;
  const highlight =
    box && canvasSize.width
      ? {
          left: `${box[0] * canvasSize.width}px`,
          top: `${box[1] * canvasSize.height}px`,
          width: `${(box[2] - box[0]) * canvasSize.width}px`,
          height: `${(box[3] - box[1]) * canvasSize.height}px`,
        }
      : null;

  return (
    <section className="pdf-pane">
      <div className="pdf-meta">
        <h2>PDF Source</h2>
        <p>{citation ? `${citation.evidence_id} · page ${citation.page ?? "-"}` : "No citation"}</p>
      </div>
      {citation ? <blockquote>{citation.quote}</blockquote> : null}
      {error ? <p className="error">{error}</p> : null}
      <div className="canvas-wrap">
        <canvas ref={canvasRef} />
        {highlight ? <div className="highlight" style={highlight} /> : null}
      </div>
    </section>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
