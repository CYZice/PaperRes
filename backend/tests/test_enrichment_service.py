from app.core.config import Settings
from app.models.evidence_unit import EvidenceUnit
from app.services.enrichment_service import EnrichmentService
from app.services.model_gateway import FakeModelGateway


class FormulaGateway(FakeModelGateway):
    def complete_json(self, system: str, user: str):
        return {"explanation": "该公式定义损失函数。"}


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
        text_proxy="L = x + y",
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
        text_proxy="Table 1",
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
        text_proxy="Figure caption",
    )

    assert service._image_path(
        evidence,
        type("Paper", (), {"paper_id": "p1", "paper_metadata": {"parsed_dir": str(tmp_path)}})(),
    ) == str(image)
