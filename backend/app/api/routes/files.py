from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models.paper import Paper

router = APIRouter(prefix="/files", tags=["files"])


@router.get("/pdfs/{paper_id}.pdf")
def get_paper_pdf(paper_id: str, db: Annotated[Session, Depends(get_db)]) -> FileResponse:
    paper = db.get(Paper, paper_id)
    if paper is None or not paper.pdf_path:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="PDF not found.")

    pdf_path = Path(paper.pdf_path)
    if not pdf_path.exists() or not pdf_path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="PDF file not found.")

    return FileResponse(pdf_path, media_type="application/pdf", filename=f"{paper_id}.pdf")
