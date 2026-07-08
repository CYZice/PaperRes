from fastapi.testclient import TestClient

from app.db.session import get_db
from app.main import app
from app.models.paper import Paper


class FakeSession:
    def __init__(self, paper=None) -> None:
        self.paper = paper

    def get(self, model, item_id):
        if model is Paper and self.paper and self.paper.paper_id == item_id:
            return self.paper
        return None


def test_get_paper_pdf_returns_file(tmp_path) -> None:
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n")
    db = FakeSession(Paper(paper_id="paper_1", pdf_path=str(pdf_path)))

    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    try:
        response = TestClient(app).get("/files/pdfs/paper_1.pdf")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.content == b"%PDF-1.4\n"


def test_get_paper_pdf_returns_404_for_missing_file() -> None:
    db = FakeSession(Paper(paper_id="paper_1", pdf_path="missing.pdf"))

    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    try:
        response = TestClient(app).get("/files/pdfs/paper_1.pdf")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 404
