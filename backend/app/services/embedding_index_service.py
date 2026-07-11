from __future__ import annotations

from dataclasses import dataclass
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.evidence_embedding import EvidenceEmbedding
from app.models.evidence_representation import EvidenceRepresentation
from app.models.paper import Paper
from app.models.paper_task import PaperTask
from app.services.model_gateway import ModelGateway, get_model_gateway

VECTOR_DIMENSION = 1024

class EmbeddingIndexError(Exception):
    pass

@dataclass(slots=True)
class EmbeddingBuildResult:
    paper_id: str
    embedded_count: int
    skipped_count: int

class EmbeddingIndexService:
    def __init__(self, db: Session, settings: Settings, model_gateway: ModelGateway | None = None) -> None:
        self.db, self.settings = db, settings
        self.model_gateway = model_gateway or get_model_gateway(settings)

    def build_for_paper(self, paper: Paper, force_rebuild: bool = False) -> EmbeddingBuildResult:
        task = self.db.scalar(select(PaperTask).where(PaperTask.paper_id == paper.paper_id, PaperTask.operation == "embed").order_by(PaperTask.created_at.desc()).limit(1))
        paper.embedding_status = "building"
        if task:
            task.status, task.progress, task.error_message = "running", 0.0, None
        self.db.commit()
        try:
            reps = self.db.scalars(select(EvidenceRepresentation).where(EvidenceRepresentation.evidence.has(paper_id=paper.paper_id), EvidenceRepresentation.status == "success", EvidenceRepresentation.is_active.is_(True), EvidenceRepresentation.indexable.is_(True))).all()
            result = self._embed(reps, paper.paper_id, force_rebuild)
            paper.embedding_status = "ready"
            # ponytail: the queue owns terminal task status so callers never observe a partial result.
            if task:
                task.progress = 0.9
            self.db.commit()
            return result
        except Exception as exc:
            self.db.rollback()
            error = EmbeddingIndexError(str(exc))
            for name in ("role", "provider", "credential_id", "http_status", "error_code", "retryable", "retry_after"):
                if hasattr(exc, name):
                    setattr(error, name, getattr(exc, name))
            raise error from exc

    def build_for_representation_ids(self, representation_ids: list[str], force_rebuild: bool = False) -> EmbeddingBuildResult:
        reps = self.db.scalars(select(EvidenceRepresentation).where(EvidenceRepresentation.representation_id.in_(list(dict.fromkeys(representation_ids))))).all()
        return self._embed(reps, "", force_rebuild)

    def _embed(self, reps: list[EvidenceRepresentation], paper_id: str, force: bool) -> EmbeddingBuildResult:
        current = {item.representation_id: item for item in self.db.scalars(select(EvidenceEmbedding).where(EvidenceEmbedding.representation_id.in_([rep.representation_id for rep in reps]), EvidenceEmbedding.embedding_model == self.settings.embedding_model)).all()} if reps else {}
        targets = [rep for rep in reps if force or not self._fresh(current.get(rep.representation_id), rep)]
        if not targets: return EmbeddingBuildResult(paper_id, 0, len(reps))
        for offset in range(0, len(targets), self.settings.embedding_batch_size):
            batch = targets[offset : offset + self.settings.embedding_batch_size]
            vectors = self.model_gateway.embed_texts([rep.text for rep in batch])
            if len(vectors) != len(batch) or any(len(vector) != VECTOR_DIMENSION for vector in vectors):
                raise EmbeddingIndexError("Embedding backend returned invalid vectors.")
            for rep, vector in zip(batch, vectors, strict=True):
                old = current.get(rep.representation_id)
                if old: self.db.delete(old)
                self.db.add(EvidenceEmbedding(representation_id=rep.representation_id, embedding_model=self.settings.embedding_model, text_hash=rep.text_hash, embedding_dim=VECTOR_DIMENSION, status="success", embedding=vector, error_message=None))
        self.db.commit()
        return EmbeddingBuildResult(paper_id, len(targets), len(reps) - len(targets))

    def _fresh(self, item: EvidenceEmbedding | None, rep: EvidenceRepresentation) -> bool:
        return bool(item and item.status == "success" and item.embedding_dim == VECTOR_DIMENSION and item.text_hash == rep.text_hash)
