from fastapi.testclient import TestClient

from app.db.session import get_db
from app.main import app
from app.models.evidence_unit import EvidenceUnit
from app.models.paper import Paper


class FakeScalars:
    def __init__(self, rows) -> None:
        self.rows = rows

    def all(self):
        return self.rows


class FakeSession:
    def __init__(self, papers=None, evidence=None) -> None:
        self.papers = {item.paper_id: item for item in papers or []}
        self.evidence = evidence or []

    def get(self, model, item_id):
        if model is Paper:
            return self.papers.get(item_id)
        if model is EvidenceUnit:
            for item in self.evidence:
                if item.evidence_id == item_id:
                    return item
        return None

    def scalar(self, statement):
        return len(self.papers)

    def scalars(self, statement):
        text = str(statement)
        if "papers" in text:
            return FakeScalars(list(self.papers.values()))
        if "figure" in text:
            return FakeScalars([item for item in self.evidence if item.modality == "figure"])
        if "table" in text:
            return FakeScalars([item for item in self.evidence if item.modality == "table"])
        if "formula" in text:
            return FakeScalars([item for item in self.evidence if item.modality == "formula"])
        return FakeScalars(self.evidence)


def override_db(db):
    def _override():
        yield db

    return _override


def make_evidence(evidence_id: str, modality: str, content: str, asset_path: str | None = None):
    return EvidenceUnit(
        evidence_id=evidence_id,
        paper_id="paper_1",
        page=1,
        section="results",
        modality=modality,
        block_type=modality,
        block_order=1,
        content=content,
        bbox=[0, 0, 10, 10],
        asset_path=asset_path,
        exclude_from_retrieval=False,
        render_policy="visible",
    )


def test_papers_reserved_agent_routes_return_stable_shapes() -> None:
    db = FakeSession(
        papers=[Paper(paper_id="paper_1", title="Alpha Paper", year=2024)],
        evidence=[
            make_evidence("fig1", "figure", "Figure 1 shows alpha.", "fig1.png"),
            make_evidence("txt1", "text", "body text"),
        ],
    )
    app.dependency_overrides[get_db] = override_db(db)
    try:
        client = TestClient(app)
        meta = client.post("/api/v1/papers/meta_search", json={"query": "Alpha"})
        content = client.get("/api/v1/papers/paper_1/content", params={"offset": 0, "limit": 20})
        figures = client.get("/api/v1/papers/paper_1/figures")
        resource = client.get("/api/v1/agent/resources/fig1")
    finally:
        app.dependency_overrides.clear()

    assert meta.status_code == 200
    assert meta.json()["schema_version"] == "paper_meta_search.v1"
    assert meta.json()["capabilities"][0]["status"] == "partial"
    assert content.status_code == 200
    assert content.json()["schema_version"] == "paper_offset_content.v1"
    assert "covered_evidence_ids" in content.json()
    assert figures.status_code == 200
    assert figures.json()["schema_version"] == "paper_resource_list.v1"
    assert figures.json()["resources"][0]["source_location"]["evidence_id"] == "fig1"
    assert resource.status_code == 200
    assert resource.json()["file_name"] == "fig1.png"
    assert resource.json()["download_url"] == "/api/v1/agent/resources/fig1/download"

    assert client.post("/papers/meta_search", json={"query": "Alpha"}).status_code == 404
    assert client.get("/agent/resources/fig1").status_code == 404


def test_agent_resource_without_asset_path_returns_501() -> None:
    db = FakeSession(
        papers=[Paper(paper_id="paper_1", title="Alpha Paper")],
        evidence=[make_evidence("txt1", "text", "body text")],
    )
    app.dependency_overrides[get_db] = override_db(db)
    try:
        response = TestClient(app).get("/api/v1/agent/resources/txt1")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 501
    assert response.json()["error"]["code"] == "RESOURCE_NOT_READY"
