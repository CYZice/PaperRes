from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.evidence import (
    ContextPackReference,
    EvidenceFilters,
    EvidenceNeighborBlock,
    EvidenceReferenceSentence,
    EvidenceSpatialNeighbor,
    SearchIntent,
    SearchScope,
)


class AgentCapabilityInfo(BaseModel):
    name: str
    status: Literal["implemented", "partial", "reserved"]
    detail: str | None = None


class AgentSourceLocation(BaseModel):
    paper_id: str
    evidence_id: str
    representation_id: str | None = None
    page: int | None = None
    bbox: list[float] | None = None
    bbox_normalized: list[float] | None = None
    block_order: int | None = None
    asset_path: str | None = None


class AgentAssetRef(BaseModel):
    asset_id: str
    asset_type: str
    label: str | None = None
    file_name: str | None = None
    evidence_id: str
    resource_api: str


class AgentEvidenceSearchRequest(BaseModel):
    query: str = Field(min_length=1)
    top_k: int = Field(default=10, ge=1, le=50)
    filters: EvidenceFilters | None = None
    scope: SearchScope | None = None
    intent: SearchIntent = "auto"
    score_threshold: float = Field(default=0.0, ge=0.0, le=1.0)


class AgentEvidenceHit(BaseModel):
    paper_id: str
    paper_title: str | None = None
    evidence_id: str
    representation_id: str
    repr_type: str
    chunk: str
    quote: str
    score: float
    section: str | None = None
    modality: str
    block_type: str | None = None
    retrieval_scope: str | None = None
    retrieval_policy: str | None = None
    semantic_role: str | None = None
    page: int | None = None
    bbox: list[float] | None = None
    block_order: int | None = None
    source_location: AgentSourceLocation
    content_api: str
    asset_refs: list[AgentAssetRef] = Field(default_factory=list)


class AgentEvidenceSearchResponse(BaseModel):
    query: str
    embedding_model: str
    resolved_scope: str | None = None
    resolved_intent: str
    retrieval_mode: str = "dense"
    capabilities: list[AgentCapabilityInfo] = Field(default_factory=list)
    hits: list[AgentEvidenceHit]


class AgentCurrentEvidence(BaseModel):
    evidence_id: str
    quote: str
    section: str | None = None
    label: str | None = None
    caption: str | None = None
    page: int | None = None
    bbox: list[float] | None = None
    modality: str | None = None
    source_location: AgentSourceLocation


class AgentContentResponse(BaseModel):
    paper_id: str
    paper_title: str | None = None
    evidence_id: str
    strategy: str = "block"
    current: AgentCurrentEvidence
    before_blocks: list[EvidenceNeighborBlock] = Field(default_factory=list)
    after_blocks: list[EvidenceNeighborBlock] = Field(default_factory=list)
    reference_sentences: list[EvidenceReferenceSentence] = Field(default_factory=list)
    spatial_neighbors: list[EvidenceSpatialNeighbor] = Field(default_factory=list)
    asset_refs: list[AgentAssetRef] = Field(default_factory=list)
    context_text: str
    context_hash: str
    capabilities: list[AgentCapabilityInfo] = Field(default_factory=list)


class AgentEvidencePackRequest(BaseModel):
    mode: Literal["query", "claims"] = "query"
    query: str | None = None
    claims: list[str] = Field(default_factory=list)
    top_k: int = Field(default=8, ge=1, le=50)
    score_threshold: float = Field(default=0.0, ge=0.0, le=1.0)
    filters: EvidenceFilters | None = None
    scope: SearchScope | None = None
    intent: SearchIntent = "auto"
    need_summary: bool = True
    need_references: bool = True
    need_content: bool = True
    max_tokens: int | None = Field(default=6000, ge=100)


class AgentEvidencePackItem(BaseModel):
    claim: str
    citation_key: str
    paper_id: str
    paper_title: str | None = None
    evidence_id: str
    representation_id: str
    repr_type: str
    quote: str
    usable_summary: str
    support_type: str
    confidence: float
    verified: bool
    section: str | None = None
    modality: str
    page: int | None = None
    bbox: list[float] | None = None
    source_location: AgentSourceLocation
    asset_refs: list[AgentAssetRef] = Field(default_factory=list)


class AgentEvidencePackResponse(BaseModel):
    mode: Literal["query", "claims"]
    query: str | None = None
    embedding_model: str | None = None
    evidence_pack: list[AgentEvidencePackItem]
    evidence_markdown: str
    references: list[ContextPackReference] = Field(default_factory=list)
    insufficient_evidence: bool
    capabilities: list[AgentCapabilityInfo] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class AgentCitationGroundingRequest(BaseModel):
    draft_answer: str = Field(min_length=1)
    paper_ids: list[str] | None = None
    top_k_per_claim: int = Field(default=5, ge=1, le=20)
    score_threshold: float = Field(default=0.65, ge=0.0, le=1.0)
    scope: SearchScope | None = "scientific"
    intent: SearchIntent = "auto"
    verification: dict | None = None


class AgentGroundedCitation(BaseModel):
    citation_key: str
    claim: str
    evidence_id: str
    representation_id: str
    quote: str
    verified: bool
    support_type: str
    confidence: float
    source_location: AgentSourceLocation


class AgentUnverifiedClaim(BaseModel):
    claim: str
    reason: str
    best_score: float | None = None


class AgentCitationGroundingResponse(BaseModel):
    grounded_answer: str
    citations: list[AgentGroundedCitation] = Field(default_factory=list)
    unverified_claims: list[AgentUnverifiedClaim] = Field(default_factory=list)
    capabilities: list[AgentCapabilityInfo] = Field(default_factory=list)


class AgentSourceResponse(BaseModel):
    evidence_id: str
    paper_id: str
    pdf_path: str | None = None
    pdf_url: str | None = None
    page: int | None = None
    page_index: int | None = None
    bbox: list[float] | None = None
    bbox_format: str | None = None
    bbox_normalized: list[float] | None = None
    page_size: list[float] | None = None
    quote: str
    source_location: AgentSourceLocation


class AgentResourceResponse(BaseModel):
    asset_id: str
    asset_type: str | None = None
    evidence_id: str | None = None
    paper_id: str | None = None
    file_name: str | None = None
    source_location: AgentSourceLocation | None = None
    capabilities: list[AgentCapabilityInfo] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class PaperMetaSearchRequest(BaseModel):
    query: str | None = None
    filters: dict | None = None
    sort: Literal["relevance", "year_desc", "year_asc"] = "relevance"
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


class PaperMetaSearchItem(BaseModel):
    paper_id: str
    title: str | None = None
    authors: list[dict] | None = None
    year: int | None = None
    doi: str | None = None
    arxiv_id: str | None = None
    venue: str | None = None
    abstract: str | None = None
    score: float | None = None


class PaperMetaSearchResponse(BaseModel):
    query: str | None = None
    total: int
    limit: int
    offset: int
    papers: list[PaperMetaSearchItem]
    capabilities: list[AgentCapabilityInfo] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class PaperOffsetContentResponse(BaseModel):
    paper_id: str
    offset: int
    limit: int
    text: str
    chars_returned: int
    next_offset: int | None = None
    more: bool = False
    covered_evidence_ids: list[str] = Field(default_factory=list)
    capabilities: list[AgentCapabilityInfo] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class PaperResourceItem(BaseModel):
    evidence_id: str
    asset_path: str | None = None
    caption: str | None = None
    page: int | None = None
    bbox: list[float] | None = None
    source_location: AgentSourceLocation


class PaperResourceListResponse(BaseModel):
    paper_id: str
    resource_type: Literal["figures", "tables", "formulas"]
    total: int
    resources: list[PaperResourceItem]
    capabilities: list[AgentCapabilityInfo] = Field(default_factory=list)
