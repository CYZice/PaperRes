from fastapi.testclient import TestClient

from app.api.routes import papers as papers_routes
from app.core.config import Settings
from app.db.session import get_db
from app.main import app
from app.models.evidence_embedding import EvidenceEmbedding
from app.models.evidence_representation import EvidenceRepresentation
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
    def __init__(self, paper=None, task=None, representations=None, embeddings=None) -> None:
        self.paper = paper
        self.task = task
        self.representations = representations or []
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
        return FakeScalars(self.representations)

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


class CountingGateway(FakeModelGateway):
    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.calls = 0
        self.text_batches = []

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        self.text_batches.append(list(texts))
        return super().embed_texts(texts)


def make_representation(
    representation_id: str,
    text: str,
    *,
    status: str = "success",
    is_active: bool = True,
    indexable: bool = True,
) -> EvidenceRepresentation:
    return EvidenceRepresentation(
        representation_id=representation_id,
        evidence_id=representation_id.removesuffix("_weak"),
        repr_type="weak",
        text=text,
        text_hash=f"hash-{representation_id}",
        status=status,
        is_active=is_active,
        indexable=indexable,
    )


def make_embedding(
    representation_id: str,
    text_hash: str,
    *,
    status: str = "success",
    embedding_dim: int = 1024,
) -> EvidenceEmbedding:
    return EvidenceEmbedding(
        representation_id=representation_id,
        embedding_model="fake-embedding-1024",
        text_hash=text_hash,
        embedding_dim=embedding_dim,
        status=status,
        embedding=[0.1] * embedding_dim,
    )


class SelectiveFakeSession(FakeSession):
    def __init__(self, *args, deleted_ids=None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.deleted_ids = set(deleted_ids or [])

    def execute(self, statement) -> None:
        self.deletes += 1
        self.embeddings = [
            item for item in self.embeddings if item.representation_id not in self.deleted_ids
        ]


def test_build_embeddings_for_paper_with_fake_provider() -> None:
    paper = Paper(paper_id="paper_1")
    task = IngestionTask(task_id="task_1", paper_id="paper_1")
    db = FakeSession(
        paper=paper,
        task=task,
        representations=[
            make_representation("e1_weak", "alpha"),
            make_representation("e2_weak", "beta"),
        ],
    )

    response = EmbeddingIndexService(db, make_settings()).build_for_paper(paper)

    assert response.embedded_count == 2
    assert response.skipped_count == 0
    assert response.skipped_unchanged_count == 0
    assert response.skipped_not_indexable_count == 0
    assert response.deleted_stale_count == 0
    assert len(db.embeddings) == 2
    assert all(len(item.embedding) == 1024 for item in db.embeddings)
    assert task.status == "completed"
    assert task.stage == "embeddings_built"


def test_build_embeddings_is_idempotent_and_skips_fresh_embeddings() -> None:
    paper = Paper(paper_id="paper_1")
    settings = make_settings()
    db = FakeSession(
        paper=paper,
        representations=[
            make_representation("e1_weak", "alpha"),
            make_representation("e2_weak", "beta"),
        ],
    )
    gateway = CountingGateway(settings)
    service = EmbeddingIndexService(db, settings, model_gateway=gateway)

    first = service.build_for_paper(paper)
    second = service.build_for_paper(paper)

    assert first.embedded_count == 2
    assert second.embedded_count == 0
    assert second.skipped_unchanged_count == 2
    assert second.skipped_count == 2
    assert len(db.embeddings) == 2
    assert db.deletes == 0
    assert gateway.calls == 1


def test_build_embeddings_skips_empty_representation_text() -> None:
    paper = Paper(paper_id="paper_1")
    db = FakeSession(
        paper=paper,
        representations=[
            make_representation("e1_weak", "alpha"),
            make_representation("e2_weak", "  "),
        ],
    )

    response = EmbeddingIndexService(db, make_settings()).build_for_paper(paper)

    assert response.embedded_count == 1
    assert response.skipped_count == 1
    assert response.skipped_not_indexable_count == 1
    assert len(db.embeddings) == 1


def test_build_embeddings_skips_inactive_failed_and_non_indexable() -> None:
    paper = Paper(paper_id="paper_1")
    db = FakeSession(
        paper=paper,
        representations=[
            make_representation("e1_weak", "alpha"),
            make_representation("e2_weak", "inactive", is_active=False),
            make_representation("e3_weak", "failed", status="failed"),
            make_representation("e4_weak", "not indexable", indexable=False),
        ],
    )

    response = EmbeddingIndexService(db, make_settings()).build_for_paper(paper)

    assert response.embedded_count == 1
    assert response.skipped_count == 3
    assert response.skipped_not_indexable_count == 3
    assert [item.representation_id for item in db.embeddings] == ["e1_weak"]


def test_build_embeddings_cleans_old_embeddings_for_non_vectorizable_items() -> None:
    paper = Paper(paper_id="paper_1")
    inactive = make_representation("e1_weak", "alpha", is_active=False)
    active = make_representation("e2_weak", "beta")
    db = FakeSession(
        paper=paper,
        representations=[inactive, active],
        embeddings=[
            make_embedding("e1_weak", inactive.text_hash),
            make_embedding("e2_weak", active.text_hash),
        ],
    )

    response = EmbeddingIndexService(db, make_settings()).build_for_paper(paper)

    assert response.embedded_count == 0
    assert response.skipped_unchanged_count == 1
    assert response.skipped_not_indexable_count == 1
    assert response.deleted_stale_count == 1
    assert [item.representation_id for item in db.embeddings] == ["e2_weak"]


def test_build_embeddings_rebuilds_only_stale_text_hash() -> None:
    paper = Paper(paper_id="paper_1")
    stale = make_representation("e1_weak", "alpha")
    fresh = make_representation("e2_weak", "beta")
    db = FakeSession(
        paper=paper,
        representations=[stale, fresh],
        embeddings=[
            make_embedding("e1_weak", "old-hash"),
            make_embedding("e2_weak", fresh.text_hash),
        ],
    )

    response = EmbeddingIndexService(db, make_settings()).build_for_paper(paper)

    assert response.embedded_count == 1
    assert response.skipped_unchanged_count == 1
    assert response.deleted_stale_count == 1
    assert [item.representation_id for item in db.embeddings] == ["e2_weak", "e1_weak"]
    assert db.embeddings[-1].text_hash == stale.text_hash


def test_build_embeddings_force_rebuilds_fresh_embeddings() -> None:
    paper = Paper(paper_id="paper_1")
    representation = make_representation("e1_weak", "alpha")
    db = FakeSession(
        paper=paper,
        representations=[representation],
        embeddings=[make_embedding("e1_weak", representation.text_hash)],
    )

    response = EmbeddingIndexService(db, make_settings()).build_for_paper(
        paper, force_rebuild=True
    )

    assert response.embedded_count == 1
    assert response.skipped_unchanged_count == 0
    assert response.deleted_stale_count == 1
    assert len(db.embeddings) == 1


def test_build_embeddings_for_representation_ids_allows_inactive_candidate() -> None:
    candidate = make_representation("e1_table_summary", "summary", is_active=False)
    db = FakeSession(representations=[candidate])

    response = EmbeddingIndexService(db, make_settings()).build_for_representation_ids(
        ["e1_table_summary"]
    )

    assert response.embedded_count == 1
    assert response.skipped_count == 0
    assert db.embeddings[0].representation_id == "e1_table_summary"


def test_build_embeddings_for_representation_ids_skips_fresh_inactive_candidate() -> None:
    candidate = make_representation("e1_table_summary", "summary", is_active=False)
    db = FakeSession(
        representations=[candidate],
        embeddings=[make_embedding(candidate.representation_id, candidate.text_hash)],
    )

    response = EmbeddingIndexService(db, make_settings()).build_for_representation_ids(
        [candidate.representation_id]
    )

    assert response.embedded_count == 0
    assert response.skipped_unchanged_count == 1
    assert response.skipped_count == 1
    assert len(db.embeddings) == 1


def test_build_embeddings_includes_enhanced_figure() -> None:
    paper = Paper(paper_id="paper_1")
    figure = make_representation(
        "e1_figure_vision",
        "enhanced figure explanation",
        indexable=True,
    )
    db = FakeSession(paper=paper, representations=[figure])

    response = EmbeddingIndexService(db, make_settings()).build_for_paper(paper)

    assert response.embedded_count == 1
    assert db.embeddings[0].representation_id == "e1_figure_vision"


def test_build_embeddings_for_representation_ids_replaces_only_targets() -> None:
    representations = [
        make_representation("e1_weak", "alpha"),
        make_representation("e2_weak", "beta"),
    ]
    old_e1 = make_embedding("e1_weak", "old")
    old_e2 = make_embedding("e2_weak", "old")
    db = SelectiveFakeSession(
        representations=representations, embeddings=[old_e1, old_e2], deleted_ids={"e1_weak"}
    )

    response = EmbeddingIndexService(db, make_settings()).build_for_representation_ids(["e1_weak"])

    assert response.embedded_count == 1
    assert response.deleted_stale_count == 1
    assert db.deletes == 1
    assert [item.representation_id for item in db.embeddings] == ["e2_weak", "e1_weak"]


def test_build_embeddings_rejects_wrong_dimension() -> None:
    paper = Paper(paper_id="paper_1")
    task = IngestionTask(task_id="task_1", paper_id="paper_1")
    db = FakeSession(
        paper=paper,
        task=task,
        representations=[make_representation("e1_weak", "alpha")],
    )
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
    db = FakeSession(
        paper=Paper(paper_id="paper_1"),
        representations=[make_representation("e1_weak", "alpha")],
    )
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
        "skipped_unchanged_count": 0,
        "skipped_not_indexable_count": 0,
        "deleted_stale_count": 0,
    }


def test_build_embeddings_endpoint_accepts_force_rebuild(monkeypatch) -> None:
    representation = make_representation("e1_weak", "alpha")
    db = FakeSession(
        paper=Paper(paper_id="paper_1"),
        representations=[representation],
        embeddings=[make_embedding("e1_weak", representation.text_hash)],
    )
    monkeypatch.setattr(papers_routes, "get_settings", make_settings)

    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    try:
        response = TestClient(app).post("/papers/paper_1/embeddings/build?force_rebuild=true")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.json()["embedded_count"] == 1
    assert response.json()["deleted_stale_count"] == 1
