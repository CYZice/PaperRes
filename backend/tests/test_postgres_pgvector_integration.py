import json
import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, func, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings, get_settings
from app.models.evidence_embedding import EvidenceEmbedding
from app.models.evidence_representation import EvidenceRepresentation
from app.models.evidence_unit import EvidenceUnit
from app.models.ingestion_task import IngestionTask
from app.models.paper import Paper
from app.schemas.evidence import EvidenceSearchRequest
from app.services.embedding_index_service import EmbeddingIndexService
from app.services.evidence_builder import EvidenceBuilderService
from app.services.retrieval_service import RetrievalService

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
if not TEST_DATABASE_URL:
    pytest.skip(
        "Set TEST_DATABASE_URL to run PostgreSQL/pgvector integration tests.",
        allow_module_level=True,
    )

database_name = make_url(TEST_DATABASE_URL).database or ""
if "test" not in database_name.lower():
    pytest.fail("TEST_DATABASE_URL must point to a dedicated database whose name contains 'test'.")


@pytest.fixture()
def migrated_database(monkeypatch):
    backend_root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    get_settings.cache_clear()

    alembic_config = Config(str(backend_root / "alembic.ini"))
    alembic_config.set_main_option("script_location", str(backend_root / "app/db/migrations"))
    alembic_config.set_main_option("sqlalchemy.url", TEST_DATABASE_URL)

    command.downgrade(alembic_config, "base")
    command.upgrade(alembic_config, "head")
    try:
        yield
    finally:
        command.downgrade(alembic_config, "base")
        get_settings.cache_clear()


def write_content_list(parsed_dir: Path, text: str) -> None:
    parsed_dir.mkdir(parents=True, exist_ok=True)
    (parsed_dir / "content_list.json").write_text(
        json.dumps([{"type": "text", "text": text, "page_idx": 0}]),
        encoding="utf-8",
    )


def test_rebuild_evidence_clears_embeddings_and_pgvector_searches(
    migrated_database, tmp_path
) -> None:
    settings = Settings(
        _env_file=None,
        database_url=TEST_DATABASE_URL,
        storage_root=str(tmp_path),
    )
    engine = create_engine(TEST_DATABASE_URL)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    parsed_dir = tmp_path / "parsed" / "paper_test"
    write_content_list(parsed_dir, "Body text about neural retrieval.")

    db = SessionLocal()
    try:
        paper = Paper(
            paper_id="paper_test",
            title="Integration Test Paper",
            source_type="upload",
            pdf_path=str(tmp_path / "paper_test.pdf"),
            paper_metadata={"parsed_dir": str(parsed_dir)},
        )
        task = IngestionTask(task_id="task_test", paper_id=paper.paper_id)
        db.add(paper)
        db.add(task)
        db.commit()

        EvidenceBuilderService(db, settings).build_for_paper(paper)
        first = EmbeddingIndexService(db, settings).build_for_paper(paper)
        second = EmbeddingIndexService(db, settings).build_for_paper(paper)
        assert first.embedded_count == 1
        assert second.embedded_count == 0
        assert second.skipped_unchanged_count == 1
        assert db.scalar(select(func.count(EvidenceEmbedding.id))) == 1

        representation = db.scalar(select(EvidenceRepresentation))
        assert representation is not None
        representation.text = "Body text about neural retrieval with updated wording."
        representation.text_hash = "changed_hash"
        db.commit()

        changed = EmbeddingIndexService(db, settings).build_for_paper(paper)
        assert changed.embedded_count == 1
        assert changed.deleted_stale_count == 1
        assert db.scalar(select(func.count(EvidenceEmbedding.id))) == 1

        EvidenceBuilderService(db, settings).build_for_paper(paper)
        assert db.scalar(select(func.count(EvidenceEmbedding.id))) == 0
        assert db.scalar(select(func.count(EvidenceUnit.evidence_id))) == 1

        EmbeddingIndexService(db, settings).build_for_paper(paper)
        response = RetrievalService(db, settings).search(
            EvidenceSearchRequest(query="neural retrieval", top_k=1)
        )

        assert len(response.evidence) == 1
        assert response.evidence[0].paper_id == paper.paper_id
    finally:
        db.close()
        engine.dispose()
