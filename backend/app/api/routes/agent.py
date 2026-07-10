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
from app.services.asset_registry_service import (
    AssetForbiddenError,
    AssetNotFoundError,
    AssetRegistryService,
    AssetUnsupportedMimeError,
)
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


@router.post(
    "/evidence/search",
    response_model=AgentEvidenceSearchResponse,
    response_model_exclude_none=True,
)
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


@router.get(
    "/content",
    response_model=AgentContentResponse,
    response_model_exclude_none=True,
)
def get_agent_content(
    evidence_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    before: int = 2,
    after: int = 2,
    include_assets: bool = True,
    debug: bool = False,
    include_source_detail: bool = False,
    include_internal: bool = False,
) -> AgentContentResponse:
    request_id = _request_id(request)
    try:
        return AgentApiService(db, get_settings()).content(
            evidence_id=evidence_id,
            before=before,
            after=after,
            include_assets=include_assets,
            debug=debug,
            include_source_detail=include_source_detail,
            include_internal=include_internal,
            request_id=request_id,
        )
    except ValueError as exc:
        return _error(status.HTTP_404_NOT_FOUND, "EVIDENCE_NOT_FOUND", str(exc), request_id)


@router.post(
    "/evidence_pack",
    response_model=AgentEvidencePackResponse,
    response_model_exclude_none=True,
)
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


@router.post(
    "/citation_grounding",
    response_model=AgentCitationGroundingResponse,
    response_model_exclude_none=True,
)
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


@router.get(
    "/source/{evidence_id}",
    response_model=AgentSourceResponse,
    response_model_exclude_none=True,
)
def resolve_agent_source(
    evidence_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    debug: bool = False,
    include_source_detail: bool = False,
    include_internal: bool = False,
) -> AgentSourceResponse:
    request_id = _request_id(request)
    try:
        return AgentApiService(db, get_settings()).source(
            evidence_id,
            debug=debug,
            include_source_detail=include_source_detail,
            include_internal=include_internal,
            request_id=request_id,
        )
    except ValueError as exc:
        return _error(status.HTTP_404_NOT_FOUND, "EVIDENCE_NOT_FOUND", str(exc), request_id)


@router.get(
    "/resources/{asset_id}",
    response_model=AgentResourceResponse,
    response_model_exclude_none=True,
)
def get_agent_resource(
    asset_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    include_internal: bool = False,
) -> AgentResourceResponse:
    request_id = _request_id(request)
    try:
        asset = AssetRegistryService(db, get_settings()).get_asset(asset_id)
    except AssetNotFoundError as exc:
        return _error(status.HTTP_404_NOT_FOUND, "RESOURCE_NOT_FOUND", str(exc), request_id)
    except AssetUnsupportedMimeError as exc:
        return _error(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            "UNSUPPORTED_RESOURCE_MIME",
            str(exc),
            request_id,
        )
    return AgentResourceResponse(
        request_id=request_id,
        asset_id=asset.asset_id,
        asset_type=asset.asset_type,
        variant=asset.variant,
        evidence_id=asset.evidence_id,
        paper_id=asset.paper_id,
        label=None,
        mime_type=asset.mime_type,
        download_available=bool(asset.relative_path or asset.content_text is not None),
        source_location=None,
        capabilities=[],
        warnings=[],
    )


@router.get("/resources/{asset_id}/download")
def download_agent_resource(
    asset_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
):
    request_id = _request_id(request)
    try:
        return AssetRegistryService(db, get_settings()).download_asset(asset_id)
    except AssetNotFoundError as exc:
        return _error(status.HTTP_404_NOT_FOUND, "RESOURCE_NOT_FOUND", str(exc), request_id)
    except AssetForbiddenError as exc:
        return _error(status.HTTP_403_FORBIDDEN, "RESOURCE_PATH_FORBIDDEN", str(exc), request_id)
    except AssetUnsupportedMimeError as exc:
        return _error(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            "UNSUPPORTED_RESOURCE_MIME",
            str(exc),
            request_id,
        )
