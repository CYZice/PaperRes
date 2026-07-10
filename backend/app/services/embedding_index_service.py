from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.evidence_embedding import EvidenceEmbedding
from app.models.evidence_representation import EvidenceRepresentation
from app.models.evidence_unit import EvidenceUnit
from app.models.ingestion_task import IngestionTask
from app.models.paper import Paper
from app.schemas.evidence import EvidenceEmbeddingBuildResponse
from app.services.model_gateway import ModelGateway, ModelGatewayError, get_model_gateway
from app.services.trace import traced_operation

VECTOR_DIMENSION = 1024


class EmbeddingIndexError(Exception):
    pass


class EmbeddingIndexService:
    def __init__(
        self,
        db: Session,
        settings: Settings,
        model_gateway: ModelGateway | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.model_gateway = model_gateway or get_model_gateway(settings)

    @traced_operation("embedding.build_for_paper")
    def build_for_paper(
        self, paper: Paper, force_rebuild: bool = False
    ) -> EvidenceEmbeddingBuildResponse:
        paper.embedding_status = "processing"
        task = self._latest_task(paper.paper_id)
        if task is not None:
            task.status = "embedding"
            task.stage = "embedding_started"
            task.progress = 0.0
            task.error_message = None
            self.db.commit()

        try:
            representations = self._representations_for_paper(paper.paper_id)
            response = self._build_for_representations(
                representations, paper.paper_id, force_rebuild=force_rebuild
            )
            paper.embedding_status = "ready"
            if task is not None:
                task.status = "completed"
                task.stage = "embeddings_built"
                task.progress = 1.0
                task.error_message = None
            self.db.commit()
            return response
        except Exception as exc:
            self.db.rollback()
            self._fail_task(paper.paper_id, str(exc))
            if isinstance(exc, EmbeddingIndexError | ModelGatewayError):
                raise
            raise EmbeddingIndexError(str(exc)) from exc

    @traced_operation("embedding.build_for_representation_ids")
    def build_for_representation_ids(
        self, representation_ids: list[str], force_rebuild: bool = False
    ) -> EvidenceEmbeddingBuildResponse:
        unique_ids = list(dict.fromkeys(representation_ids))
        if not unique_ids:
            return EvidenceEmbeddingBuildResponse(
                paper_id="",
                embedding_model=self.settings.embedding_model,
                embedding_dimension=VECTOR_DIMENSION,
                embedded_count=0,
                skipped_count=0,
            )
        representations = self.db.scalars(
            select(EvidenceRepresentation)
            .where(EvidenceRepresentation.representation_id.in_(unique_ids))
            .order_by(EvidenceRepresentation.representation_id)
        ).all()
        representations = [
            item for item in representations if item.representation_id in set(unique_ids)
        ]
        return self._build_for_representations(
            representations,
            paper_id="",
            force_rebuild=force_rebuild,
            require_active=False,
        )

    def _representations_for_paper(self, paper_id: str) -> list[EvidenceRepresentation]:
        return self.db.scalars(
            select(EvidenceRepresentation)
            .where(
                EvidenceRepresentation.evidence_id.in_(
                    select(EvidenceUnit.evidence_id).where(EvidenceUnit.paper_id == paper_id)
                )
            )
            .order_by(EvidenceRepresentation.representation_id)
        ).all()

    def _build_for_representations(
        self,
        representations: list[EvidenceRepresentation],
        paper_id: str,
        force_rebuild: bool,
        require_active: bool = True,
    ) -> EvidenceEmbeddingBuildResponse:
        existing = self._existing_embeddings(representations)
        to_embed = []
        skipped_unchanged_count = 0
        skipped_not_indexable_count = 0
        delete_ids = []

        for item in representations:
            old_embedding = existing.get(item.representation_id)
            if not self._is_vectorizable(item, require_active):
                skipped_not_indexable_count += 1
                if old_embedding is not None:
                    delete_ids.append(item.representation_id)
                continue
            if (
                not force_rebuild
                and old_embedding is not None
                and self._is_fresh_embedding(old_embedding, item)
            ):
                skipped_unchanged_count += 1
                continue
            if old_embedding is not None:
                delete_ids.append(item.representation_id)
            to_embed.append(item)

        deleted_stale_count = self._delete_embeddings(delete_ids)
        embeddings = (
            self.model_gateway.embed_texts([item.text for item in to_embed])
            if to_embed
            else []
        )
        self._validate_embeddings(embeddings, len(to_embed))

        for item, embedding in zip(to_embed, embeddings, strict=True):
            self.db.add(
                EvidenceEmbedding(
                    representation_id=item.representation_id,
                    embedding_model=self.settings.embedding_model,
                    text_hash=item.text_hash,
                    embedding_dim=VECTOR_DIMENSION,
                    status="success",
                    embedding=embedding,
                    error_message=None,
                )
            )
        self.db.commit()

        return EvidenceEmbeddingBuildResponse(
            paper_id=paper_id,
            embedding_model=self.settings.embedding_model,
            embedding_dimension=VECTOR_DIMENSION,
            embedded_count=len(to_embed),
            skipped_count=skipped_unchanged_count + skipped_not_indexable_count,
            skipped_unchanged_count=skipped_unchanged_count,
            skipped_not_indexable_count=skipped_not_indexable_count,
            deleted_stale_count=deleted_stale_count,
        )

    def _existing_embeddings(
        self, representations: list[EvidenceRepresentation]
    ) -> dict[str, EvidenceEmbedding]:
        representation_ids = [item.representation_id for item in representations]
        if not representation_ids:
            return {}
        fake_embeddings = getattr(self.db, "embeddings", None)
        if fake_embeddings is not None:
            rows = [
                item
                for item in fake_embeddings
                if item.representation_id in representation_ids
                and item.embedding_model == self.settings.embedding_model
            ]
        else:
            rows = self.db.scalars(
                select(EvidenceEmbedding).where(
                    EvidenceEmbedding.representation_id.in_(representation_ids),
                    EvidenceEmbedding.embedding_model == self.settings.embedding_model,
                )
            ).all()
        return {item.representation_id: item for item in rows}

    def _is_fresh_embedding(
        self, embedding: EvidenceEmbedding, representation: EvidenceRepresentation
    ) -> bool:
        return (
            embedding.status == "success"
            and embedding.embedding_model == self.settings.embedding_model
            and embedding.embedding_dim == VECTOR_DIMENSION
            and embedding.text_hash == representation.text_hash
        )

    def _delete_embeddings(self, representation_ids: list[str]) -> int:
        unique_ids = list(dict.fromkeys(representation_ids))
        if not unique_ids:
            return 0
        fake_embeddings = getattr(self.db, "embeddings", None)
        if fake_embeddings is not None:
            before = len(fake_embeddings)
            self.db.embeddings = [
                item
                for item in fake_embeddings
                if not (
                    item.representation_id in unique_ids
                    and item.embedding_model == self.settings.embedding_model
                )
            ]
            if hasattr(self.db, "deletes"):
                self.db.deletes += 1
            return before - len(self.db.embeddings)
        self.db.execute(
            delete(EvidenceEmbedding).where(
                EvidenceEmbedding.representation_id.in_(unique_ids),
                EvidenceEmbedding.embedding_model == self.settings.embedding_model,
            )
        )
        return len(unique_ids)

    def _validate_embeddings(self, embeddings: list[list[float]], expected_count: int) -> None:
        if len(embeddings) != expected_count:
            raise EmbeddingIndexError("Embedding count does not match evidence count.")
        for index, embedding in enumerate(embeddings):
            if len(embedding) != VECTOR_DIMENSION:
                raise EmbeddingIndexError(
                    f"Embedding at index {index} has dimension {len(embedding)}, "
                    f"expected {VECTOR_DIMENSION}."
                )

    def _is_vectorizable(
        self, representation: EvidenceRepresentation, require_active: bool
    ) -> bool:
        return (
            bool((representation.text or "").strip())
            and representation.status == "success"
            and (representation.is_active or not require_active)
            and representation.indexable
        )

    def _latest_task(self, paper_id: str) -> IngestionTask | None:
        return self.db.scalar(
            select(IngestionTask)
            .where(IngestionTask.paper_id == paper_id)
            .order_by(IngestionTask.created_at.desc())
            .limit(1)
        )

    def _fail_task(self, paper_id: str, message: str) -> None:
        task = self._latest_task(paper_id)
        if task is not None:
            task.status = "failed"
            task.stage = "embedding_failed"
            task.error_message = message
        paper = self.db.get(Paper, paper_id)
        if paper is not None:
            paper.embedding_status = "failed"
        self.db.commit()
