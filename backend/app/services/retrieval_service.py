from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.evidence_embedding import EvidenceEmbedding
from app.models.evidence_representation import EvidenceRepresentation
from app.models.evidence_unit import EvidenceUnit
from app.schemas.evidence import EvidenceSearchItem, EvidenceSearchRequest, EvidenceSearchResponse
from app.services.embedding_index_service import VECTOR_DIMENSION
from app.services.model_gateway import ModelGateway, ModelGatewayError, get_model_gateway


class RetrievalError(Exception):
    pass


class RetrievalService:
    def __init__(
        self,
        db: Session,
        settings: Settings,
        model_gateway: ModelGateway | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.model_gateway = model_gateway or get_model_gateway(settings)

    def search(self, request: EvidenceSearchRequest) -> EvidenceSearchResponse:
        query = request.query.strip()
        if not query:
            raise RetrievalError("Query must not be empty.")

        try:
            embeddings = self.model_gateway.embed_texts([query])
            if len(embeddings) != 1:
                raise RetrievalError("Query embedding response must contain exactly one vector.")
            query_embedding = embeddings[0]
            if len(query_embedding) != VECTOR_DIMENSION:
                raise RetrievalError(
                    f"Query embedding has dimension {len(query_embedding)}, "
                    f"expected {VECTOR_DIMENSION}."
                )

            distance = EvidenceEmbedding.embedding.l2_distance(query_embedding).label("distance")
            statement = (
                select(EvidenceUnit, EvidenceRepresentation, distance)
                .join(
                    EvidenceRepresentation,
                    EvidenceRepresentation.evidence_id == EvidenceUnit.evidence_id,
                )
                .join(
                    EvidenceEmbedding,
                    EvidenceEmbedding.representation_id
                    == EvidenceRepresentation.representation_id,
                )
                .where(EvidenceEmbedding.embedding_model == self.settings.embedding_model)
                .where(EvidenceEmbedding.status == "success")
                .where(EvidenceEmbedding.embedding_dim == VECTOR_DIMENSION)
                .where(EvidenceEmbedding.text_hash == EvidenceRepresentation.text_hash)
                .where(EvidenceUnit.exclude_from_retrieval.is_(False))
                .where(EvidenceRepresentation.is_active.is_(True))
                .where(EvidenceRepresentation.indexable.is_(True))
                .where(EvidenceRepresentation.status == "success")
            )
            explicit_section_filter = bool(request.filters and request.filters.section)
            if request.filters:
                if request.filters.paper_ids:
                    statement = statement.where(
                        EvidenceUnit.paper_id.in_(request.filters.paper_ids)
                    )
                if request.filters.modality:
                    statement = statement.where(EvidenceUnit.modality.in_(request.filters.modality))
                if request.filters.section:
                    statement = statement.where(EvidenceUnit.section.in_(request.filters.section))
            if not explicit_section_filter:
                statement = self._apply_scope(statement, request)

            scope = request.scope or self._scope_from_intent(request.intent, request.query)
            limit = request.top_k * 4 if scope == "scientific" else request.top_k
            rows = self.db.execute(statement.order_by(distance).limit(limit)).all()
            rows = self._rank_rows(rows, request, scope)[: request.top_k]
        except Exception as exc:
            if isinstance(exc, (RetrievalError, ModelGatewayError)):
                raise
            raise RetrievalError(str(exc)) from exc

        return EvidenceSearchResponse(
            query=query,
            embedding_model=self.settings.embedding_model,
            evidence=[
                self._item(evidence, representation, distance_value)
                for evidence, representation, distance_value in rows
            ],
        )

    def _apply_scope(self, statement, request: EvidenceSearchRequest):
        scope = request.scope or self._scope_from_intent(request.intent, request.query)
        policy = self._retrieval_policy_expr()
        if scope == "all":
            return statement.where(policy != "never_include")
        if scope == "references":
            return statement.where(
                or_(EvidenceUnit.section == "references", EvidenceUnit.modality == "reference")
            )
        if scope == "author_contributions":
            return statement.where(EvidenceUnit.section == "author_contributions")
        if scope == "funding":
            return statement.where(EvidenceUnit.section.in_(["funding", "acknowledgements"]))
        if scope == "metadata":
            return statement.where(
                EvidenceUnit.section.in_(["competing_interests", "additional_information"])
            )
        if scope == "supplementary":
            return statement.where(EvidenceUnit.section == "supplementary")
        return statement.where(policy == "default_include")

    def _retrieval_policy_expr(self):
        policy = EvidenceUnit.evidence_metadata["retrieval_policy"].astext
        return func.coalesce(policy, "default_include")

    def _scope_from_intent(self, intent: str, query: str) -> str:
        if intent == "reference_query":
            return "references"
        if intent == "author_contribution_query":
            return "author_contributions"
        if intent == "funding_query":
            return "funding"
        if intent != "auto":
            return "scientific"
        q = query.lower()
        reference_terms = (
            "reference",
            "references",
            "citation",
            "cite",
            "bibliography",
            "参考文献",
            "引用",
        )
        author_terms = (
            "author contribution",
            "author contributions",
            "who designed",
            "who performed",
            "作者贡献",
            "谁设计",
            "谁完成",
        )
        funding_terms = (
            "funding",
            "acknowledgement",
            "acknowledgment",
            "资助",
            "致谢",
        )
        supplementary_terms = (
            "supplementary",
            "supporting information",
            "appendix",
            "appendices",
            "补充材料",
            "补充信息",
        )
        if any(word in q for word in reference_terms):
            return "references"
        if any(word in q for word in author_terms):
            return "author_contributions"
        if any(word in q for word in funding_terms):
            return "funding"
        if any(word in q for word in supplementary_terms):
            return "supplementary"
        return "scientific"

    def _rank_rows(self, rows, request: EvidenceSearchRequest, scope: str):
        if scope != "scientific":
            return rows
        intent = self._ranking_intent(request)
        if intent == "general":
            return rows
        return sorted(rows, key=lambda row: (self._ranking_priority(row[0], intent), row[2]))

    def _ranking_intent(self, request: EvidenceSearchRequest) -> str:
        if request.intent in {"main_result", "method"}:
            return request.intent
        if request.intent != "auto":
            return "general"
        q = request.query.lower()
        if any(term in q for term in ("main result", "key result", "finding", "conclusion")):
            return "main_result"
        if any(term in q for term in ("method", "methods", "how did", "protocol", "procedure")):
            return "method"
        return "general"

    def _ranking_priority(self, evidence: EvidenceUnit, intent: str) -> int:
        section = evidence.section or ""
        if intent == "main_result":
            if section in {"results", "discussion", "conclusion"}:
                return 0
            if section in {"abstract", "introduction"}:
                return 1
            if section == "method":
                return 3
            return 2
        if intent == "method":
            return 0 if section == "method" else 1
        return 0

    def _item(
        self,
        evidence: EvidenceUnit,
        representation: EvidenceRepresentation,
        distance: float,
    ) -> EvidenceSearchItem:
        score = 1.0 / (1.0 + max(0.0, float(distance)))
        metadata = evidence.evidence_metadata or {}
        return EvidenceSearchItem(
            evidence_id=evidence.evidence_id,
            representation_id=representation.representation_id,
            paper_id=evidence.paper_id,
            page=evidence.page,
            section=evidence.section,
            modality=evidence.modality,
            block_type=evidence.block_type,
            content=evidence.content,
            representation_text=representation.text,
            repr_type=representation.repr_type,
            score=score,
            representation_metadata=representation.representation_metadata,
            retrieval_policy=metadata.get("retrieval_policy"),
            retrieval_scope=metadata.get("retrieval_scope"),
            semantic_role=metadata.get("semantic_role"),
        )
