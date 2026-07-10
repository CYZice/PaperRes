from fastapi.testclient import TestClient

from app.api.routes import evidence as evidence_routes
from app.core.config import Settings
from app.db.session import get_db
from app.main import app
from app.models.evidence_representation import EvidenceRepresentation
from app.models.evidence_unit import EvidenceUnit
from app.schemas.evidence import EvidenceFilters, EvidenceSearchRequest
from app.services.embedding_index_service import VECTOR_DIMENSION
from app.services.model_gateway import FakeModelGateway, RerankResult
from app.services.retrieval_service import RetrievalError, RetrievalService


def make_settings(**values) -> Settings:
    return Settings(_env_file=None, **values)


class FakeResult:
    def __init__(self, rows) -> None:
        self.rows = rows

    def all(self):
        return self.rows


class FakeSession:
    def __init__(self, rows=None) -> None:
        self.rows = rows or []
        self.statements = []

    def execute(self, statement):
        self.statements.append(statement)
        return FakeResult(self.rows)


class BadDimensionGateway(FakeModelGateway):
    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        return [[0.1, 0.2]]


class ReverseRerankGateway(FakeModelGateway):
    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.documents = []

    def rerank(self, query: str, documents: list[str], top_k: int) -> list[RerankResult]:
        self.documents = documents
        return [
            RerankResult(index=index, score=1.0 - rank * 0.1)
            for rank, index in enumerate(range(top_k - 1, -1, -1))
        ]


class FailingRerankGateway(FakeModelGateway):
    def rerank(self, query: str, documents: list[str], top_k: int) -> list[RerankResult]:
        raise RuntimeError("rerank unavailable")


def make_evidence(
    evidence_id: str,
    content: str,
    section: str = "method",
    block_type: str = "paragraph",
    metadata: dict | None = None,
) -> EvidenceUnit:
    return EvidenceUnit(
        evidence_id=evidence_id,
        paper_id="paper_1",
        page=1,
        section=section,
        modality="text",
        block_type=block_type,
        content=content,
        exclude_from_retrieval=False,
        render_policy="visible",
        evidence_metadata=metadata,
    )


def make_representation(evidence_id: str, content: str) -> EvidenceRepresentation:
    return EvidenceRepresentation(
        representation_id=f"{evidence_id}_weak",
        evidence_id=evidence_id,
        repr_type="weak",
        text=content,
        text_hash=f"hash-{evidence_id}",
        status="success",
        is_active=True,
        indexable=True,
        representation_metadata={"source": "test"},
    )


def make_row(
    evidence_id: str,
    content: str,
    distance: float,
    section: str = "method",
    block_type: str = "paragraph",
    metadata: dict | None = None,
):
    return (
        make_evidence(evidence_id, content, section, block_type, metadata),
        make_representation(evidence_id, content),
        distance,
    )


def test_search_returns_evidence_with_score() -> None:
    db = FakeSession(rows=[make_row("e1", "alpha", 0.0), make_row("e2", "beta", 1.0)])

    response = RetrievalService(db, make_settings()).search(
        EvidenceSearchRequest(query="alpha", top_k=2)
    )

    assert response.query == "alpha"
    assert response.embedding_model == "fake-embedding-1024"
    assert response.retrieval_mode == "hybrid"
    assert response.resolved_scope == "scientific"
    assert response.resolved_intent == "general"
    assert [item.evidence_id for item in response.evidence] == ["e1", "e2"]
    assert response.evidence[0].score == 1.0
    assert response.evidence[1].score == 0.5
    assert response.evidence[0].representation_id == "e1_weak"
    assert response.evidence[0].representation_metadata == {"source": "test"}
    params = db.statements[0].compile().params.values()
    assert "fake-embedding-1024" in params
    assert "success" in params
    assert VECTOR_DIMENSION in params
    assert "evidence_embeddings.text_hash = evidence_representations.text_hash" in str(
        db.statements[0]
    )
    assert len(db.statements) == 2
    assert "to_tsvector" in str(db.statements[1])


def test_search_applies_filters_to_statement() -> None:
    db = FakeSession(rows=[make_row("e1", "alpha", 0.0)])

    RetrievalService(db, make_settings()).search(
        EvidenceSearchRequest(
            query="alpha",
            top_k=2,
            filters=EvidenceFilters(
                paper_ids=["paper_1"],
                modality=["text"],
                section=["Methods"],
            ),
        )
    )

    compiled = str(db.statements[0])
    assert "evidence_units.paper_id" in compiled
    assert "evidence_units.modality" in compiled
    assert "evidence_units.section" in compiled


def test_search_defaults_to_scientific_retrieval_policy() -> None:
    db = FakeSession(rows=[make_row("e1", "alpha", 0.0)])

    RetrievalService(db, make_settings()).search(EvidenceSearchRequest(query="main result"))

    params = db.statements[0].compile().params.values()
    assert "retrieval_policy" in params
    assert "default_include" in params


def test_search_reference_intent_opens_references_scope() -> None:
    db = FakeSession(rows=[make_row("e1", "alpha", 0.0)])

    RetrievalService(db, make_settings()).search(
        EvidenceSearchRequest(query="What references does the paper cite?")
    )

    compiled = str(db.statements[0])
    assert "evidence_units.section" in compiled
    assert "evidence_units.modality" in compiled


def test_search_author_and_funding_intents_open_specific_scopes() -> None:
    db = FakeSession(rows=[make_row("e1", "alpha", 0.0)])

    RetrievalService(db, make_settings()).search(
        EvidenceSearchRequest(query="Who designed the experiments?")
    )
    RetrievalService(db, make_settings()).search(
        EvidenceSearchRequest(query="What funding supported this work?")
    )

    compiled_author = str(db.statements[0])
    compiled_funding = str(db.statements[2])
    assert any(
        "author_contributions" in str(statement.compile().params.values())
        for statement in db.statements[:2]
    )
    assert any(
        "funding" in str(statement.compile().params.values())
        for statement in db.statements[2:]
    )
    assert "evidence_units.section" in compiled_author
    assert "evidence_units.section" in compiled_funding


def test_search_supplementary_terms_open_supplementary_scope() -> None:
    db = FakeSession(rows=[make_row("e1", "alpha", 0.0)])

    RetrievalService(db, make_settings()).search(
        EvidenceSearchRequest(query="What is in the supplementary information?")
    )

    params = db.statements[0].compile().params.values()
    assert "supplementary" in params


def test_search_all_scope_keeps_conditional_index_available() -> None:
    db = FakeSession(rows=[make_row("e1", "alpha", 0.0)])

    RetrievalService(db, make_settings()).search(
        EvidenceSearchRequest(query="debug", scope="all")
    )

    params = db.statements[0].compile().params.values()
    assert "never_include" in params


def test_main_result_query_reranks_results_over_methods() -> None:
    db = FakeSession(
        rows=[
            make_row("method", "method text", 0.1, section="method"),
            make_row("result", "result text", 0.2, section="results"),
            make_row("discussion", "discussion text", 0.3, section="discussion"),
        ]
    )

    response = RetrievalService(db, make_settings()).search(
        EvidenceSearchRequest(query="What is the main result?", top_k=2, intent="main_result")
    )

    assert [item.evidence_id for item in response.evidence] == ["result", "discussion"]


def test_method_query_reranks_methods_first() -> None:
    db = FakeSession(
        rows=[
            make_row("result", "result text", 0.1, section="results"),
            make_row("method", "method text", 0.2, section="method"),
        ]
    )

    response = RetrievalService(db, make_settings()).search(
        EvidenceSearchRequest(query="What method was used?", top_k=2, intent="method")
    )

    assert [item.evidence_id for item in response.evidence] == ["method", "result"]


def test_auto_intent_stays_general_without_llm_detection() -> None:
    db = FakeSession(
        rows=[
            make_row("result", "result text", 0.1, section="results"),
            make_row("method", "method text", 0.2, section="method"),
        ]
    )

    response = RetrievalService(db, make_settings()).search(
        EvidenceSearchRequest(query="What method was used?", top_k=2)
    )

    assert response.resolved_intent == "general"
    assert response.evidence[0].score_breakdown["intent_source"] == "fallback"


def test_rerank_changes_final_order_and_breakdown() -> None:
    settings = make_settings(rerank_enabled=True)
    gateway = ReverseRerankGateway(settings)
    db = FakeSession(
        rows=[
            make_row("e1", "alpha first", 0.0),
            make_row("e2", "alpha second", 0.2),
            make_row("e3", "alpha third", 0.3),
        ]
    )

    response = RetrievalService(db, settings, model_gateway=gateway).search(
        EvidenceSearchRequest(query="alpha", top_k=2)
    )

    assert response.retrieval_mode == "hybrid_rerank"
    assert [item.evidence_id for item in response.evidence] == ["e2", "e1"]
    assert response.evidence[0].score == 1.0
    assert response.evidence[0].score_breakdown["rerank_rank"] == 1
    assert response.evidence[0].score_breakdown["rerank_score"] == 1.0
    assert response.evidence[0].score_breakdown["intent_source"] == "fallback"
    assert gateway.documents


def test_rerank_failure_keeps_hybrid_order() -> None:
    settings = make_settings(rerank_enabled=True)
    db = FakeSession(
        rows=[
            make_row("e1", "alpha first", 0.0),
            make_row("e2", "alpha second", 0.2),
        ]
    )

    response = RetrievalService(
        db,
        settings,
        model_gateway=FailingRerankGateway(settings),
    ).search(EvidenceSearchRequest(query="alpha", top_k=2))

    assert response.retrieval_mode == "hybrid"
    assert [item.evidence_id for item in response.evidence] == ["e1", "e2"]
    assert response.warnings == ["RERANK_FAILED:RuntimeError"]
    assert response.evidence[0].score_breakdown["rerank_score"] is None


def test_rerank_receives_deduplicated_evidence() -> None:
    settings = make_settings(rerank_enabled=True)
    gateway = ReverseRerankGateway(settings)
    evidence = make_evidence("e1", "alpha")
    db = FakeSession(
        rows=[
            (evidence, make_representation("e1", "low"), 1.0),
            (evidence, make_representation("e1", "high"), 0.0),
        ]
    )

    response = RetrievalService(db, settings, model_gateway=gateway).search(
        EvidenceSearchRequest(query="alpha", top_k=2)
    )

    assert len(response.evidence) == 1
    assert len(gateway.documents) == 1


def test_search_returns_empty_list_when_no_embeddings() -> None:
    response = RetrievalService(FakeSession(), make_settings()).search(
        EvidenceSearchRequest(query="alpha", top_k=2)
    )

    assert response.evidence == []


def test_search_rejects_blank_query() -> None:
    try:
        RetrievalService(FakeSession(), make_settings()).search(
            EvidenceSearchRequest(query=" ", top_k=2)
        )
    except RetrievalError as exc:
        assert "Query must not be empty" in str(exc)
    else:
        raise AssertionError("Expected blank query to fail.")


def test_search_rejects_wrong_query_embedding_dimension() -> None:
    service = RetrievalService(
        FakeSession(),
        make_settings(),
        model_gateway=BadDimensionGateway(make_settings()),
    )

    try:
        service.search(EvidenceSearchRequest(query="alpha", top_k=2))
    except RetrievalError as exc:
        assert "expected 1024" in str(exc)
    else:
        raise AssertionError("Expected wrong embedding dimension to fail.")


def test_search_endpoint_returns_response(monkeypatch) -> None:
    db = FakeSession(rows=[make_row("e1", "alpha", 0.0)])
    monkeypatch.setattr(evidence_routes, "get_settings", make_settings)

    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    try:
        response = TestClient(app).post(
            "/evidence/search", json={"query": "alpha", "top_k": 1}
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["query"] == "alpha"
    assert body["embedding_model"] == "fake-embedding-1024"
    assert body["evidence"][0]["evidence_id"] == "e1"


def test_search_endpoint_rejects_empty_query() -> None:
    response = TestClient(app).post("/evidence/search", json={"query": "", "top_k": 1})

    assert response.status_code == 422


def test_search_endpoint_maps_model_config_error(monkeypatch) -> None:
    def fake_settings():
        return make_settings(embedding_provider="dashscope")

    monkeypatch.setattr(evidence_routes, "get_settings", fake_settings)

    response = TestClient(app).post("/evidence/search", json={"query": "alpha", "top_k": 1})

    assert response.status_code == 503
