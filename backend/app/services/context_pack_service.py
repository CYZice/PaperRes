import json
import logging
import re
from typing import Literal

from pydantic import BaseModel, ValidationError, model_validator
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


class ContextPackModelItem(BaseModel):
    evidence_id: str
    usable_summary: str
    support_type: Literal[
        "direct",
        "inferred",
        "background",
        "contradictory",
        "unsupported",
        "support_type_unverified",
    ]


class ContextPackModelOutput(BaseModel):
    items: list[ContextPackModelItem]

    @model_validator(mode="before")
    @classmethod
    def accept_common_item_keys(cls, data):
        if isinstance(data, dict) and "items" not in data:
            for key in ("evidence", "results"):
                if isinstance(data.get(key), list):
                    logger.warning("CONTEXT_PACK_MODEL_ITEMS_KEY_NORMALIZED from=%s", key)
                    return {"items": data[key]}
        return data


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
            logger.warning(
                "CONTEXT_PACK_MODEL_SKIPPED query=%r need_summary=%s row_count=%s",
                query,
                need_summary,
                len(rows),
            )
            return fallback

        system = (
            "You label literature evidence for a research agent. "
            "Return only a JSON object. "
            'The top-level object must have exactly one required key named "items". '
            'Do not use "evidence", "results", arrays at the top level, markdown, or prose. '
            'The value of "items" must be an array. '
            "Each item in items must include evidence_id, usable_summary, and support_type. "
            "support_type must be one of direct, inferred, background, contradictory, "
            "unsupported, support_type_unverified.\n\n"
            "EXAMPLE INPUT:\n"
            "{\n"
            '  "query": "What electrolyte enables lithium metal batteries?",\n'
            '  "evidence": [\n'
            "    {\n"
            '      "evidence_id": "ev_001",\n'
            '      "citation_key": "[1]",\n'
            '      "quote": "A non-flammable electrolyte enables stable Li-metal cycling."\n'
            "    }\n"
            "  ]\n"
            "}\n\n"
            "EXAMPLE JSON OUTPUT:\n"
            "{\n"
            '  "items": [\n'
            "    {\n"
            '      "evidence_id": "ev_001",\n'
            '      "usable_summary": "A non-flammable electrolyte supports Li-metal cycling.",\n'
            '      "support_type": "direct"\n'
            "    }\n"
            "  ]\n"
            "}"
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
            logger.warning(
                "CONTEXT_PACK_MODEL_CALL provider=%s query=%r evidence_ids=%s",
                self.settings.structured_provider,
                query,
                [evidence.evidence_id for evidence, _citation_key, _paper, _quote in rows],
            )
            data = self.model_gateway.complete_json(system, user)
        except (ModelGatewayError, NotImplementedError, ValueError, TypeError) as exc:
            logger.warning("CONTEXT_PACK_MODEL_FALLBACK reason=%s", exc)
            return fallback

        logger.warning(
            "CONTEXT_PACK_MODEL_OUTPUT query=%r raw=%s",
            query,
            json.dumps(data, ensure_ascii=False)[:4000],
        )
        try:
            output = ContextPackModelOutput.model_validate(data)
        except ValidationError as exc:
            logger.warning(
                "CONTEXT_PACK_MODEL_FALLBACK reason=validation_error errors=%s raw=%s",
                exc.errors(),
                json.dumps(data, ensure_ascii=False)[:4000],
            )
            return fallback

        enriched = dict(fallback)
        for parsed_item in output.items:
            item = parsed_item.model_dump()
            evidence_id = parsed_item.evidence_id
            if evidence_id not in enriched:
                logger.warning(
                    "CONTEXT_PACK_MODEL_ITEM_IGNORED reason=unknown_evidence_id raw=%r",
                    item,
                )
                continue
            summary = parsed_item.usable_summary
            support_type = parsed_item.support_type
            if not summary.strip():
                logger.warning(
                    "CONTEXT_PACK_MODEL_FIELD_FALLBACK evidence_id=%s field=usable_summary raw=%r",
                    evidence_id,
                    summary,
                )
                summary = enriched[evidence_id]["usable_summary"]
            logger.warning(
                "CONTEXT_PACK_MODEL_ITEM evidence_id=%s model_support_type=%s "
                "final_support_type=%s summary=%s",
                evidence_id,
                support_type,
                support_type,
                summary.strip()[:500],
            )
            enriched[evidence_id] = {
                "usable_summary": summary.strip(),
                "support_type": support_type,
            }
        return enriched
