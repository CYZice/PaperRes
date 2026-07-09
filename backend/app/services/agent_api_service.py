import re

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.evidence_unit import EvidenceUnit
from app.models.paper import Paper
from app.schemas.agent import (
    AgentAssetRef,
    AgentCapabilityInfo,
    AgentCitationGroundingRequest,
    AgentCitationGroundingResponse,
    AgentContentResponse,
    AgentCurrentEvidence,
    AgentEvidenceHit,
    AgentEvidencePackItem,
    AgentEvidencePackRequest,
    AgentEvidencePackResponse,
    AgentEvidenceSearchRequest,
    AgentEvidenceSearchResponse,
    AgentGroundedCitation,
    AgentSourceLocation,
    AgentSourceResponse,
    AgentUnverifiedClaim,
)
from app.schemas.evidence import ContextPackRequest, EvidenceFilters, EvidenceSearchRequest
from app.services.citation_service import CitationNotFoundError, CitationService
from app.services.context_pack_service import evidence_quote
from app.services.evidence_context_builder import EvidenceContextBuilder
from app.services.model_gateway import ModelGateway, get_model_gateway
from app.services.retrieval_service import RetrievalService

VERIFIED_SUPPORT_TYPES = {"direct", "inferred", "background"}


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

    def search(self, request: AgentEvidenceSearchRequest) -> AgentEvidenceSearchResponse:
        search = RetrievalService(self.db, self.settings, self.model_gateway).search(
            EvidenceSearchRequest(
                query=request.query,
                top_k=request.top_k,
                filters=request.filters,
                scope=request.scope,
                intent=request.intent,
            )
        )
        hits = [
            self._hit(item)
            for item in search.evidence
            if item.score >= request.score_threshold
        ]
        return AgentEvidenceSearchResponse(
            query=search.query,
            embedding_model=search.embedding_model,
            resolved_scope=request.scope,
            resolved_intent=request.intent,
            capabilities=[
                AgentCapabilityInfo(
                    name="retrieval_mode",
                    status="partial",
                    detail="当前使用 dense 检索；hybrid/rerank 已在协议中预留。",
                )
            ],
            hits=hits,
        )

    def content(
        self,
        evidence_id: str,
        before: int = 2,
        after: int = 2,
    ) -> AgentContentResponse:
        data = EvidenceContextBuilder(self.db).build_for_evidence(evidence_id)
        evidence = self._require_evidence(evidence_id)
        paper = self.db.get(Paper, evidence.paper_id)
        source_location = self._source_location(evidence)
        return AgentContentResponse(
            paper_id=evidence.paper_id,
            paper_title=paper.title if paper else data.get("paper_title"),
            evidence_id=evidence_id,
            current=AgentCurrentEvidence(
                evidence_id=evidence_id,
                quote=evidence_quote(evidence.content),
                section=data.get("section") or evidence.section,
                label=data.get("label"),
                caption=data.get("caption"),
                page=evidence.page,
                bbox=evidence.bbox,
                modality=evidence.modality,
                source_location=source_location,
            ),
            before_blocks=data.get("before_blocks", []),
            after_blocks=data.get("after_blocks", []),
            reference_sentences=data.get("reference_sentences", []),
            spatial_neighbors=data.get("spatial_neighbors", []),
            asset_refs=self._asset_refs(evidence),
            context_text=data.get("context_text", ""),
            context_hash=data.get("context_hash", ""),
            capabilities=[
                AgentCapabilityInfo(
                    name="context_window",
                    status="partial",
                    detail=(
                        f"请求 before={before}, after={after} 已保留；当前底层使用默认 block 窗口。"
                    ),
                )
            ],
        )

    def evidence_pack(self, request: AgentEvidencePackRequest) -> AgentEvidencePackResponse:
        if request.mode == "claims":
            return self._claims_pack(request)
        query = (request.query or "").strip()
        if not query:
            raise ValueError("query is required when mode='query'.")
        response = self._build_single_pack(query, request, claim=query, start_index=1)
        return response

    def citation_grounding(
        self, request: AgentCitationGroundingRequest
    ) -> AgentCitationGroundingResponse:
        claims = self._split_claims(request.draft_answer)
        citations: list[AgentGroundedCitation] = []
        unverified: list[AgentUnverifiedClaim] = []
        grounded_parts: list[str] = []
        filters = EvidenceFilters(paper_ids=request.paper_ids) if request.paper_ids else None
        citation_index = 1
        for claim in claims:
            search = self.search(
                AgentEvidenceSearchRequest(
                    query=claim,
                    top_k=request.top_k_per_claim,
                    filters=filters,
                    scope=request.scope,
                    intent=request.intent,
                    score_threshold=0.0,
                )
            )
            best = search.hits[0] if search.hits else None
            if best is None or best.score < request.score_threshold:
                best_score = best.score if best is not None else None
                unverified.append(
                    AgentUnverifiedClaim(
                        claim=claim,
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
            citations.append(
                AgentGroundedCitation(
                    citation_key=citation_key,
                    claim=claim,
                    evidence_id=best.evidence_id,
                    representation_id=best.representation_id,
                    quote=best.quote,
                    verified=True,
                    support_type="direct",
                    confidence=best.score,
                    source_location=best.source_location,
                )
            )
            grounded_parts.append(f"{claim} {citation_key}")

        return AgentCitationGroundingResponse(
            grounded_answer="。".join(grounded_parts) + ("。" if grounded_parts else ""),
            citations=citations,
            unverified_claims=unverified,
            capabilities=[
                AgentCapabilityInfo(
                    name="verification",
                    status="partial",
                    detail="第一版使用 score_threshold 规则验证；llm_nli/rerank 已预留。",
                )
            ],
        )

    def source(self, evidence_id: str) -> AgentSourceResponse:
        try:
            citation = CitationService(self.db, self.settings).resolve(evidence_id)
        except CitationNotFoundError as exc:
            raise ValueError(str(exc)) from exc
        evidence = self._require_evidence(evidence_id)
        return AgentSourceResponse(
            evidence_id=citation.evidence_id,
            paper_id=citation.paper_id,
            pdf_path=citation.pdf_path,
            pdf_url=citation.pdf_url,
            page=citation.page,
            page_index=citation.page_index,
            bbox=citation.bbox,
            bbox_format=citation.bbox_format,
            bbox_normalized=citation.bbox_normalized,
            page_size=citation.page_size,
            quote=citation.quote,
            source_location=self._source_location(
                evidence,
                bbox_normalized=citation.bbox_normalized,
            ),
        )

    def _build_single_pack(
        self,
        query: str,
        request: AgentEvidencePackRequest,
        claim: str,
        start_index: int,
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
        for offset, item in enumerate(pack.context_pack):
            if item.score < request.score_threshold:
                continue
            evidence = self._require_evidence(item.evidence_id)
            citation_key = f"[E{start_index + offset}]"
            items.append(
                AgentEvidencePackItem(
                    claim=claim,
                    citation_key=citation_key,
                    paper_id=item.paper_id,
                    paper_title=item.paper_title,
                    evidence_id=item.evidence_id,
                    representation_id=item.representation_id,
                    repr_type=item.repr_type,
                    quote=item.quote,
                    usable_summary=item.usable_summary,
                    support_type=item.support_type,
                    confidence=item.score,
                    verified=item.support_type in VERIFIED_SUPPORT_TYPES,
                    section=item.section,
                    modality=item.modality,
                    page=item.page,
                    bbox=evidence.bbox,
                    source_location=self._source_location(
                        evidence, representation_id=item.representation_id
                    ),
                    asset_refs=self._asset_refs(evidence),
                )
            )
        items = self._apply_pack_budget(items, request.max_tokens)
        warnings = []
        if request.need_content:
            warnings.append(
                "need_content 已在协议中预留；第一版 evidence_pack 使用 quote/summary。"
            )
        return AgentEvidencePackResponse(
            mode=request.mode,
            query=query,
            embedding_model=pack.embedding_model,
            evidence_pack=items,
            evidence_markdown=self._markdown(items),
            references=pack.references,
            insufficient_evidence=not items,
            capabilities=[
                AgentCapabilityInfo(
                    name="evidence_pack",
                    status="partial",
                    detail="query 模式可用；claims 模式为逐 claim 聚合；token 预算为近似字符控制。",
                )
            ],
            warnings=warnings,
        )

    def _claims_pack(self, request: AgentEvidencePackRequest) -> AgentEvidencePackResponse:
        claims = [claim.strip() for claim in request.claims if claim.strip()]
        if not claims:
            raise ValueError("claims are required when mode='claims'.")

        all_items: list[AgentEvidencePackItem] = []
        all_references = []
        embedding_model = None
        warnings = ["claims 模式第一版通过逐 claim 检索聚合实现，后续可替换为 claim graph。"]
        for claim in claims:
            single = self._build_single_pack(
                claim,
                request,
                claim=claim,
                start_index=len(all_items) + 1,
            )
            embedding_model = embedding_model or single.embedding_model
            all_items.extend(single.evidence_pack)
            all_references.extend(single.references)

        all_items = self._renumber_items(self._apply_pack_budget(all_items, request.max_tokens))
        return AgentEvidencePackResponse(
            mode="claims",
            query=request.query,
            embedding_model=embedding_model,
            evidence_pack=all_items,
            evidence_markdown=self._markdown(all_items),
            references=all_references,
            insufficient_evidence=not all_items,
            capabilities=[
                AgentCapabilityInfo(
                    name="claims_mode",
                    status="partial",
                    detail="第一版逐 claim 调用检索和 context_pack；高级验证已预留。",
                )
            ],
            warnings=warnings,
        )

    def _hit(self, item) -> AgentEvidenceHit:
        evidence = self._require_evidence(item.evidence_id)
        paper = self.db.get(Paper, item.paper_id)
        return AgentEvidenceHit(
            paper_id=item.paper_id,
            paper_title=paper.title if paper else None,
            evidence_id=item.evidence_id,
            representation_id=item.representation_id,
            repr_type=item.repr_type,
            chunk=item.representation_text,
            quote=evidence_quote(item.content),
            score=item.score,
            section=item.section,
            modality=item.modality,
            block_type=item.block_type,
            retrieval_scope=item.retrieval_scope,
            retrieval_policy=item.retrieval_policy,
            semantic_role=item.semantic_role,
            page=item.page,
            bbox=evidence.bbox,
            block_order=evidence.block_order,
            source_location=self._source_location(
                evidence, representation_id=item.representation_id
            ),
            content_api=f"/agent/content?evidence_id={item.evidence_id}&before=2&after=2",
            asset_refs=self._asset_refs(evidence),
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
            asset_path=evidence.asset_path,
        )

    def _asset_refs(self, evidence: EvidenceUnit) -> list[AgentAssetRef]:
        if not evidence.asset_path:
            return []
        metadata = evidence.evidence_metadata or {}
        label = metadata.get("label") if isinstance(metadata.get("label"), str) else None
        return [
            AgentAssetRef(
                asset_id=evidence.evidence_id,
                asset_type=evidence.modality,
                label=label,
                file_name=evidence.asset_path,
                evidence_id=evidence.evidence_id,
                resource_api=f"/agent/resources/{evidence.evidence_id}",
            )
        ]

    def _require_evidence(self, evidence_id: str) -> EvidenceUnit:
        evidence = self.db.get(EvidenceUnit, evidence_id)
        if evidence is None:
            raise ValueError("Evidence not found.")
        return evidence

    def _markdown(self, items: list[AgentEvidencePackItem]) -> str:
        lines = []
        for item in items:
            lines.append(
                "\n".join(
                    [
                        f"### {item.citation_key} {item.paper_title or item.paper_id}",
                        f"- claim: {item.claim}",
                        f"- evidence_id: {item.evidence_id}",
                        f"- source: paper={item.paper_id}, page={item.page}, bbox={item.bbox}",
                        f"- quote: {item.quote}",
                        f"- summary: {item.usable_summary}",
                        f"- support_type: {item.support_type}; confidence={item.confidence:.4f}",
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
            cost = len(item.quote) + len(item.usable_summary) + len(item.claim)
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

    def _split_claims(self, text: str) -> list[str]:
        return [
            part.strip()
            for part in re.split(r"[。；;.!?\n]+", text)
            if part.strip()
        ]
