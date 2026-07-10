from dataclasses import dataclass

from sqlalchemy import desc, func, or_, select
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


@dataclass
class SearchCandidate:
    evidence: EvidenceUnit
    representation: EvidenceRepresentation
    dense_rank: int | None = None
    dense_score: float | None = None
    keyword_rank: int | None = None
    keyword_score: float | None = None
    rrf_score: float = 0.0
    section_boost: float = 1.0
    modality_boost: float = 1.0
    hybrid_score: float = 0.0
    rerank_rank: int | None = None
    rerank_score: float | None = None
    intent_source: str | None = None
    intent_confidence: float | None = None
    final_score: float = 0.0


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

        intent = self._resolved_intent(request.intent)
        scope = request.scope or self._scope_from_intent(intent, query)
        candidate_k = min(50, max(request.top_k * 4, request.top_k))
        limit = candidate_k if scope == "scientific" else request.top_k
        retrieval_mode = "hybrid"
        warnings = []

        try:
            dense_rows = self._dense_rows(query, request, scope, limit)
            keyword_rows = self._keyword_rows(query, request, scope, limit)
            candidates = self._fusion_candidates(dense_rows, keyword_rows, intent)
            candidates = sorted(
                candidates,
                key=lambda item: (item.final_score, item.rrf_score),
                reverse=True,
            )
            candidates, reranked, rerank_warning = self._rerank_candidates(
                query,
                candidates[:candidate_k],
                request.top_k,
            )
            if reranked:
                retrieval_mode = "hybrid_rerank"
            if rerank_warning:
                warnings.append(rerank_warning)
            candidates = candidates[: request.top_k]
        except Exception as exc:
            if isinstance(exc, (RetrievalError, ModelGatewayError)):
                raise
            raise RetrievalError(str(exc)) from exc

        return EvidenceSearchResponse(
            query=query,
            embedding_model=self.settings.embedding_model,
            resolved_scope=scope,
            resolved_intent=intent,
            retrieval_mode=retrieval_mode,
            evidence=[
                self._item(candidate)
                for candidate in candidates
            ],
            warnings=warnings,
        )

    def _dense_rows(self, query: str, request: EvidenceSearchRequest, scope: str, limit: int):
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
            self._base_statement(distance)
            .join(
                EvidenceEmbedding,
                EvidenceEmbedding.representation_id
                == EvidenceRepresentation.representation_id,
            )
            .where(EvidenceEmbedding.embedding_model == self.settings.embedding_model)
            .where(EvidenceEmbedding.status == "success")
            .where(EvidenceEmbedding.embedding_dim == VECTOR_DIMENSION)
            .where(EvidenceEmbedding.text_hash == EvidenceRepresentation.text_hash)
        )
        statement = self._apply_filters_and_scope(statement, request, scope)
        return self.db.execute(statement.order_by(distance).limit(limit)).all()

    def _keyword_rows(self, query: str, request: EvidenceSearchRequest, scope: str, limit: int):
        vector = func.to_tsvector("english", func.coalesce(EvidenceRepresentation.text, ""))
        tsquery = func.websearch_to_tsquery("english", query)
        rank = func.ts_rank_cd(vector, tsquery).label("keyword_rank")
        statement = (
            self._base_statement(rank)
            .where(vector.op("@@")(tsquery))
        )
        statement = self._apply_filters_and_scope(statement, request, scope)
        return self.db.execute(statement.order_by(desc(rank)).limit(limit)).all()

    def _base_statement(self, score_expr):
        return (
            select(EvidenceUnit, EvidenceRepresentation, score_expr)
            .join(
                EvidenceRepresentation,
                EvidenceRepresentation.evidence_id == EvidenceUnit.evidence_id,
            )
            .where(EvidenceUnit.exclude_from_retrieval.is_(False))
            .where(EvidenceRepresentation.is_active.is_(True))
            .where(EvidenceRepresentation.indexable.is_(True))
            .where(EvidenceRepresentation.status == "success")
        )

    def _apply_filters_and_scope(self, statement, request: EvidenceSearchRequest, scope: str):
        explicit_section_filter = bool(request.filters and request.filters.section)
        if request.filters:
            if request.filters.paper_ids:
                statement = statement.where(EvidenceUnit.paper_id.in_(request.filters.paper_ids))
            if request.filters.modality:
                statement = statement.where(EvidenceUnit.modality.in_(request.filters.modality))
            if request.filters.section:
                statement = statement.where(EvidenceUnit.section.in_(request.filters.section))
        if not explicit_section_filter:
            statement = self._apply_scope(statement, scope)
        return statement

    def _apply_scope(self, statement, scope: str):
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

    def _resolved_intent(self, intent: str) -> str:
        return "general" if intent == "auto" else intent

    def _fusion_candidates(
        self,
        dense_rows,
        keyword_rows,
        intent: str,
    ) -> list[SearchCandidate]:
        by_representation: dict[str, SearchCandidate] = {}
        for rank, (evidence, representation, distance) in enumerate(dense_rows, start=1):
            candidate = by_representation.setdefault(
                representation.representation_id,
                SearchCandidate(evidence=evidence, representation=representation),
            )
            candidate.dense_rank = rank
            candidate.dense_score = 1.0 / (1.0 + max(0.0, float(distance)))

        max_keyword = max((float(row[2] or 0.0) for row in keyword_rows), default=0.0)
        for rank, (evidence, representation, keyword_score) in enumerate(keyword_rows, start=1):
            candidate = by_representation.setdefault(
                representation.representation_id,
                SearchCandidate(evidence=evidence, representation=representation),
            )
            candidate.keyword_rank = rank
            if max_keyword > 0:
                candidate.keyword_score = max(0.0, float(keyword_score or 0.0)) / max_keyword
            else:
                candidate.keyword_score = 1.0 / rank

        by_evidence: dict[str, SearchCandidate] = {}
        for candidate in by_representation.values():
            candidate.rrf_score = self._rrf(candidate.dense_rank) + self._rrf(
                candidate.keyword_rank
            )
            base_score = (
                candidate.dense_score
                if candidate.dense_score is not None
                else candidate.keyword_score or 0.0
            )
            candidate.section_boost = self._section_boost(candidate.evidence, intent)
            candidate.modality_boost = self._modality_boost(candidate.evidence, intent)
            candidate.intent_source = "explicit" if intent != "general" else "fallback"
            candidate.intent_confidence = 1.0 if intent != "general" else 0.0
            candidate.final_score = min(
                1.0,
                base_score * candidate.section_boost * candidate.modality_boost,
            )
            candidate.hybrid_score = candidate.final_score
            existing = by_evidence.get(candidate.evidence.evidence_id)
            if existing is None or (
                candidate.final_score,
                candidate.rrf_score,
            ) > (
                existing.final_score,
                existing.rrf_score,
            ):
                by_evidence[candidate.evidence.evidence_id] = candidate
        return list(by_evidence.values())

    def _rerank_candidates(
        self,
        query: str,
        candidates: list[SearchCandidate],
        top_k: int,
    ) -> tuple[list[SearchCandidate], bool, str | None]:
        if not self.settings.rerank_enabled or not candidates:
            return candidates, False, None

        documents = [self._rerank_document(candidate) for candidate in candidates]
        try:
            results = self.model_gateway.rerank(query, documents, min(top_k, len(candidates)))
        except Exception as exc:
            return candidates, False, f"RERANK_FAILED:{type(exc).__name__}"

        reranked = []
        seen_indexes = set()
        for rank, result in enumerate(results, start=1):
            if result.index in seen_indexes or result.index < 0 or result.index >= len(candidates):
                continue
            seen_indexes.add(result.index)
            candidate = candidates[result.index]
            candidate.rerank_rank = rank
            candidate.rerank_score = max(0.0, min(1.0, float(result.score)))
            candidate.final_score = candidate.rerank_score
            reranked.append(candidate)

        if not reranked:
            return candidates, False, "RERANK_EMPTY"
        return (
            sorted(
                reranked,
                key=lambda item: (
                    item.rerank_score or 0.0,
                    item.hybrid_score,
                    item.rrf_score,
                ),
                reverse=True,
            ),
            True,
            None,
        )

    def _rerank_document(self, candidate: SearchCandidate) -> str:
        evidence = candidate.evidence
        prefix = (
            f"modality={evidence.modality}; "
            f"section={evidence.section or ''}; "
            f"page={evidence.page or ''}"
        )
        return f"{prefix}\n{candidate.representation.text}"

    def _rrf(self, rank: int | None, k: int = 60) -> float:
        return 0.0 if rank is None else 1.0 / (k + rank)

    def _section_boost(self, evidence: EvidenceUnit, intent: str) -> float:
        section = (evidence.section or "").lower()
        block_type = (evidence.block_type or "").lower()
        values = {section, block_type}
        if intent == "main_result":
            if values & {"abstract", "results", "discussion", "conclusion"}:
                return 1.25
            if "method" in values:
                return 0.85
        if intent == "method" and values & {"method", "methods", "approach", "model"}:
            return 1.25
        if intent == "dataset" and values & {"dataset", "experiment", "setup"}:
            return 1.2
        if intent == "metric" and values & {"experiment", "results", "table", "formula"}:
            return 1.15
        if intent == "limitation" and values & {"limitation", "discussion", "conclusion"}:
            return 1.2
        if intent == "future_work" and values & {"future_work", "discussion", "conclusion"}:
            return 1.15
        return 1.0

    def _modality_boost(self, evidence: EvidenceUnit, intent: str) -> float:
        modality = evidence.modality
        if intent == "figure_query" and modality == "figure":
            return 1.25
        if intent == "table_query" and modality == "table":
            return 1.25
        if intent == "formula_query" and modality == "formula":
            return 1.25
        if intent == "metric" and modality in {"table", "formula"}:
            return 1.1
        return 1.0

    def _item(self, candidate: SearchCandidate) -> EvidenceSearchItem:
        evidence = candidate.evidence
        representation = candidate.representation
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
            score=candidate.final_score,
            representation_metadata=representation.representation_metadata,
            retrieval_policy=metadata.get("retrieval_policy"),
            retrieval_scope=metadata.get("retrieval_scope"),
            semantic_role=metadata.get("semantic_role"),
            score_breakdown={
                "dense_rank": candidate.dense_rank,
                "keyword_rank": candidate.keyword_rank,
                "dense_score": candidate.dense_score,
                "keyword_score": candidate.keyword_score,
                "rrf_score": candidate.rrf_score,
                "section_boost": candidate.section_boost,
                "modality_boost": candidate.modality_boost,
                "hybrid_score": candidate.hybrid_score,
                "rerank_rank": candidate.rerank_rank,
                "rerank_score": candidate.rerank_score,
                "intent_source": candidate.intent_source,
                "intent_confidence": candidate.intent_confidence,
                "final_score": candidate.final_score,
            },
        )
