from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.config import ModelEndpointConfig, Settings
from app.models.evidence_embedding import EvidenceEmbedding
from app.models.evidence_representation import EvidenceRepresentation
from app.models.paper import Paper
from app.models.paper_task import PaperTask
from app.services.model_gateway import ModelGateway, get_model_gateway, runtime_model_name

VECTOR_DIMENSION = 1024


class EmbeddingIndexError(Exception):
    pass


@dataclass(slots=True)
class EmbeddingBuildResult:
    paper_id: str
    embedded_count: int
    skipped_count: int


@dataclass(frozen=True, slots=True)
class _EmbeddingTarget:
    representation_id: str
    text: str
    text_hash: str


class EmbeddingIndexService:
    def __init__(self, db: Session, settings: Settings, model_gateway: ModelGateway | None = None) -> None:
        self.db, self.settings = db, settings
        self.model_gateway = model_gateway or get_model_gateway(settings)

    def build_for_paper(
        self, paper: Paper, force_rebuild: bool = False, *, should_cancel=None, on_progress=None
    ) -> EmbeddingBuildResult:
        model = runtime_model_name(self.model_gateway, "embedding", self.settings.embedding_model)
        rebuild = self.db.scalar(
            select(PaperTask).where(PaperTask.operation == "reembed_all")
            .order_by(PaperTask.created_at.desc()).limit(1)
        )
        if rebuild and (rebuild.details or {}).get("target_model") == model and rebuild.status != "succeeded":
            raise EmbeddingIndexError("Embedding rebuild is in progress.")
        paper.embedding_status = "building"
        self.db.commit()
        try:
            reps = self.db.scalars(select(EvidenceRepresentation).where(EvidenceRepresentation.evidence.has(paper_id=paper.paper_id), EvidenceRepresentation.status == "success", EvidenceRepresentation.is_active.is_(True), EvidenceRepresentation.indexable.is_(True))).all()
            result = self._embed(
                reps, paper.paper_id, force_rebuild,
                should_cancel=should_cancel, on_progress=on_progress,
            )
            paper.embedding_status = "ready"
            self.db.commit()
            return result
        except Exception as exc:
            self.db.rollback()
            error = EmbeddingIndexError(str(exc))
            for name in ("role", "provider", "credential_id", "http_status", "error_code", "retryable", "retry_after"):
                if hasattr(exc, name):
                    setattr(error, name, getattr(exc, name))
            raise error from exc

    def build_for_representation_ids(
        self, representation_ids: list[str], *, model: str | None = None, should_cancel=None
    ) -> EmbeddingBuildResult:
        reps = self.db.scalars(select(EvidenceRepresentation).where(
            EvidenceRepresentation.representation_id.in_(list(dict.fromkeys(representation_ids))),
            EvidenceRepresentation.status == "success",
            EvidenceRepresentation.is_active.is_(True),
            EvidenceRepresentation.indexable.is_(True),
        )).all()
        return self._embed(reps, "", False, should_cancel, model)

    def _embed(
        self, reps: list[EvidenceRepresentation], paper_id: str, force: bool,
        should_cancel=None, model_override: str | None = None, on_progress=None,
    ) -> EmbeddingBuildResult:
        if not reps: return EmbeddingBuildResult(paper_id, 0, 0)
        resolver = getattr(self.model_gateway, "resolve_embedding_endpoint", None)
        endpoint = resolver(self.settings.embedding_model) if callable(resolver) else ModelEndpointConfig(
            role="embedding", model=runtime_model_name(self.model_gateway, "embedding", self.settings.embedding_model)
        )
        if model_override:
            endpoint = endpoint.model_copy(update={"model": model_override})
        model = endpoint.model
        current = {item.representation_id: item for item in self.db.scalars(select(EvidenceEmbedding).where(EvidenceEmbedding.representation_id.in_([rep.representation_id for rep in reps]), EvidenceEmbedding.embedding_model == model)).all()}
        targets = [
            _EmbeddingTarget(
                representation_id=rep.representation_id,
                text=rep.text,
                text_hash=rep.text_hash,
            )
            for rep in reps
            if rep.text.strip()
            and (force or not self._fresh(current.get(rep.representation_id), rep))
        ]
        if not targets: return EmbeddingBuildResult(paper_id, 0, len(reps))
        total_batches = (len(targets) + self.settings.embedding_batch_size - 1) // self.settings.embedding_batch_size
        self.db.commit()
        for offset in range(0, len(targets), self.settings.embedding_batch_size):
            if should_cancel:
                should_cancel()
                self.db.commit()
            batch = targets[offset : offset + self.settings.embedding_batch_size]
            caller = getattr(self.model_gateway, "embed_texts_for_endpoint", None)
            vectors = caller([rep.text for rep in batch], endpoint) if callable(caller) else self.model_gateway.embed_texts([rep.text for rep in batch])
            if len(vectors) != len(batch) or any(len(vector) != VECTOR_DIMENSION for vector in vectors):
                raise EmbeddingIndexError("Embedding backend returned invalid vectors.")
            if should_cancel:
                should_cancel()
            for rep, vector in zip(batch, vectors, strict=True):
                values = {
                    "representation_id": rep.representation_id,
                    "embedding_model": model,
                    "text_hash": rep.text_hash,
                    "embedding_dim": VECTOR_DIMENSION,
                    "status": "success",
                    "embedding": vector,
                    "error_message": None,
                }
                self.db.execute(
                    insert(EvidenceEmbedding)
                    .values(**values)
                    .on_conflict_do_update(
                        constraint="uq_evidence_embeddings_representation_model",
                        set_={
                            key: value
                            for key, value in values.items()
                            if key not in {"representation_id", "embedding_model"}
                        },
                    )
                )
            self.db.commit()
            if on_progress:
                on_progress(offset // self.settings.embedding_batch_size + 1, total_batches, offset + len(batch), len(targets))
        return EmbeddingBuildResult(paper_id, len(targets), len(reps) - len(targets))

    def _fresh(self, item: EvidenceEmbedding | None, rep: EvidenceRepresentation) -> bool:
        return bool(item and item.status == "success" and item.embedding_dim == VECTOR_DIMENSION and item.text_hash == rep.text_hash)
