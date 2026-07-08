from pydantic import BaseModel, Field


class EvidenceBuildResponse(BaseModel):
    paper_id: str
    evidence_count: int
    source_file: str


class EvidenceEmbeddingBuildResponse(BaseModel):
    paper_id: str
    embedding_model: str
    embedding_dimension: int
    embedded_count: int
    skipped_count: int


class EvidenceSearchRequest(BaseModel):
    query: str = Field(min_length=1)
    top_k: int = Field(default=10, ge=1, le=50)


class EvidenceSearchItem(BaseModel):
    evidence_id: str
    paper_id: str
    page: int | None
    section: str | None
    modality: str
    block_type: str | None
    content: str
    text_proxy: str
    score: float


class EvidenceSearchResponse(BaseModel):
    query: str
    embedding_model: str
    evidence: list[EvidenceSearchItem]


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
