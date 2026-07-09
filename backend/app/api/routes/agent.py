from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import get_db
from app.schemas.agent import (
    AgentCitationGroundingRequest,
    AgentCitationGroundingResponse,
    AgentContentResponse,
    AgentEvidencePackRequest,
    AgentEvidencePackResponse,
    AgentEvidenceSearchRequest,
    AgentEvidenceSearchResponse,
    AgentResourceResponse,
    AgentSourceResponse,
)
from app.services.agent_api_service import AgentApiService
from app.services.model_gateway import ModelGatewayConfigError, ModelGatewayRequestError
from app.services.retrieval_service import RetrievalError

router = APIRouter(prefix="/agent", tags=["agent"])


@router.post("/evidence/search", response_model=AgentEvidenceSearchResponse)
def search_agent_evidence(
    request: AgentEvidenceSearchRequest,
    db: Annotated[Session, Depends(get_db)],
) -> AgentEvidenceSearchResponse:
    try:
        return AgentApiService(db, get_settings()).search(request)
    except ModelGatewayConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except ModelGatewayRequestError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    except RetrievalError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/content", response_model=AgentContentResponse)
def get_agent_content(
    evidence_id: str,
    db: Annotated[Session, Depends(get_db)],
    before: int = 2,
    after: int = 2,
) -> AgentContentResponse:
    try:
        return AgentApiService(db, get_settings()).content(
            evidence_id=evidence_id,
            before=before,
            after=after,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/evidence_pack", response_model=AgentEvidencePackResponse)
def build_agent_evidence_pack(
    request: AgentEvidencePackRequest,
    db: Annotated[Session, Depends(get_db)],
) -> AgentEvidencePackResponse:
    try:
        return AgentApiService(db, get_settings()).evidence_pack(request)
    except ModelGatewayConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except ModelGatewayRequestError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    except RetrievalError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except ValueError as exc:
        message = str(exc)
        code = status.HTTP_400_BAD_REQUEST
        if "not found" in message.lower():
            code = status.HTTP_404_NOT_FOUND
        raise HTTPException(status_code=code, detail=message) from exc


@router.post("/citation_grounding", response_model=AgentCitationGroundingResponse)
def ground_agent_citations(
    request: AgentCitationGroundingRequest,
    db: Annotated[Session, Depends(get_db)],
) -> AgentCitationGroundingResponse:
    try:
        return AgentApiService(db, get_settings()).citation_grounding(request)
    except ModelGatewayConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except ModelGatewayRequestError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    except RetrievalError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/source/{evidence_id}", response_model=AgentSourceResponse)
def resolve_agent_source(
    evidence_id: str,
    db: Annotated[Session, Depends(get_db)],
) -> AgentSourceResponse:
    try:
        return AgentApiService(db, get_settings()).source(evidence_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/resources/{asset_id}", response_model=AgentResourceResponse)
def get_agent_resource(
    asset_id: str,
    db: Annotated[Session, Depends(get_db)],
) -> AgentResourceResponse:
    service = AgentApiService(db, get_settings())
    try:
        source = service.source(asset_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if not source.source_location.asset_path:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="Resource registry is reserved; this evidence has no asset_path yet.",
        )
    evidence_type = source.source_location.asset_path.rsplit(".", 1)[-1]
    return AgentResourceResponse(
        asset_id=asset_id,
        asset_type=evidence_type,
        evidence_id=source.evidence_id,
        paper_id=source.paper_id,
        file_name=source.source_location.asset_path,
        source_location=source.source_location,
        capabilities=[
            {
                "name": "resource",
                "status": "partial",
                "detail": "第一版返回已登记 asset_path；安全下载与 MIME 校验后续接入。",
            }
        ],
        warnings=["当前接口仅返回资源定位信息，不直接传输文件。"],
    )
