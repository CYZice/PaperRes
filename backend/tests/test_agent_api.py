from fastapi.testclient import TestClient

from app.api.routes import agent as agent_routes
from app.core.config import Settings
from app.db.session import get_db
from app.main import app
from app.models.evidence_representation import EvidenceRepresentation
from app.models.evidence_unit import EvidenceUnit
from app.models.paper import Paper
from app.models.resource_asset import ResourceAsset
from app.schemas.agent import AgentCitationGroundingRequest, AgentEvidencePackRequest
from app.services.agent_api_service import AgentApiService
from app.services.model_gateway import FakeModelGateway
from app.services.verifiers import LLMClaimVerifier


def make_settings(**values) -> Settings:
    return Settings(_env_file=None, **values)


class FakeResult:
    def __init__(self, rows) -> None:
        self.rows = rows

    def all(self):
        return self.rows


class FakeScalars:
    def __init__(self, rows) -> None:
        self.rows = rows

    def all(self):
        return self.rows

    def first(self):
        return self.rows[0] if self.rows else None


class FakeSession:
    def __init__(
        self, evidence=None, representations=None, papers=None, rows=None, assets=None
    ) -> None:
        self.evidence = {item.evidence_id: item for item in evidence or []}
        self.representations = representations or []
        self.papers = {item.paper_id: item for item in papers or []}
        self.rows = rows or []
        self.assets = {item.asset_id: item for item in assets or []}

    def execute(self, statement):
        return FakeResult(self.rows)

    def scalars(self, statement):
        text = str(statement)
        if "resource_assets" in text:
            rows = list(self.assets.values())
            for evidence_id in self.evidence:
                if evidence_id in text:
                    rows = [item for item in rows if item.evidence_id == evidence_id]
            return FakeScalars(rows)
        if "evidence_representations" in text:
            return FakeScalars(self.representations)
        return FakeScalars(list(self.evidence.values()))

    def scalar(self, statement):
        return len(self.evidence)

    def get(self, model, item_id):
        if model is EvidenceUnit:
            return self.evidence.get(item_id)
        if model is Paper:
            return self.papers.get(item_id)
        if model is ResourceAsset:
            return self.assets.get(item_id)
        return None


def make_evidence(
    evidence_id: str = "e1",
    content: str = "alpha result text",
    modality: str = "text",
    asset_path: str | None = None,
    paper_id: str = "paper_1",
    section: str = "results",
    block_type: str = "paragraph",
    block_order: int = 7,
    metadata: dict | None = None,
) -> EvidenceUnit:
    return EvidenceUnit(
        evidence_id=evidence_id,
        paper_id=paper_id,
        page=3,
        section=section,
        modality=modality,
        block_type=block_type,
        block_order=block_order,
        content=content,
        bbox=[1, 2, 3, 4],
        asset_path=asset_path,
        exclude_from_retrieval=False,
        render_policy="visible",
        evidence_metadata=metadata
        or {
            "retrieval_scope": "scientific",
            "retrieval_policy": "default_include",
            "bbox_normalized": [0.1, 0.2, 0.3, 0.4],
        },
    )


def make_representation(
    evidence_id: str = "e1",
    text: str = "alpha result text",
    representation_id: str | None = None,
):
    return EvidenceRepresentation(
        representation_id=representation_id or f"{evidence_id}_weak",
        evidence_id=evidence_id,
        repr_type="weak",
        text=text,
        text_hash=f"hash-{evidence_id}",
        status="success",
        is_active=True,
        indexable=True,
    )


def make_asset(
    evidence_id: str = "e1",
    asset_id: str | None = None,
    asset_type: str = "figure",
    variant: str = "original",
    mime_type: str = "image/png",
):
    return ResourceAsset(
        asset_id=asset_id or f"asset_{evidence_id}_{variant}",
        paper_id="paper_1",
        evidence_id=evidence_id,
        asset_type=asset_type,
        variant=variant,
        mime_type=mime_type,
        relative_path="parsed/paper_1/images/fig.png",
        file_name="fig.png",
    )


class DirectGateway(FakeModelGateway):
    def complete_json(self, system: str, user: str):
        return {
            "items": [
                {
                    "evidence_id": "e1",
                    "usable_summary": "direct summary",
                    "support_type": "direct",
                }
            ]
        }


class BackgroundGateway(FakeModelGateway):
    def complete_json(self, system: str, user: str):
        return {
            "items": [
                {
                    "evidence_id": "e1",
                    "usable_summary": "background summary",
                    "support_type": "background",
                }
            ]
        }


class BadVerifierGateway(FakeModelGateway):
    def complete_json(self, system: str, user: str):
        return {
            "verdict": "definitely",
            "support_type": "direct",
            "support_score": 0.99,
            "reason": "bad enum",
        }


class LowVerifiedGateway(FakeModelGateway):
    def complete_json(self, system: str, user: str):
        return {
            "verdict": "verified",
            "support_type": "direct",
            "support_score": 0.5,
            "reason": "low score",
        }


def make_db():
    evidence = make_evidence()
    representation = make_representation()
    return FakeSession(
        evidence=[evidence],
        representations=[representation],
        papers=[Paper(paper_id="paper_1", title="Paper Title", pdf_path="/tmp/paper_1.pdf")],
        rows=[(evidence, representation, 0.0)],
    )


def override_db(db):
    def _override():
        yield db

    return _override


def test_agent_search_returns_lightweight_hit(monkeypatch) -> None:
    db = make_db()
    monkeypatch.setattr(agent_routes, "get_settings", make_settings)
    app.dependency_overrides[get_db] = override_db(db)
    try:
        response = TestClient(app).post(
            "/api/v1/agent/evidence/search",
            json={"query": "alpha", "top_k": 1},
            headers={"X-Request-ID": "req_test"},
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["schema_version"] == "agent_search.v1"
    assert body["request_id"] == "req_test"
    assert body["retrieval_mode"] == "hybrid"
    assert body["resolved_intent"] == "general"
    hit = body["hits"][0]
    assert hit["evidence_id"] == "e1"
    assert hit["snippet"] == "alpha result text"
    assert hit["source"] == {"paper_id": "paper_1", "page": 3}
    assert "paper" not in hit
    assert "representation_id" not in hit
    assert "chunk" not in hit
    assert "quote" not in hit
    assert "source_location" not in hit
    assert "bbox" not in hit
    assert "content_url" not in hit
    assert "source_url" not in hit


def test_old_agent_route_is_removed() -> None:
    response = TestClient(app).post("/agent/evidence/search", json={"query": "alpha"})
    assert response.status_code == 404


def test_agent_content_pack_and_source(monkeypatch) -> None:
    db = make_db()
    monkeypatch.setattr(agent_routes, "get_settings", make_settings)
    app.dependency_overrides[get_db] = override_db(db)
    try:
        client = TestClient(app)
        content = client.get("/api/v1/agent/content", params={"evidence_id": "e1"})
        pack = client.post(
            "/api/v1/agent/evidence_pack",
            json={"mode": "query", "query": "alpha", "top_k": 1},
        )
        source = client.get("/api/v1/agent/source/e1")
    finally:
        app.dependency_overrides.clear()

    assert content.status_code == 200
    content_body = content.json()
    assert content_body["schema_version"] == "agent_content.v1"
    assert content_body["evidence_id"] == "e1"
    assert content_body["quote"] == "alpha result text"
    assert "alpha result text" in content_body["context_text"]
    assert "current" not in content_body
    assert "context_hash" not in content_body
    assert pack.status_code == 200
    pack_body = pack.json()
    assert pack_body["schema_version"] == "evidence_pack.v2"
    assert "### [E1]" in pack_body["evidence_markdown"]
    assert pack_body["items"][0]["source"] == {"paper_id": "paper_1", "page": 3}
    assert "source_location" not in pack_body["items"][0]
    assert "confidence" not in pack_body["items"][0]
    assert pack_body["coverage"]["used_items"] == 1
    assert source.status_code == 200
    source_body = source.json()
    assert source_body["schema_version"] == "source.v1"
    assert source_body["highlight"]["bbox_normalized"] == [0.1, 0.2, 0.3, 0.4]
    assert "source_location" not in source_body
    assert "bbox" not in source_body
    assert "bbox_format" not in source_body


def test_agent_citation_grounding_marks_unverified(monkeypatch) -> None:
    db = make_db()
    monkeypatch.setattr(agent_routes, "get_settings", make_settings)
    app.dependency_overrides[get_db] = override_db(db)
    try:
        response = TestClient(app).post(
            "/api/v1/agent/citation_grounding",
            json={
                "draft_answer": "alpha result text. unsupported claim",
                "top_k_per_claim": 1,
                "score_threshold": 1.1,
            },
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 422

    app.dependency_overrides[get_db] = override_db(db)
    try:
        response = TestClient(app).post(
            "/api/v1/agent/citation_grounding",
            json={
                "draft_answer": "alpha result text. unsupported claim",
                "top_k_per_claim": 1,
                "score_threshold": 0.9,
            },
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["schema_version"] == "citation_grounding.v2"
    assert body["claims"][0]["verdict"] == "verified"
    assert body["claims"][1]["verdict"] == "unverified"
    assert "[E1]" in body["grounded_answer"]
    assert "[unverified]" in body["grounded_answer"]
    assert body["citations"][0]["citation_key"] == "[E1]"
    assert body["unverified_claims"] == ["unsupported claim"]
    assert "debug_candidates" not in body["claims"][0]
    assert body["trace_summary"]["claims_total"] == 2
    assert body["trace_summary"]["verified"] == 1
    assert body["trace_summary"]["unverified"] == 1
    assert body["trace_summary"]["search_calls"] == 2
    assert body["trace_summary"]["content_calls"] == 2
    assert body["trace_summary"]["model_calls"] == 4
    assert body["trace_summary"]["citations_assigned"] == 1


def test_agent_citation_grounding_claims_mode_and_stable_numbering(monkeypatch) -> None:
    evidence = make_evidence("e1", content="alpha result text")
    db = FakeSession(
        evidence=[evidence],
        representations=[make_representation("e1")],
        papers=[Paper(paper_id="paper_1", title="Paper Title")],
        rows=[(evidence, make_representation("e1"), 0.0)],
    )
    monkeypatch.setattr(agent_routes, "get_settings", make_settings)
    app.dependency_overrides[get_db] = override_db(db)
    try:
        response = TestClient(app).post(
            "/api/v1/agent/citation_grounding",
            json={
                "claims": ["unsupported claim", "alpha result text", "alpha result text"],
                "top_k_per_claim": 1,
            },
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert [claim["order"] for claim in body["claims"]] == [0, 1, 2]
    assert body["claims"][0]["citation_keys"] == []
    assert body["claims"][1]["citation_keys"] == ["[E1]"]
    assert body["claims"][2]["citation_keys"] == ["[E2]"]
    assert "unsupported claim [unverified]" in body["grounded_answer"]
    assert "alpha result text [E1]" in body["grounded_answer"]
    assert "alpha result text [E2]" in body["grounded_answer"]


def test_agent_citation_grounding_supports_multiple_evidence(monkeypatch) -> None:
    evidence = [
        make_evidence("e1", content="alpha result text"),
        make_evidence("e2", content="alpha result text", block_order=8),
    ]
    rows = [
        (evidence[0], make_representation("e1"), 0.0),
        (evidence[1], make_representation("e2"), 0.0),
    ]
    db = FakeSession(
        evidence=evidence,
        representations=[row[1] for row in rows],
        papers=[Paper(paper_id="paper_1", title="Paper Title")],
        rows=rows,
    )
    monkeypatch.setattr(agent_routes, "get_settings", make_settings)
    app.dependency_overrides[get_db] = override_db(db)
    try:
        response = TestClient(app).post(
            "/api/v1/agent/citation_grounding",
            json={
                "claims": ["alpha result text"],
                "top_k_per_claim": 2,
                "verification": {"max_evidence_per_claim": 2},
            },
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["claims"][0]["verdict"] == "verified"
    assert body["claims"][0]["citation_keys"] == ["[E1]", "[E2]"]
    assert [citation["citation_key"] for citation in body["citations"]] == ["[E1]", "[E2]"]


def test_agent_citation_grounding_marks_partial_and_contradicted(monkeypatch) -> None:
    partial = make_evidence("partial", content="The model improves accuracy.")
    contradicted = make_evidence(
        "contradicted",
        content="The proposed model requires higher computational cost.",
        block_order=8,
    )
    db = FakeSession(
        evidence=[partial, contradicted],
        representations=[
            make_representation("partial", "The model improves accuracy."),
            make_representation(
                "contradicted", "The proposed model requires higher computational cost."
            ),
        ],
        papers=[Paper(paper_id="paper_1", title="Paper Title")],
        rows=[
            (partial, make_representation("partial"), 0.0),
            (contradicted, make_representation("contradicted"), 0.0),
        ],
    )
    monkeypatch.setattr(agent_routes, "get_settings", make_settings)
    app.dependency_overrides[get_db] = override_db(db)
    try:
        partial_response = TestClient(app).post(
            "/api/v1/agent/citation_grounding",
            json={"claims": ["The model improves both accuracy and speed"], "top_k_per_claim": 1},
        )
        contradicted_response = TestClient(app).post(
            "/api/v1/agent/citation_grounding",
            json={"claims": ["The model reduces computational cost"], "top_k_per_claim": 2},
        )
    finally:
        app.dependency_overrides.clear()

    assert partial_response.status_code == 200
    partial_body = partial_response.json()
    assert partial_body["claims"][0]["verdict"] == "partially_supported"
    assert "[partial: E1]" in partial_body["grounded_answer"]
    assert contradicted_response.status_code == 200
    contradicted_body = contradicted_response.json()
    assert contradicted_body["claims"][0]["verdict"] == "contradicted"
    assert "[contradicted: E1]" in contradicted_body["grounded_answer"]
    assert contradicted_body["citations"][0]["citation_role"] == "contradiction"


def test_agent_citation_grounding_low_score_does_not_cite(monkeypatch) -> None:
    evidence = make_evidence("e1", content="alpha result text")
    db = FakeSession(
        evidence=[evidence],
        representations=[make_representation("e1")],
        papers=[Paper(paper_id="paper_1", title="Paper Title")],
        rows=[(evidence, make_representation("e1"), 10.0)],
    )
    monkeypatch.setattr(agent_routes, "get_settings", make_settings)
    app.dependency_overrides[get_db] = override_db(db)
    try:
        response = TestClient(app).post(
            "/api/v1/agent/citation_grounding",
            json={
                "claims": ["alpha result text"],
                "top_k_per_claim": 1,
                "verification": {"min_retrieval_score": 0.5},
            },
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["claims"][0]["verdict"] == "unverified"
    assert body["claims"][0]["citation_keys"] == []
    assert body["citations"] == []


def test_agent_citation_grounding_includes_debug_candidates_when_requested(
    monkeypatch,
) -> None:
    evidence = make_evidence("e1", content="alpha result text")
    db = FakeSession(
        evidence=[evidence],
        representations=[make_representation("e1")],
        papers=[Paper(paper_id="paper_1", title="Paper Title")],
        rows=[(evidence, make_representation("e1"), 0.0)],
    )
    monkeypatch.setattr(agent_routes, "get_settings", make_settings)
    app.dependency_overrides[get_db] = override_db(db)
    try:
        response = TestClient(app).post(
            "/api/v1/agent/citation_grounding",
            json={
                "claims": ["unsupported claim"],
                "top_k_per_claim": 1,
                "verification": {"include_debug_candidates": True},
            },
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    debug = body["claims"][0]["debug_candidates"]
    assert debug[0]["evidence_id"] == "e1"
    assert debug[0]["verdict"] == "unverified"
    assert debug[0]["discard_reason"] == "unverified"


def test_agent_citation_grounding_bad_llm_output_fails_closed() -> None:
    db = make_db()
    service = AgentApiService(db, make_settings(), BadVerifierGateway(make_settings()))

    response = service.citation_grounding(
        AgentCitationGroundingRequest.model_validate(
            {"claims": ["alpha result text"], "top_k_per_claim": 1}
        )
    )

    assert response.claims[0].verdict == "unverified"
    assert response.citations == []


def test_agent_citation_grounding_low_support_score_downgrades_verified() -> None:
    db = make_db()
    service = AgentApiService(db, make_settings(), LowVerifiedGateway(make_settings()))

    response = service.citation_grounding(
        AgentCitationGroundingRequest.model_validate(
            {
                "claims": ["alpha result text"],
                "top_k_per_claim": 1,
                "verification": {
                    "verified_threshold": 0.75,
                    "partial_threshold": 0.55,
                },
            }
        )
    )

    assert response.claims[0].verdict == "unverified"
    assert response.citations == []


def test_llm_verifier_rejects_quote_outside_context() -> None:
    class Hit:
        paper_title = "Paper"
        section = "results"
        modality = "text"
        score = 0.9

    class Content:
        quote = "alpha quote"
        context_text = "different context"

    result = LLMClaimVerifier(FakeModelGateway(make_settings())).verify(
        "alpha quote", Hit(), Content()
    )

    assert result["verdict"] == "unverified"
    assert result["support_score"] == 0.0


def test_agent_source_error_uses_contract() -> None:
    db = make_db()
    app.dependency_overrides[get_db] = override_db(db)
    try:
        response = TestClient(app).get("/api/v1/agent/source/missing")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 404
    body = response.json()
    assert body["error"]["code"] == "EVIDENCE_NOT_FOUND"
    assert body["error"]["request_id"].startswith("req_")


def test_agent_search_deduplicates_representations_and_score_breakdown(monkeypatch) -> None:
    evidence = make_evidence("e1")
    rows = [
        (evidence, make_representation("e1", "low", "e1_low"), 1.0),
        (evidence, make_representation("e1", "high", "e1_high"), 0.0),
    ]
    db = FakeSession(
        evidence=[evidence],
        representations=[row[1] for row in rows],
        papers=[Paper(paper_id="paper_1", title="Paper Title")],
        rows=rows,
    )
    monkeypatch.setattr(agent_routes, "get_settings", make_settings)
    app.dependency_overrides[get_db] = override_db(db)
    try:
        response = TestClient(app).post(
            "/api/v1/agent/evidence/search",
            json={
                "query": "alpha",
                "top_k": 2,
                "include": {"score_breakdown": True, "paper_metadata": True, "assets": True},
            },
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    hits = response.json()["hits"]
    assert len(hits) == 1
    assert hits[0]["representation_id"] == "e1_high"
    assert hits[0]["score_breakdown"]["representation_id"] == "e1_high"
    assert "rrf_score" in hits[0]["score_breakdown"]


def test_agent_search_reports_rerank_debug_when_enabled(monkeypatch) -> None:
    db = make_db()

    def rerank_settings():
        return make_settings(rerank_enabled=True)

    monkeypatch.setattr(agent_routes, "get_settings", rerank_settings)
    app.dependency_overrides[get_db] = override_db(db)
    try:
        response = TestClient(app).post(
            "/api/v1/agent/evidence/search",
            json={"query": "alpha", "top_k": 1, "include": {"score_breakdown": True}},
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["retrieval_mode"] == "hybrid_rerank"
    breakdown = body["hits"][0]["score_breakdown"]
    assert breakdown["rerank_rank"] == 1
    assert breakdown["rerank_score"] is not None


def test_agent_search_diversifies_and_enforces_max_per_paper(monkeypatch) -> None:
    evidence = [
        make_evidence("p1_e1", paper_id="paper_1"),
        make_evidence("p1_e2", paper_id="paper_1"),
        make_evidence("p2_e1", paper_id="paper_2"),
        make_evidence("p2_e2", paper_id="paper_2"),
    ]
    rows = [
        (evidence[0], make_representation("p1_e1"), 0.0),
        (evidence[1], make_representation("p1_e2"), 0.1),
        (evidence[2], make_representation("p2_e1"), 0.2),
        (evidence[3], make_representation("p2_e2"), 0.3),
    ]
    db = FakeSession(
        evidence=evidence,
        representations=[row[1] for row in rows],
        papers=[Paper(paper_id="paper_1"), Paper(paper_id="paper_2")],
        rows=rows,
    )
    monkeypatch.setattr(agent_routes, "get_settings", make_settings)
    app.dependency_overrides[get_db] = override_db(db)
    try:
        response = TestClient(app).post(
            "/api/v1/agent/evidence/search",
            json={"query": "alpha", "top_k": 4, "max_per_paper": 1},
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert [hit["source"]["paper_id"] for hit in body["hits"]] == ["paper_1", "paper_2"]
    assert "PARTIAL_DIVERSITY" in body["warnings"]


def test_agent_search_filters_back_matter_and_warns(monkeypatch) -> None:
    ref = make_evidence("ref", section="references")
    db = FakeSession(
        evidence=[ref],
        representations=[make_representation("ref")],
        papers=[Paper(paper_id="paper_1")],
        rows=[(ref, make_representation("ref"), 0.0)],
    )
    monkeypatch.setattr(agent_routes, "get_settings", make_settings)
    app.dependency_overrides[get_db] = override_db(db)
    try:
        response = TestClient(app).post(
            "/api/v1/agent/evidence/search", json={"query": "main result", "top_k": 1}
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["hits"] == []
    assert "EMPTY_RESULTS_AFTER_FILTERING" in body["warnings"]


def test_agent_search_warns_on_low_confidence(monkeypatch) -> None:
    evidence = make_evidence("e1")
    db = FakeSession(
        evidence=[evidence],
        representations=[make_representation("e1")],
        papers=[Paper(paper_id="paper_1")],
        rows=[(evidence, make_representation("e1"), 2.0)],
    )
    monkeypatch.setattr(agent_routes, "get_settings", make_settings)
    app.dependency_overrides[get_db] = override_db(db)
    try:
        response = TestClient(app).post(
            "/api/v1/agent/evidence/search", json={"query": "alpha", "top_k": 1}
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert "LOW_CONFIDENCE_RESULTS" in response.json()["warnings"]


def test_agent_content_uses_caption_quote_and_temporary_asset_ref(monkeypatch) -> None:
    figure = make_evidence(
        "fig1",
        content='{"path":"figure.png","raw":"json"}',
        modality="figure",
        asset_path="figure.png",
        block_type="image",
    )
    db = FakeSession(
        evidence=[figure],
        representations=[make_representation("fig1", "Figure 3. Accuracy improves.")],
        papers=[Paper(paper_id="paper_1", title="Paper Title")],
        rows=[(figure, make_representation("fig1"), 0.0)],
        assets=[make_asset("fig1", asset_id="asset_fig1")],
    )
    monkeypatch.setattr(agent_routes, "get_settings", make_settings)
    app.dependency_overrides[get_db] = override_db(db)
    try:
        response = TestClient(app).get(
            "/api/v1/agent/content", params={"evidence_id": "fig1"}
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["quote"] == "Figure 3. Accuracy improves."
    assert "json" not in body["quote"]
    assert body["quote"] in body["context_text"]
    assert body["asset_refs"][0]["asset_id"] == "asset_fig1"
    assert body["asset_refs"][0]["mime_type"] == "image/png"
    assert "download_available" not in body["asset_refs"][0]
    assert "download_url" not in body["asset_refs"][0]


def test_agent_table_quote_avoids_raw_json(monkeypatch) -> None:
    table = make_evidence(
        "tbl1",
        content='{"headers":["Metric","Score"],"rows":[["A",1]]}',
        modality="table",
        block_type="table",
    )
    db = FakeSession(
        evidence=[table],
        representations=[],
        papers=[Paper(paper_id="paper_1")],
        rows=[(table, make_representation("tbl1"), 0.0)],
    )
    monkeypatch.setattr(agent_routes, "get_settings", make_settings)
    app.dependency_overrides[get_db] = override_db(db)
    try:
        response = TestClient(app).get(
            "/api/v1/agent/content", params={"evidence_id": "tbl1"}
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    quote = response.json()["quote"]
    assert quote == "Table columns: Metric, Score"
    assert "headers" not in quote


def test_evidence_pack_query_mode_uses_query_id_and_null_claim(monkeypatch) -> None:
    db = make_db()
    monkeypatch.setattr(agent_routes, "get_settings", make_settings)
    app.dependency_overrides[get_db] = override_db(db)
    try:
        response = TestClient(app).post(
            "/api/v1/agent/evidence_pack",
            json={"mode": "query", "query": "What is the main result?", "top_k": 1},
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    item = body["items"][0]
    assert body["schema_version"] == "evidence_pack.v2"
    assert item["claim_id"] == "query_001"
    assert "claim" not in item
    assert item["query"] == "What is the main result?"
    assert item["source"] == {"paper_id": "paper_1", "page": 3}
    assert "representation_id" not in item
    assert "bbox" not in item
    assert "### [E1]" in body["evidence_markdown"]


def test_evidence_pack_marks_background_as_weak_support() -> None:
    db = make_db()
    service = AgentApiService(
        db,
        make_settings(),
        model_gateway=BackgroundGateway(make_settings()),
    )

    response = service.evidence_pack(
        AgentEvidencePackRequest(mode="claims", claims=["alpha claim"], top_k=1, debug=True)
    )

    assert response.schema_version == "evidence_pack.v2"
    assert response.items[0].support_type == "background"
    assert response.items[0].verified is False
    assert response.coverage.weakly_supported_claims == ["alpha claim"]
    assert response.coverage.insufficient_evidence is True


def test_evidence_pack_direct_below_verification_threshold_is_not_verified() -> None:
    evidence = make_evidence("e1")
    db = FakeSession(
        evidence=[evidence],
        representations=[make_representation("e1")],
        papers=[Paper(paper_id="paper_1")],
        rows=[(evidence, make_representation("e1"), 2.0)],
    )
    service = AgentApiService(
        db,
        make_settings(),
        model_gateway=DirectGateway(make_settings()),
    )

    response = service.evidence_pack(
        AgentEvidencePackRequest(mode="claims", claims=["alpha claim"], top_k=1, debug=True)
    )

    assert response.items[0].support_type == "direct"
    assert response.items[0].confidence < 0.5
    assert response.items[0].verified is False
