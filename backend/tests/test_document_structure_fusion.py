import json

from app.models.evidence_embedding import EvidenceEmbedding
from app.models.evidence_representation import EvidenceRepresentation
from app.models.evidence_unit import EvidenceUnit
from app.models.paper import Paper
from app.services.document_structure_fusion import DocumentStructureFusionService
from app.services.evidence_builder import EvidenceBuilderService


class FakeSession:
    def __init__(self) -> None:
        self.evidence = []
        self.representations = []
        self.executed_tables = []
        self.commits = 0

    def execute(self, statement) -> None:
        text = str(statement).lower().strip()
        if text.startswith(f"delete from {EvidenceEmbedding.__tablename__}"):
            self.executed_tables.append(EvidenceEmbedding.__tablename__)
        if text.startswith(f"delete from {EvidenceRepresentation.__tablename__}"):
            self.executed_tables.append(EvidenceRepresentation.__tablename__)
            self.representations = []
        if text.startswith(f"delete from {EvidenceUnit.__tablename__}"):
            self.executed_tables.append(EvidenceUnit.__tablename__)
            self.evidence = []

    def add(self, obj) -> None:
        if isinstance(obj, EvidenceUnit):
            self.evidence.append(obj)
        elif isinstance(obj, EvidenceRepresentation):
            self.representations.append(obj)

    def scalar(self, statement):
        return None

    def commit(self) -> None:
        self.commits += 1


def settings(tmp_path, enable_grobid=False):
    return type(
        "Settings",
        (),
        {"storage_root": str(tmp_path), "enable_grobid": enable_grobid},
    )()


def write_json(path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def layout_with_figures():
    return {
        "pdf_info": [
            {
                "para_blocks": [
                    {
                        "type": "title",
                        "level": 2,
                        "index": 1,
                        "bbox": [100, 100, 300, 130],
                        "lines": [{"spans": [{"content": "Methods"}]}],
                    },
                    {
                        "type": "text",
                        "index": 2,
                        "bbox": [100, 140, 700, 200],
                        "lines": [{"spans": [{"content": "We measured cell stability."}]}],
                    },
                    {
                        "type": "chart",
                        "bbox": [100, 210, 300, 400],
                        "index": 3,
                        "blocks": [
                            {
                                "type": "chart_body",
                                "lines": [
                                    {
                                        "spans": [
                                            {
                                                "type": "chart",
                                                "image_path": "panel-a.jpg",
                                            }
                                        ]
                                    }
                                ],
                            }
                        ],
                    },
                    {
                        "type": "chart",
                        "bbox": [310, 210, 500, 400],
                        "index": 4,
                        "blocks": [
                            {
                                "type": "chart_body",
                                "lines": [
                                    {
                                        "spans": [
                                            {
                                                "type": "chart",
                                                "image_path": "panel-b.jpg",
                                            }
                                        ]
                                    }
                                ],
                            },
                            {
                                "type": "chart_caption",
                                "lines": [
                                    {
                                        "spans": [
                                            {"content": "Fig. 1 | Stability curves for both cells."}
                                        ]
                                    }
                                ],
                            },
                        ],
                    },
                ],
                "discarded_blocks": [{"type": "header", "bbox": [0, 0, 1000, 20]}],
            }
        ]
    }


def test_fusion_reads_mineru_layout_and_propagates_figure_metadata(tmp_path) -> None:
    parsed_dir = tmp_path / "parsed" / "paper_1"
    write_json(parsed_dir / "layout.json", layout_with_figures())
    write_json(
        parsed_dir / "paper_content_list_v2.json",
        [
            [
                {
                    "type": "chart",
                    "bbox": [188, 613, 327, 725],
                    "content": {
                        "image_source": {"path": "images/panel-a.jpg"},
                        "content": "a",
                    },
                },
                {
                    "type": "chart",
                    "bbox": [334, 610, 480, 718],
                    "content": {
                        "image_source": {"path": "images/panel-b.jpg"},
                        "content": "b",
                    },
                },
            ]
        ],
    )

    ir = DocumentStructureFusionService(parsed_dir).build()

    figures = [item for item in ir.blocks if item.type == "chart"]
    assert len(figures) == 2
    assert [item.img_path for item in figures] == ["images/panel-a.jpg", "images/panel-b.jpg"]
    assert {item.metadata["figure_label"] for item in figures} == {"Fig. 1"}
    assert all(item.metadata["caption"].startswith("Fig. 1") for item in figures)
    assert ir.metadata["fusion_stats"]["visual_assets"] == 2


def test_fusion_prefers_content_list_bbox_for_layout_assets(tmp_path) -> None:
    parsed_dir = tmp_path / "parsed" / "paper_1"
    write_json(parsed_dir / "layout.json", layout_with_figures())
    write_json(
        parsed_dir / "paper_content_list_v2.json",
        [
            [
                {
                    "type": "paragraph",
                    "bbox": [100, 140, 700, 200],
                    "content": {
                        "paragraph_content": [
                            {"type": "text", "content": "We measured cell stability."}
                        ]
                    },
                },
                {
                    "type": "chart",
                    "bbox": [188, 613, 327, 725],
                    "content": {"image_source": {"path": "images/panel-a.jpg"}},
                },
                {
                    "type": "chart",
                    "bbox": [334, 610, 480, 718],
                    "content": {"image_source": {"path": "images/panel-b.jpg"}},
                },
            ]
        ],
    )

    ir = DocumentStructureFusionService(parsed_dir).build()

    text = next(item for item in ir.blocks if item.content == "We measured cell stability.")
    figures = [item for item in ir.blocks if item.type == "chart"]
    assert text.bbox == [100, 140, 700, 200]
    assert figures[0].bbox == [188, 613, 327, 725]
    assert figures[1].bbox == [334, 610, 480, 718]


def test_fusion_never_falls_back_to_layout_bbox_for_text(tmp_path) -> None:
    parsed_dir = tmp_path / "parsed" / "paper_1"
    layout_text = "After 100 cycles, the Li surface shows substan- tial cracking."
    content_text = "After 100 cycles, the Li surface shows substantial cracking."
    write_json(
        parsed_dir / "layout.json",
        {
            "pdf_info": [
                {
                    "para_blocks": [
                        {
                            "type": "text",
                            "index": 13,
                            "bbox": [299, 515, 555, 748],
                            "lines": [
                                {
                                    "spans": [
                                        {"content": layout_text}
                                    ]
                                }
                            ],
                        }
                    ]
                }
            ]
        },
    )
    write_json(
        parsed_dir / "paper_content_list_v2.json",
        [
            [
                {
                    "type": "paragraph",
                    "bbox": [502, 651, 932, 946],
                    "content": {
                        "paragraph_content": [
                            {
                                "type": "text",
                                "content": content_text,
                            }
                        ]
                    },
                }
            ]
        ],
    )

    ir = DocumentStructureFusionService(parsed_dir).build()

    assert ir.blocks[0].content == content_text
    assert ir.blocks[0].bbox == [502, 651, 932, 946]
    assert ir.blocks[0].metadata["bbox_source"] == "content_list_v2"


def test_fusion_ignores_content_list_structural_level_in_text(tmp_path) -> None:
    parsed_dir = tmp_path / "parsed" / "paper_1"
    write_json(
        parsed_dir / "content_list_v2.json",
        [
            [
                {
                    "type": "title",
                    "content": {
                        "title_content": [{"type": "text", "content": "Conclusions"}],
                        "level": 2,
                    },
                    "bbox": [10, 20, 100, 40],
                }
            ]
        ],
    )

    ir = DocumentStructureFusionService(parsed_dir).build()

    assert ir.blocks[0].content == "Conclusions"


def test_evidence_build_uses_content_list_ir_with_layout_enrichment(tmp_path) -> None:
    parsed_dir = tmp_path / "parsed" / "paper_1"
    write_json(parsed_dir / "layout.json", layout_with_figures())
    write_json(
        parsed_dir / "content_list_v2.json",
        [
            [
                {
                    "type": "chart",
                    "bbox": [188, 613, 327, 725],
                    "content": {
                        "image_source": {"path": "images/panel-a.jpg"},
                        "content": "a",
                    },
                },
                {
                    "type": "chart",
                    "bbox": [334, 610, 480, 718],
                    "content": {
                        "image_source": {"path": "images/panel-b.jpg"},
                        "content": "b",
                    },
                },
            ]
        ],
    )
    (parsed_dir / "images").mkdir(parents=True)
    (parsed_dir / "images" / "panel-a.jpg").write_bytes(b"panel-a")
    (parsed_dir / "images" / "panel-b.jpg").write_bytes(b"panel-b")
    paper = Paper(paper_id="paper_1", paper_metadata={"parsed_dir": str(parsed_dir)})
    db = FakeSession()

    response = EvidenceBuilderService(db, settings(tmp_path)).build_for_paper(paper)

    assert response.source_file.endswith("content_list_v2.json")
    figures = [item for item in db.evidence if item.modality == "figure"]
    assert len(figures) == 2
    assert all(item.asset_path for item in figures)
    assert {item.evidence_metadata["figure_group_id"] for item in figures} == {"fig._1"}
    assert figures[0].bbox == [188, 613, 327, 725]
    assert figures[0].evidence_metadata["bbox_source"] == "content_list_v2"
    assert figures[0].evidence_metadata["resource_key"].startswith("resource:paper_1:")
    assert figures[0].evidence_metadata["asset_sha256"]
    assert figures[0].evidence_metadata["asset_relative_path"] == "images/panel-a.jpg"
    assert paper.paper_metadata["parse_quality"]["evidence_count"] == 2
    assert paper.paper_metadata["parse_quality"]["asset_count"] == 2
    assert paper.paper_metadata["document_ir_version"] == "document-ir-v1"


def test_evidence_build_keeps_empty_visual_assets_from_content_list(tmp_path) -> None:
    parsed_dir = tmp_path / "parsed" / "paper_1"
    write_json(parsed_dir / "layout.json", layout_with_figures())
    write_json(
        parsed_dir / "content_list_v2.json",
        [
            [
                {
                    "type": "chart",
                    "bbox": [188, 613, 327, 725],
                    "content": {
                        "image_source": {"path": "images/panel-a.jpg"},
                        "content": "",
                    },
                }
            ]
        ],
    )
    paper = Paper(paper_id="paper_1", paper_metadata={"parsed_dir": str(parsed_dir)})
    db = FakeSession()

    EvidenceBuilderService(db, settings(tmp_path)).build_for_paper(paper)

    assert len(db.evidence) == 1
    assert db.evidence[0].modality == "figure"
    assert db.evidence[0].asset_path == "images/panel-a.jpg"
    assert db.evidence[0].bbox == [188, 613, 327, 725]


def test_evidence_build_falls_back_to_content_list_without_layout(tmp_path) -> None:
    parsed_dir = tmp_path / "parsed" / "paper_1"
    write_json(
        parsed_dir / "content_list_v2.json",
        [[{"type": "paragraph", "content": {"paragraph_content": ["fallback body"]}}]],
    )
    paper = Paper(paper_id="paper_1", paper_metadata={"parsed_dir": str(parsed_dir)})
    db = FakeSession()

    response = EvidenceBuilderService(db, settings(tmp_path)).build_for_paper(paper)

    assert response.source_file.endswith("content_list_v2.json")
    assert db.evidence[0].content == "fallback body"
