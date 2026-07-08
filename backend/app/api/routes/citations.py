from fastapi import APIRouter, status

from app.schemas.common import NotImplementedResponse

router = APIRouter(prefix="/citations", tags=["citations"])


@router.get("/{evidence_id}", status_code=status.HTTP_501_NOT_IMPLEMENTED)
def resolve_citation(evidence_id: str) -> NotImplementedResponse:
    return NotImplementedResponse(detail=f"Citation resolve is not implemented yet: {evidence_id}")

