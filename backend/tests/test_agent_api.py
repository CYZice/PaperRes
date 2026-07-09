from fastapi.testclient import TestClient

from app.api.routes import agent as agent_routes
from app.core.config import Settings
from app.db.session import get_db
from app.main import app
from app.models.evidence_representation import EvidenceRepresentation
from app.models.evidence_unit import EvidenceUnit
from app.models.paper import Paper


def make_settings(**values) -> Settings:
    values.setdefault("model_provider", "fake")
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


class FakeSession:
    def __init__(self, evidence=None, representations=None, papers=None, rows=None) -> None:
        self.evidence = {item.evidence_id: item for item in evidence or []}
        self.representations = representations or []
        self.papers = {item.paper_id: item for item in papers or []}
        self.rows = rows or []

    def execute(self, statement):
        return FakeResult(self.rows)

    def scalars(self, statement):
        text = str(statement)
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
        return None


def make_evidence(
    evidence_id: str = "e1",
    content: str = "alpha result text",
    modality: str = "text",
    asset_path: str | None = None,
) -> EvidenceUnit:
    return EvidenceUnit(
        evidence_id=evidence_id,
        paper_id="paper_1",
        page=3,
        section="results",
        modality=modality,
        block_type="paragraph",
        block_order=7,
        content=content,
        bbox=[1, 2, 3, 4],
        asset_path=asset_path,
        exclude_from_retrieval=False,
        render_policy="visible",
        evidence_metadata={"retrieval_scope": "scientific", "retrieval_policy": "default_include"},
    )


def make_representation(evidence_id: str = "e1", text: str = "alpha result text"):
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


def test_agent_search_returns_source_location(monkeypatch) -> None:
    db = make_db()
    monkeypatch.setattr(agent_routes, "get_settings", make_settings)
    app.dependency_overrides[get_db] = override_db(db)
    try:
        response = TestClient(app).post(
            "/agent/evidence/search", json={"query": "alpha", "top_k": 1}
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    hit = response.json()["hits"][0]
    assert hit["evidence_id"] == "e1"
    assert hit["paper_title"] == "Paper Title"
    assert hit["source_location"]["page"] == 3
    assert hit["source_location"]["bbox"] == [1, 2, 3, 4]
    assert hit["content_api"].startswith("/agent/content")


def test_agent_content_pack_and_source(monkeypatch) -> None:
    db = make_db()
    monkeypatch.setattr(agent_routes, "get_settings", make_settings)
    app.dependency_overrides[get_db] = override_db(db)
    try:
        client = TestClient(app)
        content = client.get("/agent/content", params={"evidence_id": "e1"})
        pack = client.post(
            "/agent/evidence_pack",
            json={"mode": "query", "query": "alpha", "top_k": 1},
        )
        source = client.get("/agent/source/e1")
    finally:
        app.dependency_overrides.clear()

    assert content.status_code == 200
    assert content.json()["current"]["source_location"]["evidence_id"] == "e1"
    assert pack.status_code == 200
    pack_body = pack.json()
    assert pack_body["evidence_pack"][0]["confidence"] == 1.0
    assert "### [E1]" in pack_body["evidence_markdown"]
    assert pack_body["evidence_pack"][0]["source_location"]["evidence_id"] == "e1"
    assert source.status_code == 200
    assert source.json()["source_location"]["bbox"] == [1, 2, 3, 4]


def test_agent_citation_grounding_marks_unverified(monkeypatch) -> None:
    db = make_db()
    monkeypatch.setattr(agent_routes, "get_settings", make_settings)
    app.dependency_overrides[get_db] = override_db(db)
    try:
        response = TestClient(app).post(
            "/agent/citation_grounding",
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
            "/agent/citation_grounding",
            json={
                "draft_answer": "alpha result text. unsupported claim",
                "top_k_per_claim": 1,
                "score_threshold": 1.0,
            },
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["citations"]
    assert "[E1]" in body["grounded_answer"]
