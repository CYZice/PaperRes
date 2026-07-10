from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Pagination(BaseModel):
    page: int
    page_size: int
    total: int
    total_pages: int
    has_next: bool
    has_prev: bool


class PaperRef(BaseModel):
    paper_id: str
    title: str | None = None
    year: int | None = None
    doi: str | None = None
    arxiv_id: str | None = None
    venue: str | None = None
    publication_type: str | None = None
    language: str | None = None


class SourceLocation(BaseModel):
    page: int | None = None
    bbox: list[float] | None = None
    coordinate_space: Literal["normalized"] | None = None
    char_start: int | None = None
    char_end: int | None = None
    section_title: str | None = None
    section_type: str | None = None


class AssetRef(BaseModel):
    asset_id: str
    asset_type: str
    mime_type: str | None = None
    caption: str | None = None
    location: SourceLocation | None = None


class ProcessingStatus(BaseModel):
    fulltext: Literal["missing", "local_pdf", "parsed_artifacts", "content_ready"]
    parse: Literal["not_started", "queued", "running", "succeeded", "failed"]
    evidence: Literal["not_started", "building", "ready", "failed"]
    embedding: Literal["not_started", "building", "ready", "failed"]
    multimodal: Literal["not_started", "partial", "ready", "failed"]


class Capabilities(BaseModel):
    has_fulltext: bool
    can_read_content: bool
    can_search_evidence: bool
    can_download_pdf: bool
    has_assets: bool
    ai_ready: bool


class AssetCounts(BaseModel):
    pdf: int = 0
    figure: int = 0
    table: int = 0
    formula: int = 0
    image: int = 0
    attachment: int = 0


class PaperQuality(BaseModel):
    score: float | None = None
    signals: dict[str, float] = Field(default_factory=dict)


class PaperSummary(PaperRef):
    authors: list[dict] | None = None
    abstract: str | None = None
    keywords: list[str] | None = None
    source_provenance: str | None = None
    source_url: str | None = None
    processing_status: ProcessingStatus
    capabilities: Capabilities
    asset_counts: AssetCounts
    paper_quality: PaperQuality


class SearchRange(StrictModel):
    gte: int | None = None
    lte: int | None = None


class PaperFilters(StrictModel):
    year: SearchRange | None = None
    venue: list[str] = Field(default_factory=list)
    doi: str | None = None
    language: list[str] = Field(default_factory=list)
    publication_type: list[str] = Field(default_factory=list)
    has_fulltext: bool | None = None
    ai_ready: bool | None = None


class SortSpec(StrictModel):
    field: Literal["year", "created_at", "updated_at", "paper_quality.score"] = "year"
    order: Literal["asc", "desc"] = "desc"


class PaperSearchRequest(StrictModel):
    query: str | None = None
    filters: PaperFilters = Field(default_factory=PaperFilters)
    sort: SortSpec = Field(default_factory=SortSpec)
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=100)


class EvidenceScope(StrictModel):
    paper_ids: list[str] = Field(default_factory=list, max_length=500)
    evidence_ids: list[str] = Field(default_factory=list, max_length=2000)


class EvidenceFilters(PaperFilters):
    modality: list[str] = Field(default_factory=list)
    block_type: list[str] = Field(default_factory=list)
    section_type: list[str] = Field(default_factory=list)
    has_assets: bool | None = None


class EvidenceSearchRequest(StrictModel):
    query: str = Field(min_length=1)
    scope: EvidenceScope = Field(default_factory=EvidenceScope)
    filters: EvidenceFilters = Field(default_factory=EvidenceFilters)
    top_k: int = Field(default=50, ge=1, le=100)
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=10, ge=1, le=50)


class RepresentationRef(BaseModel):
    representation_id: str
    type: str


class EvidenceContent(BaseModel):
    snippet: str
    quote: str
    quote_language: str | None = None


class EvidenceHit(BaseModel):
    evidence_id: str
    representation: RepresentationRef
    paper: PaperRef
    content: EvidenceContent
    location: SourceLocation | None = None
    modality: str
    block_type: str | None = None
    score: float | None = None
    assets: list[AssetRef] = Field(default_factory=list)


class EvidenceCitation(BaseModel):
    evidence_id: str
    paper: PaperRef
    quote: str
    location: SourceLocation | None = None
    assets: list[AssetRef] = Field(default_factory=list)


class EvidencePackRequest(StrictModel):
    question: str = Field(min_length=1)
    evidence_ids: list[str] = Field(min_length=1, max_length=200)
    include_contradictions: bool = True


class CitationClaim(StrictModel):
    claim_id: str
    text: str = Field(min_length=1)


class CitationGroundRequest(StrictModel):
    claims: list[CitationClaim] = Field(min_length=1, max_length=50)
    evidence_ids: list[str] = Field(min_length=1, max_length=200)


class OperationRequest(StrictModel):
    force: bool = False
    provider: str | None = None
    options: dict = Field(default_factory=dict)


class BibliographyFormatRequest(StrictModel):
    style: str = "gbt7714"
    paper_ids: list[str] = Field(default_factory=list)
    reference_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def require_source(self):
        if not self.paper_ids and not self.reference_ids:
            raise ValueError("paper_ids or reference_ids is required")
        return self


class TaskResponse(BaseModel):
    task_id: str
    paper_id: str | None = None
    operation: str
    status: str
    progress: float
    error_message: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
