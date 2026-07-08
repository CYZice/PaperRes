from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import get_db
from app.schemas.citations import CitationResolveResponse
from app.services.citation_service import CitationNotFoundError, CitationService

router = APIRouter(prefix="/citations", tags=["citations"])


@router.get("/{evidence_id}", response_model=CitationResolveResponse)
def resolve_citation(
    evidence_id: str, db: Annotated[Session, Depends(get_db)]
) -> CitationResolveResponse:
    try:
        return CitationService(db, get_settings()).resolve(evidence_id)
    except CitationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
