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
    AgentEvidenceSourceRef,
    AgentEvidencePackCoverage,
    AgentEvidencePackItem,
    AgentEvidencePackRequest,
    AgentEvidencePackResponse,
    AgentEvidenceSearchRequest,
    AgentEvidenceSearchResponse,
    AgentGroundedClaim,
    AgentSourceHighlight,
    AgentSourceLocation,
    AgentSourceResponse,
    PaperBrief,
)
from app.schemas.evidence import ContextPackRequest, EvidenceFilters, EvidenceSearchRequest
from app.services.asset_registry_service import AssetRegistryService
from app.services.citation_service import CitationNotFoundError, CitationService
from app.services.context_pack_service import evidence_quote
from app.services.evidence_context_builder import EvidenceContextBuilder
from app.services.model_gateway import ModelGateway, get_model_gateway
from app.services.retrieval_service import RetrievalService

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
        self, request: AgentEvidenceSearchRequest, request_id: str | None = None
    ) -> AgentEvidenceSearchResponse:
        filters = self._merge_filters(request.filters, request.paper_ids)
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
        warnings = []
        if search.evidence and not hits:
            warnings.append("EMPTY_RESULTS_AFTER_FILTERING")
        if hits and max(hit.score for hit in hits) < 0.5:
            warnings.append("LOW_CONFIDENCE_RESULTS")
        if skipped_for_quota:
            warnings.append("PARTIAL_DIVERSITY")
        return AgentEvidenceSearchResponse(
            request_id=request_id or self._request_id(),
            query=search.query,
            embedding_model=search.embedding_model,
            resolved_scope=request.scope or "scientific",
            resolved_intent=request.intent,
            capabilities=[
                AgentCapabilityInfo(
                    name="retrieval_mode",
                    status="partial",
                    detail="当前使用 dense 检索；hybrid/rerank 已在协议中预留。",
                )
            ],
            hits=hits,
            warnings=warnings,
        )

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
    ) -> AgentContentResponse:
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
        return AgentContentResponse(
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
        claims = self._split_claims(request.draft_answer)
        grounded_claims: list[AgentGroundedClaim] = []
        grounded_parts: list[str] = []
        filters = EvidenceFilters(paper_ids=request.paper_ids) if request.paper_ids else None
        citation_index = 1
        for claim_index, claim in enumerate(claims, start=1):
            search = self.search(
                AgentEvidenceSearchRequest(
                    query=claim,
                    top_k=request.top_k_per_claim,
                    filters=filters,
                    scope=request.scope,
                    intent=request.intent,
                    score_threshold=0.0,
                    debug=True,
                    include_source_detail=True,
                ),
                request_id=request_id,
            )
            best = search.hits[0] if search.hits else None
            if best is None or best.score < request.score_threshold:
                best_score = best.score if best is not None else None
                grounded_claims.append(
                    AgentGroundedClaim(
                        claim_id=f"claim_{claim_index:03d}",
                        claim_text=claim,
                        verdict="unverified",
                        support_type="unsupported",
                        reason="No supporting evidence above threshold.",
                        best_score=best_score,
                    )
                )
                grounded_parts.append(f"{claim} [unverified]")
                continue

            # 读取上下文以保留后续 NLI/claim verification 的接入点。
            self.content(best.evidence_id)
            citation_key = f"[E{citation_index}]"
            citation_index += 1
            grounded_claims.append(
                AgentGroundedClaim(
                    claim_id=f"claim_{claim_index:03d}",
                    claim_text=claim,
                    verdict="verified",
                    support_type="direct",
                    citation_keys=[citation_key],
                    evidence=[
                        AgentClaimEvidence(
                            citation_key=citation_key,
                            evidence_id=best.evidence_id,
                            representation_id=best.representation_id,
                            quote=best.quote,
                            source_location=best.source_location,
                        )
                    ],
                    reason="Evidence score met threshold.",
                    best_score=best.score,
                )
            )
            grounded_parts.append(f"{claim} {citation_key}")

        return AgentCitationGroundingResponse(
            request_id=request_id or self._request_id(),
            grounded_answer="。".join(grounded_parts) + ("。" if grounded_parts else ""),
            claims=grounded_claims,
            capabilities=[
                AgentCapabilityInfo(
                    name="verification",
                    status="partial",
                    detail="第一版使用 score_threshold 规则验证；llm_nli/rerank 已预留。",
                )
            ],
            warnings=[],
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
                        if request.debug or request.include_source_detail or request.include_internal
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
                    "dense_score": item.score,
                    "final_score": item.score,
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

    def _split_claims(self, text: str) -> list[str]:
        return [
            part.strip()
            for part in re.split(r"[。；;.!?\n]+", text)
            if part.strip()
        ]
