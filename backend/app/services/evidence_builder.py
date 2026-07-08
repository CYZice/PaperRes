import json
from hashlib import sha256
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.evidence_embedding import EvidenceEmbedding
from app.models.evidence_representation import EvidenceRepresentation
from app.models.evidence_unit import EvidenceUnit
from app.models.ingestion_task import IngestionTask
from app.models.paper import Paper
from app.schemas.evidence import EvidenceBuildResponse


class EvidenceBuildError(Exception):
    pass


class EvidenceBuilderService:
    def __init__(self, db: Session, settings: Settings) -> None:
        self.db = db
        self.storage_root = Path(settings.storage_root).resolve()

    def build_for_paper(self, paper: Paper) -> EvidenceBuildResponse:
        parsed_dir = self._parsed_dir(paper)
        source_file = self._content_file(parsed_dir)
        data = json.loads(source_file.read_text(encoding="utf-8"))
        units, representations = self._build_units(paper.paper_id, data, source_file.name)

        paper_evidence_ids = select(EvidenceUnit.evidence_id).where(
            EvidenceUnit.paper_id == paper.paper_id
        )
        paper_representation_ids = select(EvidenceRepresentation.representation_id).where(
            EvidenceRepresentation.evidence_id.in_(paper_evidence_ids)
        )
        self.db.execute(
            delete(EvidenceEmbedding).where(
                EvidenceEmbedding.representation_id.in_(paper_representation_ids)
            )
        )
        self.db.execute(
            delete(EvidenceRepresentation).where(
                EvidenceRepresentation.evidence_id.in_(paper_evidence_ids)
            )
        )
        self.db.execute(delete(EvidenceUnit).where(EvidenceUnit.paper_id == paper.paper_id))
        for unit in units:
            self.db.add(unit)
        for representation in representations:
            self.db.add(representation)

        metadata = dict(paper.paper_metadata or {})
        metadata.update(
            {
                "evidence_source_file": str(source_file),
                "evidence_count": len(units),
            }
        )
        paper.paper_metadata = metadata
        self._update_latest_task(paper.paper_id)
        self.db.commit()

        return EvidenceBuildResponse(
            paper_id=paper.paper_id,
            evidence_count=len(units),
            source_file=str(source_file),
        )

    def count_for_paper(self, paper_id: str) -> int:
        return self.db.scalar(
            select(func.count(EvidenceUnit.evidence_id)).where(EvidenceUnit.paper_id == paper_id)
        ) or 0

    def _parsed_dir(self, paper: Paper) -> Path:
        metadata = paper.paper_metadata or {}
        parsed_dir = Path(
            metadata.get("parsed_dir") or self.storage_root / "parsed" / paper.paper_id
        )
        if not parsed_dir.exists() or not parsed_dir.is_dir():
            raise EvidenceBuildError(f"Parsed directory does not exist: {parsed_dir}")
        return parsed_dir

    def _content_file(self, parsed_dir: Path) -> Path:
        for pattern in (
            "content_list_v2.json",
            "*_content_list_v2.json",
            "content_list.json",
            "*_content_list.json",
        ):
            matches = sorted(parsed_dir.rglob(pattern))
            if matches:
                return matches[0]
        raise EvidenceBuildError(f"No MinerU content list found under: {parsed_dir}")

    def _build_units(
        self, paper_id: str, data: Any, filename: str
    ) -> tuple[list[EvidenceUnit], list[EvidenceRepresentation]]:
        if filename.endswith("content_list_v2.json"):
            blocks = self._iter_v2(data)
        else:
            blocks = self._iter_v1(data)

        units = []
        representations = []
        for index, block in enumerate(blocks, start=1):
            unit, representation = self._unit_from_block(paper_id, block, index)
            if unit is not None:
                units.append(unit)
            if representation is not None:
                representations.append(representation)
        return units, representations

    def _iter_v2(self, data: Any) -> list[dict[str, Any]]:
        if not isinstance(data, list):
            raise EvidenceBuildError("content_list_v2.json must be a list.")

        blocks = []
        for page_index, page in enumerate(data, start=1):
            if not isinstance(page, list):
                continue
            for block in page:
                if isinstance(block, dict):
                    item = dict(block)
                    item.setdefault("page", page_index)
                    blocks.append(item)
        return blocks

    def _iter_v1(self, data: Any) -> list[dict[str, Any]]:
        if not isinstance(data, list):
            raise EvidenceBuildError("content_list.json must be a list.")
        return [block for block in data if isinstance(block, dict)]

    def _unit_from_block(
        self, paper_id: str, block: dict[str, Any], index: int
    ) -> tuple[EvidenceUnit | None, EvidenceRepresentation | None]:
        raw_type = str(block.get("type") or "")
        mapping = {
            "title": ("text", "title"),
            "section": ("text", "section_heading"),
            "section_head": ("text", "section_heading"),
            "section_heading": ("text", "section_heading"),
            "paragraph": ("text", "text"),
            "text": ("text", "text"),
            "table": ("table", "table"),
            "image": ("figure", "image"),
            "chart": ("figure", "chart"),
            "equation": ("formula", "equation"),
            "equation_interline": ("formula", "equation"),
            "list": ("text", "list"),
            "ref_text": ("reference", "reference_list"),
            "reference": ("reference", "reference_list"),
            "code": ("text", "code"),
            "footnote": ("text", "footnote"),
            "header": ("text", "header_footer"),
            "footer": ("text", "header_footer"),
            "header_footer": ("text", "header_footer"),
            "page_header": ("text", "header_footer"),
            "page_footer": ("text", "header_footer"),
            "page_number": ("text", "header_footer"),
        }
        if raw_type not in mapping:
            return None, None

        page = self._page(block)
        modality, block_type = mapping[raw_type]
        content = self._content(block, raw_type)
        weak_text = self._weak_text(block, raw_type, content)
        if not content.strip() and not weak_text:
            return None, None

        exclude_from_retrieval = block_type == "header_footer"
        metadata = {
            "mineru_type": raw_type,
        }
        bbox_metadata = self._bbox_metadata(block.get("bbox"))
        if bbox_metadata:
            metadata.update(bbox_metadata)

        evidence_id = f"{paper_id}_p{page or 0}_b{index}"
        unit = EvidenceUnit(
            evidence_id=evidence_id,
            paper_id=paper_id,
            page=page,
            section=None,
            modality=modality,
            block_type=block_type,
            block_order=index,
            exclude_from_retrieval=exclude_from_retrieval,
            render_policy="hidden" if exclude_from_retrieval else "visible",
            content=content,
            bbox=block.get("bbox"),
            asset_path=block.get("img_path") or block.get("image_path"),
            parser="mineru",
            confidence=None,
            evidence_metadata=metadata,
        )
        representation = self._weak_representation(unit, weak_text)
        return unit, representation

    def _weak_representation(
        self, evidence: EvidenceUnit, text: str
    ) -> EvidenceRepresentation | None:
        text = text.strip()
        if not text or evidence.block_type == "header_footer":
            return None
        indexable = evidence.modality != "figure" and not evidence.exclude_from_retrieval
        return EvidenceRepresentation(
            representation_id=f"{evidence.evidence_id}_weak",
            evidence_id=evidence.evidence_id,
            repr_type="weak",
            text=text,
            model_name=None,
            prompt_version=None,
            text_hash=self._text_hash(text),
            status="success",
            is_active=True,
            indexable=indexable,
            error_message=None,
            representation_metadata={"source": "evidence_builder"},
        )

    def _text_hash(self, text: str) -> str:
        return sha256(text.encode("utf-8")).hexdigest()

    def _bbox_metadata(self, bbox: Any) -> dict[str, Any] | None:
        normalized = self._mineru_normalized_bbox(bbox)
        if normalized is None:
            return None
        return {
            "bbox_format": "mineru_0_1000",
            "bbox_normalized": normalized,
            "bbox_source": "content_list_v2",
        }

    def _mineru_normalized_bbox(self, bbox: Any) -> list[float] | None:
        if not isinstance(bbox, list) or len(bbox) != 4:
            return None
        try:
            values = [float(value) for value in bbox]
        except (TypeError, ValueError):
            return None
        x0, y0, x1, y1 = values
        if not (0 <= x0 < x1 <= 1000 and 0 <= y0 < y1 <= 1000):
            return None
        return [value / 1000 for value in values]

    def _page(self, block: dict[str, Any]) -> int | None:
        page = block.get("page")
        if page is not None:
            return int(page)
        page_idx = block.get("page_idx")
        if page_idx is None:
            return None
        return int(page_idx) + 1

    def _content(self, block: dict[str, Any], raw_type: str) -> str:
        content = block.get("content")
        if isinstance(content, dict):
            text = self._text_from_content_dict(content, raw_type)
            return text or json.dumps(content, ensure_ascii=False)
        if content is not None:
            return str(content)

        for key in ("text", "table_body", "image_caption", "table_caption", "chart_caption"):
            value = block.get(key)
            if value:
                return self._flatten(value)
        return json.dumps(block, ensure_ascii=False)

    def _weak_text(self, block: dict[str, Any], raw_type: str, content: str) -> str:
        if raw_type in {"table", "image", "chart"}:
            captions = []
            for key in (
                "table_caption",
                "image_caption",
                "chart_caption",
                "caption",
            ):
                if block.get(key):
                    captions.append(self._flatten(block[key]))
            if captions:
                return " ".join(captions).strip()
        return content.strip()

    def _text_from_content_dict(self, content: dict[str, Any], raw_type: str) -> str:
        keys_by_type = {
            "title": ("title_content",),
            "paragraph": ("paragraph_content",),
            "equation_interline": ("math_content",),
            "table": ("table_caption", "table_content", "table_footnote"),
            "image": ("image_caption", "image_footnote"),
            "chart": ("chart_caption", "chart_footnote"),
            "list": ("list_items",),
            "code": ("code_content", "text"),
            "footnote": ("footnote_content", "text"),
            "header": ("text", "content"),
            "footer": ("text", "content"),
            "header_footer": ("text", "content"),
            "page_header": ("text", "content"),
            "page_footer": ("text", "content"),
            "page_number": ("text", "content"),
        }
        parts = []
        for key in keys_by_type.get(raw_type, ()):
            if key in content:
                parts.append(self._flatten(content[key]))
        return " ".join(part for part in parts if part).strip()

    def _flatten(self, value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, dict):
            if "content" in value:
                return self._flatten(value["content"])
            return " ".join(self._flatten(item) for item in value.values()).strip()
        if isinstance(value, list):
            return " ".join(self._flatten(item) for item in value).strip()
        return str(value)

    def _update_latest_task(self, paper_id: str) -> None:
        task = self.db.scalar(
            select(IngestionTask)
            .where(IngestionTask.paper_id == paper_id)
            .order_by(IngestionTask.created_at.desc())
            .limit(1)
        )
        if task is None:
            return
        task.status = "evidence_built"
        task.stage = "evidence_units_built"
        task.progress = 1.0
        task.error_message = None
