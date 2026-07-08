from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import get_db
from app.models.evidence_unit import EvidenceUnit
from app.schemas.common import NotImplementedResponse
from app.schemas.evidence import EvidenceSearchRequest, EvidenceSearchResponse, EvidenceUnitResponse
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


@router.post("/context_pack", status_code=status.HTTP_501_NOT_IMPLEMENTED)
def build_context_pack() -> NotImplementedResponse:
    return NotImplementedResponse(detail="Context packs will be implemented after evidence search.")


@router.get("/{evidence_id}", response_model=EvidenceUnitResponse)
def get_evidence(
    evidence_id: str, db: Annotated[Session, Depends(get_db)]
) -> EvidenceUnitResponse:
    evidence = db.get(EvidenceUnit, evidence_id)
    if evidence is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Evidence not found.")

    return EvidenceUnitResponse(
        evidence_id=evidence.evidence_id,
        paper_id=evidence.paper_id,
        page=evidence.page,
        section=evidence.section,
        modality=evidence.modality,
        block_type=evidence.block_type,
        content=evidence.content,
        text_proxy=evidence.text_proxy,
        bbox=evidence.bbox,
        asset_path=evidence.asset_path,
        parser=evidence.parser,
        confidence=evidence.confidence,
        metadata=evidence.evidence_metadata,
    )
