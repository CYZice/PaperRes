from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.schemas.evidence import (
    ContextPackReference,
    EvidenceFilters,
    EvidenceNeighborBlock,
    EvidenceReferenceSentence,
    EvidenceSpatialNeighbor,
    SearchIntent,
    SearchScope,
)


class AgentApiMeta(BaseModel):
    schema_version: str
    request_id: str


class AgentError(BaseModel):
    code: str
    message: str
    details: dict = Field(default_factory=dict)
    request_id: str


class AgentErrorResponse(BaseModel):
    error: AgentError


class AgentCapabilityInfo(BaseModel):
    name: str
    status: Literal["implemented", "partial", "reserved"]
    detail: str | None = None


class SourceLocation(BaseModel):
    paper_id: str
    evidence_id: str
    representation_id: str | None = None
    page: int | None = None
    bbox: list[float] | None = None
    bbox_normalized: list[float] | None = None
    block_order: int | None = None
    char_start: int | None = None
    char_end: int | None = None
    asset_id: str | None = None
    asset_path: str | None = None


AgentSourceLocation = SourceLocation


class AgentEvidenceSourceRef(BaseModel):
    paper_id: str
    page: int | None = None


class PaperBrief(BaseModel):
    paper_id: str
    title: str | None = None
    authors: list[dict] | list[str] | None = None
    year: int | None = None
    doi: str | None = None
    venue: str | None = None


class AssetRef(BaseModel):
    asset_id: str
    asset_type: str
    variant: str | None = None
    mime_type: str | None = None
    label: str | None = None
    file_name: str | None = None
    evidence_id: str | None = None
    resource_api: str | None = None
    download_url: str | None = None
    download_available: bool | None = None


AgentAssetRef = AssetRef


class AgentIncludeOptions(BaseModel):
    paper_metadata: bool = False
    score_breakdown: bool = False
    assets: bool = True


class AgentEvidenceSearchRequest(BaseModel):
    query: str = Field(min_length=1)
    paper_ids: list[str] = Field(default_factory=list)
    corpus_ids: list[str] = Field(default_factory=list)
    top_k: int = Field(default=10, ge=1, le=50)
    filters: EvidenceFilters | None = None
    scope: SearchScope | None = "scientific"
    intent: SearchIntent = "auto"
    score_threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    max_per_paper: int | None = Field(default=3, ge=1, le=50)
    diversify_by_paper: bool = True
    include: AgentIncludeOptions = Field(default_factory=AgentIncludeOptions)
    debug: bool = False
    include_source_detail: bool = False
    include_internal: bool = False


class EvidenceHit(BaseModel):
    evidence_id: str
    modality: str
    snippet: str
    score: float
    source: AgentEvidenceSourceRef
    paper: PaperBrief | None = None
    paper_id: str | None = None
    paper_title: str | None = None
    representation_id: str | None = None
    repr_type: str | None = None
    chunk: str | None = None
    quote: str | None = None
    section: str | None = None
    block_type: str | None = None
    retrieval_scope: str | None = None
    retrieval_policy: str | None = None
    semantic_role: str | None = None
    page: int | None = None
    bbox: list[float] | None = None
    block_order: int | None = None
    source_location: AgentSourceLocation | None = None
    confidence: Literal["high", "medium", "low"] | None = None
    score_breakdown: dict | None = None
    content_url: str | None = None
    source_url: str | None = None
    asset_refs: list[AgentAssetRef] = Field(default_factory=list)


AgentEvidenceHit = EvidenceHit


class AgentEvidenceSearchResponse(AgentApiMeta):
    schema_version: str = "agent_search.v1"
    query: str
    embedding_model: str
    resolved_scope: str | None = None
    resolved_intent: str
    retrieval_mode: str = "dense"
    capabilities: list[AgentCapabilityInfo] = Field(default_factory=list)
    hits: list[AgentEvidenceHit]
    warnings: list[str] = Field(default_factory=list)


class AgentCurrentEvidence(BaseModel):
    evidence_id: str
    representation_id: str | None = None
    quote: str
    section: str | None = None
    section_path: list[str] = Field(default_factory=list)
    label: str | None = None
    caption: str | None = None
    page: int | None = None
    bbox: list[float] | None = None
    modality: str | None = None
    source_location: AgentSourceLocation | None = None


class AgentContentResponse(AgentApiMeta):
    schema_version: str = "agent_content.v1"
    evidence_id: str
    modality: str | None = None
    quote: str
    paper: PaperBrief | None = None
    paper_id: str | None = None
    paper_title: str | None = None
    strategy: str = "block"
    current: AgentCurrentEvidence | None = None
    before_blocks: list[EvidenceNeighborBlock] = Field(default_factory=list)
    after_blocks: list[EvidenceNeighborBlock] = Field(default_factory=list)
    reference_sentences: list[EvidenceReferenceSentence] = Field(default_factory=list)
    spatial_neighbors: list[EvidenceSpatialNeighbor] = Field(default_factory=list)
    related_evidence_refs: list[dict] = Field(default_factory=list)
    asset_refs: list[AgentAssetRef] = Field(default_factory=list)
    context_text: str
    context_hash: str | None = None
    capabilities: list[AgentCapabilityInfo] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class AgentEvidencePackRequest(BaseModel):
    mode: Literal["query", "claims"] = "query"
    query: str | None = None
    claims: list[str] = Field(default_factory=list)
    top_k: int = Field(default=8, ge=1, le=50)
    score_threshold: float = Field(default=0.0, ge=0.0, le=1.0)
    filters: EvidenceFilters | None = None
    scope: SearchScope | None = "scientific"
    intent: SearchIntent = "auto"
    need_summary: bool = True
    need_references: bool = True
    need_content: bool = True
    max_tokens: int | None = Field(default=6000, ge=100)
    debug: bool = False
    include_source_detail: bool = False
    include_internal: bool = False


class AgentEvidencePackItem(BaseModel):
    claim_id: str | None = None
    claim: str | None = None
    query: str | None = None
    citation_key: str
    paper_id: str | None = None
    paper_title: str | None = None
    evidence_id: str
    representation_id: str | None = None
    repr_type: str | None = None
    quote: str
    usable_summary: str
    support_type: str
    source: AgentEvidenceSourceRef
    confidence: float | None = None
    verified: bool | None = None
    section: str | None = None
    modality: str
    page: int | None = None
    bbox: list[float] | None = None
    source_location: AgentSourceLocation | None = None
    asset_refs: list[AgentAssetRef] = Field(default_factory=list)


class AgentEvidencePackCoverage(BaseModel):
    total_hits: int
    used_items: int
    insufficient_evidence: bool
    unsupported_claims: list[str] = Field(default_factory=list)
    weakly_supported_claims: list[str] = Field(default_factory=list)


class AgentEvidencePackResponse(AgentApiMeta):
    schema_version: str = "evidence_pack.v2"
    pack_id: str
    mode: Literal["query", "claims"]
    query: str | None = None
    embedding_model: str | None = None
    items: list[AgentEvidencePackItem]
    evidence_markdown: str
    references: list[ContextPackReference] = Field(default_factory=list)
    coverage: AgentEvidencePackCoverage
    capabilities: list[AgentCapabilityInfo] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class AgentCitationVerificationOptions(BaseModel):
    splitter: Literal["rule", "none"] = "rule"
    verifier: Literal["llm", "rule"] = "llm"
    max_evidence_per_claim: int = Field(default=3, ge=1, le=5)
    min_retrieval_score: float = Field(default=0.35, ge=0.0, le=1.0)
    verified_threshold: float = Field(default=0.75, ge=0.0, le=1.0)
    partial_threshold: float = Field(default=0.55, ge=0.0, le=1.0)
    contradiction_policy: Literal["conservative"] = "conservative"
    include_debug_candidates: bool = False


class AgentCitationGroundingRequest(BaseModel):
    draft_answer: str | None = Field(default=None, min_length=1)
    claims: list[str] = Field(default_factory=list)
    paper_ids: list[str] | None = None
    top_k_per_claim: int = Field(default=5, ge=1, le=20)
    score_threshold: float = Field(default=0.65, ge=0.0, le=1.0)
    scope: SearchScope | None = "scientific"
    intent: SearchIntent = "auto"
    verification: AgentCitationVerificationOptions = Field(
        default_factory=AgentCitationVerificationOptions
    )

    @model_validator(mode="after")
    def require_draft_or_claims(self):
        if self.draft_answer or any(claim.strip() for claim in self.claims):
            return self
        raise ValueError("draft_answer or claims is required.")


class AgentGroundedCitation(BaseModel):
    citation_key: str
    citation_role: Literal["support", "partial", "contradiction"] = "support"
    claim: str | None = None
    paper_id: str | None = None
    paper_title: str | None = None
    evidence_id: str
    representation_id: str | None = None
    quote: str
    verified: bool
    support_type: str
    confidence: float | None = None
    retrieval_score: float | None = None
    support_score: float | None = None
    source_location: AgentSourceLocation
    source_url: str | None = None


class AgentClaimEvidence(BaseModel):
    citation_key: str
    paper_id: str | None = None
    paper_title: str | None = None
    evidence_id: str
    representation_id: str | None = None
    quote: str
    context: str | None = None
    retrieval_score: float | None = None
    support_score: float | None = None
    support_type: str | None = None
    source_location: AgentSourceLocation
    source_url: str | None = None
    asset_refs: list[AgentAssetRef] = Field(default_factory=list)


class AgentDebugCandidate(BaseModel):
    evidence_id: str
    representation_id: str | None = None
    paper_id: str | None = None
    retrieval_score: float | None = None
    support_score: float | None = None
    verdict: str
    support_type: str | None = None
    reason: str
    discard_reason: str | None = None


class AgentGroundedClaim(BaseModel):
    claim_id: str
    claim_text: str
    order: int | None = None
    start_char: int | None = None
    end_char: int | None = None
    verdict: Literal["verified", "partially_supported", "contradicted", "unverified"]
    support_type: str
    citation_keys: list[str] = Field(default_factory=list)
    evidence: list[AgentClaimEvidence] = Field(default_factory=list)
    reason: str
    best_score: float | None = None
    debug_candidates: list[AgentDebugCandidate] | None = None


class AgentTraceSummary(BaseModel):
    trace_id: str
    claims_total: int
    verified: int = 0
    partially_supported: int = 0
    contradicted: int = 0
    unverified: int = 0
    search_calls: int = 0
    content_calls: int = 0
    model_calls: int = 0
    verifier: str = "llm"
    citations_assigned: int = 0
    elapsed_ms: int = 0


class AgentCitationGroundingResponse(AgentApiMeta):
    schema_version: str = "citation_grounding.v2"
    grounded_answer: str
    claims: list[AgentGroundedClaim] = Field(default_factory=list)
    citations: list[AgentGroundedCitation] = Field(default_factory=list)
    unverified_claims: list[str] = Field(default_factory=list)
    trace_summary: AgentTraceSummary | None = None
    capabilities: list[AgentCapabilityInfo] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class AgentSourceHighlight(BaseModel):
    page: int | None = None
    page_index: int | None = None
    bbox: list[float] | None = None
    bbox_normalized: list[float] | None = None
    bbox_format: str | None = None
    page_size: list[float] | None = None


class AgentSourceResponse(AgentApiMeta):
    schema_version: str = "source.v1"
    evidence_id: str
    paper_id: str
    paper_title: str | None = None
    pdf_path: str | None = None
    pdf_url: str | None = None
    page: int | None = None
    page_index: int | None = None
    bbox: list[float] | None = None
    bbox_format: str | None = None
    bbox_normalized: list[float] | None = None
    page_size: list[float] | None = None
    quote: str
    source_location: AgentSourceLocation | None = None
    asset_refs: list[AgentAssetRef] = Field(default_factory=list)
    highlight: AgentSourceHighlight
    warnings: list[str] = Field(default_factory=list)


class AgentResourceResponse(AgentApiMeta):
    schema_version: str = "resource.v1"
    asset_id: str
    asset_type: str | None = None
    variant: str | None = None
    evidence_id: str | None = None
    paper_id: str | None = None
    label: str | None = None
    mime_type: str | None = None
    file_name: str | None = None
    download_url: str | None = None
    download_available: bool = False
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


class PaperMetaSearchResponse(AgentApiMeta):
    schema_version: str = "paper_meta_search.v1"
    query: str | None = None
    total: int
    limit: int
    offset: int
    papers: list[PaperMetaSearchItem]
    capabilities: list[AgentCapabilityInfo] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class PaperOffsetContentResponse(AgentApiMeta):
    schema_version: str = "paper_offset_content.v1"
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


class PaperResourceListResponse(AgentApiMeta):
    schema_version: str = "paper_resource_list.v1"
    paper_id: str
    resource_type: Literal["figures", "tables", "formulas"]
    total: int
    resources: list[PaperResourceItem]
    capabilities: list[AgentCapabilityInfo] = Field(default_factory=list)
