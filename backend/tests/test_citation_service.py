from fastapi.testclient import TestClient

from app.api.routes import citations as citations_routes
from app.db.session import get_db
from app.main import app
from app.models.evidence_unit import EvidenceUnit
from app.models.paper import Paper
from app.services.citation_service import CitationNotFoundError, CitationService


def make_settings(tmp_path=None):
    return type("Settings", (), {"storage_root": str(tmp_path or ".")})()


class FakeSession:
    def __init__(self, evidence=None, paper=None) -> None:
        self.evidence = evidence
        self.paper = paper

    def get(self, model, item_id):
        if model is EvidenceUnit and self.evidence and self.evidence.evidence_id == item_id:
            return self.evidence
        if model is Paper and self.paper and self.paper.paper_id == item_id:
            return self.paper
        return None


def make_evidence() -> EvidenceUnit:
    return EvidenceUnit(
        evidence_id="e1",
        paper_id="paper_1",
        page=3,
        section="Results",
        modality="text",
        block_type="paragraph",
        content="alpha\n beta",
        exclude_from_retrieval=False,
        render_policy="visible",
        bbox=[1, 2, 3, 4],
        parser="mineru",
    )


def test_resolve_citation_returns_pdf_path_and_quote() -> None:
    db = FakeSession(make_evidence(), Paper(paper_id="paper_1", pdf_path="D:/paper.pdf"))

    response = CitationService(db, make_settings()).resolve("e1")

    assert response.evidence_id == "e1"
    assert response.paper_id == "paper_1"
    assert response.pdf_path == "D:/paper.pdf"
    assert response.pdf_url == "/files/pdfs/paper_1.pdf"
    assert response.page == 3
    assert response.page_index == 2
    assert response.bbox == [1, 2, 3, 4]
    assert response.bbox_format == "mineru_0_1000"
    assert response.bbox_normalized == [0.001, 0.002, 0.003, 0.004]
    assert response.page_size is None
    assert response.quote == "alpha beta"


def test_resolve_citation_prefers_stored_normalized_bbox() -> None:
    evidence = make_evidence()
    evidence.evidence_metadata = {
        "bbox_format": "mineru_0_1000",
        "bbox_normalized": [0.063, 0.903, 0.494, 0.945],
    }
    paper = Paper(
        paper_id="paper_1",
        pdf_path="D:/paper.pdf",
    )
    db = FakeSession(evidence, paper)

    response = CitationService(db, make_settings()).resolve("e1")

    assert response.bbox_format == "mineru_0_1000"
    assert response.bbox_normalized == [0.063, 0.903, 0.494, 0.945]
    assert response.page_size is None


def test_resolve_citation_missing_evidence() -> None:
    try:
        CitationService(FakeSession(), make_settings()).resolve("missing")
    except CitationNotFoundError as exc:
        assert "Evidence not found" in str(exc)
    else:
        raise AssertionError("Expected missing citation to fail.")


def test_resolve_citation_endpoint_returns_response() -> None:
    db = FakeSession(make_evidence(), Paper(paper_id="paper_1", pdf_path="D:/paper.pdf"))
    citations_routes.get_settings.cache_clear()

    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    try:
        response = TestClient(app).get("/citations/e1")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["pdf_path"] == "D:/paper.pdf"
    assert body["pdf_url"] == "/files/pdfs/paper_1.pdf"
    assert body["page_index"] == 2
    assert body["bbox_normalized"] == [0.001, 0.002, 0.003, 0.004]
    assert body["quote"] == "alpha beta"


def test_resolve_citation_endpoint_returns_404() -> None:
    def override_db():
        yield FakeSession()

    app.dependency_overrides[get_db] = override_db
    try:
        response = TestClient(app).get("/citations/missing")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 404
