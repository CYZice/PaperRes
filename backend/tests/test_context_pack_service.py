from fastapi.testclient import TestClient

from app.api.routes import evidence as evidence_routes
from app.core.config import Settings
from app.db.session import get_db
from app.main import app
from app.models.evidence_representation import EvidenceRepresentation
from app.models.evidence_unit import EvidenceUnit
from app.models.paper import Paper
from app.schemas.evidence import ContextPackRequest, EvidenceFilters
from app.services.context_pack_service import ContextPackService, evidence_quote
from app.services.model_gateway import FakeModelGateway


def make_settings(**values) -> Settings:
    return Settings(_env_file=None, **values)


class FakeResult:
    def __init__(self, rows) -> None:
        self.rows = rows

    def all(self):
        return self.rows


class FakeSession:
    def __init__(self, rows=None, papers=None) -> None:
        self.rows = rows or []
        self.papers = {paper.paper_id: paper for paper in papers or []}
        self.statements = []

    def execute(self, statement):
        self.statements.append(statement)
        return FakeResult(self.rows)

    def get(self, model, item_id):
        if model is Paper:
            return self.papers.get(item_id)
        return None


class BadJsonGateway(FakeModelGateway):
    def complete_json(self, system: str, user: str):
        return {"usable_summary": "", "support_type": "maybe"}


class MissingItemsGateway(FakeModelGateway):
    def complete_json(self, system: str, user: str):
        return {"items": "not-a-list"}


class FailingGateway(FakeModelGateway):
    def complete_json(self, system: str, user: str):
        raise ValueError("boom")


class BatchJsonGateway(FakeModelGateway):
    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.calls = []

    def complete_json(self, system: str, user: str):
        self.calls.append((system, user))
        return {
            "items": [
                {
                    "evidence_id": "e1",
                    "usable_summary": "summary one",
                    "support_type": "background",
                },
                {
                    "evidence_id": "e2",
                    "usable_summary": "summary two",
                    "support_type": "contradictory",
                },
            ]
        }


class ListJsonGateway(FakeModelGateway):
    def complete_json(self, system: str, user: str):
        return {
            "items": [
                {
                    "evidence_id": "e1",
                    "usable_summary": "summary from wrapped list",
                    "support_type": "direct",
                }
            ]
        }


class EvidenceKeyJsonGateway(FakeModelGateway):
    def complete_json(self, system: str, user: str):
        return {
            "evidence": [
                {
                    "evidence_id": "e1",
                    "usable_summary": "summary from evidence key",
                    "support_type": "direct",
                }
            ]
        }


def make_evidence(evidence_id: str, content: str) -> EvidenceUnit:
    return EvidenceUnit(
        evidence_id=evidence_id,
        paper_id="paper_1",
        page=1,
        section="Methods",
        modality="text",
        block_type="paragraph",
        content=content,
        exclude_from_retrieval=False,
        render_policy="visible",
    )


def make_representation(evidence_id: str, text: str) -> EvidenceRepresentation:
    return EvidenceRepresentation(
        representation_id=f"{evidence_id}_weak",
        evidence_id=evidence_id,
        repr_type="weak",
        text=text,
        text_hash=f"hash-{evidence_id}",
        status="success",
        is_active=True,
        indexable=True,
    )


def make_row(evidence_id: str, content: str, distance: float):
    return (
        make_evidence(evidence_id, content),
        make_representation(evidence_id, content),
        distance,
    )


def test_context_pack_assigns_citation_keys_and_references() -> None:
    paper = Paper(paper_id="paper_1", title="Paper Title", authors=[{"name": "A"}], year=2024)
    db = FakeSession(
        rows=[make_row("e1", "alpha", 0.0), make_row("e2", "beta", 1.0)],
        papers=[paper],
    )

    response = ContextPackService(
        db,
        make_settings(),
        model_gateway=BadJsonGateway(make_settings()),
    ).build(ContextPackRequest(query="alpha", top_k=2))

    assert [item.citation_key for item in response.context_pack] == ["[1]", "[2]"]
    assert response.context_pack[0].representation_id == "e1_weak"
    assert response.context_pack[0].paper_title == "Paper Title"
    assert response.context_pack[0].usable_summary == "alpha"
    assert response.context_pack[0].support_type == "support_type_unverified"
    assert [item.evidence_id for item in response.references] == ["e1", "e2"]
    assert response.references[0].citation_key == "[1]"
    assert response.references[0].citation_keys == ["[1]"]


def test_context_pack_fallbacks_to_unverified_when_model_fails() -> None:
    paper = Paper(paper_id="paper_1", title="Paper Title")
    db = FakeSession(rows=[make_row("e1", "alpha", 0.0)], papers=[paper])

    response = ContextPackService(
        db,
        make_settings(),
        model_gateway=FailingGateway(make_settings()),
    ).build(ContextPackRequest(query="alpha", top_k=1))

    assert response.context_pack[0].usable_summary == "alpha"
    assert response.context_pack[0].support_type == "support_type_unverified"


def test_context_pack_fallbacks_to_unverified_when_items_missing() -> None:
    paper = Paper(paper_id="paper_1", title="Paper Title")
    db = FakeSession(rows=[make_row("e1", "alpha", 0.0)], papers=[paper])

    response = ContextPackService(
        db,
        make_settings(),
        model_gateway=MissingItemsGateway(make_settings()),
    ).build(ContextPackRequest(query="alpha", top_k=1))

    assert response.context_pack[0].support_type == "support_type_unverified"


def test_context_pack_uses_single_batch_enrichment_call() -> None:
    paper = Paper(paper_id="paper_1", title="Paper Title")
    gateway = BatchJsonGateway(make_settings())
    db = FakeSession(
        rows=[make_row("e1", "alpha", 0.0), make_row("e2", "beta", 1.0)],
        papers=[paper],
    )

    response = ContextPackService(db, make_settings(), model_gateway=gateway).build(
        ContextPackRequest(query="alpha", top_k=2)
    )

    assert len(gateway.calls) == 1
    assert response.context_pack[0].usable_summary == "summary one"
    assert response.context_pack[0].support_type == "background"
    assert response.context_pack[1].usable_summary == "summary two"
    assert response.context_pack[1].support_type == "contradictory"
    system_prompt = gateway.calls[0][0]
    assert 'key named "items"' in system_prompt
    assert 'Do not use "evidence", "results", arrays at the top level' in system_prompt
    assert "EXAMPLE INPUT" in system_prompt
    assert "EXAMPLE JSON OUTPUT" in system_prompt
    assert '"items"' in system_prompt


def test_context_pack_validates_structured_items() -> None:
    paper = Paper(paper_id="paper_1", title="Paper Title")
    db = FakeSession(rows=[make_row("e1", "alpha", 0.0)], papers=[paper])

    response = ContextPackService(
        db,
        make_settings(),
        model_gateway=ListJsonGateway(make_settings()),
    ).build(ContextPackRequest(query="alpha", top_k=1))

    assert response.context_pack[0].usable_summary == "summary from wrapped list"
    assert response.context_pack[0].support_type == "direct"


def test_context_pack_accepts_evidence_key_from_model_output() -> None:
    paper = Paper(paper_id="paper_1", title="Paper Title")
    db = FakeSession(rows=[make_row("e1", "alpha", 0.0)], papers=[paper])

    response = ContextPackService(
        db,
        make_settings(),
        model_gateway=EvidenceKeyJsonGateway(make_settings()),
    ).build(ContextPackRequest(query="alpha", top_k=1))

    assert response.context_pack[0].usable_summary == "summary from evidence key"
    assert response.context_pack[0].support_type == "direct"


def test_context_pack_paper_reference_mode_deduplicates_paper() -> None:
    paper = Paper(paper_id="paper_1", title="Paper Title")
    db = FakeSession(
        rows=[make_row("e1", "alpha", 0.0), make_row("e2", "beta", 1.0)],
        papers=[paper],
    )

    response = ContextPackService(
        db,
        make_settings(),
        model_gateway=BadJsonGateway(make_settings()),
    ).build(ContextPackRequest(query="alpha", top_k=2, reference_mode="paper"))

    assert len(response.references) == 1
    assert response.references[0].paper_id == "paper_1"
    assert response.references[0].citation_key is None
    assert response.references[0].citation_keys == ["[1]", "[2]"]
    assert response.references[0].evidence_ids == ["e1", "e2"]


def test_context_pack_passes_filters_to_retrieval() -> None:
    db = FakeSession(rows=[make_row("e1", "alpha", 0.0)], papers=[Paper(paper_id="paper_1")])

    ContextPackService(db, make_settings(), model_gateway=BadJsonGateway(make_settings())).build(
        ContextPackRequest(
            query="alpha",
            top_k=1,
            filters=EvidenceFilters(paper_ids=["paper_1"], modality=["text"]),
        )
    )

    compiled = str(db.statements[0])
    assert "evidence_units.paper_id" in compiled
    assert "evidence_units.modality" in compiled


def test_evidence_quote_cleans_whitespace_and_truncates() -> None:
    quote = evidence_quote(" alpha\n\n beta\t" + ("x" * 700))

    assert "\n" not in quote
    assert "\t" not in quote
    assert quote.startswith("alpha beta")
    assert len(quote) == 600
    assert quote.endswith("...")


def test_context_pack_endpoint_returns_response(monkeypatch) -> None:
    db = FakeSession(rows=[make_row("e1", "alpha", 0.0)], papers=[Paper(paper_id="paper_1")])
    monkeypatch.setattr(evidence_routes, "get_settings", make_settings)

    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    try:
        response = TestClient(app).post(
            "/evidence/context_pack", json={"query": "alpha", "top_k": 1}
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["query"] == "alpha"
    assert body["context_pack"][0]["citation_key"] == "[1]"
    assert body["references"][0]["evidence_id"] == "e1"


def test_context_pack_endpoint_rejects_empty_query() -> None:
    response = TestClient(app).post("/evidence/context_pack", json={"query": "", "top_k": 1})

    assert response.status_code == 422
