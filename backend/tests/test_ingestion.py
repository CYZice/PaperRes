from io import BytesIO
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.db.session import get_db
from app.main import app
from app.models.ingestion_task import IngestionTask
from app.models.paper import Paper
from app.services.ingestion_service import IngestionService


class FakeSession:
    def __init__(self, existing_paper=None) -> None:
        self.objects = []
        self.committed = False
        self.rolled_back = False
        self.existing_paper = existing_paper

    def add(self, obj) -> None:
        self.objects.append(obj)

    def scalar(self, statement):
        return self.existing_paper

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True


def test_ingest_uploaded_pdf_saves_file_and_records(tmp_path) -> None:
    db = FakeSession()
    file = SimpleNamespace(
        filename="sample.pdf",
        content_type="application/pdf",
        file=BytesIO(b"%PDF-1.4\n"),
    )

    response = IngestionService(db, str(tmp_path)).ingest_uploaded_pdf(file, title="Sample")

    assert response.status == "saved"
    assert (tmp_path / "pdfs" / f"{response.paper_id}.pdf").read_bytes() == b"%PDF-1.4\n"
    assert db.committed is True
    assert isinstance(db.objects[0], Paper)
    assert isinstance(db.objects[1], IngestionTask)
    assert db.objects[0].title == "Sample"
    assert db.objects[0].pdf_sha256
    assert db.objects[0].paper_metadata["pdf_sha256"] == db.objects[0].pdf_sha256
    assert db.objects[1].task_id == response.task_id


def test_ingest_accepts_octet_stream_pdf_upload(tmp_path) -> None:
    db = FakeSession()
    file = SimpleNamespace(
        filename="sample.pdf",
        content_type="application/octet-stream",
        file=BytesIO(b"%PDF-1.4\n"),
    )

    response = IngestionService(db, str(tmp_path)).ingest_uploaded_pdf(file)

    assert response.status == "saved"
    assert db.committed is True


def test_ingest_duplicate_pdf_returns_existing_paper_and_cleans_new_file(tmp_path) -> None:
    existing = Paper(
        paper_id="paper_existing",
        pdf_sha256="e5c62df5dab5c87b6a015ef3d43597074d1eec433b15f51aec63b8582d0e4ab4",
    )
    db = FakeSession(existing_paper=existing)
    file = SimpleNamespace(
        filename="sample.pdf",
        content_type="application/pdf",
        file=BytesIO(b"%PDF-1.4\n"),
    )

    response = IngestionService(db, str(tmp_path)).ingest_uploaded_pdf(file)

    assert response.paper_id == "paper_existing"
    assert response.status == "duplicate"
    assert db.committed is True
    assert isinstance(db.objects[0], IngestionTask)
    assert list((tmp_path / "pdfs").glob("*.pdf")) == []


def test_ingest_rejects_non_pdf(tmp_path) -> None:
    db = FakeSession()
    file = SimpleNamespace(filename="sample.txt", content_type="text/plain", file=BytesIO(b"text"))

    try:
        IngestionService(db, str(tmp_path)).ingest_uploaded_pdf(file)
    except ValueError as exc:
        assert "PDF" in str(exc)
    else:
        raise AssertionError("Expected non-PDF upload to be rejected.")

    assert db.committed is False


def test_ingest_rejects_pdf_filename_with_non_pdf_content(tmp_path) -> None:
    db = FakeSession()
    file = SimpleNamespace(
        filename="sample.pdf",
        content_type="application/pdf",
        file=BytesIO(b"not a pdf"),
    )

    try:
        IngestionService(db, str(tmp_path)).ingest_uploaded_pdf(file)
    except ValueError as exc:
        assert "valid PDF" in str(exc)
    else:
        raise AssertionError("Expected spoofed PDF upload to be rejected.")

    assert db.committed is False
    assert list((tmp_path / "pdfs").glob("*.pdf")) == []


def test_ingest_rejects_pdf_over_size_limit_and_cleans_file(tmp_path) -> None:
    db = FakeSession()
    file = SimpleNamespace(
        filename="sample.pdf",
        content_type="application/pdf",
        file=BytesIO(b"%PDF-" + (b"x" * 10)),
    )

    try:
        IngestionService(db, str(tmp_path), max_upload_bytes=8).ingest_uploaded_pdf(file)
    except ValueError as exc:
        assert "byte limit" in str(exc)
    else:
        raise AssertionError("Expected oversized PDF upload to be rejected.")

    assert db.committed is False
    assert db.rolled_back is True
    assert list((tmp_path / "pdfs").glob("*.pdf")) == []


def test_ingest_endpoint(tmp_path, monkeypatch) -> None:
    db = FakeSession()
    monkeypatch.setenv("STORAGE_ROOT", str(tmp_path))
    get_settings.cache_clear()

    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    try:
        client = TestClient(app)
        response = client.post(
            "/papers/ingest",
            data={"title": "Endpoint Sample"},
            files={"file": ("paper.pdf", b"%PDF-1.4\n", "application/pdf")},
        )
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()

    assert response.status_code == 201
    data = response.json()
    assert data["paper_id"].startswith("paper_")
    assert data["task_id"].startswith("task_")
    assert data["status"] == "saved"
    assert (tmp_path / "pdfs" / f"{data['paper_id']}.pdf").exists()


def test_ingest_endpoint_rejects_spoofed_pdf(tmp_path, monkeypatch) -> None:
    db = FakeSession()
    monkeypatch.setenv("STORAGE_ROOT", str(tmp_path))
    get_settings.cache_clear()

    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    try:
        client = TestClient(app)
        response = client.post(
            "/papers/ingest",
            files={"file": ("paper.pdf", b"not a pdf", "application/pdf")},
        )
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()

    assert response.status_code == 400
    assert "valid PDF" in response.json()["detail"]
    assert db.committed is False


def test_ingest_endpoint_rejects_pdf_over_configured_size_limit(tmp_path, monkeypatch) -> None:
    db = FakeSession()
    monkeypatch.setenv("STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("MAX_UPLOAD_BYTES", "8")
    get_settings.cache_clear()

    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    try:
        client = TestClient(app)
        response = client.post(
            "/papers/ingest",
            files={"file": ("paper.pdf", b"%PDF-xxxxxxxxxx", "application/pdf")},
        )
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()

    assert response.status_code == 400
    assert "byte limit" in response.json()["detail"]
    assert db.committed is False
