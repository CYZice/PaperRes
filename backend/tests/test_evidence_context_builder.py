from app.models.evidence_representation import EvidenceRepresentation
from app.models.evidence_unit import EvidenceUnit
from app.models.paper import Paper
from app.services.evidence_context_builder import EvidenceContextBuilder


class FakeScalars:
    def __init__(self, items) -> None:
        self.items = items

    def all(self):
        return self.items


class FakeSession:
    def __init__(self, paper=None, evidence=None, representations=None) -> None:
        self.paper = paper
        self.evidence = evidence or []
        self.representations = representations or []

    def get(self, model, item_id):
        if model is EvidenceUnit:
            return next((item for item in self.evidence if item.evidence_id == item_id), None)
        if model is Paper and self.paper and self.paper.paper_id == item_id:
            return self.paper
        return None

    def scalars(self, statement):
        if "evidence_representations" in str(statement).lower():
            return FakeScalars(self.representations)
        return FakeScalars(self.evidence)


def make_evidence(
    evidence_id: str,
    modality: str,
    content: str,
    block_order: int,
    block_type: str = "text",
    bbox=None,
    exclude: bool = False,
) -> EvidenceUnit:
    return EvidenceUnit(
        evidence_id=evidence_id,
        paper_id="p1",
        page=1,
        section="Methods",
        modality=modality,
        block_type=block_type,
        block_order=block_order,
        content=content,
        bbox=bbox,
        exclude_from_retrieval=exclude,
        render_policy="hidden" if exclude else "visible",
    )


def make_representation(evidence_id: str, text: str) -> EvidenceRepresentation:
    return EvidenceRepresentation(
        representation_id=f"{evidence_id}_weak",
        evidence_id=evidence_id,
        repr_type="weak",
        text=text,
        text_hash=f"hash-{evidence_id}",
        status="success",
        is_active=True,
        indexable=True,
    )


def test_extracts_labels_for_multimodal_evidence() -> None:
    builder = EvidenceContextBuilder(FakeSession())

    assert builder.extract_label("figure", "Fig. 1(a) Ablation") == "Figure 1(a)"
    assert builder.extract_label("figure", "如图1所示") == "Figure 1"
    assert builder.extract_label("table", "Table I Results") == "Table 1"
    assert builder.extract_label("formula", "Eq. (3)") == "Equation 3"


def test_builds_context_from_neighbors_and_reference_sentences() -> None:
    evidence = [
        make_evidence("t1", "text", "Before paragraph.", 1),
        make_evidence("h1", "text", "Journal header", 2, "header_footer", exclude=True),
        make_evidence("f1", "figure", "Figure 2. Ablation results.", 3, "image"),
        make_evidence("t2", "text", "After paragraph.", 4),
        make_evidence("t3", "text", "As shown in Fig. 2, the module helps.", 5),
    ]
    representations = [
        make_representation("f1", "Figure 2. Ablation results."),
        make_representation("t3", "As shown in Fig. 2, the module helps."),
    ]
    db = FakeSession(
        paper=Paper(paper_id="p1", title="Paper Title"),
        evidence=evidence,
        representations=representations,
    )

    context = EvidenceContextBuilder(db).build_for_evidence("f1")

    assert context["label"] == "Figure 2"
    assert [item["evidence_id"] for item in context["before_blocks"]] == ["t1"]
    assert [item["evidence_id"] for item in context["after_blocks"]][:1] == ["t2"]
    assert context["reference_sentences"][0]["evidence_id"] == "t3"
    assert "Journal header" not in context["context_text"]
    assert "Paper Title" in context["context_text"]


def test_before_after_limits_and_reading_order() -> None:
    evidence = [
        make_evidence("b1", "text", "Older before.", 1),
        make_evidence("b2", "text", "Nearest before.", 2),
        make_evidence("cur", "text", "Current.", 3),
        make_evidence("a1", "text", "First after.", 4),
        make_evidence("a2", "text", "Second after.", 5),
    ]
    db = FakeSession(
        paper=Paper(paper_id="p1", title="Paper Title"),
        evidence=evidence,
        representations=[],
    )

    context = EvidenceContextBuilder(db).build_for_evidence("cur", before_k=2, after_k=1)

    assert [item["evidence_id"] for item in context["before_blocks"]] == ["b1", "b2"]
    assert [item["evidence_id"] for item in context["after_blocks"]] == ["a1"]


def test_builds_spatial_neighbors_and_truncates_context() -> None:
    long_text = "alpha " * 400
    evidence = [
        make_evidence("above", "text", long_text, 1, bbox=[100, 100, 900, 200]),
        make_evidence("tbl", "table", "Table 1. Results", 2, "table", bbox=[100, 250, 900, 500]),
        make_evidence("below", "text", "below text", 3, bbox=[100, 520, 900, 600]),
    ]
    db = FakeSession(
        paper=Paper(paper_id="p1", title="Paper Title"),
        evidence=evidence,
        representations=[make_representation("tbl", "Table 1. Results")],
    )

    context = EvidenceContextBuilder(db).build_for_evidence("tbl")

    assert context["label"] == "Table 1"
    assert {item["relation"] for item in context["spatial_neighbors"]} == {"above", "below"}
    assert len(context["context_text"]) <= 1502


def test_target_caption_prefers_weak_representation_over_active_enriched() -> None:
    evidence = [make_evidence("fig", "figure", "raw figure", 1, "image")]
    db = FakeSession(
        paper=Paper(paper_id="p1", title="Paper Title"),
        evidence=evidence,
        representations=[
            make_representation("fig", "Figure 1. Clean caption."),
            EvidenceRepresentation(
                representation_id="fig_vision",
                evidence_id="fig",
                repr_type="figure_vision",
                text="polluted enriched text",
                text_hash="hash",
                status="success",
                is_active=True,
                indexable=True,
            ),
        ],
    )

    context = EvidenceContextBuilder(db).build_for_evidence("fig")

    assert context["caption"] == "Figure 1. Clean caption."
    assert "polluted enriched text" not in context["context_text"]
