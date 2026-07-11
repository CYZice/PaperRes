import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import requests
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.citation_context import CitationContext
from app.models.evidence_unit import EvidenceUnit
from app.models.paper import Paper
from app.models.paper_reference import PaperReference
from app.schemas.structure import PaperStructureEnrichResponse
from app.services.artifact_manifest import write_artifact_manifest
from app.services.trace import traced_operation

TEI_NS = {"tei": "http://www.tei-c.org/ns/1.0"}
XML_ID = "{http://www.w3.org/XML/1998/namespace}id"
SECTION_ALIASES = {
    "references": {"references", "bibliography", "reference", "参考文献"},
    "funding": {"funding", "funding information", "基金资助"},
    "author_contributions": {
        "author contributions",
        "authors contributions",
        "authors' contributions",
        "contributions",
        "作者贡献",
    },
    "competing_interests": {
        "competing interests",
        "conflict of interest",
        "conflicts of interest",
        "利益冲突",
    },
    "acknowledgements": {
        "acknowledgements",
        "acknowledgments",
        "acknowledgement",
        "acknowledgment",
        "致谢",
    },
    "results": {"result", "results", "results and discussion", "结果"},
    "method": {"method", "methods", "methodology", "materials and methods", "方法"},
    "discussion": {"discussion", "讨论"},
    "conclusion": {"conclusion", "conclusions", "结论"},
    "introduction": {"introduction", "intro", "引言"},
    "abstract": {"abstract", "摘要"},
}


class GrobidError(Exception):
    pass


class GrobidConfigError(GrobidError):
    pass


class GrobidRequestError(GrobidError):
    pass


class GrobidService:
    def __init__(self, db: Session, settings: Settings, http_client=requests) -> None:
        self.db = db
        self.settings = settings
        self.http = http_client
        self.storage_root = Path(settings.storage_root).resolve()

    @traced_operation("parse.grobid.enrich")
    def enrich(self, paper: Paper) -> PaperStructureEnrichResponse:
        raise GrobidConfigError(
            "GROBID enrichment is disabled until its legacy ORM writes are migrated to the v1 contract."
        )
        if not self.settings.enable_grobid:
            raise GrobidConfigError("ENABLE_GROBID is false.")
        if not paper.pdf_path:
            raise GrobidConfigError("Paper has no PDF path.")

        tei = self._process_pdf(Path(paper.pdf_path))
        parsed_dir = self.storage_root / "parsed" / paper.paper_id
        parsed_dir.mkdir(parents=True, exist_ok=True)
        tei_path = parsed_dir / "grobid.tei.xml"
        tei_path.write_text(tei, encoding="utf-8")
        manifest_path = self._write_manifest(paper, parsed_dir)

        parsed = self.parse_tei(tei)
        self._update_paper(paper, parsed, tei_path)
        self._update_parse_quality(paper, manifest_path)
        paper.parse_status = "ready"
        paper.storage_status = "parsed_fulltext"
        paper.paper_quality = "good"
        references = self._replace_references(paper.paper_id, parsed["references"])
        contexts = self._replace_contexts(
            paper.paper_id, parsed["citation_contexts"], references
        )
        self.db.commit()
        return PaperStructureEnrichResponse(
            paper_id=paper.paper_id,
            tei_path=str(tei_path),
            references_count=len(references),
            citation_contexts_count=len(contexts),
        )

    def _process_pdf(self, pdf_path: Path) -> str:
        if not pdf_path.exists():
            raise GrobidConfigError(f"PDF does not exist: {pdf_path}")
        try:
            with pdf_path.open("rb") as fh:
                response = self.http.post(
                    f"{self.settings.grobid_base_url.rstrip('/')}/api/processFulltextDocument",
                    files={"input": (pdf_path.name, fh, "application/pdf")},
                    data=[
                        ("consolidateHeader", "1"),
                        ("includeRawCitations", "1"),
                        ("generateIDs", "1"),
                        ("segmentSentences", "1"),
                        ("teiCoordinates", "head"),
                        ("teiCoordinates", "p"),
                        ("teiCoordinates", "s"),
                        ("teiCoordinates", "ref"),
                        ("teiCoordinates", "biblStruct"),
                        ("teiCoordinates", "figure"),
                        ("teiCoordinates", "formula"),
                    ],
                    timeout=self.settings.grobid_timeout_seconds,
                )
            response.raise_for_status()
            return response.text
        except Exception as exc:
            raise GrobidRequestError(f"GROBID request failed: {exc}") from exc

    def parse_tei(self, tei: str) -> dict[str, Any]:
        try:
            root = ET.fromstring(tei)
        except ET.ParseError as exc:
            raise GrobidError(f"Invalid TEI XML: {exc}") from exc

        metadata = self._metadata(root)
        references = self._references(root)
        contexts = self._citation_contexts(root)
        sections = self._sections(root)
        callouts = self._callouts(root)
        return {
            "metadata": metadata,
            "references": references,
            "citation_contexts": contexts,
            "sections": sections,
            "callouts": callouts,
        }

    def _metadata(self, root: ET.Element) -> dict[str, Any]:
        analytic = root.find(".//tei:sourceDesc//tei:analytic", TEI_NS)
        monogr = root.find(".//tei:sourceDesc//tei:monogr", TEI_NS)
        title = self._text(analytic.find("tei:title", TEI_NS) if analytic is not None else None)
        title = title or self._text(root.find(".//tei:titleStmt/tei:title", TEI_NS))
        author_root = analytic if analytic is not None else root.find(".//tei:titleStmt", TEI_NS)
        authors = self._authors(author_root)
        year = self._year(root.find(".//tei:sourceDesc//tei:date", TEI_NS))
        doi = self._idno(root, "DOI")
        abstract = self._text(root.find(".//tei:profileDesc/tei:abstract", TEI_NS))
        venue = self._text(monogr.find("tei:title", TEI_NS) if monogr is not None else None)
        return {
            "title": title,
            "authors": authors or None,
            "year": year,
            "doi": doi,
            "venue": venue,
            "abstract": abstract,
        }

    def _references(self, root: ET.Element) -> list[dict[str, Any]]:
        rows = []
        for ordinal, bibl in enumerate(root.findall(".//tei:listBibl/tei:biblStruct", TEI_NS), 1):
            analytic = bibl.find("tei:analytic", TEI_NS)
            monogr = bibl.find("tei:monogr", TEI_NS)
            raw = self._text(bibl.find("tei:note[@type='raw_reference']", TEI_NS))
            ref_title = self._text(
                analytic.find("tei:title", TEI_NS) if analytic is not None else None
            )
            ref_venue = self._text(
                monogr.find("tei:title", TEI_NS) if monogr is not None else None
            )
            rows.append(
                {
                    "ordinal": ordinal,
                    "raw_text": raw or self._text(bibl),
                    "title": ref_title,
                    "authors": self._authors(analytic),
                    "year": self._year(bibl.find(".//tei:date", TEI_NS)),
                    "venue": ref_venue,
                    "doi": self._idno(bibl, "DOI"),
                    "url": self._url(bibl),
                    "grobid_bibl_id": bibl.attrib.get(XML_ID),
                    "confidence": self._float(bibl.attrib.get("cert")),
                    "metadata": {"source": "grobid"},
                }
            )
        return rows

    def _citation_contexts(self, root: ET.Element) -> list[dict[str, Any]]:
        parent = {child: item for item in root.iter() for child in item}
        rows = []
        for node in root.findall(".//tei:text//tei:ref[@type='bibr']", TEI_NS):
            if self._ancestor(node, parent, {"listBibl"}) is not None:
                continue
            target = (node.attrib.get("target") or "").lstrip("#")
            holder = self._ancestor(node, parent, {"p", "head", "note"})
            if holder is None:
                holder = node
            rows.append(
                {
                    "grobid_bibl_id": target or None,
                    "section": self._section(node, parent),
                    "marker": self._text(node),
                    "context_text": self._text(holder),
                    "metadata": {"source": "grobid"},
                }
            )
        return [row for row in rows if row["context_text"]]

    def _update_paper(self, paper: Paper, parsed: dict[str, Any], tei_path: Path) -> None:
        metadata = parsed["metadata"]
        for field in ("title", "authors", "abstract", "year", "doi", "venue"):
            if not getattr(paper, field) and metadata.get(field):
                setattr(paper, field, metadata[field])
        paper_metadata = dict(paper.paper_metadata or {})
        paper_metadata["grobid"] = {
            "status": "enriched",
            "tei_path": str(tei_path),
            "metadata_fields": [key for key, value in metadata.items() if value],
            "sections": parsed.get("sections", []),
        }
        paper.paper_metadata = paper_metadata

    def _sections(self, root: ET.Element) -> list[dict[str, Any]]:
        rows = []
        for part in ("body", "back"):
            base = root.find(f".//tei:text/tei:{part}", TEI_NS)
            if base is None:
                continue
            ordinal = 0
            stack: list[tuple[ET.Element, list[str]]] = [
                (div, []) for div in list(base) if div.tag.rsplit("}", 1)[-1] == "div"
            ]
            while stack:
                div, parent_path = stack.pop(0)
                title = self._text(div.find("tei:head", TEI_NS))
                section_path = parent_path + ([title] if title else [])
                if title:
                    ordinal += 1
                    rows.append(
                        {
                            "source": "grobid",
                            "part": part,
                            "ordinal": ordinal,
                            "title": title,
                            "section_type": self._section_type(title),
                            "section_path": section_path,
                            "section_path_key": self._section_path_key(
                                part, self._section_type(title), ordinal, title
                            ),
                            "xml_id": div.attrib.get(XML_ID),
                            "coords": self._coords(div.attrib.get("coords")),
                        }
                    )
                for child in list(div):
                    if child.tag.rsplit("}", 1)[-1] == "div":
                        stack.append((child, section_path))
        return rows

    def _callouts(self, root: ET.Element) -> list[dict[str, Any]]:
        parent = {child: item for item in root.iter() for child in item}
        rows = []
        for node in root.findall(".//tei:text//tei:ref", TEI_NS):
            ref_type = node.attrib.get("type")
            if ref_type not in {"bibr", "figure", "table", "formula"}:
                continue
            holder = self._ancestor(node, parent, {"p", "head", "note"})
            rows.append(
                {
                    "source": "grobid",
                    "type": ref_type,
                    "target": (node.attrib.get("target") or "").lstrip("#") or None,
                    "marker": self._text(node),
                    "section": self._section(node, parent),
                    "context_text": self._text(holder) if holder is not None else self._text(node),
                    "coords": self._coords(node.attrib.get("coords")),
                }
            )
        return [row for row in rows if row["context_text"]]

    def _replace_references(
        self, paper_id: str, rows: list[dict[str, Any]]
    ) -> list[PaperReference]:
        self.db.execute(delete(CitationContext).where(CitationContext.paper_id == paper_id))
        self.db.execute(delete(PaperReference).where(PaperReference.paper_id == paper_id))
        references = []
        for row in rows:
            reference = PaperReference(
                reference_id=f"{paper_id}_ref_{row['ordinal']}",
                paper_id=paper_id,
                ordinal=row["ordinal"],
                raw_text=row["raw_text"],
                title=row["title"],
                authors=row["authors"] or None,
                year=row["year"],
                venue=row["venue"],
                doi=row["doi"],
                url=row["url"],
                grobid_bibl_id=row["grobid_bibl_id"],
                confidence=row["confidence"],
                reference_metadata=row["metadata"],
            )
            self.db.add(reference)
            references.append(reference)
        self.db.flush()
        return references

    def _replace_contexts(
        self, paper_id: str, rows: list[dict[str, Any]], references: list[PaperReference]
    ) -> list[CitationContext]:
        by_bibl = {
            item.grobid_bibl_id: item
            for item in references
            if item.grobid_bibl_id
        }
        evidence = self.db.scalars(
            select(EvidenceUnit)
            .where(EvidenceUnit.paper_id == paper_id, EvidenceUnit.modality == "text")
            .order_by(EvidenceUnit.evidence_id)
        ).all()
        contexts = []
        for index, row in enumerate(rows, 1):
            match, method, score = self._match_evidence(row["context_text"], evidence)
            reference = by_bibl.get(row["grobid_bibl_id"])
            metadata = dict(row["metadata"])
            metadata.update(
                {
                    "marker": row["marker"],
                    "grobid_bibl_id": row["grobid_bibl_id"],
                    "reference_ordinal": reference.ordinal if reference is not None else None,
                    "reference_id": reference.reference_id if reference is not None else None,
                    "matched_evidence_id": match.evidence_id if match is not None else None,
                    "alignment_method": method,
                    "alignment_score": score,
                }
            )
            context = CitationContext(
                context_id=f"{paper_id}_ctx_{index}",
                paper_id=paper_id,
                reference_id=reference.reference_id if reference is not None else None,
                evidence_id=match.evidence_id if match is not None else None,
                page=match.page if match is not None else None,
                section=row["section"] or (match.section if match is not None else None),
                marker=row["marker"],
                context_text=row["context_text"],
                context_metadata=metadata,
            )
            self.db.add(context)
            contexts.append(context)
        return contexts

    def _match_evidence(
        self, context: str, evidence: list[EvidenceUnit]
    ) -> tuple[EvidenceUnit | None, str | None, float]:
        context_norm = self._norm(context)
        if len(context_norm) < 20:
            return None, None, 0.0
        best = None
        best_score = 0.0
        context_terms = set(context_norm.split())
        for item in evidence:
            text_norm = self._norm(item.content)
            if not text_norm:
                continue
            if text_norm == context_norm:
                return item, "exact", 1.0
            if text_norm in context_norm or context_norm in text_norm:
                return item, "substring", 1.0
            terms = set(text_norm.split())
            score = len(context_terms & terms) / max(1, min(len(context_terms), len(terms)))
            if score > best_score:
                best = item
                best_score = score
        return (best, "token_overlap", best_score) if best_score >= 0.55 else (None, None, 0.0)

    def _authors(self, node: ET.Element | None) -> list[dict[str, str]]:
        if node is None:
            return []
        rows = []
        for author in node.findall("tei:author", TEI_NS):
            name = self._text(author.find("tei:persName", TEI_NS)) or self._text(author)
            if name:
                rows.append({"name": name})
        return rows

    def _idno(self, node: ET.Element, id_type: str) -> str | None:
        for idno in node.findall(".//tei:idno", TEI_NS):
            if (idno.attrib.get("type") or "").lower() == id_type.lower():
                return self._text(idno)
        return None

    def _url(self, node: ET.Element) -> str | None:
        for item in node.findall(".//tei:ptr", TEI_NS) + node.findall(".//tei:ref", TEI_NS):
            target = item.attrib.get("target")
            if target and target.startswith(("http://", "https://")):
                return target
        return None

    def _year(self, node: ET.Element | None) -> int | None:
        value = (node.attrib.get("when") if node is not None else None) or self._text(node)
        match = re.search(r"(19|20)\d{2}", value or "")
        return int(match.group(0)) if match else None

    def _section(self, node: ET.Element, parent: dict[ET.Element, ET.Element]) -> str | None:
        current = parent.get(node)
        while current is not None:
            head = current.find("tei:head", TEI_NS)
            if head is not None:
                return self._text(head)
            current = parent.get(current)
        return None

    def _section_type(self, title: str | None) -> str:
        normalized = self._norm_heading(title)
        for section_type, aliases in SECTION_ALIASES.items():
            if normalized in aliases:
                return section_type
        return normalized.replace(" ", "_")[:80] or "unknown"

    def _section_path_key(
        self, part: str, section_type: str, ordinal: int, title: str | None
    ) -> str:
        slug = self._norm_heading(title).replace(" ", "-") or "untitled"
        return f"{part}/{section_type}/{ordinal:03d}/{slug}"

    def _norm_heading(self, text: str | None) -> str:
        clean = re.sub(r"\s+", " ", text or "").strip().lower()
        clean = re.sub(r"^(\d+(\.\d+)*|[ivxlcdm]+|[a-z])[\s.)-]+", "", clean)
        clean = re.sub(r"[^a-z0-9\u4e00-\u9fff ]+", " ", clean)
        return re.sub(r"\s+", " ", clean).strip()

    def _ancestor(
        self, node: ET.Element, parent: dict[ET.Element, ET.Element], names: set[str]
    ) -> ET.Element | None:
        current = parent.get(node)
        while current is not None:
            if current.tag.rsplit("}", 1)[-1] in names:
                return current
            current = parent.get(current)
        return None

    def _text(self, node: ET.Element | None) -> str | None:
        if node is None:
            return None
        text = " ".join(part.strip() for part in node.itertext() if part.strip())
        return re.sub(r"\s+", " ", text).strip() or None

    def _norm(self, value: str | None) -> str:
        return re.sub(r"\s+", " ", (value or "").lower()).strip()

    def _float(self, value: str | None) -> float | None:
        try:
            return float(value) if value is not None else None
        except ValueError:
            return None

    def _coords(self, value: str | None) -> list[dict[str, Any]]:
        if not value:
            return []
        rows = []
        for item in value.split(";"):
            parts = [part.strip() for part in item.split(",") if part.strip()]
            if len(parts) != 5:
                continue
            try:
                page = int(float(parts[0]))
                x, y, width, height = [float(part) for part in parts[1:]]
            except ValueError:
                continue
            rows.append(
                {
                    "page": page,
                    "bbox": [x, y, x + width, y + height],
                    "bbox_format": "grobid_pdf",
                }
            )
        return rows

    def _write_manifest(self, paper: Paper, parsed_dir: Path) -> Path:
        return write_artifact_manifest(
            parsed_dir,
            paper.paper_id,
            paper.pdf_sha256 or (paper.paper_metadata or {}).get("pdf_sha256"),
            {
                "mineru": {"enabled": True},
                "grobid": {
                    "enabled": True,
                    "version": None,
                    "base_url": self.settings.grobid_base_url,
                },
            },
        )

    def _update_parse_quality(self, paper: Paper, manifest_path: Path) -> None:
        metadata = dict(paper.paper_metadata or {})
        parse_quality = dict(metadata.get("parse_quality") or {})
        parse_quality.update(
            {
                "structure_quality": "grobid_fused",
                "parser_versions": {
                    **dict(parse_quality.get("parser_versions") or {}),
                    "grobid": None,
                },
            }
        )
        metadata["parse_quality"] = parse_quality
        metadata["artifact_manifest_path"] = str(manifest_path)
        paper.paper_metadata = metadata
