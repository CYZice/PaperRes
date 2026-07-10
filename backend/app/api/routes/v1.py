from hashlib import sha256
from math import ceil
from pathlib import Path
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import get_db
from app.models.evidence_representation import EvidenceRepresentation
from app.models.evidence_unit import EvidenceUnit
from app.models.ingestion_task import IngestionTask
from app.models.paper import Paper
from app.models.paper_content import PaperContent
from app.models.paper_reference import PaperReference
from app.models.resource_asset import ResourceAsset
from app.schemas.evidence import EvidenceSearchRequest as InternalEvidenceSearchRequest
from app.schemas.references import ReferenceFormatRequest
from app.schemas.v1 import (
    AssetCounts, AssetRef, Capabilities, EvidenceCitation, EvidenceContent, EvidenceHit,
    EvidenceSearchRequest, PageResponse, Pagination, PaperQuality, PaperRef,
    PaperSearchRequest, PaperSummary, ProcessingStatus, RepresentationRef, SourceLocation,
    TaskResponse,
)
from app.services.embedding_index_service import EmbeddingIndexService
from app.services.enrichment_service import EnrichmentService
from app.services.evidence_builder import EvidenceBuilderService
from app.services.ingestion_service import IngestionService
from app.services.mineru_service import MinerUService
from app.services.reference_format_service import ReferenceFormatService
from app.services.retrieval_service import RetrievalService
from app.services.grobid_service import GrobidService

router = APIRouter(prefix="/api/v1", tags=["v1"])


def _request_id(request: Request) -> str:
    return request.headers.get("x-request-id") or f"req_{uuid.uuid4().hex[:12]}"


def _error(code: str, message: str, request_id: str, status_code: int, **details):
    return JSONResponse(
        status_code=status_code,
        headers={"X-Request-ID": request_id},
        content={"error": {"code": code, "message": message, "details": details, "request_id": request_id}},
    )


def _page(page: int, page_size: int, total: int) -> Pagination:
    total_pages = ceil(total / page_size) if total else 0
    return Pagination(
        page=page, page_size=page_size, total=total, total_pages=total_pages,
        has_next=page < total_pages, has_prev=page > 1,
    )


def _location(item: EvidenceUnit | ResourceAsset) -> SourceLocation | None:
    page = getattr(item, "page", None) or getattr(item, "source_page", None)
    bbox = getattr(item, "bbox", None) or getattr(item, "bbox_normalized", None)
    if page is None and not bbox:
        return None
    return SourceLocation(
        page=page, bbox=bbox, coordinate_space="normalized" if bbox else None,
        char_start=getattr(item, "char_start", None), char_end=getattr(item, "char_end", None),
        section_title=getattr(item, "section", None), section_type=getattr(item, "section_type", None),
    )


def _paper_ref(paper: Paper) -> PaperRef:
    return PaperRef(
        paper_id=paper.paper_id, title=paper.title, year=paper.year, doi=paper.doi,
        arxiv_id=paper.arxiv_id, venue=paper.venue, publication_type=paper.publication_type,
        language=paper.language,
    )


def _assets(db: Session, paper_id: str, evidence_id: str | None = None) -> list[AssetRef]:
    statement = select(ResourceAsset).where(ResourceAsset.paper_id == paper_id)
    if evidence_id:
        statement = statement.where(ResourceAsset.evidence_id == evidence_id)
    return [
        AssetRef(
            asset_id=item.asset_id, asset_type=item.asset_type, mime_type=item.mime_type,
            caption=(item.content_text or None), location=_location(item),
        )
        for item in db.scalars(statement).all()
    ]


def _paper_summary(db: Session, paper: Paper) -> PaperSummary:
    assets = _assets(db, paper.paper_id)
    counts = AssetCounts()
    for asset in assets:
        if asset.asset_type in counts.model_fields:
            setattr(counts, asset.asset_type, getattr(counts, asset.asset_type) + 1)
    fulltext = "content_ready" if db.get(PaperContent, paper.paper_id) else (
        "parsed_artifacts" if paper.parse_status == "ready" else "local_pdf" if paper.pdf_path else "missing"
    )
    processing = ProcessingStatus(
        fulltext=fulltext,
        parse={"pending": "not_started", "processing": "running", "ready": "succeeded"}.get(paper.parse_status or "", "failed" if paper.parse_status == "failed" else "not_started"),
        evidence={"pending": "not_started", "processing": "building", "ready": "ready"}.get(paper.evidence_status or "", "failed" if paper.evidence_status == "failed" else "not_started"),
        embedding={"pending": "not_started", "processing": "building", "ready": "ready"}.get(paper.embedding_status or "", "failed" if paper.embedding_status == "failed" else "not_started"),
        multimodal={"pending": "not_started", "processing": "partial", "ready": "ready", "partial": "partial"}.get(paper.multimodal_status or "", "failed" if paper.multimodal_status == "failed" else "not_started"),
    )
    capabilities = Capabilities(
        has_fulltext=fulltext == "content_ready", can_read_content=fulltext == "content_ready",
        can_search_evidence=processing.evidence == "ready", can_download_pdf=counts.pdf > 0,
        has_assets=any(getattr(counts, key) for key in ("figure", "table", "formula", "image", "attachment")),
        ai_ready=processing.evidence == "ready" and processing.embedding == "ready",
    )
    quality = PaperQuality(score={"good": 0.9, "suspicious": 0.5, "failed": 0.0}.get(paper.paper_quality or "", None))
    return PaperSummary(
        **_paper_ref(paper).model_dump(), authors=paper.authors, abstract=paper.abstract,
        keywords=paper.keywords, source_provenance=paper.source_provenance,
        source_url=paper.source_url, processing_status=processing, capabilities=capabilities,
        asset_counts=counts, paper_quality=quality,
    )


def _hit(db: Session, item, score: float | None = None) -> EvidenceHit:
    evidence = db.get(EvidenceUnit, item.evidence_id if hasattr(item, "evidence_id") else item)
    paper = db.get(Paper, evidence.paper_id)
    representation = next(
        iter(db.scalars(select(EvidenceRepresentation).where(
            EvidenceRepresentation.evidence_id == evidence.evidence_id,
            EvidenceRepresentation.is_active.is_(True),
        )).all()),
        None,
    )
    quote = (evidence.content or "").strip()
    return EvidenceHit(
        evidence_id=evidence.evidence_id,
        representation=RepresentationRef(
            representation_id=representation.representation_id if representation else None,
            type=representation.repr_type if representation else "raw",
        ),
        paper=_paper_ref(paper), content=EvidenceContent(snippet=quote[:320], quote=quote[:1200]),
        location=_location(evidence), modality=evidence.modality, block_type=evidence.block_type,
        score=score, assets=_assets(db, evidence.paper_id, evidence.evidence_id),
    )


@router.get("/papers/meta-catalog")
def meta_catalog(request: Request, include_sample_values: bool = False):
    fields = [
        {"name": "year", "type": "integer", "filterable": True, "sortable": True, "searchable": False, "operators": ["eq", "gte", "lte"]},
        {"name": "venue", "type": "string", "filterable": True, "sortable": False, "searchable": True, "operators": ["eq", "in", "match_phrase"]},
        {"name": "doi", "type": "string", "filterable": True, "sortable": False, "searchable": True, "operators": ["eq"]},
        {"name": "language", "type": "enum", "filterable": True, "sortable": False, "searchable": False, "operators": ["eq", "in"]},
        {"name": "publication_type", "type": "enum", "filterable": True, "sortable": False, "searchable": False, "operators": ["eq", "in"]},
        {"name": "has_fulltext", "type": "boolean", "filterable": True, "sortable": False, "searchable": False, "operators": ["eq"]},
        {"name": "ai_ready", "type": "boolean", "filterable": True, "sortable": False, "searchable": False, "operators": ["eq"]},
    ]
    return JSONResponse(
        content={"fields": fields, "default_fields": ["paper_id", "title", "authors", "year", "doi", "venue", "abstract", "publication_type", "language", "keywords", "processing_status", "capabilities", "asset_counts"], "sort_fields": ["year", "created_at", "updated_at", "paper_quality.score"], "default_sort": {"field": "year", "order": "desc"}},
        headers={"X-Request-ID": _request_id(request)},
    )


@router.post("/papers/search")
def search_papers(body: PaperSearchRequest, request: Request, db: Session = Depends(get_db)):
    statement = select(Paper)
    count = select(func.count(Paper.paper_id))
    predicates = []
    if body.query:
        pattern = f"%{body.query.strip()}%"
        predicates.append(or_(Paper.title.ilike(pattern), Paper.abstract.ilike(pattern), Paper.doi.ilike(pattern), Paper.venue.ilike(pattern)))
    if body.filters.year:
        if body.filters.year.gte is not None: predicates.append(Paper.year >= body.filters.year.gte)
        if body.filters.year.lte is not None: predicates.append(Paper.year <= body.filters.year.lte)
    if body.filters.venue: predicates.append(Paper.venue.in_(body.filters.venue))
    if body.filters.doi: predicates.append(Paper.doi == body.filters.doi)
    if body.filters.language: predicates.append(Paper.language.in_(body.filters.language))
    if body.filters.publication_type: predicates.append(Paper.publication_type.in_(body.filters.publication_type))
    for predicate in predicates:
        statement = statement.where(predicate); count = count.where(predicate)
    if body.sort.field == "year":
        statement = statement.order_by(Paper.year.desc().nullslast() if body.sort.order == "desc" else Paper.year.asc().nullsfirst())
    elif body.sort.field == "created_at":
        statement = statement.order_by(Paper.created_at.desc() if body.sort.order == "desc" else Paper.created_at.asc())
    else:
        statement = statement.order_by(Paper.updated_at.desc() if body.sort.order == "desc" else Paper.updated_at.asc())
    total = db.scalar(count) or 0
    papers = db.scalars(statement.offset((body.page - 1) * body.page_size).limit(body.page_size)).all()
    items = [_paper_summary(db, paper).model_dump() for paper in papers]
    if body.filters.has_fulltext is not None or body.filters.ai_ready is not None:
        items = [item for item in items if (body.filters.has_fulltext is None or item["capabilities"]["has_fulltext"] == body.filters.has_fulltext) and (body.filters.ai_ready is None or item["capabilities"]["ai_ready"] == body.filters.ai_ready)]
        total = len(items)
    return JSONResponse(content={"items": items, "pagination": _page(body.page, body.page_size, total).model_dump()}, headers={"X-Request-ID": _request_id(request)})


@router.post("/papers", status_code=status.HTTP_201_CREATED)
def ingest_paper(
    request: Request,
    file: UploadFile = File(),
    title: str | None = Form(default=None),
    db: Session = Depends(get_db),
):
    result = IngestionService(db, get_settings().storage_root, get_settings().max_upload_bytes).ingest_uploaded_pdf(file, title)
    paper = db.get(Paper, result.paper_id)
    existing = db.scalar(select(ResourceAsset).where(ResourceAsset.paper_id == paper.paper_id, ResourceAsset.asset_type == "pdf").limit(1))
    if existing is None:
        db.add(ResourceAsset(
            asset_id=f"asset_pdf_{paper.paper_id}", paper_id=paper.paper_id, asset_type="pdf",
            variant="original", mime_type="application/pdf", relative_path=paper.pdf_path,
            file_name=f"{paper.paper_id}.pdf",
        ))
        db.commit()
    return JSONResponse(status_code=201, headers={"X-Request-ID": _request_id(request)}, content={"paper_id": result.paper_id, "task_id": result.task_id})


@router.get("/papers/{paper_id}", response_model=PaperSummary)
def get_paper(paper_id: str, request: Request, db: Session = Depends(get_db)):
    paper = db.get(Paper, paper_id)
    if paper is None:
        return _error("PAPER_NOT_FOUND", "Paper not found.", _request_id(request), 404, paper_id=paper_id)
    return JSONResponse(content=_paper_summary(db, paper).model_dump(), headers={"X-Request-ID": _request_id(request)})


@router.get("/papers/{paper_id}/content")
def get_content(paper_id: str, request: Request, offset: int = 0, limit: int = 2000, db: Session = Depends(get_db)):
    request_id = _request_id(request)
    if offset < 0 or not 1 <= limit <= 10000:
        return _error("INVALID_ARGUMENT", "offset and limit are invalid.", request_id, 400)
    paper = db.get(Paper, paper_id)
    content = db.get(PaperContent, paper_id)
    if paper is None:
        return _error("PAPER_NOT_FOUND", "Paper not found.", request_id, 404, paper_id=paper_id)
    if content is None:
        return _error("CONTENT_NOT_READY", "Paper content is not ready.", request_id, 409, paper_id=paper_id, fulltext_status="local_pdf" if paper.pdf_path else "missing")
    text = content.text[offset:offset + limit]
    end = offset + len(text)
    return JSONResponse(content={"paper": _paper_ref(paper).model_dump(), "content": {"text": text, "char_start": offset, "char_end": end, "chars_returned": len(text), "next_offset": end if end < content.char_length else None, "more": end < content.char_length}}, headers={"X-Request-ID": request_id})


@router.get("/papers/{paper_id}/evidence")
def list_evidence(paper_id: str, request: Request, modality: str | None = None, block_type: str | None = None, section_type: str | None = None, page: int = 1, page_size: int = 20, db: Session = Depends(get_db)):
    request_id = _request_id(request)
    if page < 1 or not 1 <= page_size <= 100:
        return _error("INVALID_ARGUMENT", "page and page_size are invalid.", request_id, 400)
    if db.get(Paper, paper_id) is None:
        return _error("PAPER_NOT_FOUND", "Paper not found.", request_id, 404, paper_id=paper_id)
    statement = select(EvidenceUnit).where(EvidenceUnit.paper_id == paper_id)
    count = select(func.count(EvidenceUnit.evidence_id)).where(EvidenceUnit.paper_id == paper_id)
    for column, value in ((EvidenceUnit.modality, modality), (EvidenceUnit.block_type, block_type), (EvidenceUnit.section_type, section_type)):
        if value:
            statement = statement.where(column == value); count = count.where(column == value)
    total = db.scalar(count) or 0
    rows = db.scalars(statement.order_by(EvidenceUnit.block_order, EvidenceUnit.evidence_id).offset((page - 1) * page_size).limit(page_size)).all()
    return JSONResponse(content={"items": [_hit(db, item).model_dump() for item in rows], "pagination": _page(page, page_size, total).model_dump()}, headers={"X-Request-ID": request_id})


@router.get("/papers/{paper_id}/assets")
def list_assets(paper_id: str, request: Request, asset_types: str | None = None, page: int = 1, page_size: int = 20, db: Session = Depends(get_db)):
    request_id = _request_id(request)
    if db.get(Paper, paper_id) is None:
        return _error("PAPER_NOT_FOUND", "Paper not found.", request_id, 404, paper_id=paper_id)
    statement = select(ResourceAsset).where(ResourceAsset.paper_id == paper_id)
    if asset_types:
        statement = statement.where(ResourceAsset.asset_type.in_([value.strip() for value in asset_types.split(",") if value.strip()]))
    rows = db.scalars(statement.order_by(ResourceAsset.asset_id)).all()
    items = [AssetRef(asset_id=row.asset_id, asset_type=row.asset_type, mime_type=row.mime_type, caption=row.content_text, location=_location(row)).model_dump() for row in rows]
    start = (page - 1) * page_size
    return JSONResponse(content={"items": items[start:start + page_size], "pagination": _page(page, page_size, len(items)).model_dump()}, headers={"X-Request-ID": request_id})


@router.post("/evidence/search")
def search_evidence(body: EvidenceSearchRequest, request: Request, db: Session = Depends(get_db)):
    request_id = _request_id(request)
    try:
        internal = RetrievalService(db, get_settings()).search(InternalEvidenceSearchRequest(query=body.query, top_k=body.top_k))
    except Exception as exc:
        return _error("BACKEND_UNAVAILABLE", str(exc), request_id, 503)
    rows = []
    for result in internal.evidence:
        evidence = db.get(EvidenceUnit, result.evidence_id)
        if evidence is None:
            continue
        if body.filters.paper_ids and evidence.paper_id not in body.filters.paper_ids: continue
        if body.filters.modality and evidence.modality not in body.filters.modality: continue
        if body.filters.block_type and evidence.block_type not in body.filters.block_type: continue
        if body.filters.section_type and evidence.section_type not in body.filters.section_type: continue
        rows.append(_hit(db, evidence, result.score).model_dump())
    start = (body.page - 1) * body.page_size
    return JSONResponse(content={"items": rows[start:start + body.page_size], "pagination": _page(body.page, body.page_size, len(rows)).model_dump()}, headers={"X-Request-ID": request_id})


@router.get("/evidence/{evidence_id}", response_model=EvidenceHit)
def get_evidence(evidence_id: str, request: Request, db: Session = Depends(get_db)):
    evidence = db.get(EvidenceUnit, evidence_id)
    if evidence is None:
        return _error("EVIDENCE_NOT_FOUND", "Evidence not found.", _request_id(request), 404, evidence_id=evidence_id)
    return JSONResponse(content=_hit(db, evidence).model_dump(exclude={"score"}), headers={"X-Request-ID": _request_id(request)})


@router.get("/evidence/{evidence_id}/content")
def get_evidence_content(evidence_id: str, request: Request, before: int = 1200, after: int = 2400, db: Session = Depends(get_db)):
    request_id = _request_id(request)
    evidence = db.get(EvidenceUnit, evidence_id)
    if evidence is None:
        return _error("EVIDENCE_NOT_FOUND", "Evidence not found.", request_id, 404, evidence_id=evidence_id)
    content = db.get(PaperContent, evidence.paper_id)
    if content is None or evidence.char_start is None or evidence.char_end is None:
        return _error("CONTENT_NOT_READY", "Evidence content is not ready.", request_id, 409, evidence_id=evidence_id)
    start, end = max(0, evidence.char_start - before), min(content.char_length, evidence.char_end + after)
    return JSONResponse(content={"evidence_id": evidence_id, "paper": _paper_ref(db.get(Paper, evidence.paper_id)).model_dump(), "content": {"text": content.text[start:end], "evidence_char_start": evidence.char_start, "evidence_char_end": evidence.char_end, "window_char_start": start, "window_char_end": end, "more_before": start > 0, "more_after": end < content.char_length}, "location": _location(evidence).model_dump() if _location(evidence) else None, "assets": [item.model_dump() for item in _assets(db, evidence.paper_id, evidence_id)]}, headers={"X-Request-ID": request_id})


@router.get("/evidence/{evidence_id}/source")
def get_evidence_source(evidence_id: str, request: Request, db: Session = Depends(get_db)):
    evidence = db.get(EvidenceUnit, evidence_id)
    if evidence is None:
        return _error("EVIDENCE_NOT_FOUND", "Evidence not found.", _request_id(request), 404, evidence_id=evidence_id)
    paper = db.get(Paper, evidence.paper_id)
    pdf = db.scalar(select(ResourceAsset).where(ResourceAsset.paper_id == evidence.paper_id, ResourceAsset.asset_type == "pdf").limit(1))
    hit = _hit(db, evidence)
    citation = EvidenceCitation(evidence_id=evidence.evidence_id, paper=hit.paper, quote=hit.content.quote, location=hit.location, assets=hit.assets)
    return JSONResponse(content={"citation": citation.model_dump(), "pdf_asset_id": pdf.asset_id if pdf else None}, headers={"X-Request-ID": _request_id(request)})


@router.get("/assets/{asset_id}")
def get_asset(asset_id: str, request: Request, db: Session = Depends(get_db)):
    asset = db.get(ResourceAsset, asset_id)
    if asset is None:
        return _error("ASSET_NOT_FOUND", "Asset not found.", _request_id(request), 404, asset_id=asset_id)
    paper = db.get(Paper, asset.paper_id)
    return JSONResponse(content={"asset_id": asset.asset_id, "paper": _paper_ref(paper).model_dump(), "asset_type": asset.asset_type, "mime_type": asset.mime_type, "caption": asset.content_text, "location": _location(asset).model_dump() if _location(asset) else None, "created_from": "parser"}, headers={"X-Request-ID": _request_id(request)})


@router.get("/assets/{asset_id}/download")
def download_asset(asset_id: str, request: Request, db: Session = Depends(get_db)):
    asset = db.get(ResourceAsset, asset_id)
    if asset is None:
        return _error("ASSET_NOT_FOUND", "Asset not found.", _request_id(request), 404, asset_id=asset_id)
    path = Path(asset.relative_path or "")
    if not path.exists() or not path.is_file():
        return _error("ASSET_NOT_FOUND", "Asset file not found.", _request_id(request), 404, asset_id=asset_id)
    return FileResponse(path, media_type=asset.mime_type, filename=asset.file_name or asset.asset_id, headers={"X-Request-ID": _request_id(request)})


@router.get("/papers/{paper_id}/relations")
def list_relations(paper_id: str, relation: str, request: Request, page: int = 1, page_size: int = 25, db: Session = Depends(get_db)):
    request_id = _request_id(request)
    if relation not in {"references", "citations"}:
        return _error("INVALID_ARGUMENT", "relation must be references or citations.", request_id, 400)
    if db.get(Paper, paper_id) is None:
        return _error("PAPER_NOT_FOUND", "Paper not found.", request_id, 404, paper_id=paper_id)
    if relation == "references":
        rows = db.scalars(select(PaperReference).where(PaperReference.paper_id == paper_id).order_by(PaperReference.ordinal)).all()
        items = [{"relation": "references", "reference_id": row.reference_id, "raw_text": row.raw_text, "order_index": row.ordinal, "target_paper": None} for row in rows]
    else:
        items = []
    start = (page - 1) * page_size
    return JSONResponse(content={"items": items[start:start + page_size], "pagination": _page(page, page_size, len(items)).model_dump()}, headers={"X-Request-ID": request_id})


@router.get("/papers/{paper_id}/citation-contexts")
def list_citation_contexts(paper_id: str, request: Request, page: int = 1, page_size: int = 25, db: Session = Depends(get_db)):
    from app.models.citation_context import CitationContext
    request_id = _request_id(request)
    if db.get(Paper, paper_id) is None:
        return _error("PAPER_NOT_FOUND", "Paper not found.", request_id, 404, paper_id=paper_id)
    rows = db.scalars(select(CitationContext).where(CitationContext.paper_id == paper_id).order_by(CitationContext.context_id)).all()
    items = [{"citation_context_id": row.context_id, "reference_id": row.reference_id, "context": {"quote": row.context_text, "location": {"page": row.page, "section_title": row.section}}} for row in rows]
    start = (page - 1) * page_size
    return JSONResponse(content={"items": items[start:start + page_size], "pagination": _page(page, page_size, len(items)).model_dump()}, headers={"X-Request-ID": request_id})


@router.post("/bibliography/format")
def format_bibliography(body: dict, request: Request, db: Session = Depends(get_db)):
    request_id = _request_id(request)
    paper_ids, reference_ids = body.get("paper_ids", []), body.get("reference_ids", [])
    if not paper_ids and not reference_ids:
        return _error("INVALID_ARGUMENT", "paper_ids or reference_ids is required.", request_id, 400)
    style = body.get("style", "gbt7714")
    items = []
    for paper_id in paper_ids:
        paper = db.get(Paper, paper_id)
        if paper:
            formatted = ReferenceFormatService(db)._format_item(paper, style, len(items) + 1)
            items.append({"source_type": "paper", "paper_id": paper_id, "formatted": formatted})
    for reference_id in reference_ids:
        reference = db.get(PaperReference, reference_id)
        if reference:
            formatted = ReferenceFormatService(db)._format_item(reference, style, len(items) + 1)
            items.append({"source_type": "reference", "reference_id": reference_id, "formatted": formatted})
    return JSONResponse(content={"items": items, "style": style}, headers={"X-Request-ID": request_id})


def _task_response(task: IngestionTask, operation: str | None = None) -> dict:
    return TaskResponse(
        task_id=task.task_id, paper_id=task.paper_id, operation=operation or (task.stage or "ingest"),
        status={"saved": "succeeded", "parsed": "succeeded", "completed": "succeeded", "parsing": "running", "embedding": "running"}.get(task.status, task.status),
        progress=task.progress, error_message=task.error_message, created_at=task.created_at,
        updated_at=task.updated_at,
    ).model_dump(mode="json")


def _materialize_content(db: Session, paper_id: str) -> None:
    evidence = db.scalars(select(EvidenceUnit).where(EvidenceUnit.paper_id == paper_id).order_by(EvidenceUnit.block_order, EvidenceUnit.evidence_id)).all()
    parts, cursor = [], 0
    for item in evidence:
        text = (item.content or "").strip()
        if not text:
            item.char_start = None; item.char_end = None
            continue
        if parts:
            parts.append("\n\n"); cursor += 2
        item.char_start = cursor
        parts.append(text)
        cursor += len(text)
        item.char_end = cursor
        item.coordinate_space = "normalized" if item.bbox else None
    text = "".join(parts)
    content = db.get(PaperContent, paper_id)
    if content is None:
        content = PaperContent(paper_id=paper_id, text=text, content_sha256=sha256(text.encode()).hexdigest(), char_length=len(text))
        db.add(content)
    else:
        content.text, content.content_sha256, content.char_length = text, sha256(text.encode()).hexdigest(), len(text)
    db.commit()


@router.post("/papers/{paper_id}/operations/{operation}")
def run_operation(paper_id: str, operation: str, body: dict, request: Request, db: Session = Depends(get_db)):
    request_id = _request_id(request)
    paper = db.get(Paper, paper_id)
    if paper is None:
        return _error("PAPER_NOT_FOUND", "Paper not found.", request_id, 404, paper_id=paper_id)
    if operation not in {"parse", "build_evidence", "embed", "structure", "multimodal"}:
        return _error("INVALID_ARGUMENT", "Unknown operation.", request_id, 400, operation=operation)
    try:
        if operation == "parse":
            response = MinerUService(db, get_settings()).submit_parse(paper, force=bool(body.get("force")))
            task = db.get(IngestionTask, response.task_id)
        elif operation == "build_evidence":
            EvidenceBuilderService(db, get_settings()).build_for_paper(paper)
            _materialize_content(db, paper_id)
            task = db.scalar(select(IngestionTask).where(IngestionTask.paper_id == paper_id).order_by(IngestionTask.updated_at.desc()).limit(1))
        elif operation == "embed":
            EmbeddingIndexService(db, get_settings()).build_for_paper(paper, force_rebuild=bool(body.get("force")))
            task = db.scalar(select(IngestionTask).where(IngestionTask.paper_id == paper_id).order_by(IngestionTask.updated_at.desc()).limit(1))
        elif operation == "structure":
            GrobidService(db, get_settings()).enrich(paper)
            task = db.scalar(select(IngestionTask).where(IngestionTask.paper_id == paper_id).order_by(IngestionTask.updated_at.desc()).limit(1))
        else:
            EnrichmentService(db, get_settings()).enrich_paper(paper)
            task = db.scalar(select(IngestionTask).where(IngestionTask.paper_id == paper_id).order_by(IngestionTask.updated_at.desc()).limit(1))
    except Exception as exc:
        return _error("OPERATION_NOT_ALLOWED", str(exc), request_id, 409, paper_id=paper_id, operation=operation)
    if task is None:
        return _error("INTERNAL_ERROR", "Operation did not create a task.", request_id, 500)
    return JSONResponse(content=_task_response(task, operation), headers={"X-Request-ID": request_id})


@router.get("/tasks/{task_id}")
def get_task(task_id: str, request: Request, db: Session = Depends(get_db)):
    task = db.get(IngestionTask, task_id)
    if task is None:
        return _error("TASK_NOT_FOUND", "Task not found.", _request_id(request), 404, task_id=task_id)
    return JSONResponse(content=_task_response(task), headers={"X-Request-ID": _request_id(request)})


@router.post("/tasks/{task_id}/refresh")
def refresh_task(task_id: str, request: Request, db: Session = Depends(get_db)):
    task = db.get(IngestionTask, task_id)
    if task is None:
        return _error("TASK_NOT_FOUND", "Task not found.", _request_id(request), 404, task_id=task_id)
    paper = db.get(Paper, task.paper_id) if task.paper_id else None
    if task.status == "parsing" and paper is not None:
        try:
            MinerUService(db, get_settings()).poll_parse(paper)
        except Exception as exc:
            return _error("BACKEND_UNAVAILABLE", str(exc), _request_id(request), 503)
    return JSONResponse(content=_task_response(task, "parse"), headers={"X-Request-ID": _request_id(request)})


@router.post("/evidence/packs")
def build_pack(body: dict, request: Request, db: Session = Depends(get_db)):
    question = str(body.get("question") or "").strip()
    if not question:
        return _error("INVALID_ARGUMENT", "question is required.", _request_id(request), 400)
    results = RetrievalService(db, get_settings()).search(InternalEvidenceSearchRequest(query=question, top_k=min(int(body.get("top_k", 8)), 50)))
    items = []
    for result in results.evidence:
        hit = _hit(db, result, result.score)
        citation = EvidenceCitation(evidence_id=hit.evidence_id, paper=hit.paper, quote=hit.content.quote, location=hit.location, assets=hit.assets)
        items.append({"evidence_id": hit.evidence_id, "support_type": "supporting", "confidence": result.score, "citation": citation.model_dump()})
    return JSONResponse(content={"pack_id": f"pack_{uuid.uuid4().hex[:12]}", "question": question, "items": items}, headers={"X-Request-ID": _request_id(request)})


@router.post("/citations/ground")
def ground_citations(body: dict, request: Request, db: Session = Depends(get_db)):
    claims = body.get("claims") or []
    if not isinstance(claims, list) or not claims:
        return _error("INVALID_ARGUMENT", "claims is required.", _request_id(request), 400)
    items = []
    for index, claim in enumerate(claims, 1):
        text = str(claim.get("text") if isinstance(claim, dict) else claim).strip()
        claim_id = str(claim.get("claim_id") if isinstance(claim, dict) else f"claim_{index}")
        results = RetrievalService(db, get_settings()).search(InternalEvidenceSearchRequest(query=text, top_k=min(int(body.get("top_k", 5)), 20)))
        citations = []
        for result in results.evidence:
            hit = _hit(db, result, result.score)
            citations.append(EvidenceCitation(evidence_id=hit.evidence_id, paper=hit.paper, quote=hit.content.quote, location=hit.location, assets=hit.assets).model_dump())
        items.append({"claim_id": claim_id, "status": "supported" if citations else "insufficient_evidence", "confidence": citations[0] and results.evidence[0].score if citations else 0.0, "citations": citations})
    return JSONResponse(content={"items": items}, headers={"X-Request-ID": _request_id(request)})
