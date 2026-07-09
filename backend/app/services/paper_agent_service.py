from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models.evidence_unit import EvidenceUnit
from app.models.paper import Paper
from app.schemas.agent import (
    AgentCapabilityInfo,
    AgentSourceLocation,
    PaperMetaSearchItem,
    PaperMetaSearchRequest,
    PaperMetaSearchResponse,
    PaperOffsetContentResponse,
    PaperResourceItem,
    PaperResourceListResponse,
)
from app.services.context_pack_service import evidence_quote


class PaperAgentService:
    def __init__(self, db: Session) -> None:
        self.db = db

    def meta_search(
        self, request: PaperMetaSearchRequest, request_id: str
    ) -> PaperMetaSearchResponse:
        statement = select(Paper)
        count_statement = select(func.count(Paper.paper_id))
        query = (request.query or "").strip()
        if query:
            pattern = f"%{query}%"
            predicate = or_(
                Paper.title.ilike(pattern),
                Paper.abstract.ilike(pattern),
                Paper.doi.ilike(pattern),
                Paper.arxiv_id.ilike(pattern),
                Paper.venue.ilike(pattern),
            )
            statement = statement.where(predicate)
            count_statement = count_statement.where(predicate)

        filters = request.filters or {}
        year_from = filters.get("year_from")
        year_to = filters.get("year_to")
        venues = filters.get("venues")
        if isinstance(year_from, int):
            statement = statement.where(Paper.year >= year_from)
            count_statement = count_statement.where(Paper.year >= year_from)
        if isinstance(year_to, int):
            statement = statement.where(Paper.year <= year_to)
            count_statement = count_statement.where(Paper.year <= year_to)
        if isinstance(venues, list) and venues:
            statement = statement.where(Paper.venue.in_(venues))
            count_statement = count_statement.where(Paper.venue.in_(venues))

        if request.sort == "year_desc":
            statement = statement.order_by(Paper.year.desc().nullslast(), Paper.paper_id)
        elif request.sort == "year_asc":
            statement = statement.order_by(Paper.year.asc().nullsfirst(), Paper.paper_id)
        else:
            statement = statement.order_by(Paper.paper_id)

        total = self.db.scalar(count_statement) or 0
        papers = self.db.scalars(statement.limit(request.limit).offset(request.offset)).all()
        return PaperMetaSearchResponse(
            request_id=request_id,
            query=query or None,
            total=total,
            limit=request.limit,
            offset=request.offset,
            papers=[
                PaperMetaSearchItem(
                    paper_id=paper.paper_id,
                    title=paper.title,
                    authors=paper.authors,
                    year=paper.year,
                    doi=paper.doi,
                    arxiv_id=paper.arxiv_id,
                    venue=paper.venue,
                    abstract=paper.abstract,
                    score=1.0 if query else None,
                )
                for paper in papers
            ],
            capabilities=[
                AgentCapabilityInfo(
                    name="papers/meta_search",
                    status="partial",
                    detail=(
                        "第一版只检索本地 metadata；"
                        "facets/freshness/external providers 已预留。"
                    ),
                )
            ],
            warnings=["当前 relevance 为本地字段匹配近似值。"] if query else [],
        )

    def offset_content(
        self, paper_id: str, offset: int, limit: int, request_id: str
    ) -> PaperOffsetContentResponse:
        if self.db.get(Paper, paper_id) is None:
            raise ValueError("Paper not found.")
        rows = self.db.scalars(
            select(EvidenceUnit)
            .where(EvidenceUnit.paper_id == paper_id)
            .order_by(
                EvidenceUnit.block_order.is_(None),
                EvidenceUnit.block_order,
                EvidenceUnit.evidence_id,
            )
        ).all()
        parts = []
        spans = []
        cursor = 0
        for evidence in rows:
            text = (evidence.content or "").strip()
            if not text:
                continue
            if parts:
                parts.append("\n\n")
                cursor += 2
            start = cursor
            parts.append(text)
            cursor += len(text)
            spans.append((start, cursor, evidence.evidence_id))

        full_text = "".join(parts)
        chunk = full_text[offset : offset + limit]
        end = offset + len(chunk)
        covered = [
            evidence_id
            for start, span_end, evidence_id in spans
            if start < end and span_end > offset
        ]
        next_offset = end if end < len(full_text) else None
        return PaperOffsetContentResponse(
            request_id=request_id,
            paper_id=paper_id,
            offset=offset,
            limit=limit,
            text=chunk,
            chars_returned=len(chunk),
            next_offset=next_offset,
            more=next_offset is not None,
            covered_evidence_ids=covered,
            capabilities=[
                AgentCapabilityInfo(
                    name="offset_content",
                    status="partial",
                    detail="第一版由 evidence block 拼接近似全文；PaperContentSpan 已预留。",
                )
            ],
        )

    def resources(
        self, paper_id: str, resource_type: str, request_id: str
    ) -> PaperResourceListResponse:
        if self.db.get(Paper, paper_id) is None:
            raise ValueError("Paper not found.")
        modality = {
            "figures": "figure",
            "tables": "table",
            "formulas": "formula",
        }[resource_type]
        rows = self.db.scalars(
            select(EvidenceUnit)
            .where(EvidenceUnit.paper_id == paper_id)
            .where(EvidenceUnit.modality == modality)
            .order_by(
                EvidenceUnit.block_order.is_(None),
                EvidenceUnit.block_order,
                EvidenceUnit.evidence_id,
            )
        ).all()
        resources = [
            PaperResourceItem(
                evidence_id=evidence.evidence_id,
                asset_path=evidence.asset_path,
                caption=self._caption(evidence),
                page=evidence.page,
                bbox=evidence.bbox,
                source_location=AgentSourceLocation(
                    paper_id=evidence.paper_id,
                    evidence_id=evidence.evidence_id,
                    page=evidence.page,
                    bbox=evidence.bbox,
                    block_order=evidence.block_order,
                    asset_path=evidence.asset_path,
                ),
            )
            for evidence in rows
        ]
        return PaperResourceListResponse(
            request_id=request_id,
            paper_id=paper_id,
            resource_type=resource_type,
            total=len(resources),
            resources=resources,
            capabilities=[
                AgentCapabilityInfo(
                    name=f"papers/{resource_type}",
                    status="partial",
                    detail="第一版按 EvidenceUnit.modality 枚举；结构化资源 registry 已预留。",
                )
            ],
        )

    def _caption(self, evidence: EvidenceUnit) -> str | None:
        metadata = evidence.evidence_metadata or {}
        caption = metadata.get("caption")
        if isinstance(caption, str) and caption.strip():
            return caption.strip()
        if evidence.modality in {"figure", "table", "formula"}:
            return evidence_quote(evidence.content, limit=240)
        return None
