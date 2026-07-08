from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.evidence_embedding import EvidenceEmbedding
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
            evidence = self.db.scalars(
                select(EvidenceUnit)
                .where(EvidenceUnit.paper_id == paper.paper_id)
                .order_by(EvidenceUnit.evidence_id)
            ).all()
            vectorizable = [item for item in evidence if (item.text_proxy or "").strip()]
            skipped_count = len(evidence) - len(vectorizable)
            embeddings = self.model_gateway.embed_texts([item.text_proxy for item in vectorizable])
            self._validate_embeddings(embeddings, len(vectorizable))

            paper_evidence_ids = select(EvidenceUnit.evidence_id).where(
                EvidenceUnit.paper_id == paper.paper_id
            )
            self.db.execute(
                delete(EvidenceEmbedding).where(
                    EvidenceEmbedding.evidence_id.in_(paper_evidence_ids),
                    EvidenceEmbedding.embedding_model == self.settings.embedding_model,
                )
            )
            for item, embedding in zip(vectorizable, embeddings, strict=True):
                self.db.add(
                    EvidenceEmbedding(
                        evidence_id=item.evidence_id,
                        embedding_model=self.settings.embedding_model,
                        embedding=embedding,
                    )
                )

            if task is not None:
                task.status = "completed"
                task.stage = "embeddings_built"
                task.progress = 1.0
                task.error_message = None
            self.db.commit()
        except Exception as exc:
            self.db.rollback()
            self._fail_task(paper.paper_id, str(exc))
            if isinstance(exc, EmbeddingIndexError):
                raise
            if isinstance(exc, ModelGatewayError):
                raise
            raise EmbeddingIndexError(str(exc)) from exc

        return EvidenceEmbeddingBuildResponse(
            paper_id=paper.paper_id,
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
