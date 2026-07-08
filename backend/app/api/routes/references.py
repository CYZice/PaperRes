from fastapi import APIRouter, status

from app.schemas.common import NotImplementedResponse

router = APIRouter(prefix="/references", tags=["references"])


@router.post("/format", status_code=status.HTTP_501_NOT_IMPLEMENTED)
def format_references() -> NotImplementedResponse:
    return NotImplementedResponse(
        detail="Reference formatting will be implemented after citation data exists."
    )
