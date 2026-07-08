from pydantic import BaseModel, Field


class EvidenceBuildResponse(BaseModel):
    paper_id: str
    evidence_count: int
    source_file: str


class EvidenceSearchRequest(BaseModel):
    query: str
    top_k: int = Field(default=10, ge=1, le=50)


class EvidenceSearchItem(BaseModel):
    evidence_id: str
    paper_id: str
    page: int | None
    section: str | None
    modality: str
    content: str
    score: float


class EvidenceUnitResponse(BaseModel):
    evidence_id: str
    paper_id: str
    page: int | None
    section: str | None
    modality: str
    block_type: str | None
    content: str
    text_proxy: str
    bbox: list[float] | None
    asset_path: str | None
    parser: str | None
    confidence: float | None
    metadata: dict | None


class PaperEvidenceListResponse(BaseModel):
    paper_id: str
    total: int
    limit: int
    offset: int
    evidence: list[EvidenceUnitResponse]
