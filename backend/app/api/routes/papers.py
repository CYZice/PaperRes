import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import get_db
from app.models.citation_context import CitationContext
from app.models.evidence_unit import EvidenceUnit
from app.models.paper import Paper
from app.models.paper_reference import PaperReference
from app.schemas.agent import (
    PaperMetaSearchRequest,
    PaperMetaSearchResponse,
    PaperOffsetContentResponse,
    PaperResourceListResponse,
)
from app.schemas.common import NotImplementedResponse
from app.schemas.evidence import (
    EvidenceBuildResponse,
    EvidenceEmbeddingBuildResponse,
    PaperEvidenceListResponse,
)
from app.schemas.papers import PaperDetailResponse, PaperIngestResponse, PaperParseResponse
from app.schemas.structure import (
    CitationContextListResponse,
    CitationContextResponse,
    MultimodalEnrichResponse,
    PaperReferenceListResponse,
    PaperReferenceResponse,
    PaperStructureEnrichResponse,
)
from app.services.embedding_index_service import EmbeddingIndexError, EmbeddingIndexService
from app.services.enrichment_service import EnrichmentService
from app.services.evidence_builder import EvidenceBuildError, EvidenceBuilderService
from app.services.evidence_context_builder import EvidenceContextBuilder
from app.services.grobid_service import GrobidConfigError, GrobidRequestError, GrobidService
from app.services.ingestion_service import IngestionService
from app.services.mineru_service import MinerUConfigError, MinerURequestError, MinerUService
from app.services.model_gateway import ModelGatewayConfigError, ModelGatewayRequestError
from app.services.paper_agent_service import PaperAgentService

router = APIRouter(prefix="/papers", tags=["papers"])
v1_router = APIRouter(prefix="/api/v1/papers", tags=["agent-papers"])


def _request_id(request: Request) -> str:
    return request.headers.get("x-request-id") or f"req_{uuid.uuid4().hex[:12]}"


def _error(status_code: int, code: str, message: str, request_id: str, details: dict | None = None):
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "code": code,
                "message": message,
                "details": details or {},
                "request_id": request_id,
            }
        },
    )


@router.post("/ingest", response_model=PaperIngestResponse, status_code=status.HTTP_201_CREATED)
def ingest_paper(
    file: Annotated[UploadFile, File()],
    db: Annotated[Session, Depends(get_db)],
    title: Annotated[str | None, Form()] = None,
) -> PaperIngestResponse:
    settings = get_settings()
    service = IngestionService(db, settings.storage_root, settings.max_upload_bytes)
    try:
        return service.ingest_uploaded_pdf(file, title=title)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/batch_ingest", status_code=status.HTTP_501_NOT_IMPLEMENTED)
def batch_ingest_papers() -> NotImplementedResponse:
    return NotImplementedResponse(
        detail="Batch ingestion will be implemented after single PDF ingestion."
    )


@router.post("/meta_search", include_in_schema=False)
def old_meta_search_removed():
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="Use /api/v1/papers/meta_search.",
    )


@v1_router.post("/meta_search", response_model=PaperMetaSearchResponse)
def meta_search_papers(
    request: PaperMetaSearchRequest,
    http_request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> PaperMetaSearchResponse:
    return PaperAgentService(db).meta_search(request, request_id=_request_id(http_request))


@router.post("/{paper_id}/parse", response_model=PaperParseResponse)
def parse_paper(
    paper_id: str, db: Annotated[Session, Depends(get_db)], force: bool = False
) -> PaperParseResponse:
    paper = db.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Paper not found.")

    service = MinerUService(db, get_settings())
    try:
        return service.submit_parse(paper, force=force)
    except MinerUConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except MinerURequestError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@router.post("/{paper_id}/parse/poll", response_model=PaperParseResponse)
def poll_paper_parse(
    paper_id: str, db: Annotated[Session, Depends(get_db)]
) -> PaperParseResponse:
    paper = db.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Paper not found.")

    service = MinerUService(db, get_settings())
    try:
        return service.poll_parse(paper)
    except MinerUConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except MinerURequestError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@router.post("/{paper_id}/evidence/build", response_model=EvidenceBuildResponse)
def build_paper_evidence(
    paper_id: str, db: Annotated[Session, Depends(get_db)]
) -> EvidenceBuildResponse:
    paper = db.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Paper not found.")

    try:
        return EvidenceBuilderService(db, get_settings()).build_for_paper(paper)
    except EvidenceBuildError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/{paper_id}/embeddings/build", response_model=EvidenceEmbeddingBuildResponse)
def build_paper_embeddings(
    paper_id: str,
    db: Annotated[Session, Depends(get_db)],
    force_rebuild: bool = False,
) -> EvidenceEmbeddingBuildResponse:
    paper = db.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Paper not found.")

    try:
        return EmbeddingIndexService(db, get_settings()).build_for_paper(
            paper, force_rebuild=force_rebuild
        )
    except ModelGatewayConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except ModelGatewayRequestError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    except EmbeddingIndexError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/{paper_id}/structure/enrich", response_model=PaperStructureEnrichResponse)
def enrich_paper_structure(
    paper_id: str, db: Annotated[Session, Depends(get_db)]
) -> PaperStructureEnrichResponse:
    paper = db.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Paper not found.")
    try:
        return GrobidService(db, get_settings()).enrich(paper)
    except GrobidConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except GrobidRequestError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@router.post("/{paper_id}/enrich_multimodal", response_model=MultimodalEnrichResponse)
def enrich_paper_multimodal(
    paper_id: str,
    db: Annotated[Session, Depends(get_db)],
    reembed: bool = False,
    batch_size: int | None = None,
    resume: bool = True,
    reembed_changed: bool = False,
) -> MultimodalEnrichResponse:
    paper = db.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Paper not found.")
    try:
        return EnrichmentService(db, get_settings()).enrich_paper(
            paper,
            reembed=reembed,
            batch_size=batch_size,
            resume=resume,
            reembed_changed=reembed_changed,
        )
    except ModelGatewayConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except ModelGatewayRequestError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@router.post("/{paper_id}/build_context")
def build_paper_context(paper_id: str, db: Annotated[Session, Depends(get_db)]):
    if db.get(Paper, paper_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Paper not found.")
    return EvidenceContextBuilder(db).build_for_paper(paper_id)


@router.get("/{paper_id}/references", response_model=PaperReferenceListResponse)
def list_paper_references(
    paper_id: str, db: Annotated[Session, Depends(get_db)]
) -> PaperReferenceListResponse:
    if db.get(Paper, paper_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Paper not found.")
    rows = db.scalars(
        select(PaperReference)
        .where(PaperReference.paper_id == paper_id)
        .order_by(PaperReference.ordinal)
    ).all()
    return PaperReferenceListResponse(
        paper_id=paper_id, references=[_reference_response(item) for item in rows]
    )


@router.get("/{paper_id}/citation_contexts", response_model=CitationContextListResponse)
def list_paper_citation_contexts(
    paper_id: str, db: Annotated[Session, Depends(get_db)]
) -> CitationContextListResponse:
    if db.get(Paper, paper_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Paper not found.")
    rows = db.scalars(
        select(CitationContext)
        .where(CitationContext.paper_id == paper_id)
        .order_by(CitationContext.context_id)
    ).all()
    return CitationContextListResponse(
        paper_id=paper_id, citation_contexts=[_context_response(item) for item in rows]
    )


@router.get("/{paper_id}/evidence", response_model=PaperEvidenceListResponse)
def list_paper_evidence(
    paper_id: str,
    db: Annotated[Session, Depends(get_db)],
    limit: int = 50,
    offset: int = 0,
) -> PaperEvidenceListResponse:
    if limit < 1 or limit > 200:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="limit must be 1-200.")
    if offset < 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="offset must be >= 0.")
    if db.get(Paper, paper_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Paper not found.")

    total = EvidenceBuilderService(db, get_settings()).count_for_paper(paper_id)
    evidence = db.scalars(
        select(EvidenceUnit)
        .where(EvidenceUnit.paper_id == paper_id)
        .order_by(EvidenceUnit.evidence_id)
        .limit(limit)
        .offset(offset)
    ).all()
    return PaperEvidenceListResponse(
        paper_id=paper_id,
        total=total,
        limit=limit,
        offset=offset,
        evidence=[_evidence_response(item) for item in evidence],
    )


@v1_router.get("/{paper_id}/content", response_model=PaperOffsetContentResponse)
def get_paper_offset_content(
    paper_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    offset: int = 0,
    limit: int = 2000,
) -> PaperOffsetContentResponse:
    request_id = _request_id(request)
    if offset < 0:
        return _error(
            status.HTTP_400_BAD_REQUEST, "BAD_REQUEST", "offset must be >= 0.", request_id
        )
    if limit < 1 or limit > 20000:
        return _error(
            status.HTTP_400_BAD_REQUEST,
            "BAD_REQUEST",
            "limit must be 1-20000.",
            request_id,
        )
    try:
        return PaperAgentService(db).offset_content(paper_id, offset, limit, request_id)
    except ValueError as exc:
        return _error(status.HTTP_404_NOT_FOUND, "PAPER_NOT_FOUND", str(exc), request_id)


@v1_router.get("/{paper_id}/figures", response_model=PaperResourceListResponse)
def list_paper_figures(
    paper_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> PaperResourceListResponse:
    request_id = _request_id(request)
    try:
        return PaperAgentService(db).resources(paper_id, "figures", request_id)
    except ValueError as exc:
        return _error(status.HTTP_404_NOT_FOUND, "PAPER_NOT_FOUND", str(exc), request_id)


@v1_router.get("/{paper_id}/tables", response_model=PaperResourceListResponse)
def list_paper_tables(
    paper_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> PaperResourceListResponse:
    request_id = _request_id(request)
    try:
        return PaperAgentService(db).resources(paper_id, "tables", request_id)
    except ValueError as exc:
        return _error(status.HTTP_404_NOT_FOUND, "PAPER_NOT_FOUND", str(exc), request_id)


@v1_router.get("/{paper_id}/formulas", response_model=PaperResourceListResponse)
def list_paper_formulas(
    paper_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> PaperResourceListResponse:
    request_id = _request_id(request)
    try:
        return PaperAgentService(db).resources(paper_id, "formulas", request_id)
    except ValueError as exc:
        return _error(status.HTTP_404_NOT_FOUND, "PAPER_NOT_FOUND", str(exc), request_id)


@router.get("/{paper_id}", response_model=PaperDetailResponse)
def get_paper(
    paper_id: str, db: Annotated[Session, Depends(get_db)]
) -> PaperDetailResponse:
    paper = db.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Paper not found.")

    evidence_count = db.scalar(
        select(func.count(EvidenceUnit.evidence_id)).where(EvidenceUnit.paper_id == paper_id)
    )
    return PaperDetailResponse(
        paper_id=paper.paper_id,
        title=paper.title,
        authors=paper.authors,
        year=paper.year,
        doi=paper.doi,
        arxiv_id=paper.arxiv_id,
        abstract=paper.abstract,
        pdf_path=paper.pdf_path,
        evidence_count=evidence_count or 0,
    )


def _evidence_response(item: EvidenceUnit):
    return {
        "evidence_id": item.evidence_id,
        "paper_id": item.paper_id,
        "page": item.page,
        "section": item.section,
        "modality": item.modality,
        "block_type": item.block_type,
        "content": item.content,
        "block_order": item.block_order,
        "exclude_from_retrieval": item.exclude_from_retrieval,
        "render_policy": item.render_policy,
        "bbox": item.bbox,
        "asset_path": item.asset_path,
        "parser": item.parser,
        "confidence": item.confidence,
        "metadata": item.evidence_metadata,
    }


def _reference_response(item: PaperReference) -> PaperReferenceResponse:
    return PaperReferenceResponse(
        reference_id=item.reference_id,
        paper_id=item.paper_id,
        ordinal=item.ordinal,
        raw_text=item.raw_text,
        title=item.title,
        authors=item.authors,
        year=item.year,
        venue=item.venue,
        doi=item.doi,
        url=item.url,
        grobid_bibl_id=item.grobid_bibl_id,
        confidence=item.confidence,
        metadata=item.reference_metadata,
    )


def _context_response(item: CitationContext) -> CitationContextResponse:
    return CitationContextResponse(
        context_id=item.context_id,
        paper_id=item.paper_id,
        reference_id=item.reference_id,
        evidence_id=item.evidence_id,
        page=item.page,
        section=item.section,
        marker=item.marker,
        context_text=item.context_text,
        metadata=item.context_metadata,
    )
