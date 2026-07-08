from app.models.evidence_unit import EvidenceUnit
from app.models.paper import Paper
from app.models.paper_reference import PaperReference
from app.schemas.references import ReferenceFormatRequest
from app.services.reference_format_service import ReferenceFormatError, ReferenceFormatService


class FakeScalars:
    def __init__(self, rows) -> None:
        self.rows = rows

    def all(self):
        return self.rows


class FakeSession:
    def __init__(self) -> None:
        self.evidence = [
            EvidenceUnit(
                evidence_id="e1",
                paper_id="p1",
                modality="text",
                content="a",
                exclude_from_retrieval=False,
                render_policy="visible",
            ),
            EvidenceUnit(
                evidence_id="e2",
                paper_id="p1",
                modality="text",
                content="b",
                exclude_from_retrieval=False,
                render_policy="visible",
            ),
            EvidenceUnit(
                evidence_id="e3",
                paper_id="p2",
                modality="text",
                content="c",
                exclude_from_retrieval=False,
                render_policy="visible",
            ),
        ]
        self.papers = {
            "p1": Paper(paper_id="p1", title="Paper One", authors=[{"name": "A"}], year=2024),
            "p2": Paper(paper_id="p2", title="Paper Two", authors=None, year=None),
        }

    def scalars(self, statement):
        return FakeScalars(self.evidence)

    def get(self, model, item_id):
        return self.papers.get(item_id)


def test_format_references_deduplicates_by_paper() -> None:
    response = ReferenceFormatService(FakeSession()).format(
        ReferenceFormatRequest(evidence_ids=["e1", "e2", "e3"], style="ieee")
    )

    assert len(response.references) == 2
    assert response.references[0].startswith('[1] A, "Paper One"')
    assert "Paper Two" in response.references[1]


def test_format_references_rejects_unknown_style() -> None:
    try:
        ReferenceFormatService(FakeSession()).format(
            ReferenceFormatRequest(evidence_ids=["e1"], style="mla")
        )
    except ReferenceFormatError as exc:
        assert "gbt7714" in str(exc)
    else:
        raise AssertionError("Expected bad style to fail.")


def test_format_structured_reference_falls_back_to_raw_text() -> None:
    reference = PaperReference(
        reference_id="r1",
        paper_id="p1",
        ordinal=1,
        raw_text="Raw reference text.",
    )

    text = ReferenceFormatService(FakeSession())._format_item(reference, "gbt7714", 1)

    assert text == "[1] Raw reference text."
