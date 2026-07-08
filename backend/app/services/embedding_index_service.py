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

    def build_for_paper(self, paper: Paper) -> EvidenceEmbeddingBuildResponse:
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
                representations, paper.paper_id, replace=True
            )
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

    def build_for_representation_ids(
        self, representation_ids: list[str]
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
            representations, paper_id="", replace=True, require_active=False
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
        replace: bool,
        require_active: bool = True,
    ) -> EvidenceEmbeddingBuildResponse:
        vectorizable = [
            item for item in representations if self._is_vectorizable(item, require_active)
        ]
        skipped_count = len(representations) - len(vectorizable)
        embeddings = self.model_gateway.embed_texts([item.text for item in vectorizable])
        self._validate_embeddings(embeddings, len(vectorizable))

        if replace and vectorizable:
            self.db.execute(
                delete(EvidenceEmbedding).where(
                    EvidenceEmbedding.representation_id.in_(
                        [item.representation_id for item in vectorizable]
                    ),
                    EvidenceEmbedding.embedding_model == self.settings.embedding_model,
                )
            )
        for item, embedding in zip(vectorizable, embeddings, strict=True):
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
            embedded_count=len(vectorizable),
            skipped_count=skipped_count,
        )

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
        if task is None:
            return
        task.status = "failed"
        task.stage = "embedding_failed"
        task.error_message = message
        self.db.commit()
