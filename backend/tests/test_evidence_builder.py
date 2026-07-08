import json

from fastapi.testclient import TestClient

from app.db.session import get_db
from app.main import app
from app.models.evidence_embedding import EvidenceEmbedding
from app.models.evidence_unit import EvidenceUnit
from app.models.ingestion_task import IngestionTask
from app.models.paper import Paper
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
        if text.startswith(f"delete from {EvidenceUnit.__tablename__}"):
            self.executed_tables.append(EvidenceUnit.__tablename__)
            self.evidence = []

    def add(self, obj) -> None:
        if isinstance(obj, EvidenceUnit):
            self.evidence.append(obj)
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
    paper = Paper(paper_id="paper_1", paper_metadata={"parsed_dir": str(parsed_dir)})
    task = IngestionTask(task_id="task_1", paper_id="paper_1")
    db = FakeSession(paper=paper, task=task)

    response = EvidenceBuilderService(db, make_settings(tmp_path)).build_for_paper(paper)

    assert response.evidence_count == 4
    assert [item.block_type for item in db.evidence] == [
        "heading",
        "paragraph",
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
    assert db.evidence[0].text_proxy == "Body"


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
    assert db.evidence[1].text_proxy == "Figure 1"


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
    assert db.deletes == 4
    assert db.executed_tables == [
        "evidence_embeddings",
        "evidence_units",
        "evidence_embeddings",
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
            text_proxy="one",
        ),
        EvidenceUnit(
            evidence_id="e2",
            paper_id="paper_1",
            modality="text",
            content="two",
            text_proxy="two",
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
