import html
import json
import mimetypes
import re
from hashlib import sha256
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.citation_context import CitationContext
from app.models.evidence_embedding import EvidenceEmbedding
from app.models.evidence_representation import EvidenceRepresentation
from app.models.evidence_unit import EvidenceUnit
from app.models.ingestion_task import IngestionTask
from app.models.paper import Paper
from app.models.resource_asset import ResourceAsset
from app.schemas.evidence import EvidenceBuildResponse
from app.services.artifact_manifest import file_sha256, stable_hash
from app.services.document_structure_fusion import DocumentIR, DocumentStructureFusionService
from app.services.trace import traced_operation

SECTION_ALIASES = {
    "abstract": ("abstract", "摘要"),
    "introduction": ("introduction", "intro", "引言"),
    "method": (
        "method",
        "methods",
        "methodology",
        "materials and methods",
        "experimental",
        "experiment",
        "experiments",
        "experimental setup",
        "方法",
        "实验",
    ),
    "results": ("result", "results", "结果"),
    "discussion": ("discussion", "讨论"),
    "conclusion": ("conclusion", "conclusions", "结论"),
    "references": ("references", "bibliography", "reference", "参考文献"),
    "author_contributions": (
        "author contributions",
        "authors contributions",
        "authors' contributions",
        "contributions",
        "作者贡献",
    ),
    "acknowledgements": (
        "acknowledgements",
        "acknowledgments",
        "acknowledgement",
        "acknowledgment",
        "致谢",
    ),
    "competing_interests": (
        "competing interests",
        "conflict of interest",
        "conflicts of interest",
        "利益冲突",
    ),
    "funding": ("funding", "funding information", "基金资助"),
    "supplementary": (
        "appendix",
        "appendices",
        "supplementary",
        "supplementary material",
        "supplementary materials",
        "supplementary information",
        "supporting information",
    ),
    "additional_information": (
        "additional information",
        "data availability",
        "code availability",
        "附加信息",
        "补充信息",
        "数据可用性",
        "代码可用性",
    ),
}
MAIN_BODY_SECTIONS = {
    "abstract",
    "introduction",
    "method",
    "results",
    "discussion",
    "conclusion",
    "unknown",
}
CONDITIONAL_SECTIONS = {"references", "author_contributions"}
DEFAULT_EXCLUDE_SECTIONS = {
    "acknowledgements",
    "competing_interests",
    "funding",
    "additional_information",
    "supplementary",
}


class EvidenceBuildError(Exception):
    pass


class EvidenceBuilderService:
    def __init__(self, db: Session, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.storage_root = Path(settings.storage_root).resolve()

    @traced_operation("evidence.build_for_paper")
    def build_for_paper(self, paper: Paper) -> EvidenceBuildResponse:
        parsed_dir = self._parsed_dir(paper)
        document_ir = self._document_ir(paper, parsed_dir)
        if document_ir is not None:
            source_file = Path(
                document_ir.metadata.get("document_ir_source_file") or parsed_dir / "layout.json"
            )
            units, representations = self._build_units_from_ir(
                paper.paper_id, document_ir, parsed_dir
            )
        else:
            source_file = self._content_file(parsed_dir)
            data = json.loads(source_file.read_text(encoding="utf-8"))
            units, representations = self._build_units(
                paper.paper_id, data, source_file.name, parsed_dir
            )

        paper_evidence_ids = select(EvidenceUnit.evidence_id).where(
            EvidenceUnit.paper_id == paper.paper_id
        )
        paper_representation_ids = select(EvidenceRepresentation.representation_id).where(
            EvidenceRepresentation.evidence_id.in_(paper_evidence_ids)
        )
        if document_ir is not None:
            self.db.execute(
                delete(CitationContext).where(CitationContext.paper_id == paper.paper_id)
            )
        self.db.execute(delete(ResourceAsset).where(ResourceAsset.paper_id == paper.paper_id))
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
        self._register_assets(paper, units, parsed_dir)
        if document_ir is not None:
            self._refresh_grobid_links(paper, parsed_dir)

        metadata = dict(paper.paper_metadata or {})
        metadata.update(
            {
                "evidence_source_file": str(source_file),
                "evidence_count": len(units),
            }
        )
        if document_ir is not None:
            metadata.update(document_ir.metadata)
        metadata["parse_quality"] = self._parse_quality(
            paper, units, parsed_dir, document_ir
        )
        paper.paper_metadata = metadata
        paper.storage_status = "parsed_fulltext"
        paper.evidence_status = "ready"
        paper.embedding_status = "pending"
        paper.paper_quality = metadata["parse_quality"].get("status", "unknown")
        self._update_latest_task(paper.paper_id)
        self.db.commit()

        return EvidenceBuildResponse(
            paper_id=paper.paper_id,
            evidence_count=len(units),
            source_file=str(source_file),
        )

    def _document_ir(self, paper: Paper, parsed_dir: Path) -> DocumentIR | None:
        if not (parsed_dir / "layout.json").exists():
            return None

        enable_grobid = bool(getattr(self.settings, "enable_grobid", False))
        tei_path = parsed_dir / "grobid.tei.xml"
        grobid_service = None
        if enable_grobid and not tei_path.exists():
            from app.services.grobid_service import GrobidError, GrobidService

            try:
                GrobidService(self.db, self.settings).enrich(paper)
            except GrobidError as exc:
                metadata = dict(paper.paper_metadata or {})
                quality = dict(metadata.get("parse_quality") or {})
                quality.update(
                    {
                        "structure_quality": "partial",
                        "fallback_reason": str(exc),
                    }
                )
                metadata["parse_quality"] = quality
                paper.paper_metadata = metadata

        from app.services.grobid_service import GrobidService
        if enable_grobid and tei_path.exists():
            grobid_service = GrobidService(self.db, self.settings)

        return DocumentStructureFusionService(
            parsed_dir,
            grobid_service,
        ).build(require_grobid=False)

    def _refresh_grobid_links(self, paper: Paper, parsed_dir: Path) -> None:
        if not bool(getattr(self.settings, "enable_grobid", False)):
            return
        tei_path = parsed_dir / "grobid.tei.xml"
        if not tei_path.exists():
            return
        from app.services.grobid_service import GrobidService

        if hasattr(self.db, "flush"):
            self.db.flush()
        service = GrobidService(self.db, self.settings)
        parsed = service.parse_tei(tei_path.read_text(encoding="utf-8"))
        references = service._replace_references(paper.paper_id, parsed["references"])
        service._replace_contexts(paper.paper_id, parsed["citation_contexts"], references)

    def _build_units_from_ir(
        self, paper_id: str, document_ir: DocumentIR, parsed_dir: Path | None = None
    ) -> tuple[list[EvidenceUnit], list[EvidenceRepresentation]]:
        parsed_dir = parsed_dir or self.storage_root / "parsed" / paper_id
        blocks = []
        for block in document_ir.blocks:
            item = {
                "type": block.type,
                "content": block.content,
                "page": block.page,
                "bbox": block.bbox,
                "__fusion_metadata": block.metadata,
            }
            if block.img_path:
                item["img_path"] = block.img_path
            blocks.append(item)

        unit_rows = []
        section_state = {"section_type": "unknown", "section_title": None}
        for index, block in enumerate(blocks, start=1):
            unit, weak_text = self._unit_from_block(
                paper_id, block, index, section_state, parsed_dir
            )
            if unit is not None:
                unit_rows.append((unit, weak_text))
        units = [unit for unit, _ in unit_rows]
        self._propagate_figure_metadata(units)

        representations = []
        for unit, weak_text in unit_rows:
            representation = self._weak_representation(
                unit, self._representation_text(unit, weak_text)
            )
            if representation is not None:
                representations.append(representation)
        return units, representations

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
        self, paper_id: str, data: Any, filename: str, parsed_dir: Path
    ) -> tuple[list[EvidenceUnit], list[EvidenceRepresentation]]:
        if filename.endswith("content_list_v2.json"):
            blocks = self._iter_v2(data)
        else:
            blocks = self._iter_v1(data)

        unit_rows = []
        section_state = {"section_type": "unknown", "section_title": None}
        for index, block in enumerate(blocks, start=1):
            unit, weak_text = self._unit_from_block(
                paper_id, block, index, section_state, parsed_dir
            )
            if unit is not None:
                unit_rows.append((unit, weak_text))
        units = [unit for unit, _ in unit_rows]
        self._propagate_figure_metadata(units)

        representations = []
        for unit, weak_text in unit_rows:
            representation = self._weak_representation(
                unit, self._representation_text(unit, weak_text)
            )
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
        self,
        paper_id: str,
        block: dict[str, Any],
        index: int,
        section_state: dict[str, Any],
        parsed_dir: Path,
    ) -> tuple[EvidenceUnit | None, str]:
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
            "page_footnote": ("text", "footnote"),
        }
        if raw_type not in mapping:
            return None, ""

        page = self._page(block)
        modality, block_type = mapping[raw_type]
        content = self._content(block, raw_type)
        weak_text = self._weak_text(block, raw_type, content)
        if not content.strip() and not weak_text:
            return None, ""

        fusion_metadata = dict(block.get("__fusion_metadata") or {})
        if raw_type == "title" and int(fusion_metadata.get("mineru_level") or 1) > 1:
            block_type = "section_heading"

        detected_section = self._detect_section(content, raw_type, block_type)
        if detected_section is not None:
            section_state["section_type"] = detected_section
            section_state["section_title"] = self._clean_heading(content)
            if block_type in {"text", "title"}:
                block_type = "section_heading"
        section_type = section_state["section_type"]
        section_title = section_state["section_title"]
        fusion_section = self._section_from_fusion(fusion_metadata)
        if fusion_section and section_type == "unknown":
            section_type = fusion_section
            section_title = fusion_metadata.get("grobid_section_title") or section_title
        if block_type == "reference_list":
            section_type = "references"
            section_title = section_title or "References"
        if section_type == "references" and block_type in {"text", "list", "reference_list"}:
            modality = "reference"
            block_type = "reference_item"
        elif section_type == "author_contributions" and block_type == "text":
            block_type = "author_statement"

        retrieval_policy = self._retrieval_policy(section_type, block_type)
        exclude_from_retrieval = retrieval_policy == "never_include"
        caption = str(fusion_metadata.get("caption") or self._caption(block) or "")
        asset_path = self._asset_path(block, content)
        image_source = asset_path or self._image_source_path_from_content(content)
        figure_label = fusion_metadata.get("figure_label") or self._figure_label(caption or content)
        panel_label = fusion_metadata.get("panel_label") or self._panel_label(content)
        metadata = {
            "mineru_type": raw_type,
            "raw_mineru_type": raw_type,
            "section_title": section_title,
            "semantic_role": self._semantic_role(section_type, block_type),
            "retrieval_policy": retrieval_policy,
            "retrieval_scope": self._retrieval_scope(section_type),
            "structure_source": "mineru_rules",
        }
        metadata.update(fusion_metadata)
        if caption:
            metadata["caption"] = caption
            metadata["caption_source"] = metadata.get("caption_source") or "block"
        if image_source:
            metadata["image_source"] = image_source
        if figure_label:
            metadata["figure_label"] = figure_label
        if panel_label:
            metadata["panel_label"] = panel_label
        bbox_metadata = self._bbox_metadata(
            block.get("bbox"), str(fusion_metadata.get("bbox_source") or "content_list_v2")
        )
        if bbox_metadata:
            metadata.update(bbox_metadata)
        metadata.update(self._resource_metadata(parsed_dir, paper_id, asset_path, modality))

        evidence_id = f"{paper_id}_p{page or 0}_b{index}"
        unit = EvidenceUnit(
            evidence_id=evidence_id,
            paper_id=paper_id,
            page=page,
            section=section_type,
            modality=modality,
            block_type=block_type,
            block_order=index,
            exclude_from_retrieval=exclude_from_retrieval,
            render_policy="hidden" if exclude_from_retrieval else "visible",
            content=content,
            bbox=block.get("bbox"),
            asset_path=asset_path,
            parser="mineru",
            confidence=None,
            evidence_metadata=metadata,
        )
        return unit, weak_text

    def _resource_metadata(
        self, parsed_dir: Path, paper_id: str, asset_path: str | None, modality: str
    ) -> dict[str, Any]:
        if not asset_path:
            return {}
        normalized_path = asset_path.replace("\\", "/").lstrip("/")
        asset_type = "figure" if modality == "figure" else modality
        candidate = (parsed_dir / normalized_path).resolve()
        root = parsed_dir.resolve()
        try:
            relative = candidate.relative_to(root).as_posix()
        except ValueError:
            relative = normalized_path
            candidate = None
        if candidate is not None and candidate.exists() and candidate.is_file():
            digest = file_sha256(candidate)
            resource_key = f"resource:{paper_id}:{digest[:16]}"
            return {
                "resource_key": resource_key,
                "asset_relative_path": relative,
                "asset_sha256": digest,
                "asset_type": asset_type,
            }
        return {
            "resource_key": f"resource:{paper_id}:path:{stable_hash(normalized_path)[:16]}",
            "asset_relative_path": relative,
            "asset_sha256": None,
            "asset_type": asset_type,
        }

    def _register_assets(
        self, paper: Paper, units: list[EvidenceUnit], parsed_dir: Path
    ) -> None:
        pdf_relative = self._relative_to_storage(Path(paper.pdf_path)) if paper.pdf_path else None
        if pdf_relative:
            self.db.add(
                ResourceAsset(
                    asset_id=self._asset_id(paper.paper_id, None, "pdf", "original"),
                    paper_id=paper.paper_id,
                    evidence_id=None,
                    asset_type="pdf",
                    variant="original",
                    mime_type="application/pdf",
                    relative_path=pdf_relative,
                    file_name=Path(pdf_relative).name,
                )
            )

        for unit in units:
            metadata = unit.evidence_metadata or {}
            bbox_normalized = metadata.get("bbox_normalized")
            if unit.modality == "figure" and unit.asset_path:
                relative = self._asset_relative_path(parsed_dir, unit.asset_path)
                mime_type = self._image_mime(relative or unit.asset_path)
                if relative and mime_type:
                    self.db.add(
                        self._asset(
                            unit,
                            asset_type="figure",
                            variant="original",
                            mime_type=mime_type,
                            relative_path=relative,
                            bbox_normalized=bbox_normalized,
                        )
                    )
            elif unit.modality == "table":
                markdown = self._table_markdown(unit.content)
                if markdown.strip():
                    self.db.add(
                        self._asset(
                            unit,
                            asset_type="table",
                            variant="markdown",
                            mime_type="text/markdown",
                            content_text=markdown,
                            bbox_normalized=bbox_normalized,
                        )
                    )
                    self.db.add(
                        self._asset(
                            unit,
                            asset_type="table",
                            variant="html",
                            mime_type="text/html",
                            content_text=self._table_html(unit.content, markdown),
                            bbox_normalized=bbox_normalized,
                        )
                    )
            elif unit.modality == "formula":
                latex = self._formula_latex(unit)
                if latex.strip():
                    self.db.add(
                        self._asset(
                            unit,
                            asset_type="formula",
                            variant="latex",
                            mime_type="text/x-latex",
                            content_text=latex,
                            bbox_normalized=bbox_normalized,
                        )
                    )

    def _asset(
        self,
        unit: EvidenceUnit,
        asset_type: str,
        variant: str,
        mime_type: str,
        relative_path: str | None = None,
        content_text: str | None = None,
        bbox_normalized: Any = None,
    ) -> ResourceAsset:
        return ResourceAsset(
            asset_id=self._asset_id(unit.paper_id, unit.evidence_id, asset_type, variant),
            paper_id=unit.paper_id,
            evidence_id=unit.evidence_id,
            asset_type=asset_type,
            variant=variant,
            mime_type=mime_type,
            relative_path=relative_path,
            content_text=content_text,
            source_page=unit.page,
            bbox_normalized=(
                bbox_normalized if self._valid_bbox_normalized(bbox_normalized) else None
            ),
            file_name=self._asset_file_name(unit, asset_type, variant, mime_type, relative_path),
        )

    def _asset_id(
        self, paper_id: str, evidence_id: str | None, asset_type: str, variant: str
    ) -> str:
        key = f"{paper_id}:{evidence_id or 'paper'}:{asset_type}:{variant}"
        return f"asset_{stable_hash(key)[:24]}"

    def _asset_file_name(
        self,
        unit: EvidenceUnit,
        asset_type: str,
        variant: str,
        mime_type: str,
        relative_path: str | None,
    ) -> str:
        if relative_path and asset_type == "figure":
            return Path(relative_path).name
        extension = {
            "text/markdown": ".md",
            "text/html": ".html",
            "text/x-latex": ".tex",
            "text/plain": ".txt",
        }.get(mime_type, "")
        return f"{unit.paper_id}_{unit.evidence_id}_{asset_type}_{variant}{extension}"

    def _relative_to_storage(self, path: Path) -> str | None:
        candidate = path.resolve()
        try:
            return candidate.relative_to(self.storage_root).as_posix()
        except ValueError:
            return None

    def _asset_relative_path(self, parsed_dir: Path, asset_path: str) -> str | None:
        normalized = asset_path.replace("\\", "/").lstrip("/")
        candidate = (parsed_dir / normalized).resolve()
        try:
            candidate.relative_to(parsed_dir.resolve())
        except ValueError:
            return None
        return self._relative_to_storage(candidate)

    def _image_mime(self, path: str) -> str | None:
        mime_type = mimetypes.guess_type(path)[0]
        return mime_type if mime_type in {"image/png", "image/jpeg"} else None

    def _table_markdown(self, content: str | None) -> str:
        text = (content or "").strip()
        data = self._json_object(text)
        if not data:
            return text
        headers = data.get("headers") or data.get("columns")
        rows = data.get("rows") or data.get("data")
        if not isinstance(headers, list) or not isinstance(rows, list):
            return text
        header = [str(item) for item in headers]
        lines = [
            "| " + " | ".join(header) + " |",
            "| " + " | ".join("---" for _ in header) + " |",
        ]
        for row in rows:
            values = self._table_row_values(row, header)
            lines.append("| " + " | ".join(str(item) for item in values) + " |")
        return "\n".join(lines)

    def _table_html(self, content: str | None, markdown: str) -> str:
        text = (content or "").strip()
        data = self._json_object(text)
        headers = data.get("headers") or data.get("columns") if data else None
        rows = data.get("rows") or data.get("data") if data else None
        if not isinstance(headers, list) or not isinstance(rows, list):
            return f"<pre>{html.escape(markdown)}</pre>"
        head = "".join(f"<th>{html.escape(str(item))}</th>" for item in headers)
        body_rows = []
        for row in rows:
            values = self._table_row_values(row, headers)
            body_rows.append(
                "<tr>"
                + "".join(f"<td>{html.escape(str(item))}</td>" for item in values)
                + "</tr>"
            )
        return (
            f"<table><thead><tr>{head}</tr></thead>"
            f"<tbody>{''.join(body_rows)}</tbody></table>"
        )

    def _table_row_values(self, row: Any, headers: list) -> list:
        if isinstance(row, list):
            return row
        if isinstance(row, dict):
            return [row.get(key) for key in headers]
        return [row]

    def _formula_latex(self, unit: EvidenceUnit) -> str:
        metadata = unit.evidence_metadata or {}
        latex = metadata.get("latex") or metadata.get("math_content")
        return str(latex or unit.content or "")

    def _valid_bbox_normalized(self, value: Any) -> bool:
        if not isinstance(value, list) or len(value) != 4:
            return False
        try:
            x0, y0, x1, y1 = [float(item) for item in value]
        except (TypeError, ValueError):
            return False
        return 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1

    def _weak_representation(
        self, evidence: EvidenceUnit, text: str
    ) -> EvidenceRepresentation | None:
        text = text.strip()
        if (
            not text
            or evidence.exclude_from_retrieval
            or evidence.block_type in {"section_heading", "title"}
        ):
            return None
        indexable = not evidence.exclude_from_retrieval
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

    def _bbox_metadata(self, bbox: Any, source: str = "content_list_v2") -> dict[str, Any] | None:
        normalized = self._mineru_normalized_bbox(bbox)
        if normalized is None:
            return None
        return {
            "bbox_format": "mineru_0_1000",
            "bbox_normalized": normalized,
            "bbox_source": source,
        }

    def _mineru_normalized_bbox(self, bbox: Any) -> list[float] | None:
        if not isinstance(bbox, list) or len(bbox) != 4:
            return None
        try:
            values = [float(value) for value in bbox]
        except (TypeError, ValueError):
            return None
        x0, y0, x1, y1 = values
        if 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1:
            return values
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
            "section": ("text", "content", "section_title", "title_content"),
            "section_head": ("text", "content", "section_title", "title_content"),
            "section_heading": ("text", "content", "section_title", "title_content"),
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
            return " ".join(
                self._flatten(item)
                for key, item in value.items()
                if key not in {"type", "score", "bbox", "image_source", "level"}
            ).strip()
        if isinstance(value, list):
            return " ".join(self._flatten(item) for item in value).strip()
        return str(value)

    def _representation_text(self, evidence: EvidenceUnit, weak_text: str) -> str:
        metadata = evidence.evidence_metadata or {}
        if evidence.modality == "figure" and metadata.get("caption"):
            return str(metadata["caption"])
        return weak_text

    def _asset_path(self, block: dict[str, Any], content: str) -> str | None:
        path = block.get("img_path") or block.get("image_path")
        if isinstance(path, str) and path:
            return path
        return self._image_source_path_from_content(content)

    def _image_source_path_from_content(self, content: str) -> str | None:
        data = self._json_object(content)
        source = data.get("image_source") if data else None
        path = source.get("path") if isinstance(source, dict) else None
        return path if isinstance(path, str) and path else None

    def _json_object(self, value: str) -> dict[str, Any] | None:
        try:
            data = json.loads(value)
        except (TypeError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def _propagate_figure_metadata(self, units: list[EvidenceUnit]) -> None:
        figures_by_page: dict[int | None, list[EvidenceUnit]] = {}
        for unit in units:
            if unit.modality == "figure":
                figures_by_page.setdefault(unit.page, []).append(unit)

        for figures in figures_by_page.values():
            caption_units = [
                unit
                for unit in figures
                if (unit.evidence_metadata or {}).get("caption")
                and (unit.evidence_metadata or {}).get("figure_label")
            ]
            if not caption_units:
                continue
            for unit in figures:
                metadata = dict(unit.evidence_metadata or {})
                if metadata.get("caption") and metadata.get("figure_label"):
                    continue
                nearest = min(
                    caption_units,
                    key=lambda item: abs((item.block_order or 0) - (unit.block_order or 0)),
                )
                source = nearest.evidence_metadata or {}
                if not metadata.get("caption") and source.get("caption"):
                    metadata["caption"] = source["caption"]
                    metadata["caption_source"] = "same_page_figure_caption"
                if not metadata.get("figure_label") and source.get("figure_label"):
                    metadata["figure_label"] = source["figure_label"]
                unit.evidence_metadata = metadata

    def _detect_section(
        self, content: str, raw_type: str, block_type: str
    ) -> str | None:
        heading = self._clean_heading(content)
        if not heading or len(heading) > 80:
            return None
        if block_type != "section_heading" and raw_type not in {"section", "section_head"}:
            if "\n" in content or len(heading.split()) > 6:
                return None
        normalized = re.sub(r"^\d+(\.\d+)*\s+", "", heading.lower())
        normalized = re.sub(r"[^a-z0-9\u4e00-\u9fff ]+", "", normalized)
        normalized = re.sub(r"\s+", " ", normalized).strip()
        for section_type, aliases in SECTION_ALIASES.items():
            if normalized in aliases:
                return section_type
        return None

    def _section_from_fusion(self, metadata: dict[str, Any]) -> str | None:
        title = metadata.get("grobid_section_title")
        if not isinstance(title, str) or not title.strip():
            return None
        detected = self._detect_section(title, "section", "section_heading")
        if detected:
            return detected
        if metadata.get("grobid_part") == "back":
            return "additional_information"
        slug = re.sub(r"^\d+(\.\d+)*\s+", "", title.lower())
        slug = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "_", slug)
        slug = re.sub(r"_+", "_", slug).strip("_")
        return slug[:80] or None

    def _clean_heading(self, content: str) -> str:
        text = re.sub(r"\s+", " ", content or "").strip()
        return text.strip(" .:-–—")

    def _retrieval_policy(self, section_type: str, block_type: str) -> str:
        if block_type == "header_footer":
            return "never_include"
        if section_type in CONDITIONAL_SECTIONS:
            return "conditional_include"
        if section_type in DEFAULT_EXCLUDE_SECTIONS:
            return "default_exclude"
        return "default_include"

    def _semantic_role(self, section_type: str, block_type: str) -> str:
        if block_type == "header_footer":
            return "noise"
        if section_type == "references":
            return "bibliography"
        if section_type == "author_contributions":
            return "author_statement"
        if section_type in DEFAULT_EXCLUDE_SECTIONS:
            return "back_matter"
        if section_type in MAIN_BODY_SECTIONS:
            return "main_body"
        return "unknown"

    def _retrieval_scope(self, section_type: str) -> str:
        if section_type == "references":
            return "references"
        if section_type == "author_contributions":
            return "author_contributions"
        if section_type in {"funding", "acknowledgements"}:
            return "funding"
        if section_type == "supplementary":
            return "supplementary"
        if section_type in {"competing_interests", "additional_information"}:
            return "metadata"
        return "scientific"

    def _parse_quality(
        self,
        paper: Paper,
        units: list[EvidenceUnit],
        parsed_dir: Path,
        document_ir: DocumentIR | None,
    ) -> dict[str, Any]:
        metadata = dict(paper.paper_metadata or {})
        quality = dict(metadata.get("parse_quality") or {})
        asset_count = sum(1 for unit in units if unit.asset_path)
        pages = [unit.page for unit in units if unit.page is not None]
        grobid_used = bool(
            document_ir
            and (document_ir.metadata.get("fusion_sources") or {}).get("grobid")
        )
        status = "good" if units else "suspicious"
        quality.update(
            {
                "status": status,
                "pages": max(pages) if pages else quality.get("pages"),
                "evidence_count": len(units),
                "asset_count": asset_count,
                "ocr_enabled": bool(getattr(self.settings, "mineru_is_ocr", False)),
                "fallback_reason": quality.get("fallback_reason")
                if units
                else "evidence_count_zero",
                "structure_quality": "grobid_fused"
                if grobid_used
                else quality.get("structure_quality", "rule_only"),
                "parser_versions": {
                    "mineru": getattr(self.settings, "mineru_model_version", None),
                    "grobid": None,
                },
            }
        )
        if not self._content_file_exists(parsed_dir):
            quality["status"] = "failed"
            quality["fallback_reason"] = "content_list_missing"
        return quality

    def _content_file_exists(self, parsed_dir: Path) -> bool:
        try:
            self._content_file(parsed_dir)
        except EvidenceBuildError:
            return False
        return True

    def _caption(self, block: dict[str, Any]) -> str:
        captions = []
        for key in ("image_caption", "table_caption", "chart_caption", "caption"):
            if block.get(key):
                captions.append(self._flatten(block[key]))
        content = block.get("content")
        if isinstance(content, dict):
            for key in ("image_caption", "table_caption", "chart_caption", "caption"):
                if content.get(key):
                    captions.append(self._flatten(content[key]))
        caption = " ".join(item for item in captions if item).strip()
        if caption:
            return caption
        content_text = (
            self._flatten(content) if content is not None else str(block.get("text") or "")
        )
        match = self._figure_caption_match(content_text)
        return match.group(0).strip() if match else ""

    def _figure_label(self, text: str) -> str | None:
        match = self._figure_caption_match(text)
        if not match:
            return None
        return f"Fig. {match.group(1)}"

    def _figure_caption_match(self, text: str):
        return re.search(
            r"\b(?:fig(?:ure)?\.?|图)\s*([0-9]+[a-zA-Z]?)\b[^\n]*",
            text or "",
            flags=re.IGNORECASE,
        )

    def _panel_label(self, text: str) -> str | None:
        data = self._json_object(text)
        if data and isinstance(data.get("content"), str):
            text = data["content"]
        clean = re.sub(r"\s+", " ", text or "").strip()
        if len(clean) > 12:
            return None
        match = re.match(r"^([a-zA-Z])(?:$|[\s,.)])", clean)
        return match.group(1).lower() if match else None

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
