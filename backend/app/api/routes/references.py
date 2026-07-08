from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.schemas.references import ReferenceFormatRequest, ReferenceFormatResponse
from app.services.reference_format_service import ReferenceFormatError, ReferenceFormatService

router = APIRouter(prefix="/references", tags=["references"])


@router.post("/format", response_model=ReferenceFormatResponse)
def format_references(
    request: ReferenceFormatRequest,
    db: Annotated[Session, Depends(get_db)],
) -> ReferenceFormatResponse:
    try:
        return ReferenceFormatService(db).format(request)
    except ReferenceFormatError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
