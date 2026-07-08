import json
import logging
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.citation_context import CitationContext
from app.models.paper import Paper
from app.models.paper_reference import PaperReference
from app.schemas.evidence import (
    ContextPackItem,
    ContextPackReference,
    ContextPackRequest,
    ContextPackResponse,
    EvidenceSearchRequest,
)
from app.services.model_gateway import ModelGateway, ModelGatewayError, get_model_gateway
from app.services.retrieval_service import RetrievalService

FALLBACK_SUPPORT_TYPE = "support_type_unverified"
SUPPORT_TYPES = {
    "direct",
    "inferred",
    "background",
    "contradictory",
    "unsupported",
    FALLBACK_SUPPORT_TYPE,
}
logger = logging.getLogger(__name__)


def evidence_quote(content: str | None, limit: int = 600) -> str:
    text = re.sub(r"\s+", " ", (content or "").strip())
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def fallback_summary(quote: str, limit: int = 220) -> str:
    return evidence_quote(quote, limit)


class ContextPackService:
    def __init__(
        self,
        db: Session,
        settings: Settings,
        model_gateway: ModelGateway | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.model_gateway = model_gateway or get_model_gateway(settings)

    def build(self, request: ContextPackRequest) -> ContextPackResponse:
        search = RetrievalService(self.db, self.settings, self.model_gateway).search(
            EvidenceSearchRequest(
                query=request.query,
                top_k=request.top_k,
                filters=request.filters,
                scope=request.scope,
                intent=request.intent,
            )
        )

        rows = []
        for index, evidence in enumerate(search.evidence, start=1):
            citation_key = f"[{index}]"
            paper = self.db.get(Paper, evidence.paper_id)
            quote = evidence_quote(evidence.content)
            rows.append((evidence, citation_key, paper, quote))

        enrichments = self._enrich_batch(request.query, rows, request.need_summary)
        context_pack = []
        references = []
        paper_references = {}
        for evidence, citation_key, paper, quote in rows:
            enrichment = enrichments[evidence.evidence_id]
            structured_reference = self._structured_reference(evidence.evidence_id)
            context_pack.append(
                ContextPackItem(
                    evidence_id=evidence.evidence_id,
                    representation_id=evidence.representation_id,
                    repr_type=evidence.repr_type,
                    citation_key=citation_key,
                    paper_id=evidence.paper_id,
                    paper_title=paper.title if paper else None,
                    page=evidence.page,
                    section=evidence.section,
                    modality=evidence.modality,
                    quote=quote,
                    usable_summary=enrichment["usable_summary"],
                    support_type=enrichment["support_type"],
                    score=evidence.score,
                )
            )
            if request.need_references and request.reference_mode == "evidence":
                references.append(
                    ContextPackReference(
                        citation_key=citation_key,
                        evidence_id=evidence.evidence_id,
                        citation_keys=[citation_key],
                        evidence_ids=[evidence.evidence_id],
                        paper_id=evidence.paper_id,
                        title=(
                            structured_reference.title
                            if structured_reference is not None
                            else paper.title if paper else None
                        ),
                        authors=(
                            structured_reference.authors
                            if structured_reference is not None
                            else paper.authors if paper else None
                        ),
                        year=(
                            structured_reference.year
                            if structured_reference is not None
                            else paper.year if paper else None
                        ),
                        doi=(
                            structured_reference.doi
                            if structured_reference is not None
                            else paper.doi if paper else None
                        ),
                        venue=(
                            structured_reference.venue
                            if structured_reference is not None
                            else None
                        ),
                        raw_text=(
                            structured_reference.raw_text
                            if structured_reference is not None
                            else None
                        ),
                        url=structured_reference.url if structured_reference is not None else None,
                    )
                )
            elif request.need_references:
                reference = paper_references.get(evidence.paper_id)
                if reference is None:
                    reference = ContextPackReference(
                        citation_keys=[],
                        evidence_ids=[],
                        paper_id=evidence.paper_id,
                        title=paper.title if paper else None,
                        authors=paper.authors if paper else None,
                        year=paper.year if paper else None,
                        doi=paper.doi if paper else None,
                        venue=paper.venue if paper else None,
                    )
                    paper_references[evidence.paper_id] = reference
                reference.citation_keys.append(citation_key)
                reference.evidence_ids.append(evidence.evidence_id)

        if request.need_references and request.reference_mode == "paper":
            references = list(paper_references.values())

        return ContextPackResponse(
            query=search.query,
            embedding_model=search.embedding_model,
            context_pack=context_pack,
            references=references,
        )

    def _structured_reference(self, evidence_id: str) -> PaperReference | None:
        try:
            context = self.db.scalar(
                select(CitationContext)
                .where(CitationContext.evidence_id == evidence_id)
                .limit(1)
            )
            if context is None or context.reference_id is None:
                return None
            return self.db.get(PaperReference, context.reference_id)
        except Exception:
            return None

    def _enrich_batch(
        self,
        query: str,
        rows: list[tuple],
        need_summary: bool,
    ) -> dict[str, dict[str, str]]:
        fallback = {
            evidence.evidence_id: {
                "usable_summary": fallback_summary(evidence.representation_text or quote),
                "support_type": FALLBACK_SUPPORT_TYPE,
            }
            for evidence, _citation_key, _paper, quote in rows
        }
        if not need_summary or not rows:
            return fallback

        system = (
            "You label literature evidence for a research agent. "
            "Return only JSON with items. "
            "Each item must include evidence_id, usable_summary, and support_type. "
            "support_type must be one of direct, inferred, background, contradictory, "
            "unsupported, support_type_unverified."
        )
        user = json.dumps(
            {
                "query": query,
                "evidence": [
                    {
                        "evidence_id": evidence.evidence_id,
                        "citation_key": citation_key,
                        "quote": quote,
                    }
                    for evidence, citation_key, _paper, quote in rows
                ],
            },
            ensure_ascii=False,
        )
        try:
            data = self.model_gateway.complete_json(system, user)
        except (ModelGatewayError, NotImplementedError, ValueError, TypeError) as exc:
            logger.warning("Context pack enrichment fell back: %s", exc)
            return fallback

        items = data.get("items")
        if not isinstance(items, list):
            logger.warning("Context pack enrichment fell back: missing items list.")
            return fallback

        enriched = dict(fallback)
        for item in items:
            if not isinstance(item, dict):
                continue
            evidence_id = item.get("evidence_id")
            if evidence_id not in enriched:
                continue
            summary = item.get("usable_summary")
            support_type = item.get("support_type")
            if not isinstance(summary, str) or not summary.strip():
                logger.warning("Context pack enrichment fell back for %s summary.", evidence_id)
                summary = enriched[evidence_id]["usable_summary"]
            if not isinstance(support_type, str) or support_type not in SUPPORT_TYPES:
                logger.warning(
                    "Context pack enrichment fell back for %s support_type.", evidence_id
                )
                support_type = FALLBACK_SUPPORT_TYPE
            enriched[evidence_id] = {
                "usable_summary": summary.strip(),
                "support_type": support_type,
            }
        return enriched
