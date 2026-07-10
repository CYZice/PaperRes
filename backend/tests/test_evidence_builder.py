import json

from fastapi.testclient import TestClient

from app.db.session import get_db
from app.main import app
from app.models.evidence_embedding import EvidenceEmbedding
from app.models.evidence_representation import EvidenceRepresentation
from app.models.evidence_unit import EvidenceUnit
from app.models.ingestion_task import IngestionTask
from app.models.paper import Paper
from app.models.resource_asset import ResourceAsset
from app.services.document_structure_fusion import DocumentIR, DocumentIRBlock
from app.services.evidence_builder import EvidenceBuildError, EvidenceBuilderService


class FakeScalars:
    def __init__(self, items) -> None:
        self.items = items

    def all(self):
        return self.items


class FakeSession:
    def __init__(self, paper=None, task=None, evidence=None) -> None:
        self.paper = paper
        self.task = task
        self.evidence = evidence or []
        self.representations = []
        self.assets = []
        self.commits = 0
        self.deletes = 0
        self.executed_tables = []

    def get(self, model, item_id):
        if model is Paper and self.paper and self.paper.paper_id == item_id:
            return self.paper
        if model is EvidenceUnit:
            return next((item for item in self.evidence if item.evidence_id == item_id), None)
        return None

    def scalar(self, statement):
        text = str(statement).lower()
        if "count" in text:
            return len(self.evidence)
        return self.task

    def scalars(self, statement):
        return FakeScalars(self.evidence[1:2])

    def execute(self, statement) -> None:
        self.deletes += 1
        text = str(statement).lower().strip()
        if text.startswith(f"delete from {EvidenceEmbedding.__tablename__}"):
            self.executed_tables.append(EvidenceEmbedding.__tablename__)
        if text.startswith(f"delete from {EvidenceRepresentation.__tablename__}"):
            self.executed_tables.append(EvidenceRepresentation.__tablename__)
            self.representations = []
        if text.startswith(f"delete from {ResourceAsset.__tablename__}"):
            self.executed_tables.append(ResourceAsset.__tablename__)
            self.assets = []
        if text.startswith(f"delete from {EvidenceUnit.__tablename__}"):
            self.executed_tables.append(EvidenceUnit.__tablename__)
            self.evidence = []

    def add(self, obj) -> None:
        if isinstance(obj, EvidenceUnit):
            self.evidence.append(obj)
        elif isinstance(obj, EvidenceRepresentation):
            self.representations.append(obj)
        elif isinstance(obj, ResourceAsset):
            self.assets.append(obj)
        elif isinstance(obj, IngestionTask):
            self.task = obj

    def commit(self) -> None:
        self.commits += 1


def write_json(path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def make_settings(tmp_path):
    return type("Settings", (), {"storage_root": str(tmp_path)})()


def test_build_from_content_list_v2(tmp_path) -> None:
    parsed_dir = tmp_path / "parsed" / "paper_1"
    write_json(
        parsed_dir / "content_list_v2.json",
        [
            [
                {
                    "type": "title",
                    "content": {"title_content": [{"type": "text", "content": "Intro"}]},
                    "bbox": [1, 2, 3, 4],
                },
                {
                    "type": "paragraph",
                    "content": {
                        "paragraph_content": [{"type": "text", "content": "A paragraph."}]
                    },
                },
            ],
            [
                {
                    "type": "table",
                    "content": {"table_caption": ["Table 1"], "table_content": "A|B"},
                    "img_path": "images/table.jpg",
                },
                {
                    "type": "equation_interline",
                    "content": {"math_content": [{"content": "x+y"}]},
                },
            ],
        ],
    )
    pdf_path = tmp_path / "pdfs" / "paper_1.pdf"
    pdf_path.parent.mkdir(parents=True)
    pdf_path.write_bytes(b"%PDF-")
    paper = Paper(
        paper_id="paper_1",
        pdf_path=str(pdf_path),
        paper_metadata={"parsed_dir": str(parsed_dir)},
    )
    task = IngestionTask(task_id="task_1", paper_id="paper_1")
    db = FakeSession(paper=paper, task=task)

    response = EvidenceBuilderService(db, make_settings(tmp_path)).build_for_paper(paper)

    assert response.evidence_count == 4
    assert [item.block_type for item in db.evidence] == [
        "section_heading",
        "text",
        "table",
        "equation",
    ]
    assert db.evidence[0].page == 1
    assert db.evidence[0].evidence_metadata["bbox_format"] == "mineru_0_1000"
    assert db.evidence[0].evidence_metadata["bbox_normalized"] == [0.001, 0.002, 0.003, 0.004]
    assert db.evidence[0].evidence_metadata["bbox_source"] == "content_list_v2"
    assert "bbox_normalized" not in db.evidence[1].evidence_metadata
    assert db.evidence[2].page == 2
    assert db.evidence[2].asset_path == "images/table.jpg"
    assert db.evidence[2].exclude_from_retrieval is False
    assert len(db.representations) == 3
    assert db.representations[0].text == "A paragraph."
    assert any(item.asset_type == "pdf" for item in db.assets)
    assert any(item.asset_type == "table" and item.variant == "markdown" for item in db.assets)
    assert any(item.asset_type == "table" and item.variant == "html" for item in db.assets)
    assert any(item.asset_type == "formula" and item.variant == "latex" for item in db.assets)
    assert task.status == "evidence_built"


def test_build_from_prefixed_content_list_v2(tmp_path) -> None:
    parsed_dir = tmp_path / "parsed" / "paper_1"
    write_json(
        parsed_dir / "uuid_content_list_v2.json",
        [[{"type": "paragraph", "content": {"paragraph_content": ["Body"]}}]],
    )
    paper = Paper(paper_id="paper_1", paper_metadata={"parsed_dir": str(parsed_dir)})
    db = FakeSession(paper=paper)

    response = EvidenceBuilderService(db, make_settings(tmp_path)).build_for_paper(paper)

    assert response.evidence_count == 1
    assert db.representations[0].text == "Body"


def test_build_from_content_list_v1(tmp_path) -> None:
    parsed_dir = tmp_path / "parsed" / "paper_1"
    write_json(
        parsed_dir / "content_list.json",
        [
            {"type": "text", "text": "Body", "page_idx": 0},
            {
                "type": "image",
                "image_caption": ["Figure 1"],
                "img_path": "images/fig.jpg",
                "page_idx": 1,
            },
            {"type": "table", "table_caption": ["Table 1"], "page_idx": 1},
            {"type": "equation", "text": "$x+y$", "page_idx": 2},
        ],
    )
    paper = Paper(paper_id="paper_1", paper_metadata={"parsed_dir": str(parsed_dir)})
    db = FakeSession(paper=paper)

    EvidenceBuilderService(db, make_settings(tmp_path)).build_for_paper(paper)

    assert [item.modality for item in db.evidence] == ["text", "figure", "table", "formula"]
    assert db.evidence[0].page == 1
    figure_representation = next(
        item for item in db.representations if item.evidence_id.endswith("_b2")
    )
    assert figure_representation.text == "Figure 1"
    assert figure_representation.indexable is True


def test_build_maps_lightread_block_types(tmp_path) -> None:
    parsed_dir = tmp_path / "parsed" / "paper_1"
    write_json(
        parsed_dir / "content_list.json",
        [
            {"type": "list", "text": "1. item", "page_idx": 0},
            {"type": "ref_text", "text": "[1] Paper", "page_idx": 0},
            {"type": "code", "text": "print('x')", "page_idx": 0},
            {"type": "header", "text": "Journal Header", "page_idx": 0},
        ],
    )
    paper = Paper(paper_id="paper_1", paper_metadata={"parsed_dir": str(parsed_dir)})
    db = FakeSession(paper=paper)

    EvidenceBuilderService(db, make_settings(tmp_path)).build_for_paper(paper)

    assert [item.block_type for item in db.evidence] == [
        "list",
        "reference_item",
        "code",
        "header_footer",
    ]
    reference = db.evidence[1]
    assert reference.section == "references"
    assert reference.modality == "reference"
    assert reference.exclude_from_retrieval is False
    assert reference.evidence_metadata["retrieval_policy"] == "conditional_include"
    header = db.evidence[-1]
    assert header.exclude_from_retrieval is True
    assert header.evidence_metadata["retrieval_policy"] == "never_include"
    assert header.render_policy == "hidden"
    assert all(item.evidence_id != header.evidence_id for item in db.representations)


def test_section_propagation_marks_back_matter_without_disabling_index(tmp_path) -> None:
    parsed_dir = tmp_path / "parsed" / "paper_1"
    write_json(
        parsed_dir / "content_list.json",
        [
            {"type": "section", "text": "Results", "page_idx": 0},
            {"type": "text", "text": "The main result is strong.", "page_idx": 0},
            {"type": "image", "image_caption": ["Figure 1. Result plot."], "page_idx": 0},
            {"type": "section", "text": "References", "page_idx": 1},
            {"type": "text", "text": "1. Someone. A cited paper. 2020.", "page_idx": 1},
            {"type": "section", "text": "Author contributions", "page_idx": 1},
            {
                "type": "text",
                "text": "A.B. designed the experiments and C.D. performed analysis.",
                "page_idx": 1,
            },
        ],
    )
    paper = Paper(paper_id="paper_1", paper_metadata={"parsed_dir": str(parsed_dir)})
    db = FakeSession(paper=paper)

    EvidenceBuilderService(db, make_settings(tmp_path)).build_for_paper(paper)

    body = db.evidence[1]
    figure = db.evidence[2]
    reference = db.evidence[4]
    contribution = db.evidence[6]
    assert body.section == "results"
    assert body.evidence_metadata["retrieval_policy"] == "default_include"
    assert figure.section == "results"
    assert figure.evidence_metadata["caption"] == "Figure 1. Result plot."
    assert reference.section == "references"
    assert reference.block_type == "reference_item"
    assert reference.evidence_metadata["retrieval_policy"] == "conditional_include"
    assert reference.exclude_from_retrieval is False
    assert contribution.section == "author_contributions"
    assert contribution.block_type == "author_statement"
    assert contribution.evidence_metadata["retrieval_policy"] == "conditional_include"
    assert contribution.exclude_from_retrieval is False
    assert {item.evidence_id for item in db.representations} >= {
        reference.evidence_id,
        contribution.evidence_id,
    }


def test_figure_panels_inherit_caption_and_image_source_path(tmp_path) -> None:
    parsed_dir = tmp_path / "parsed" / "paper_1"
    image_dir = parsed_dir / "images"
    image_dir.mkdir(parents=True)
    (image_dir / "panel-a.jpg").write_bytes(b"jpg")
    (image_dir / "panel-b.jpg").write_bytes(b"jpg")
    write_json(
        parsed_dir / "content_list_v2.json",
        [
            [
                {
                    "type": "chart",
                    "content": {
                        "image_source": {"path": "images/panel-a.jpg"},
                        "content": "a",
                        "chart_caption": [],
                    },
                    "bbox": [100, 100, 300, 300],
                },
                {
                    "type": "chart",
                    "content": {
                        "image_source": {"path": "images/panel-b.jpg"},
                        "content": "b",
                        "chart_caption": [],
                    },
                    "bbox": [310, 100, 500, 300],
                },
                {
                    "type": "chart",
                    "content": "Fig. 1 | Electrochemical properties for different electrolytes.",
                    "bbox": [100, 310, 500, 400],
                },
            ]
        ],
    )
    paper = Paper(paper_id="paper_1", paper_metadata={"parsed_dir": str(parsed_dir)})
    db = FakeSession(paper=paper)

    EvidenceBuilderService(db, make_settings(tmp_path)).build_for_paper(paper)

    panel_a, panel_b, caption = db.evidence
    assert panel_a.asset_path == "images/panel-a.jpg"
    assert panel_a.evidence_metadata["image_source"] == "images/panel-a.jpg"
    assert panel_a.evidence_metadata["panel_label"] == "a"
    assert panel_a.evidence_metadata["figure_label"] == "Fig. 1"
    assert panel_a.evidence_metadata["caption"].startswith("Fig. 1 |")
    assert panel_a.evidence_metadata["caption_source"] == "same_page_figure_caption"
    assert panel_a.bbox == [100, 100, 300, 300]
    assert panel_b.asset_path == "images/panel-b.jpg"
    assert panel_b.evidence_metadata["panel_label"] == "b"
    assert panel_b.evidence_metadata["figure_label"] == "Fig. 1"
    assert caption.evidence_metadata["figure_label"] == "Fig. 1"
    assert any(item.evidence_id == panel_a.evidence_id for item in db.representations)
    figure_assets = [item for item in db.assets if item.asset_type == "figure"]
    assert len(figure_assets) == 2
    assert all(item.mime_type == "image/jpeg" for item in figure_assets)


def test_section_heading_does_not_create_weak_representation(tmp_path) -> None:
    parsed_dir = tmp_path / "parsed" / "paper_1"
    write_json(
        parsed_dir / "content_list.json",
        [
            {"type": "section", "text": "Conclusions", "page_idx": 0},
            {"type": "text", "text": "The actual conclusion text.", "page_idx": 0},
        ],
    )
    paper = Paper(paper_id="paper_1", paper_metadata={"parsed_dir": str(parsed_dir)})
    db = FakeSession(paper=paper)

    EvidenceBuilderService(db, make_settings(tmp_path)).build_for_paper(paper)

    heading = db.evidence[0]
    body = db.evidence[1]
    assert heading.block_type == "section_heading"
    assert heading.exclude_from_retrieval is False
    assert all(item.evidence_id != heading.evidence_id for item in db.representations)
    assert any(item.evidence_id == body.evidence_id for item in db.representations)


def test_title_headings_mark_sections_without_weak_representation(tmp_path) -> None:
    parsed_dir = tmp_path / "parsed" / "paper_1"
    write_json(
        parsed_dir / "content_list_v2.json",
        [
            [
                {
                    "type": "title",
                    "content": {
                        "title_content": [{"type": "text", "content": "References"}],
                        "level": 2,
                    },
                },
                {
                    "type": "list",
                    "content": {"list_items": ["1. Someone. A cited paper."]},
                },
                {
                    "type": "title",
                    "content": {
                        "title_content": [
                            {"type": "text", "content": "Author contributions"}
                        ],
                        "level": 2,
                    },
                },
                {
                    "type": "paragraph",
                    "content": {"paragraph_content": ["A.B. designed the experiments."]},
                },
            ]
        ],
    )
    paper = Paper(paper_id="paper_1", paper_metadata={"parsed_dir": str(parsed_dir)})
    db = FakeSession(paper=paper)

    EvidenceBuilderService(db, make_settings(tmp_path)).build_for_paper(paper)

    references_heading, reference, author_heading, contribution = db.evidence
    assert references_heading.content == "References"
    assert references_heading.block_type == "section_heading"
    assert reference.section == "references"
    assert reference.block_type == "reference_item"
    assert reference.evidence_metadata["retrieval_policy"] == "conditional_include"
    assert author_heading.content == "Author contributions"
    assert author_heading.block_type == "section_heading"
    assert contribution.section == "author_contributions"
    assert contribution.block_type == "author_statement"
    represented = {item.evidence_id for item in db.representations}
    assert references_heading.evidence_id not in represented
    assert author_heading.evidence_id not in represented


def test_back_matter_sections_are_default_excluded(tmp_path) -> None:
    parsed_dir = tmp_path / "parsed" / "paper_1"
    write_json(
        parsed_dir / "content_list_v2.json",
        [
            [
                {
                    "type": "title",
                    "content": {
                        "title_content": [{"type": "text", "content": "Acknowledgements"}],
                        "level": 2,
                    },
                },
                {
                    "type": "paragraph",
                    "content": {"paragraph_content": ["Supported by a grant."]},
                },
                {
                    "type": "title",
                    "content": {
                        "title_content": [{"type": "text", "content": "Competing interests"}],
                        "level": 2,
                    },
                },
                {
                    "type": "paragraph",
                    "content": {"paragraph_content": ["The authors declare no interests."]},
                },
                {
                    "type": "title",
                    "content": {
                        "title_content": [{"type": "text", "content": "Additional information"}],
                        "level": 2,
                    },
                },
                {
                    "type": "paragraph",
                    "content": {"paragraph_content": ["Reprints are available online."]},
                },
            ]
        ],
    )
    paper = Paper(paper_id="paper_1", paper_metadata={"parsed_dir": str(parsed_dir)})
    db = FakeSession(paper=paper)

    EvidenceBuilderService(db, make_settings(tmp_path)).build_for_paper(paper)

    policies = [item.evidence_metadata["retrieval_policy"] for item in db.evidence]
    assert policies == [
        "default_exclude",
        "default_exclude",
        "default_exclude",
        "default_exclude",
        "default_exclude",
        "default_exclude",
    ]
    assert all(item.evidence_metadata["semantic_role"] == "back_matter" for item in db.evidence)
    assert all(item.block_type != "title" for item in db.evidence[::2])
    assert {item.text for item in db.representations} == {
        "Supported by a grant.",
        "The authors declare no interests.",
        "Reprints are available online.",
    }


def test_grobid_metadata_does_not_override_mineru_back_matter_sections(tmp_path) -> None:
    db = FakeSession()
    ir = DocumentIR(
        blocks=[
            DocumentIRBlock(
                type="title",
                content="References",
                metadata={"grobid_section_title": "Electrochemical stability"},
            ),
            DocumentIRBlock(
                type="list",
                content="1. Someone. A cited paper.",
                metadata={"grobid_section_title": "Electrochemical stability"},
            ),
        ],
        metadata={},
    )

    service = EvidenceBuilderService(db, make_settings(tmp_path))
    units, representations = service._build_units_from_ir("paper_1", ir)

    assert units[0].section == "references"
    assert units[0].block_type == "section_heading"
    assert units[1].section == "references"
    assert units[1].block_type == "reference_item"
    assert units[1].evidence_metadata["retrieval_policy"] == "conditional_include"
    assert [item.text for item in representations] == ["1. Someone. A cited paper."]


def test_build_requires_parsed_dir(tmp_path) -> None:
    paper = Paper(paper_id="paper_1", paper_metadata={"parsed_dir": str(tmp_path / "missing")})

    try:
        EvidenceBuilderService(FakeSession(paper=paper), make_settings(tmp_path)).build_for_paper(
            paper
        )
    except EvidenceBuildError as exc:
        assert "Parsed directory" in str(exc)
    else:
        raise AssertionError("Expected missing parsed dir to fail.")


def test_build_requires_content_list(tmp_path) -> None:
    parsed_dir = tmp_path / "parsed" / "paper_1"
    parsed_dir.mkdir(parents=True)
    paper = Paper(paper_id="paper_1", paper_metadata={"parsed_dir": str(parsed_dir)})

    try:
        EvidenceBuilderService(FakeSession(paper=paper), make_settings(tmp_path)).build_for_paper(
            paper
        )
    except EvidenceBuildError as exc:
        assert "content list" in str(exc)
    else:
        raise AssertionError("Expected missing content list to fail.")


def test_rebuild_is_idempotent(tmp_path) -> None:
    parsed_dir = tmp_path / "parsed" / "paper_1"
    write_json(parsed_dir / "content_list.json", [{"type": "text", "text": "Body", "page_idx": 0}])
    paper = Paper(paper_id="paper_1", paper_metadata={"parsed_dir": str(parsed_dir)})
    db = FakeSession(paper=paper, evidence=[EvidenceUnit(evidence_id="old", paper_id="paper_1")])

    service = EvidenceBuilderService(db, make_settings(tmp_path))
    first = service.build_for_paper(paper)
    second = service.build_for_paper(paper)

    assert first.evidence_count == 1
    assert second.evidence_count == 1
    assert len(db.evidence) == 1
    assert db.deletes == 8
    assert db.executed_tables == [
        "resource_assets",
        "evidence_embeddings",
        "evidence_representations",
        "evidence_units",
        "resource_assets",
        "evidence_embeddings",
        "evidence_representations",
        "evidence_units",
    ]


def test_list_paper_evidence_endpoint_supports_limit_offset() -> None:
    paper = Paper(paper_id="paper_1")
    evidence = [
        EvidenceUnit(
            evidence_id="e1",
            paper_id="paper_1",
            modality="text",
            content="one",
            exclude_from_retrieval=False,
            render_policy="visible",
        ),
        EvidenceUnit(
            evidence_id="e2",
            paper_id="paper_1",
            modality="text",
            content="two",
            exclude_from_retrieval=False,
            render_policy="visible",
        ),
    ]
    db = FakeSession(paper=paper, evidence=evidence)

    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    try:
        response = TestClient(app).get("/papers/paper_1/evidence?limit=1&offset=1")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    assert body["limit"] == 1
    assert body["offset"] == 1
    assert body["evidence"][0]["evidence_id"] == "e2"


def test_get_evidence_endpoint_returns_404() -> None:
    db = FakeSession()

    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    try:
        response = TestClient(app).get("/evidence/missing")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 404
