from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.evidence_unit import EvidenceUnit
from app.models.paper import Paper
from app.schemas.citations import CitationResolveResponse
from app.services.context_pack_service import evidence_quote


class CitationNotFoundError(Exception):
    pass


class CitationService:
    def __init__(self, db: Session, settings: Settings) -> None:
        self.db = db

    def resolve(self, evidence_id: str) -> CitationResolveResponse:
        evidence = self.db.get(EvidenceUnit, evidence_id)
        if evidence is None:
            raise CitationNotFoundError("Evidence not found.")

        paper = self.db.get(Paper, evidence.paper_id)
        metadata = evidence.evidence_metadata or {}
        return CitationResolveResponse(
            evidence_id=evidence.evidence_id,
            paper_id=evidence.paper_id,
            pdf_path=paper.pdf_path if paper else None,
            pdf_url=f"/files/pdfs/{evidence.paper_id}.pdf" if paper and paper.pdf_path else None,
            page=evidence.page,
            page_index=evidence.page - 1 if evidence.page is not None else None,
            bbox=evidence.bbox,
            bbox_format=self._bbox_format(evidence),
            bbox_normalized=self._normalized_bbox(evidence, metadata),
            page_size=None,
            quote=evidence_quote(evidence.content, evidence.text_proxy),
        )

    def _bbox_format(self, evidence: EvidenceUnit) -> str | None:
        metadata = evidence.evidence_metadata or {}
        value = metadata.get("bbox_format")
        if isinstance(value, str):
            return value
        if evidence.parser == "mineru" and evidence.bbox:
            return "mineru_0_1000"
        return None

    def _normalized_bbox(
        self, evidence: EvidenceUnit, metadata: dict
    ) -> list[float] | None:
        stored = metadata.get("bbox_normalized")
        if self._valid_normalized_bbox(stored):
            return [float(value) for value in stored]

        bbox = evidence.bbox
        if evidence.parser != "mineru" or not bbox or len(bbox) != 4:
            return None
        try:
            values = [float(value) for value in bbox]
        except (TypeError, ValueError):
            return None
        x0, y0, x1, y1 = values
        if not (0 <= x0 < x1 <= 1000 and 0 <= y0 < y1 <= 1000):
            return None
        return [value / 1000 for value in values]

    def _valid_normalized_bbox(self, value) -> bool:
        if not isinstance(value, list) or len(value) != 4:
            return False
        try:
            x0, y0, x1, y1 = [float(item) for item in value]
        except (TypeError, ValueError):
            return False
        return 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1
