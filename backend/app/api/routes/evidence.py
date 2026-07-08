from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import get_db
from app.models.evidence_representation import EvidenceRepresentation
from app.models.evidence_unit import EvidenceUnit
from app.schemas.evidence import (
    ContextPackRequest,
    ContextPackResponse,
    EvidenceContextResponse,
    EvidenceRepresentationResponse,
    EvidenceSearchRequest,
    EvidenceSearchResponse,
    EvidenceUnitResponse,
)
from app.services.context_pack_service import ContextPackService
from app.services.evidence_context_builder import EvidenceContextBuilder
from app.services.model_gateway import ModelGatewayConfigError, ModelGatewayRequestError
from app.services.retrieval_service import RetrievalError, RetrievalService

router = APIRouter(prefix="/evidence", tags=["evidence"])


@router.post("/search", response_model=EvidenceSearchResponse)
def search_evidence(
    request: EvidenceSearchRequest,
    db: Annotated[Session, Depends(get_db)],
) -> EvidenceSearchResponse:
    try:
        return RetrievalService(db, get_settings()).search(request)
    except ModelGatewayConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except ModelGatewayRequestError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    except RetrievalError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/context_pack", response_model=ContextPackResponse)
def build_context_pack(
    request: ContextPackRequest,
    db: Annotated[Session, Depends(get_db)],
) -> ContextPackResponse:
    try:
        return ContextPackService(db, get_settings()).build(request)
    except ModelGatewayConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except ModelGatewayRequestError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    except RetrievalError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/{evidence_id}", response_model=EvidenceUnitResponse)
def get_evidence(
    evidence_id: str, db: Annotated[Session, Depends(get_db)]
) -> EvidenceUnitResponse:
    evidence = db.get(EvidenceUnit, evidence_id)
    if evidence is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Evidence not found.")
    representations = db.scalars(
        select(EvidenceRepresentation)
        .where(EvidenceRepresentation.evidence_id == evidence_id)
        .order_by(EvidenceRepresentation.representation_id)
    ).all()
    active = next((item for item in representations if item.is_active), None)

    return EvidenceUnitResponse(
        evidence_id=evidence.evidence_id,
        paper_id=evidence.paper_id,
        page=evidence.page,
        section=evidence.section,
        modality=evidence.modality,
        block_type=evidence.block_type,
        content=evidence.content,
        block_order=evidence.block_order,
        exclude_from_retrieval=evidence.exclude_from_retrieval,
        render_policy=evidence.render_policy,
        bbox=evidence.bbox,
        asset_path=evidence.asset_path,
        parser=evidence.parser,
        confidence=evidence.confidence,
        metadata=evidence.evidence_metadata,
        active_representation=_representation_response(active) if active is not None else None,
        representations=[_representation_response(item) for item in representations],
    )


@router.get("/{evidence_id}/context", response_model=EvidenceContextResponse)
def get_evidence_context(
    evidence_id: str, db: Annotated[Session, Depends(get_db)]
) -> EvidenceContextResponse:
    try:
        return EvidenceContextResponse(
            **EvidenceContextBuilder(db).build_for_evidence(evidence_id)
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


def _representation_response(item: EvidenceRepresentation) -> EvidenceRepresentationResponse:
    return EvidenceRepresentationResponse(
        representation_id=item.representation_id,
        evidence_id=item.evidence_id,
        repr_type=item.repr_type,
        text=item.text,
        model_name=item.model_name,
        prompt_version=item.prompt_version,
        status=item.status,
        is_active=item.is_active,
        indexable=item.indexable,
        error_message=item.error_message,
        metadata=item.representation_metadata,
    )
