from fastapi.testclient import TestClient

from app.api.routes import agent as agent_routes
from app.core.config import Settings
from app.db.session import get_db
from app.main import app
from app.models.evidence_unit import EvidenceUnit
from app.models.paper import Paper
from app.models.resource_asset import ResourceAsset


class FakeScalars:
    def __init__(self, rows) -> None:
        self.rows = rows

    def all(self):
        return self.rows

    def first(self):
        return self.rows[0] if self.rows else None


class FakeSession:
    def __init__(self, papers=None, evidence=None, assets=None) -> None:
        self.papers = {item.paper_id: item for item in papers or []}
        self.evidence = evidence or []
        self.assets = {item.asset_id: item for item in assets or []}

    def get(self, model, item_id):
        if model is Paper:
            return self.papers.get(item_id)
        if model is EvidenceUnit:
            for item in self.evidence:
                if item.evidence_id == item_id:
                    return item
        if model is ResourceAsset:
            return self.assets.get(item_id)
        return None

    def scalar(self, statement):
        return len(self.papers)

    def scalars(self, statement):
        text = str(statement)
        if "resource_assets" in text:
            rows = list(self.assets.values())
            if "fig1" in text:
                rows = [item for item in rows if item.evidence_id == "fig1"]
            return FakeScalars(rows)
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


def make_settings(storage_root: str) -> Settings:
    return Settings(_env_file=None, model_provider="fake", storage_root=storage_root)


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
        assets=[
            ResourceAsset(
                asset_id="asset_fig1",
                paper_id="paper_1",
                evidence_id="fig1",
                asset_type="figure",
                variant="original",
                mime_type="image/png",
                relative_path="parsed/paper_1/images/fig1.png",
                file_name="fig1.png",
            )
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
    assert resource.json()["asset_id"] == "asset_fig1"
    assert resource.json()["download_available"] is True
    assert "file_name" not in resource.json()
    assert "download_url" not in resource.json()
    assert "relative_path" not in resource.json()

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

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "RESOURCE_NOT_FOUND"


def test_agent_resource_downloads_file_and_text_assets(tmp_path, monkeypatch) -> None:
    image_dir = tmp_path / "parsed" / "paper_1" / "images"
    image_dir.mkdir(parents=True)
    (image_dir / "fig1.png").write_bytes(b"png")
    db = FakeSession(
        papers=[Paper(paper_id="paper_1", title="Alpha Paper")],
        assets=[
            ResourceAsset(
                asset_id="asset_fig1",
                paper_id="paper_1",
                evidence_id="fig1",
                asset_type="figure",
                variant="original",
                mime_type="image/png",
                relative_path="parsed/paper_1/images/fig1.png",
                file_name="fig1.png",
            ),
            ResourceAsset(
                asset_id="asset_table",
                paper_id="paper_1",
                evidence_id="tbl1",
                asset_type="table",
                variant="markdown",
                mime_type="text/markdown",
                content_text="| A |\n| --- |\n| 1 |",
                file_name="table.md",
            ),
        ],
    )
    monkeypatch.setattr(agent_routes, "get_settings", lambda: make_settings(str(tmp_path)))
    app.dependency_overrides[get_db] = override_db(db)
    try:
        client = TestClient(app)
        image = client.get("/api/v1/agent/resources/asset_fig1/download")
        table = client.get("/api/v1/agent/resources/asset_table/download")
    finally:
        app.dependency_overrides.clear()

    assert image.status_code == 200
    assert image.content == b"png"
    assert image.headers["content-type"] == "image/png"
    assert table.status_code == 200
    assert "| A |" in table.text
    assert table.headers["content-type"].startswith("text/markdown")


def test_agent_resource_rejects_bad_mime_and_unsafe_path(tmp_path, monkeypatch) -> None:
    db = FakeSession(
        papers=[Paper(paper_id="paper_1", title="Alpha Paper")],
        assets=[
            ResourceAsset(
                asset_id="asset_bad_mime",
                paper_id="paper_1",
                asset_type="figure",
                variant="original",
                mime_type="application/x-msdownload",
                relative_path="ok.bin",
            ),
            ResourceAsset(
                asset_id="asset_escape",
                paper_id="paper_1",
                asset_type="figure",
                variant="original",
                mime_type="image/png",
                relative_path="../outside.png",
            ),
        ],
    )
    monkeypatch.setattr(agent_routes, "get_settings", lambda: make_settings(str(tmp_path)))
    app.dependency_overrides[get_db] = override_db(db)
    try:
        client = TestClient(app)
        bad_mime = client.get("/api/v1/agent/resources/asset_bad_mime")
        unsafe = client.get("/api/v1/agent/resources/asset_escape/download")
    finally:
        app.dependency_overrides.clear()

    assert bad_mime.status_code == 415
    assert bad_mime.json()["error"]["code"] == "UNSUPPORTED_RESOURCE_MIME"
    assert unsafe.status_code == 403
    assert unsafe.json()["error"]["code"] == "RESOURCE_PATH_FORBIDDEN"
