import json
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile

from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.db.session import get_db
from app.main import app
from app.models.ingestion_task import IngestionTask
from app.models.paper import Paper
from app.services.mineru_service import MinerUService


class FakeResponse:
    def __init__(self, json_body=None, status_code=200, content=b"") -> None:
        self._json_body = json_body or {}
        self.status_code = status_code
        self.content = content

    def json(self):
        return self._json_body

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeMinerUClient:
    def __init__(self, zip_bytes=b"") -> None:
        self.zip_bytes = zip_bytes
        self.posts = []
        self.puts = []

    def post(self, url, headers=None, json=None, timeout=None):
        self.posts.append((url, headers, json, timeout))
        return FakeResponse(
            {
                "code": 0,
                "msg": "ok",
                "data": {"batch_id": "batch_1", "file_urls": ["https://upload"]},
            }
        )

    def put(self, url, data=None, timeout=None):
        self.puts.append((url, data.read(), timeout))
        return FakeResponse(status_code=200)

    def get(self, url, headers=None, timeout=None):
        if "extract-results" in url:
            return FakeResponse(
                {
                    "code": 0,
                    "msg": "ok",
                    "data": {
                        "batch_id": "batch_1",
                        "extract_result": [
                            {
                                "file_name": "paper.pdf",
                                "state": "done",
                                "err_msg": "",
                                "full_zip_url": "https://zip",
                            }
                        ],
                    },
                }
            )
        return FakeResponse(content=self.zip_bytes)


class FailedMinerUClient(FakeMinerUClient):
    def get(self, url, headers=None, timeout=None):
        return FakeResponse(
            {
                "code": 0,
                "msg": "ok",
                "data": {
                    "batch_id": "batch_1",
                    "extract_result": [
                        {
                            "file_name": "paper.pdf",
                            "state": "failed",
                            "err_msg": "bad pdf",
                        }
                    ],
                },
            }
        )


class FakeSession:
    def __init__(self, paper=None, task=None) -> None:
        self.paper = paper
        self.task = task
        self.added = []
        self.commits = 0

    def get(self, model, item_id):
        if model is Paper and self.paper and self.paper.paper_id == item_id:
            return self.paper
        return None

    def scalar(self, statement):
        return self.task

    def add(self, obj) -> None:
        self.added.append(obj)
        if isinstance(obj, IngestionTask):
            self.task = obj

    def commit(self) -> None:
        self.commits += 1


def make_settings(tmp_path, token="token"):
    return SimpleNamespace(
        storage_root=str(tmp_path),
        mineru_api_token=token,
        mineru_base_url="https://mineru.net",
        mineru_model_version="vlm",
        mineru_language="ch",
        mineru_enable_table=True,
        mineru_enable_formula=True,
        mineru_is_ocr=False,
    )


def make_zip() -> bytes:
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr("full.md", "# Parsed")
        archive.writestr("content_list.json", "[]")
    return output.getvalue()


def test_submit_parse_updates_task_and_metadata(tmp_path) -> None:
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n")
    paper = Paper(paper_id="paper_1", pdf_path=str(pdf_path), paper_metadata={})
    task = IngestionTask(task_id="task_1", paper_id="paper_1")
    db = FakeSession(paper=paper, task=task)
    client = FakeMinerUClient()

    response = MinerUService(db, make_settings(tmp_path), client).submit_parse(paper)

    assert response.status == "parsing"
    assert response.stage == "mineru_submitted"
    assert response.mineru_batch_id == "batch_1"
    assert paper.paper_metadata["mineru_state"] == "pending"
    assert client.puts[0][1] == b"%PDF-1.4\n"


def test_poll_parse_done_downloads_and_extracts_zip(tmp_path) -> None:
    paper = Paper(
        paper_id="paper_1",
        pdf_path=str(tmp_path / "paper.pdf"),
        paper_metadata={"mineru_batch_id": "batch_1"},
    )
    task = IngestionTask(task_id="task_1", paper_id="paper_1")
    db = FakeSession(paper=paper, task=task)

    response = MinerUService(db, make_settings(tmp_path), FakeMinerUClient(make_zip())).poll_parse(
        paper
    )

    parsed_dir = tmp_path / "parsed" / "paper_1"
    assert response.status == "parsed"
    assert response.stage == "mineru_done"
    assert (parsed_dir / "full.md").read_text(encoding="utf-8") == "# Parsed"
    assert (parsed_dir / "mineru_result.json").exists()
    manifest = parsed_dir / "artifact_manifest.json"
    assert manifest.exists()
    manifest_body = json.loads(manifest.read_text(encoding="utf-8"))
    assert manifest_body["schema_version"] == "artifact_manifest.v1"
    assert manifest_body["parsers"]["mineru"]["content_list_path"] == "content_list.json"
    assert paper.paper_metadata["mineru_state"] == "done"
    assert paper.paper_metadata["artifact_manifest_path"] == str(manifest)
    assert paper.paper_metadata["parse_quality"]["status"] == "good"
    assert paper.paper_metadata["parse_quality"]["structure_quality"] == "partial"


def test_poll_parse_failed_marks_task_failed(tmp_path) -> None:
    paper = Paper(
        paper_id="paper_1",
        pdf_path=str(tmp_path / "paper.pdf"),
        paper_metadata={"mineru_batch_id": "batch_1"},
    )
    task = IngestionTask(task_id="task_1", paper_id="paper_1")
    db = FakeSession(paper=paper, task=task)

    response = MinerUService(db, make_settings(tmp_path), FailedMinerUClient()).poll_parse(paper)

    assert response.status == "failed"
    assert response.stage == "mineru_failed"
    assert response.error_message == "bad pdf"
    assert paper.paper_metadata["last_parse_error"] == "bad pdf"
    assert paper.paper_metadata["parse_quality"]["status"] == "failed"


def test_submit_parse_returns_existing_done_task_without_force(tmp_path) -> None:
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n")
    paper = Paper(
        paper_id="paper_1",
        pdf_path=str(pdf_path),
        paper_metadata={"mineru_state": "done"},
    )
    task = IngestionTask(task_id="task_1", paper_id="paper_1", status="parsed")
    db = FakeSession(paper=paper, task=task)
    client = FakeMinerUClient()

    response = MinerUService(db, make_settings(tmp_path), client).submit_parse(paper)

    assert response.status == "parsed"
    assert client.posts == []


def test_parse_endpoint_requires_token(tmp_path, monkeypatch) -> None:
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n")
    paper = Paper(paper_id="paper_1", pdf_path=str(pdf_path), paper_metadata={})
    db = FakeSession(paper=paper, task=IngestionTask(task_id="task_1", paper_id="paper_1"))
    monkeypatch.setenv("STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("MINERU_API_TOKEN", "")
    get_settings.cache_clear()

    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    try:
        response = TestClient(app).post("/papers/paper_1/parse")
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()

    assert response.status_code == 503
    assert "MINERU_API_TOKEN" in response.json()["detail"]


def test_parse_endpoint_unknown_paper_returns_404() -> None:
    db = FakeSession()

    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    try:
        response = TestClient(app).post("/papers/missing/parse")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 404
