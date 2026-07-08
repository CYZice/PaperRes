from app.core.config import Settings
from app.models.evidence_embedding import EvidenceEmbedding
from app.models.evidence_representation import EvidenceRepresentation
from app.models.evidence_unit import EvidenceUnit
from app.models.paper import Paper
from app.services.embedding_index_service import VECTOR_DIMENSION
from app.services.enrichment_service import EnrichmentService
from app.services.model_gateway import FakeModelGateway


class FormulaGateway(FakeModelGateway):
    def complete_json(self, system: str, user: str):
        return {"explanation": "该公式定义损失函数。"}


class BadEmbeddingGateway(FakeModelGateway):
    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        return [[0.1, 0.2] for _ in texts]


class FakeScalars:
    def __init__(self, items) -> None:
        self.items = items

    def all(self):
        return self.items


class FakeSession:
    def __init__(self, evidence=None, representations=None) -> None:
        self.evidence = evidence or []
        self.representations = representations or []
        self.embeddings = []
        self.commits = 0
        self.executes = 0

    def scalars(self, statement):
        if "evidence_representations" in str(statement).lower():
            return FakeScalars(self.representations)
        return FakeScalars(self.evidence)

    def execute(self, statement) -> None:
        self.executes += 1

    def add(self, obj) -> None:
        if isinstance(obj, EvidenceRepresentation):
            self.representations.append(obj)
        if isinstance(obj, EvidenceEmbedding):
            self.embeddings.append(obj)

    def commit(self) -> None:
        self.commits += 1


def make_evidence(evidence_id: str, modality: str, content: str) -> EvidenceUnit:
    return EvidenceUnit(
        evidence_id=evidence_id,
        paper_id="p1",
        page=1,
        modality=modality,
        block_type="table" if modality == "table" else "equation",
        content=content,
        exclude_from_retrieval=False,
        render_policy="visible",
    )


def make_representation(evidence_id: str, repr_type: str = "weak") -> EvidenceRepresentation:
    return EvidenceRepresentation(
        representation_id=f"{evidence_id}_{repr_type}",
        evidence_id=evidence_id,
        repr_type=repr_type,
        text="existing",
        text_hash=f"hash-{evidence_id}",
        status="success",
        is_active=True,
        indexable=True,
    )


def test_formula_enrichment_uses_complete_json() -> None:
    settings = Settings(_env_file=None)
    service = EnrichmentService(
        db=None,
        settings=settings,
        model_gateway=FormulaGateway(settings),
    )
    evidence = EvidenceUnit(
        evidence_id="e1",
        paper_id="p1",
        page=1,
        modality="formula",
        block_type="equation",
        content="L = x + y",
        exclude_from_retrieval=False,
        render_policy="visible",
    )

    proxy, metadata = service._formula_proxy(evidence)

    assert proxy == "该公式定义损失函数。"
    assert metadata["method"] == "llm"


def test_table_enrichment_flattens_json_content() -> None:
    service = EnrichmentService(db=None, settings=Settings(_env_file=None))
    evidence = EvidenceUnit(
        evidence_id="e1",
        paper_id="p1",
        page=1,
        modality="table",
        block_type="table",
        content='{"caption":"Table 1","rows":[["A","B"]]}',
        exclude_from_retrieval=False,
        render_policy="visible",
    )

    proxy, metadata = service._table_proxy(evidence)

    assert "Table 1" in proxy
    assert "A" in proxy
    assert metadata["type"] == "table"


def test_figure_enrichment_resolves_image_source_path(tmp_path) -> None:
    image = tmp_path / "images" / "figure.jpg"
    image.parent.mkdir()
    image.write_bytes(b"fake")
    service = EnrichmentService(
        db=None,
        settings=Settings(_env_file=None, storage_root=str(tmp_path.parent)),
    )
    evidence = EvidenceUnit(
        evidence_id="e1",
        paper_id="p1",
        page=1,
        modality="figure",
        block_type="image",
        content='{"image_source":{"path":"images/figure.jpg"}}',
        exclude_from_retrieval=False,
        render_policy="visible",
    )

    assert service._image_path(
        evidence,
        type("Paper", (), {"paper_id": "p1", "paper_metadata": {"parsed_dir": str(tmp_path)}})(),
    ) == str(image)


def test_enrich_paper_creates_active_representation_without_reembedding() -> None:
    evidence = [make_evidence("e1", "table", '{"caption":"Table 1","rows":[["A","B"]]}')]
    db = FakeSession(evidence=evidence)

    response = EnrichmentService(db=db, settings=Settings(_env_file=None)).enrich_paper(
        Paper(paper_id="p1"), reembed=False
    )

    assert response.enriched_count == 1
    assert response.changed_representation_ids == [db.representations[0].representation_id]
    assert db.executes == 0
    assert db.representations[0].repr_type == "table_summary"
    assert db.representations[0].is_active is True


def test_enrich_paper_batch_resume_leaves_remaining() -> None:
    evidence = [
        make_evidence("e1", "table", '{"caption":"Table 1"}'),
        make_evidence("e2", "formula", "x+y"),
        make_evidence("e3", "table", '{"caption":"Done"}'),
    ]
    representations = [make_representation("e3", "table_summary")]

    response = EnrichmentService(
        db=FakeSession(evidence=evidence, representations=representations),
        settings=Settings(_env_file=None),
    ).enrich_paper(Paper(paper_id="p1"), batch_size=1, resume=True)

    assert response.processed_count == 1
    assert response.remaining_count == 1
    assert response.changed_representation_ids[0].startswith("e1_table_summary_")


def test_enrich_paper_records_single_item_failure() -> None:
    evidence = [
        make_evidence("e1", "table", "bad"),
        make_evidence("e2", "table", '{"caption":"ok"}'),
    ]
    service = EnrichmentService(
        db=FakeSession(evidence=evidence), settings=Settings(_env_file=None)
    )
    original_proxy = service._proxy

    def flaky_proxy(item, all_evidence, all_representations, paper):
        if item.evidence_id == "e1":
            raise ValueError("boom")
        return original_proxy(item, all_evidence, all_representations, paper)

    service._proxy = flaky_proxy

    response = service.enrich_paper(Paper(paper_id="p1"), resume=False)

    assert response.processed_count == 2
    assert response.failed_count == 1
    assert len(response.changed_representation_ids) == 1
    assert response.changed_representation_ids[0].startswith("e2_table_summary_")
    assert any(item.status == "failed" for item in service.db.representations)


def test_enrich_paper_reembeds_candidate_before_activation() -> None:
    evidence = [make_evidence("e1", "table", '{"caption":"Updated"}')]
    old_active = make_representation("e1", "weak")
    db = FakeSession(evidence=evidence, representations=[old_active])

    response = EnrichmentService(db=db, settings=Settings(_env_file=None)).enrich_paper(
        Paper(paper_id="p1"), reembed_changed=True, resume=False
    )

    new_representation = db.representations[-1]
    assert response.failed_count == 0
    assert response.changed_representation_ids == [new_representation.representation_id]
    assert len(db.embeddings) == 1
    assert db.embeddings[0].representation_id == new_representation.representation_id
    assert len(db.embeddings[0].embedding) == VECTOR_DIMENSION
    assert old_active.is_active is False
    assert new_representation.is_active is True


def test_enrich_paper_keeps_old_active_when_incremental_embedding_fails() -> None:
    evidence = [make_evidence("e1", "table", '{"caption":"Updated"}')]
    old_active = make_representation("e1", "weak")
    settings = Settings(_env_file=None)
    db = FakeSession(evidence=evidence, representations=[old_active])

    response = EnrichmentService(
        db=db,
        settings=settings,
        model_gateway=BadEmbeddingGateway(settings),
    ).enrich_paper(Paper(paper_id="p1"), reembed_changed=True, resume=False)

    failed_candidate = db.representations[-1]
    assert response.failed_count == 1
    assert response.changed_representation_ids == []
    assert old_active.is_active is True
    assert failed_candidate.status == "failed"
    assert failed_candidate.is_active is False
    assert failed_candidate.indexable is False
    assert failed_candidate.error_message is not None
