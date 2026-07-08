from fastapi.testclient import TestClient

from app.api.routes import papers as papers_routes
from app.core.config import Settings
from app.db.session import get_db
from app.main import app
from app.models.evidence_embedding import EvidenceEmbedding
from app.models.evidence_unit import EvidenceUnit
from app.models.ingestion_task import IngestionTask
from app.models.paper import Paper
from app.services.embedding_index_service import EmbeddingIndexError, EmbeddingIndexService
from app.services.model_gateway import FakeModelGateway


def make_settings(**values) -> Settings:
    return Settings(_env_file=None, **values)


class FakeScalars:
    def __init__(self, items) -> None:
        self.items = items

    def all(self):
        return self.items


class FakeSession:
    def __init__(self, paper=None, task=None, evidence=None, embeddings=None) -> None:
        self.paper = paper
        self.task = task
        self.evidence = evidence or []
        self.embeddings = embeddings or []
        self.commits = 0
        self.rollbacks = 0
        self.deletes = 0

    def get(self, model, item_id):
        if model is Paper and self.paper and self.paper.paper_id == item_id:
            return self.paper
        return None

    def scalar(self, statement):
        return self.task

    def scalars(self, statement):
        return FakeScalars(self.evidence)

    def execute(self, statement) -> None:
        self.deletes += 1
        self.embeddings = []

    def add(self, obj) -> None:
        if isinstance(obj, EvidenceEmbedding):
            self.embeddings.append(obj)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1


class BadDimensionGateway(FakeModelGateway):
    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        return [[0.1, 0.2] for _ in texts]


def make_evidence(evidence_id: str, text_proxy: str) -> EvidenceUnit:
    return EvidenceUnit(
        evidence_id=evidence_id,
        paper_id="paper_1",
        modality="text",
        content=text_proxy or "empty",
        text_proxy=text_proxy,
    )


def test_build_embeddings_for_paper_with_fake_provider() -> None:
    paper = Paper(paper_id="paper_1")
    task = IngestionTask(task_id="task_1", paper_id="paper_1")
    db = FakeSession(
        paper=paper,
        task=task,
        evidence=[make_evidence("e1", "alpha"), make_evidence("e2", "beta")],
    )

    response = EmbeddingIndexService(db, make_settings()).build_for_paper(paper)

    assert response.embedded_count == 2
    assert response.skipped_count == 0
    assert len(db.embeddings) == 2
    assert all(len(item.embedding) == 1024 for item in db.embeddings)
    assert task.status == "completed"
    assert task.stage == "embeddings_built"


def test_rebuild_embeddings_is_idempotent() -> None:
    paper = Paper(paper_id="paper_1")
    db = FakeSession(
        paper=paper,
        evidence=[make_evidence("e1", "alpha"), make_evidence("e2", "beta")],
    )
    service = EmbeddingIndexService(db, make_settings())

    service.build_for_paper(paper)
    service.build_for_paper(paper)

    assert len(db.embeddings) == 2
    assert db.deletes == 2


def test_build_embeddings_skips_empty_text_proxy() -> None:
    paper = Paper(paper_id="paper_1")
    db = FakeSession(
        paper=paper,
        evidence=[make_evidence("e1", "alpha"), make_evidence("e2", "  ")],
    )

    response = EmbeddingIndexService(db, make_settings()).build_for_paper(paper)

    assert response.embedded_count == 1
    assert response.skipped_count == 1
    assert len(db.embeddings) == 1


def test_build_embeddings_rejects_wrong_dimension() -> None:
    paper = Paper(paper_id="paper_1")
    task = IngestionTask(task_id="task_1", paper_id="paper_1")
    db = FakeSession(paper=paper, task=task, evidence=[make_evidence("e1", "alpha")])
    service = EmbeddingIndexService(
        db,
        make_settings(),
        model_gateway=BadDimensionGateway(make_settings()),
    )

    try:
        service.build_for_paper(paper)
    except EmbeddingIndexError as exc:
        assert "expected 1024" in str(exc)
    else:
        raise AssertionError("Expected wrong embedding dimension to fail.")

    assert task.status == "failed"
    assert task.stage == "embedding_failed"


def test_build_embeddings_endpoint_returns_404_for_missing_paper() -> None:
    db = FakeSession()

    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    try:
        response = TestClient(app).post("/papers/missing/embeddings/build")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 404


def test_build_embeddings_endpoint_returns_response(monkeypatch) -> None:
    db = FakeSession(paper=Paper(paper_id="paper_1"), evidence=[make_evidence("e1", "alpha")])
    monkeypatch.setattr(papers_routes, "get_settings", make_settings)

    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    try:
        response = TestClient(app).post("/papers/paper_1/embeddings/build")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.json() == {
        "paper_id": "paper_1",
        "embedding_model": "fake-embedding-1024",
        "embedding_dimension": 1024,
        "embedded_count": 1,
        "skipped_count": 0,
    }
