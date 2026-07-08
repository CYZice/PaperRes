from pydantic import BaseModel


class CitationResolveResponse(BaseModel):
    evidence_id: str
    paper_id: str
    page: int | None
    bbox: list[float] | None
    quote: str
    pdf_url: str | None

