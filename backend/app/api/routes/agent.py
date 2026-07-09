import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse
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

router = APIRouter(prefix="/api/v1/agent", tags=["agent"])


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


@router.post("/evidence/search", response_model=AgentEvidenceSearchResponse)
def search_agent_evidence(
    request: AgentEvidenceSearchRequest,
    http_request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> AgentEvidenceSearchResponse:
    request_id = _request_id(http_request)
    try:
        return AgentApiService(db, get_settings()).search(request, request_id=request_id)
    except ModelGatewayConfigError as exc:
        return _error(
            status.HTTP_503_SERVICE_UNAVAILABLE, "MODEL_CONFIG_ERROR", str(exc), request_id
        )
    except ModelGatewayRequestError as exc:
        return _error(status.HTTP_502_BAD_GATEWAY, "MODEL_REQUEST_ERROR", str(exc), request_id)
    except RetrievalError as exc:
        return _error(status.HTTP_400_BAD_REQUEST, "RETRIEVAL_ERROR", str(exc), request_id)
    except ValueError as exc:
        return _error(status.HTTP_404_NOT_FOUND, "EVIDENCE_NOT_FOUND", str(exc), request_id)


@router.get("/content", response_model=AgentContentResponse)
def get_agent_content(
    evidence_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    before: int = 2,
    after: int = 2,
    include_assets: bool = True,
) -> AgentContentResponse:
    request_id = _request_id(request)
    try:
        return AgentApiService(db, get_settings()).content(
            evidence_id=evidence_id,
            before=before,
            after=after,
            include_assets=include_assets,
            request_id=request_id,
        )
    except ValueError as exc:
        return _error(status.HTTP_404_NOT_FOUND, "EVIDENCE_NOT_FOUND", str(exc), request_id)


@router.post("/evidence_pack", response_model=AgentEvidencePackResponse)
def build_agent_evidence_pack(
    request: AgentEvidencePackRequest,
    http_request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> AgentEvidencePackResponse:
    request_id = _request_id(http_request)
    try:
        return AgentApiService(db, get_settings()).evidence_pack(request, request_id=request_id)
    except ModelGatewayConfigError as exc:
        return _error(
            status.HTTP_503_SERVICE_UNAVAILABLE, "MODEL_CONFIG_ERROR", str(exc), request_id
        )
    except ModelGatewayRequestError as exc:
        return _error(status.HTTP_502_BAD_GATEWAY, "MODEL_REQUEST_ERROR", str(exc), request_id)
    except RetrievalError as exc:
        return _error(status.HTTP_400_BAD_REQUEST, "RETRIEVAL_ERROR", str(exc), request_id)
    except ValueError as exc:
        message = str(exc)
        code = status.HTTP_400_BAD_REQUEST
        error_code = "BAD_REQUEST"
        if "not found" in message.lower():
            code = status.HTTP_404_NOT_FOUND
            error_code = "EVIDENCE_NOT_FOUND"
        return _error(code, error_code, message, request_id)


@router.post("/citation_grounding", response_model=AgentCitationGroundingResponse)
def ground_agent_citations(
    request: AgentCitationGroundingRequest,
    http_request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> AgentCitationGroundingResponse:
    request_id = _request_id(http_request)
    try:
        return AgentApiService(db, get_settings()).citation_grounding(
            request, request_id=request_id
        )
    except ModelGatewayConfigError as exc:
        return _error(
            status.HTTP_503_SERVICE_UNAVAILABLE, "MODEL_CONFIG_ERROR", str(exc), request_id
        )
    except ModelGatewayRequestError as exc:
        return _error(status.HTTP_502_BAD_GATEWAY, "MODEL_REQUEST_ERROR", str(exc), request_id)
    except RetrievalError as exc:
        return _error(status.HTTP_400_BAD_REQUEST, "RETRIEVAL_ERROR", str(exc), request_id)
    except ValueError as exc:
        return _error(status.HTTP_404_NOT_FOUND, "EVIDENCE_NOT_FOUND", str(exc), request_id)


@router.get("/source/{evidence_id}", response_model=AgentSourceResponse)
def resolve_agent_source(
    evidence_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> AgentSourceResponse:
    request_id = _request_id(request)
    try:
        return AgentApiService(db, get_settings()).source(evidence_id, request_id=request_id)
    except ValueError as exc:
        return _error(status.HTTP_404_NOT_FOUND, "EVIDENCE_NOT_FOUND", str(exc), request_id)


@router.get("/resources/{asset_id}", response_model=AgentResourceResponse)
def get_agent_resource(
    asset_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> AgentResourceResponse:
    request_id = _request_id(request)
    service = AgentApiService(db, get_settings())
    evidence_id = asset_id.removeprefix("virtual_asset_")
    try:
        source = service.source(evidence_id, request_id=request_id)
    except ValueError as exc:
        return _error(status.HTTP_404_NOT_FOUND, "EVIDENCE_NOT_FOUND", str(exc), request_id)
    if not source.source_location.asset_path:
        return _error(
            status.HTTP_501_NOT_IMPLEMENTED,
            "RESOURCE_NOT_READY",
            "Resource registry is reserved; this evidence has no asset_path yet.",
            request_id,
        )
    evidence_type = source.source_location.asset_path.rsplit(".", 1)[-1]
    return AgentResourceResponse(
        request_id=request_id,
        asset_id=asset_id,
        asset_type=evidence_type,
        evidence_id=source.evidence_id,
        paper_id=source.paper_id,
        label=None,
        mime_type=None,
        file_name=source.source_location.asset_path,
        download_url=f"/api/v1/agent/resources/{asset_id}/download",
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
