import json
import logging
import re
import uuid
from hashlib import sha256

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.evidence_unit import EvidenceUnit
from app.models.paper import Paper
from app.schemas.agent import (
    AgentAssetRef,
    AgentCapabilityInfo,
    AgentCitationGroundingRequest,
    AgentCitationGroundingResponse,
    AgentClaimEvidence,
    AgentContentResponse,
    AgentCurrentEvidence,
    AgentEvidenceHit,
    AgentEvidencePackCoverage,
    AgentEvidencePackItem,
    AgentEvidencePackRequest,
    AgentEvidencePackResponse,
    AgentEvidenceSearchRequest,
    AgentEvidenceSearchResponse,
    AgentEvidenceSourceRef,
    AgentDebugCandidate,
    AgentGroundedCitation,
    AgentGroundedClaim,
    AgentSourceHighlight,
    AgentSourceLocation,
    AgentSourceResponse,
    AgentTraceSummary,
    PaperBrief,
)
from app.schemas.evidence import ContextPackRequest, EvidenceFilters, EvidenceSearchRequest
from app.services.asset_registry_service import AssetRegistryService
from app.services.citation_service import CitationNotFoundError, CitationService
from app.services.context_pack_service import evidence_quote
from app.services.evidence_context_builder import EvidenceContextBuilder
from app.services.model_gateway import ModelGateway, get_model_gateway
from app.services.retrieval_service import RetrievalService
from app.services.trace import TraceCollector, TraceContext
from app.services.verifiers import LLMClaimVerifier

BACK_MATTER_SECTIONS = {
    "references",
    "author_contributions",
    "acknowledgements",
    "funding",
    "competing_interests",
    "additional_information",
    "header_footer",
}
VERIFICATION_THRESHOLD = 0.5
logger = logging.getLogger(__name__)


class AgentApiService:
    def __init__(
        self,
        db: Session,
        settings: Settings,
        model_gateway: ModelGateway | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.model_gateway = model_gateway or get_model_gateway(settings)

    def search(
        self,
        request: AgentEvidenceSearchRequest,
        request_id: str | None = None,
        trace: TraceCollector | None = None,
    ) -> AgentEvidenceSearchResponse:
        span = (
            trace.start_span(
                "agent.search",
                query=request.query,
                intent=request.intent,
                scope=request.scope,
                top_k=request.top_k,
            )
            if trace
            else None
        )
        filters = self._merge_filters(request.filters, request.paper_ids)
        try:
            search = RetrievalService(self.db, self.settings, self.model_gateway).search(
                EvidenceSearchRequest(
                    query=request.query,
                    top_k=min(50, request.top_k * 4)
                    if request.diversify_by_paper or request.max_per_paper
                    else request.top_k,
                    filters=filters,
                    scope=request.scope or "scientific",
                    intent=request.intent,
                )
            )
        except Exception:
            if trace and span:
                trace.finish_span(span, status="error")
            raise
        threshold = request.score_threshold or 0.0
        candidates = [
            item
            for item in search.evidence
            if item.score >= threshold and not self._is_back_matter(item, request.scope)
        ]
        by_evidence = {}
        for item in candidates:
            existing = by_evidence.get(item.evidence_id)
            if existing is None or item.score > existing.score:
                by_evidence[item.evidence_id] = item
        candidates = sorted(by_evidence.values(), key=lambda item: item.score, reverse=True)
        if request.diversify_by_paper:
            candidates = self._round_robin_by_paper(candidates)

        per_paper: dict[str, int] = {}
        hits = []
        skipped_for_quota = False
        for item in candidates:
            if request.max_per_paper is not None:
                count = per_paper.get(item.paper_id, 0)
                if count >= request.max_per_paper:
                    skipped_for_quota = True
                    continue
                per_paper[item.paper_id] = count + 1
            hits.append(
                self._hit(
                    item,
                    include_assets=request.include.assets,
                    include_paper_metadata=request.include.paper_metadata,
                    debug=request.debug or request.include.score_breakdown,
                    include_source_detail=request.include_source_detail,
                    include_score_breakdown=request.include.score_breakdown or request.debug,
                )
            )
            if len(hits) >= request.top_k:
                break
        warnings = list(search.warnings)
        if search.evidence and not hits:
            warnings.append("EMPTY_RESULTS_AFTER_FILTERING")
        if hits and max(hit.score for hit in hits) < 0.5:
            warnings.append("LOW_CONFIDENCE_RESULTS")
        if skipped_for_quota:
            warnings.append("PARTIAL_DIVERSITY")
        response = AgentEvidenceSearchResponse(
            request_id=request_id or self._request_id(),
            query=search.query,
            embedding_model=search.embedding_model,
            resolved_scope=search.resolved_scope,
            resolved_intent=search.resolved_intent,
            retrieval_mode=search.retrieval_mode,
            capabilities=[
                AgentCapabilityInfo(
                    name="retrieval_mode",
                    status="implemented",
                    detail="当前使用 dense + PostgreSQL FTS hybrid 检索；rerank 已预留。",
                )
            ],
            hits=hits,
            warnings=warnings,
        )
        if trace and span:
            trace.finish_span(
                span,
                filters=filters.model_dump(exclude_none=True) if filters else None,
                hit_count=len(search.evidence),
                selected_evidence_ids=[hit.evidence_id for hit in hits],
            )
        return response

    def content(
        self,
        evidence_id: str,
        before: int = 2,
        after: int = 2,
        include_assets: bool = True,
        debug: bool = False,
        include_source_detail: bool = False,
        include_internal: bool = False,
        request_id: str | None = None,
        trace: TraceCollector | None = None,
    ) -> AgentContentResponse:
        span = (
            trace.start_span(
                "agent.content", evidence_id=evidence_id, before=before, after=after
            )
            if trace
            else None
        )
        try:
            data = EvidenceContextBuilder(self.db).build_for_evidence(
                evidence_id, before_k=before, after_k=after
            )
            evidence = self._require_evidence(evidence_id)
            paper = self.db.get(Paper, evidence.paper_id)
            source_location = self._source_location(evidence)
            quote = self._build_source_quote(
                evidence, caption=data.get("caption"), label=data.get("label")
            )
            context_text = data.get("context_text", "")
            if quote and quote not in context_text:
                context_text = f"{quote}\n\n{context_text}".strip()
            context_hash = sha256(context_text.encode("utf-8")).hexdigest()
        except Exception:
            if trace and span:
                trace.finish_span(span, status="error")
            raise
        response = AgentContentResponse(
            request_id=request_id or self._request_id(),
            paper=self._paper_brief(paper, evidence.paper_id) if debug else None,
            paper_id=evidence.paper_id,
            paper_title=(paper.title if paper else data.get("paper_title")) if debug else None,
            evidence_id=evidence_id,
            modality=evidence.modality,
            quote=quote,
            current=(
                AgentCurrentEvidence(
                    evidence_id=evidence_id,
                    representation_id=None,
                    quote=quote,
                    section=data.get("section") or evidence.section,
                    section_path=self._section_path(evidence),
                    label=data.get("label"),
                    caption=data.get("caption"),
                    page=evidence.page,
                    bbox=evidence.bbox if include_source_detail else None,
                    modality=evidence.modality,
                    source_location=source_location,
                )
                if debug or include_source_detail or include_internal
                else None
            ),
            before_blocks=data.get("before_blocks", []),
            after_blocks=data.get("after_blocks", []),
            reference_sentences=data.get("reference_sentences", []),
            spatial_neighbors=data.get("spatial_neighbors", []),
            asset_refs=self._asset_refs(evidence) if include_assets else [],
            context_text=context_text,
            context_hash=context_hash if debug else None,
            capabilities=[
                AgentCapabilityInfo(
                    name="context_window",
                    status="implemented",
                    detail=f"按 block_order 返回 before={before}, after={after} 上下文。",
                )
            ],
            warnings=[],
        )
        if trace and span:
            trace.finish_span(
                span,
                asset_refs=len(response.asset_refs),
                context_length=len(response.context_text or ""),
                before_blocks=len(response.before_blocks),
                after_blocks=len(response.after_blocks),
                reference_sentences=len(response.reference_sentences),
            )
        return response

    def evidence_pack(
        self, request: AgentEvidencePackRequest, request_id: str | None = None
    ) -> AgentEvidencePackResponse:
        if request.mode == "claims":
            return self._claims_pack(request, request_id=request_id)
        query = (request.query or "").strip()
        if not query:
            raise ValueError("query is required when mode='query'.")
        response = self._build_single_pack(
            query,
            request,
            claim=None,
            claim_id="query_001",
            query_text=query,
            request_id=request_id,
        )
        return response

    def citation_grounding(
        self, request: AgentCitationGroundingRequest, request_id: str | None = None
    ) -> AgentCitationGroundingResponse:
        trace_context = TraceContext(
            request_id=request_id,
            operation="agent.citation_grounding",
            paper_id=request.paper_ids[0] if request.paper_ids else None,
            metadata={"paper_ids": request.paper_ids, "verifier": request.verification.verifier},
        )
        with TraceCollector(trace_context) as trace:
            return self._citation_grounding(request, request_id, trace)

    def _citation_grounding(
        self,
        request: AgentCitationGroundingRequest,
        request_id: str | None,
        trace: TraceCollector,
    ) -> AgentCitationGroundingResponse:
        claims = self._citation_claims(request)
        grounded_claims: list[AgentGroundedClaim] = []
        filters = EvidenceFilters(paper_ids=request.paper_ids) if request.paper_ids else None
        options = request.verification
        if request.score_threshold > options.verified_threshold:
            options = options.model_copy(
                update={"verified_threshold": request.score_threshold}
            )
        warnings: list[str] = []
        llm_verifier = LLMClaimVerifier(self.model_gateway)

        for claim in claims:
            claim_span = trace.start_span(
                "agent.citation.claim", claim_id=claim["claim_id"], claim=claim["text"]
            )
            search = self.search(
                AgentEvidenceSearchRequest(
                    query=claim["text"],
                    top_k=request.top_k_per_claim,
                    filters=filters,
                    scope=request.scope,
                    intent=request.intent,
                    score_threshold=0.0,
                    debug=True,
                    include_source_detail=True,
                ),
                request_id=request_id,
                trace=trace,
            )
            trace.increment("search_calls")
            candidates = []
            for hit in search.hits:
                if hit.score < options.min_retrieval_score:
                    candidates.append(
                        {
                            "hit": hit,
                            "content": None,
                            "verification": {
                                "verdict": "unverified",
                                "support_type": "unsupported",
                                "support_score": hit.score,
                                "reason": "Retrieval score is below the minimum threshold.",
                                "verifier": options.verifier,
                            },
                        }
                    )
                    continue
                try:
                    trace.increment("content_calls")
                    content = self.content(
                        hit.evidence_id,
                        before=1,
                        after=1,
                        include_assets=True,
                        debug=True,
                        include_source_detail=True,
                        request_id=request_id,
                        trace=trace,
                    )
                except ValueError:
                    warnings.append(f"CONTENT_UNAVAILABLE:{hit.evidence_id}")
                    candidates.append(
                        {
                            "hit": hit,
                            "content": None,
                            "verification": {
                                "verdict": "unverified",
                                "support_type": "unsupported",
                                "support_score": 0.0,
                                "reason": "Content is unavailable.",
                                "verifier": options.verifier,
                            },
                        }
                    )
                    continue
                if options.verifier == "rule":
                    verification = self._verify_claim_support(
                        claim["text"], hit, content, options
                    )
                    verification["verifier"] = "rule"
                else:
                    verification = llm_verifier.verify(claim["text"], hit, content)
                verification = self._normalize_verification_thresholds(
                    verification, options
                )
                candidates.append(
                    {
                        "hit": hit,
                        "content": content,
                        "verification": verification,
                    }
                )

            grounded_claim = self._build_grounded_claim(
                claim,
                candidates,
                max_evidence=options.max_evidence_per_claim,
                include_debug_candidates=options.include_debug_candidates,
            )
            grounded_claims.append(grounded_claim)
            trace.finish_span(
                claim_span,
                search_hits=len(search.hits),
                candidates=len(candidates),
                verdict=grounded_claim.verdict,
                citation_keys=grounded_claim.citation_keys,
            )

        self._assign_grounding_citations(grounded_claims)
        citations = self._collect_grounding_citations(grounded_claims)
        unverified_claims = [
            claim.claim_text for claim in grounded_claims if claim.verdict == "unverified"
        ]

        return AgentCitationGroundingResponse(
            request_id=request_id or self._request_id(),
            grounded_answer=self._render_grounded_answer(grounded_claims),
            claims=grounded_claims,
            citations=citations,
            unverified_claims=unverified_claims,
            trace_summary=self._grounding_trace_summary(
                trace.context, grounded_claims, citations, options.verifier
            ),
            capabilities=[
                AgentCapabilityInfo(
                    name="verification",
                    status="implemented",
                    detail="v2 使用 search -> content -> LLM verifier；失败时 fail closed。",
                )
            ],
            warnings=list(dict.fromkeys(warnings)),
        )

    def source(
        self,
        evidence_id: str,
        debug: bool = False,
        include_source_detail: bool = False,
        include_internal: bool = False,
        request_id: str | None = None,
    ) -> AgentSourceResponse:
        try:
            citation = CitationService(self.db, self.settings).resolve(evidence_id)
        except CitationNotFoundError as exc:
            raise ValueError(str(exc)) from exc
        evidence = self._require_evidence(evidence_id)
        paper = self.db.get(Paper, evidence.paper_id)
        return AgentSourceResponse(
            request_id=request_id or self._request_id(),
            evidence_id=citation.evidence_id,
            paper_id=citation.paper_id,
            paper_title=paper.title if paper else None,
            pdf_path=citation.pdf_path if include_internal else None,
            pdf_url=citation.pdf_url,
            page=citation.page if include_source_detail else None,
            page_index=citation.page_index if include_source_detail else None,
            bbox=citation.bbox if include_source_detail else None,
            bbox_format=citation.bbox_format if include_source_detail else None,
            bbox_normalized=citation.bbox_normalized if include_source_detail else None,
            page_size=citation.page_size if include_source_detail else None,
            quote=citation.quote,
            source_location=(
                self._source_location(evidence, bbox_normalized=citation.bbox_normalized)
                if debug or include_source_detail or include_internal
                else None
            ),
            asset_refs=self._asset_refs(evidence),
            highlight=AgentSourceHighlight(
                page=citation.page,
                page_index=citation.page_index,
                bbox=citation.bbox if include_source_detail else None,
                bbox_normalized=citation.bbox_normalized,
                bbox_format=citation.bbox_format if include_source_detail else None,
                page_size=citation.page_size if include_source_detail else None,
            ),
            warnings=[],
        )

    def _build_single_pack(
        self,
        query: str,
        request: AgentEvidencePackRequest,
        claim: str | None,
        claim_id: str,
        query_text: str | None = None,
        request_id: str | None = None,
    ) -> AgentEvidencePackResponse:
        from app.services.context_pack_service import ContextPackService

        pack = ContextPackService(self.db, self.settings, self.model_gateway).build(
            ContextPackRequest(
                query=query,
                top_k=request.top_k,
                filters=request.filters,
                scope=request.scope,
                intent=request.intent,
                need_summary=request.need_summary,
                need_references=request.need_references,
            )
        )
        items: list[AgentEvidencePackItem] = []
        support_normalized = False
        for item in pack.context_pack:
            if item.score < request.score_threshold:
                continue
            evidence = self._require_evidence(item.evidence_id)
            support_type = self._normalize_support_type(item.support_type)
            support_normalized = support_normalized or support_type != item.support_type
            logger.warning(
                "AGENT_SUPPORT_TYPE_DECISION evidence_id=%s raw_support_type=%s "
                "normalized_support_type=%s verified=%s score=%.6f",
                item.evidence_id,
                item.support_type,
                support_type,
                support_type == "direct" and item.score >= VERIFICATION_THRESHOLD,
                item.score,
            )
            items.append(
                AgentEvidencePackItem(
                    claim_id=claim_id,
                    claim=claim,
                    query=query_text,
                    citation_key="[E0]",
                    paper_id=item.paper_id if request.debug else None,
                    paper_title=item.paper_title if request.debug else None,
                    evidence_id=item.evidence_id,
                    representation_id=item.representation_id if request.debug else None,
                    repr_type=item.repr_type if request.debug else None,
                    quote=self._build_source_quote(evidence),
                    usable_summary=item.usable_summary,
                    support_type=support_type,
                    source=AgentEvidenceSourceRef(paper_id=item.paper_id, page=item.page),
                    confidence=item.score if request.debug else None,
                    verified=(
                        support_type == "direct" and item.score >= VERIFICATION_THRESHOLD
                        if request.debug
                        else None
                    ),
                    section=item.section if request.debug else None,
                    modality=item.modality,
                    page=item.page if request.include_source_detail else None,
                    bbox=evidence.bbox if request.include_source_detail else None,
                    source_location=(
                        self._source_location(evidence, representation_id=item.representation_id)
                        if (
                            request.debug
                            or request.include_source_detail
                            or request.include_internal
                        )
                        else None
                    ),
                    asset_refs=self._asset_refs(evidence),
                )
            )
        items = self._renumber_items(self._apply_pack_budget(items, request.max_tokens))
        warnings = []
        if support_normalized:
            warnings.append("SUPPORT_TYPE_NORMALIZED")
        if request.need_content:
            warnings.append(
                "need_content 已在协议中预留；第一版 evidence_pack 使用 quote/summary。"
            )
        unsupported, weak = self._claim_coverage(
            {claim_id: claim or query}, items, query_mode=claim is None
        )
        return AgentEvidencePackResponse(
            request_id=request_id or self._request_id(),
            pack_id=f"pack_{uuid.uuid4().hex[:12]}",
            mode=request.mode,
            query=query,
            embedding_model=pack.embedding_model,
            items=items,
            evidence_markdown=self._markdown(items),
            references=pack.references,
            coverage=AgentEvidencePackCoverage(
                total_hits=len(pack.context_pack),
                used_items=len(items),
                insufficient_evidence=not items or bool(unsupported or weak),
                unsupported_claims=unsupported,
                weakly_supported_claims=weak,
            ),
            capabilities=[
                AgentCapabilityInfo(
                    name="evidence_pack",
                    status="partial",
                    detail="query 模式可用；claims 模式为逐 claim 聚合；token 预算为近似字符控制。",
                )
            ],
            warnings=warnings,
        )

    def _claims_pack(
        self, request: AgentEvidencePackRequest, request_id: str | None = None
    ) -> AgentEvidencePackResponse:
        claims = [claim.strip() for claim in request.claims if claim.strip()]
        if not claims:
            raise ValueError("claims are required when mode='claims'.")

        all_items: list[AgentEvidencePackItem] = []
        all_references = []
        embedding_model = None
        warnings = ["claims 模式第一版通过逐 claim 检索聚合实现，后续可替换为 claim graph。"]
        for claim_index, claim in enumerate(claims, start=1):
            claim_id = f"claim_{claim_index:03d}"
            single = self._build_single_pack(
                claim,
                request,
                claim=claim,
                claim_id=claim_id,
            )
            embedding_model = embedding_model or single.embedding_model
            all_items.extend(single.items)
            all_references.extend(single.references)
            warnings.extend(warning for warning in single.warnings if warning not in warnings)

        all_items = self._renumber_items(self._apply_pack_budget(all_items, request.max_tokens))
        claim_map = {f"claim_{index:03d}": claim for index, claim in enumerate(claims, start=1)}
        unsupported, weak = self._claim_coverage(claim_map, all_items)
        return AgentEvidencePackResponse(
            request_id=request_id or self._request_id(),
            pack_id=f"pack_{uuid.uuid4().hex[:12]}",
            mode="claims",
            query=request.query,
            embedding_model=embedding_model,
            items=all_items,
            evidence_markdown=self._markdown(all_items),
            references=all_references,
            coverage=AgentEvidencePackCoverage(
                total_hits=len(all_items),
                used_items=len(all_items),
                insufficient_evidence=bool(unsupported or weak),
                unsupported_claims=unsupported,
                weakly_supported_claims=weak,
            ),
            capabilities=[
                AgentCapabilityInfo(
                    name="claims_mode",
                    status="partial",
                    detail="第一版逐 claim 调用检索和 context_pack；高级验证已预留。",
                )
            ],
            warnings=warnings,
        )

    def _hit(
        self,
        item,
        include_paper_metadata: bool = False,
        debug: bool = False,
        include_source_detail: bool = False,
        include_assets: bool = True,
        include_score_breakdown: bool = False,
    ) -> AgentEvidenceHit:
        evidence = self._require_evidence(item.evidence_id)
        paper = self.db.get(Paper, item.paper_id)
        confidence = self._confidence(item.score)
        return AgentEvidenceHit(
            evidence_id=item.evidence_id,
            modality=item.modality,
            snippet=item.representation_text,
            score=item.score,
            source=AgentEvidenceSourceRef(paper_id=item.paper_id, page=item.page),
            asset_refs=self._asset_refs(evidence) if include_assets else [],
            paper=self._paper_brief(paper, item.paper_id) if include_paper_metadata else None,
            paper_id=item.paper_id if debug else None,
            paper_title=paper.title if paper and include_paper_metadata else None,
            representation_id=item.representation_id if debug else None,
            repr_type=item.repr_type if debug else None,
            chunk=item.representation_text if debug else None,
            quote=self._build_source_quote(evidence) if debug else None,
            section=item.section if debug else None,
            block_type=item.block_type if debug else None,
            retrieval_scope=item.retrieval_scope if debug else None,
            retrieval_policy=item.retrieval_policy if debug else None,
            semantic_role=item.semantic_role if debug else None,
            page=item.page if include_source_detail else None,
            bbox=evidence.bbox if include_source_detail else None,
            block_order=evidence.block_order if debug else None,
            source_location=(
                self._source_location(evidence, representation_id=item.representation_id)
                if debug or include_source_detail
                else None
            ),
            confidence=confidence if debug else None,
            score_breakdown=(
                {
                    **(item.score_breakdown or {"final_score": item.score}),
                    "confidence": confidence,
                    "representation_id": item.representation_id,
                }
                if include_score_breakdown
                else None
            ),
            content_url=(
                f"/api/v1/agent/content?evidence_id={item.evidence_id}&before=2&after=2"
                if debug
                else None
            ),
            source_url=f"/api/v1/agent/source/{item.evidence_id}" if debug else None,
        )

    def _source_location(
        self,
        evidence: EvidenceUnit,
        representation_id: str | None = None,
        bbox_normalized: list[float] | None = None,
    ) -> AgentSourceLocation:
        return AgentSourceLocation(
            paper_id=evidence.paper_id,
            evidence_id=evidence.evidence_id,
            representation_id=representation_id,
            page=evidence.page,
            bbox=evidence.bbox,
            bbox_normalized=bbox_normalized,
            block_order=evidence.block_order,
            asset_id=self._primary_asset_id(evidence.evidence_id),
            asset_path=evidence.asset_path,
        )

    def _asset_refs(self, evidence: EvidenceUnit) -> list[AgentAssetRef]:
        assets = AssetRegistryService(self.db, self.settings).list_assets_by_evidence(
            evidence.evidence_id
        )
        if not assets:
            return []
        metadata = evidence.evidence_metadata or {}
        label = (
            metadata.get("label")
            or metadata.get("caption")
            or metadata.get("section_title")
        )
        label = label if isinstance(label, str) else None
        return [
            AgentAssetRef(
                asset_id=asset.asset_id,
                asset_type=asset.asset_type,
                variant=asset.variant,
                mime_type=asset.mime_type,
            )
            for asset in assets
        ]

    def _primary_asset_id(self, evidence_id: str) -> str | None:
        assets = AssetRegistryService(self.db, self.settings).list_assets_by_evidence(evidence_id)
        return assets[0].asset_id if assets else None

    def _paper_brief(self, paper: Paper | None, paper_id: str) -> PaperBrief:
        return PaperBrief(
            paper_id=paper_id,
            title=paper.title if paper else None,
            authors=paper.authors if paper else None,
            year=paper.year if paper else None,
            doi=paper.doi if paper else None,
            venue=paper.venue if paper else None,
        )

    def _merge_filters(
        self, filters: EvidenceFilters | None, paper_ids: list[str]
    ) -> EvidenceFilters | None:
        if not paper_ids:
            return filters
        if filters is None:
            return EvidenceFilters(paper_ids=paper_ids)
        merged = filters.model_copy(deep=True)
        existing = merged.paper_ids or []
        merged.paper_ids = list(dict.fromkeys([*existing, *paper_ids]))
        return merged

    def _section_path(self, evidence: EvidenceUnit) -> list[str]:
        metadata = evidence.evidence_metadata or {}
        section_path = metadata.get("section_path")
        if isinstance(section_path, list):
            return [str(item) for item in section_path]
        for key in ("section_title", "section_type"):
            value = metadata.get(key)
            if isinstance(value, str) and value.strip():
                return [value.strip()]
        return [evidence.section] if evidence.section else []

    def _confidence(self, score: float) -> str:
        if score >= 0.8:
            return "high"
        if score >= 0.5:
            return "medium"
        return "low"

    def _request_id(self) -> str:
        return f"req_{uuid.uuid4().hex[:12]}"

    def _require_evidence(self, evidence_id: str) -> EvidenceUnit:
        evidence = self.db.get(EvidenceUnit, evidence_id)
        if evidence is None:
            raise ValueError("Evidence not found.")
        return evidence

    def _markdown(self, items: list[AgentEvidencePackItem]) -> str:
        lines = []
        for item in items:
            source = item.source
            score_text = (
                f"; confidence={item.confidence:.4f}" if item.confidence is not None else ""
            )
            lines.append(
                "\n".join(
                    [
                        f"### {item.citation_key} {item.paper_title or source.paper_id}",
                        f"- claim_id: {item.claim_id}",
                        f"- claim: {item.claim}",
                        f"- query: {item.query}",
                        f"- evidence_id: {item.evidence_id}",
                        f"- source: paper={source.paper_id}, page={source.page}",
                        f"- quote: {item.quote}",
                        f"- summary: {item.usable_summary}",
                        f"- support_type: {item.support_type}{score_text}",
                    ]
                )
            )
        return "\n\n".join(lines)

    def _apply_pack_budget(
        self, items: list[AgentEvidencePackItem], max_tokens: int | None
    ) -> list[AgentEvidencePackItem]:
        if not max_tokens:
            return items
        # 不引入 tokenizer，按 1 token ~= 4 chars 做保守近似。
        char_budget = max_tokens * 4
        used = 0
        kept = []
        for item in items:
            cost = len(item.quote) + len(item.usable_summary) + len(item.claim or item.query or "")
            if kept and used + cost > char_budget:
                break
            used += cost
            kept.append(item)
        return kept

    def _renumber_items(
        self, items: list[AgentEvidencePackItem]
    ) -> list[AgentEvidencePackItem]:
        for index, item in enumerate(items, start=1):
            item.citation_key = f"[E{index}]"
        return items

    def _is_back_matter(self, item, scope: str | None) -> bool:
        if (scope or "scientific") != "scientific":
            return False
        values = [item.section, item.block_type, item.retrieval_scope, item.semantic_role]
        return any((value or "").lower() in BACK_MATTER_SECTIONS for value in values)

    def _round_robin_by_paper(self, items: list) -> list:
        buckets: dict[str, list] = {}
        for item in items:
            buckets.setdefault(item.paper_id, []).append(item)
        ordered = []
        while buckets:
            for paper_id in list(buckets):
                bucket = buckets[paper_id]
                ordered.append(bucket.pop(0))
                if not bucket:
                    del buckets[paper_id]
        return ordered

    def _build_source_quote(
        self, evidence: EvidenceUnit, caption: str | None = None, label: str | None = None
    ) -> str:
        metadata = evidence.evidence_metadata or {}
        metadata_caption = (
            metadata.get("caption") if isinstance(metadata.get("caption"), str) else None
        )
        if evidence.modality == "figure":
            return evidence_quote(caption or metadata_caption or label or "[Figure]")
        if evidence.modality == "table":
            table_caption = caption or metadata_caption
            if table_caption and table_caption.strip().startswith(("{", "[")):
                table_caption = None
            return evidence_quote(table_caption or self._table_brief(evidence.content))
        if evidence.modality == "formula":
            latex = metadata.get("latex") if isinstance(metadata.get("latex"), str) else None
            return evidence_quote(evidence.content or latex or "")
        return evidence_quote(evidence.content)

    def _table_brief(self, content: str | None) -> str:
        text = (content or "").strip()
        try:
            data = json.loads(text)
        except (TypeError, ValueError):
            return text
        if isinstance(data, dict):
            caption = data.get("caption")
            if isinstance(caption, str) and caption.strip():
                return caption.strip()
            headers = data.get("headers") or data.get("columns")
            if isinstance(headers, list) and headers:
                return "Table columns: " + ", ".join(str(item) for item in headers[:8])
        if isinstance(data, list) and data and isinstance(data[0], dict):
            return "Table columns: " + ", ".join(str(key) for key in list(data[0])[:8])
        return text

    def _normalize_support_type(self, support_type: str) -> str:
        if support_type == "direct":
            return "direct"
        if support_type in {"background", "inferred"}:
            return "background"
        return "unsupported"

    def _claim_coverage(
        self,
        claim_map: dict[str, str],
        items: list[AgentEvidencePackItem],
        query_mode: bool = False,
    ) -> tuple[list[str], list[str]]:
        if query_mode:
            return (["query_001"] if not items else []), []
        by_claim = {claim_id: [] for claim_id in claim_map}
        for item in items:
            if item.claim_id in by_claim:
                by_claim[item.claim_id].append(item)
        unsupported = []
        weak = []
        for claim_id, claim_items in by_claim.items():
            claim = claim_map[claim_id]
            if any(item.support_type == "direct" for item in claim_items):
                continue
            if any(item.support_type == "background" for item in claim_items):
                weak.append(claim)
            else:
                unsupported.append(claim)
        return unsupported, weak

    def _citation_claims(self, request: AgentCitationGroundingRequest) -> list[dict]:
        direct_claims = [claim.strip() for claim in request.claims if claim.strip()]
        if direct_claims:
            return [
                {
                    "claim_id": f"claim_{index:03d}",
                    "text": claim,
                    "order": index - 1,
                    "start_char": None,
                    "end_char": None,
                }
                for index, claim in enumerate(direct_claims, start=1)
            ]

        text = (request.draft_answer or "").strip()
        if request.verification.splitter == "none":
            return [
                {
                    "claim_id": "claim_001",
                    "text": text,
                    "order": 0,
                    "start_char": 0,
                    "end_char": len(text),
                }
            ]

        claims = []
        for match in re.finditer(r"[^。！？；;.!?\n]+", text):
            claim_text = match.group(0).strip()
            if not self._is_groundable_claim(claim_text):
                continue
            claims.append(
                {
                    "claim_id": f"claim_{len(claims) + 1:03d}",
                    "text": claim_text,
                    "order": len(claims),
                    "start_char": match.start(),
                    "end_char": match.end(),
                }
            )
        if not claims and text:
            claims.append(
                {
                    "claim_id": "claim_001",
                    "text": text,
                    "order": 0,
                    "start_char": 0,
                    "end_char": len(text),
                }
            )
        return claims

    def _is_groundable_claim(self, claim: str) -> bool:
        normalized = claim.strip().lower()
        if len(normalized) < 4:
            return False
        return normalized not in {
            "综上所述",
            "具体如下",
            "本文认为",
            "in summary",
            "overall",
        }

    def _verify_claim_support(self, claim: str, hit, content, options) -> dict:
        evidence_text = f"{content.quote}\n{content.context_text}".strip()
        if hit.score < options.min_retrieval_score:
            return {
                "verdict": "unverified",
                "support_type": "unsupported",
                "support_score": hit.score,
                "reason": "Retrieval score is below the minimum threshold.",
            }

        keyword_overlap = self._keyword_overlap(claim, evidence_text)
        entity_overlap = self._entity_overlap(claim, evidence_text)
        if claim.lower() in evidence_text.lower():
            entity_overlap = 1.0
        support_score = min(
            1.0,
            0.5 * hit.score + 0.3 * keyword_overlap + 0.2 * entity_overlap,
        )
        if self._has_contradiction(claim, evidence_text) and max(
            keyword_overlap, entity_overlap
        ) >= 0.25:
            return {
                "verdict": "contradicted",
                "support_type": "contradictory",
                "support_score": max(support_score, options.partial_threshold),
                "reason": "Evidence appears to contradict the claim.",
            }
        if support_score >= options.verified_threshold and keyword_overlap >= 0.65:
            return {
                "verdict": "verified",
                "support_type": "direct",
                "support_score": support_score,
                "reason": "Evidence directly overlaps with the claim.",
            }
        if support_score >= options.partial_threshold and keyword_overlap >= 0.35:
            return {
                "verdict": "partially_supported",
                "support_type": "background",
                "support_score": support_score,
                "reason": "Evidence is related but does not fully establish the claim.",
            }
        return {
            "verdict": "unverified",
            "support_type": "unsupported",
            "support_score": support_score,
            "reason": "Retrieved evidence is not strong enough to verify the claim.",
        }

    def _normalize_verification_thresholds(self, verification: dict, options) -> dict:
        result = dict(verification)
        score = result.get("support_score", 0.0)
        score = float(score) if isinstance(score, int | float) else 0.0
        result["support_score"] = max(0.0, min(1.0, score))
        verdict = result.get("verdict")
        if verdict == "verified" and result["support_score"] < options.verified_threshold:
            if result["support_score"] >= options.partial_threshold:
                result["verdict"] = "partially_supported"
                if result.get("support_type") == "direct":
                    result["support_type"] = "background"
                result["reason"] = "Verifier score is below the verified threshold."
            else:
                result["verdict"] = "unverified"
                result["support_type"] = "unsupported"
                result["reason"] = "Verifier score is below the support threshold."
        elif verdict == "partially_supported" and result["support_score"] < options.partial_threshold:
            result["verdict"] = "unverified"
            result["support_type"] = "unsupported"
            result["reason"] = "Verifier score is below the partial support threshold."
        elif verdict == "contradicted" and result["support_score"] < options.partial_threshold:
            result["verdict"] = "unverified"
            result["support_type"] = "unsupported"
            result["reason"] = "Contradiction score is below the support threshold."
        return result

    def _keyword_overlap(self, claim: str, evidence_text: str) -> float:
        claim_lower = claim.lower()
        evidence_lower = evidence_text.lower()
        if claim_lower and claim_lower in evidence_lower:
            return 1.0
        tokens = self._claim_tokens(claim)
        if not tokens:
            return 0.0
        matches = sum(1 for token in tokens if token.lower() in evidence_lower)
        return matches / len(tokens)

    def _claim_tokens(self, text: str) -> list[str]:
        stopwords = {
            "the",
            "and",
            "for",
            "with",
            "that",
            "this",
            "both",
            "using",
            "uses",
            "used",
        }
        tokens = [
            token
            for token in re.findall(
                r"[A-Za-z][A-Za-z0-9-]{2,}|\d+(?:\.\d+)?(?:-\d+(?:\.\d+)?)?",
                text,
            )
            if token.lower() not in stopwords
        ]
        for segment in re.findall(r"[\u4e00-\u9fff]{2,}", text):
            if len(segment) <= 4:
                tokens.append(segment)
            else:
                tokens.extend(segment[index : index + 2] for index in range(len(segment) - 1))
        return list(dict.fromkeys(tokens))

    def _entity_overlap(self, claim: str, evidence_text: str) -> float:
        entities = re.findall(
            r"\b[A-Z][A-Z0-9-]{1,}\b|\b[A-Za-z]*\d+[A-Za-z0-9-]*\b|\d+(?:\.\d+)?(?:-\d+(?:\.\d+)?)?",
            claim,
        )
        if not entities:
            return 0.0
        evidence_lower = evidence_text.lower()
        matches = sum(1 for entity in entities if entity.lower() in evidence_lower)
        return matches / len(entities)

    def _has_contradiction(self, claim: str, evidence_text: str) -> bool:
        claim_lower = claim.lower()
        evidence_lower = evidence_text.lower()
        opposite_pairs = [
            (
                ("reduce", "reduces", "reduced", "lower", "decrease", "decreases"),
                ("higher", "increase", "increases", "requires higher"),
            ),
            (
                ("improve", "improves", "increase", "increases", "higher"),
                ("decrease", "decreases", "lower", "worse"),
            ),
            (("降低", "减少", "下降"), ("增加", "升高", "更高")),
            (("提高", "增加", "改善"), ("降低", "下降", "更低")),
            (("使用", "采用"), ("不使用", "未使用", "不采用")),
        ]
        for claim_terms, evidence_terms in opposite_pairs:
            if any(term in claim_lower for term in claim_terms) and any(
                term in evidence_lower for term in evidence_terms
            ):
                return True
        return False

    def _build_grounded_claim(
        self,
        claim: dict,
        candidates: list[dict],
        max_evidence: int,
        include_debug_candidates: bool = False,
    ) -> AgentGroundedClaim:
        visible = [
            candidate
            for candidate in candidates
            if candidate["verification"]["verdict"] != "unverified"
        ]
        priority = {"verified": 3, "contradicted": 2, "partially_supported": 1}
        visible.sort(
            key=lambda item: (
                priority.get(item["verification"]["verdict"], 0),
                item["verification"]["support_score"],
                item["hit"].score,
                item["hit"].evidence_id,
            ),
            reverse=True,
        )
        best_score = max(
            (candidate["verification"]["support_score"] for candidate in candidates),
            default=None,
        )
        if not visible:
            reason = (
                "No candidate evidence was available."
                if not candidates
                else candidates[0]["verification"]["reason"]
            )
            return AgentGroundedClaim(
                claim_id=claim["claim_id"],
                claim_text=claim["text"],
                order=claim["order"],
                start_char=claim["start_char"],
                end_char=claim["end_char"],
                verdict="unverified",
                support_type="unsupported",
                reason=reason,
                best_score=best_score,
                debug_candidates=(
                    self._debug_candidates(candidates, []) if include_debug_candidates else None
                ),
            )

        verdict = visible[0]["verification"]["verdict"]
        selected = [
            candidate
            for candidate in visible
            if candidate["verification"]["verdict"] == verdict
        ][:max_evidence]
        evidence = []
        for candidate in selected:
            hit = candidate["hit"]
            content = candidate["content"]
            verification = candidate["verification"]
            source_location = hit.source_location or (
                content.current.source_location
                if content.current and content.current.source_location
                else None
            )
            if source_location is None:
                source_location = self._source_location(
                    self._require_evidence(hit.evidence_id),
                    representation_id=hit.representation_id,
                )
            evidence.append(
                AgentClaimEvidence(
                    citation_key="[E0]",
                    paper_id=hit.source.paper_id,
                    paper_title=hit.paper_title,
                    evidence_id=hit.evidence_id,
                    representation_id=hit.representation_id,
                    quote=content.quote,
                    context=self._short_text(content.context_text, 1200),
                    retrieval_score=hit.score,
                    support_score=verification["support_score"],
                    support_type=verification["support_type"],
                    source_location=source_location,
                    source_url=f"/api/v1/agent/source/{hit.evidence_id}",
                    asset_refs=content.asset_refs,
                )
            )

        return AgentGroundedClaim(
            claim_id=claim["claim_id"],
            claim_text=claim["text"],
            order=claim["order"],
            start_char=claim["start_char"],
            end_char=claim["end_char"],
            verdict=verdict,
            support_type=selected[0]["verification"]["support_type"],
            evidence=evidence,
            reason=selected[0]["verification"]["reason"],
            best_score=max(item.support_score or 0.0 for item in evidence),
            debug_candidates=(
                self._debug_candidates(candidates, selected)
                if include_debug_candidates
                else None
            ),
        )

    def _debug_candidates(
        self, candidates: list[dict], selected: list[dict]
    ) -> list[AgentDebugCandidate]:
        selected_ids = {candidate["hit"].evidence_id for candidate in selected}
        rows = []
        for candidate in candidates:
            hit = candidate["hit"]
            verification = candidate["verification"]
            rows.append(
                AgentDebugCandidate(
                    evidence_id=hit.evidence_id,
                    representation_id=hit.representation_id,
                    paper_id=hit.source.paper_id,
                    retrieval_score=hit.score,
                    support_score=verification.get("support_score"),
                    verdict=verification.get("verdict", "unverified"),
                    support_type=verification.get("support_type"),
                    reason=verification.get("reason", ""),
                    discard_reason=None
                    if hit.evidence_id in selected_ids
                    else self._discard_reason(verification),
                )
            )
        return rows

    def _discard_reason(self, verification: dict) -> str:
        verdict = verification.get("verdict")
        if verdict == "unverified":
            return "unverified"
        return "not selected"

    def _assign_grounding_citations(self, claims: list[AgentGroundedClaim]) -> None:
        citation_index = 1
        for claim in claims:
            if claim.verdict == "unverified":
                continue
            claim.citation_keys = []
            for evidence in claim.evidence:
                citation_key = f"[E{citation_index}]"
                citation_index += 1
                evidence.citation_key = citation_key
                claim.citation_keys.append(citation_key)

    def _collect_grounding_citations(
        self, claims: list[AgentGroundedClaim]
    ) -> list[AgentGroundedCitation]:
        citations = []
        for claim in claims:
            if claim.verdict == "unverified":
                continue
            for evidence in claim.evidence:
                citations.append(
                    AgentGroundedCitation(
                        citation_key=evidence.citation_key,
                        citation_role=self._citation_role(claim.verdict),
                        claim=claim.claim_text,
                        paper_id=evidence.paper_id,
                        paper_title=evidence.paper_title,
                        evidence_id=evidence.evidence_id,
                        representation_id=evidence.representation_id,
                        quote=evidence.quote,
                        verified=claim.verdict == "verified",
                        support_type=evidence.support_type or claim.support_type,
                        confidence=evidence.support_score,
                        retrieval_score=evidence.retrieval_score,
                        support_score=evidence.support_score,
                        source_location=evidence.source_location,
                        source_url=evidence.source_url,
                    )
                )
        return citations

    def _citation_role(self, verdict: str) -> str:
        if verdict == "partially_supported":
            return "partial"
        if verdict == "contradicted":
            return "contradiction"
        return "support"

    def _grounding_trace_summary(
        self,
        trace_context: TraceContext,
        claims: list[AgentGroundedClaim],
        citations: list[AgentGroundedCitation],
        verifier: str,
    ) -> AgentTraceSummary:
        counts = {
            "verified": 0,
            "partially_supported": 0,
            "contradicted": 0,
            "unverified": 0,
        }
        for claim in claims:
            counts[claim.verdict] += 1
        return AgentTraceSummary(
            trace_id=trace_context.trace_id,
            claims_total=len(claims),
            verified=counts["verified"],
            partially_supported=counts["partially_supported"],
            contradicted=counts["contradicted"],
            unverified=counts["unverified"],
            search_calls=trace_context.counters.get("search_calls", 0),
            content_calls=trace_context.counters.get("content_calls", 0),
            model_calls=trace_context.counters.get("model_calls", 0),
            verifier=verifier,
            citations_assigned=len(citations),
            elapsed_ms=trace_context.elapsed_ms,
        )

    def _render_grounded_answer(self, claims: list[AgentGroundedClaim]) -> str:
        parts = []
        for claim in claims:
            if claim.verdict == "unverified":
                marker = "[unverified]"
            elif claim.verdict == "verified":
                marker = "".join(claim.citation_keys)
            else:
                keys = ", ".join(key.strip("[]") for key in claim.citation_keys)
                label = "partial" if claim.verdict == "partially_supported" else "contradicted"
                marker = f"[{label}: {keys}]"
            parts.append(f"{claim.claim_text} {marker}")
        return "。".join(parts) + ("。" if parts else "")

    def _short_text(self, text: str, limit: int) -> str:
        text = (text or "").strip()
        if len(text) <= limit:
            return text
        return text[: limit - 3].rstrip() + "..."
