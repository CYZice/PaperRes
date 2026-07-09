from app.core.config import Settings
from app.models.evidence_unit import EvidenceUnit
from app.models.paper_reference import PaperReference
from app.services.grobid_service import GrobidService

TEI = """<?xml version="1.0" encoding="UTF-8"?>
<TEI xmlns="http://www.tei-c.org/ns/1.0">
  <teiHeader>
    <fileDesc>
      <titleStmt><title>Sample Paper</title></titleStmt>
      <sourceDesc>
        <biblStruct>
          <analytic>
            <title>Structured Title</title>
            <author><persName><forename>Alice</forename><surname>Zhang</surname></persName></author>
          </analytic>
          <monogr><title>Journal X</title><imprint><date when="2024"/></imprint></monogr>
          <idno type="DOI">10.1000/example</idno>
        </biblStruct>
      </sourceDesc>
    </fileDesc>
    <profileDesc><abstract><p>This is the abstract.</p></abstract></profileDesc>
  </teiHeader>
  <text>
    <body>
      <div><head>Introduction</head>
        <p>Prior work <ref type="bibr" target="#b0">[1]</ref> is important.</p>
      </div>
    </body>
    <back>
      <listBibl>
        <biblStruct xml:id="b0">
          <analytic>
            <title>Referenced Work</title>
            <author><persName><forename>Bob</forename><surname>Li</surname></persName></author>
          </analytic>
          <monogr><title>Conf Y</title><imprint><date when="2020"/></imprint></monogr>
          <idno type="DOI">10.2000/ref</idno>
          <note type="raw_reference">Bob Li. Referenced Work. Conf Y, 2020.</note>
        </biblStruct>
      </listBibl>
    </back>
  </text>
</TEI>
"""


def test_parse_tei_extracts_metadata_references_and_contexts() -> None:
    service = GrobidService(db=None, settings=Settings(_env_file=None))

    parsed = service.parse_tei(TEI)

    assert parsed["metadata"]["title"] == "Structured Title"
    assert parsed["metadata"]["authors"] == [{"name": "Alice Zhang"}]
    assert parsed["metadata"]["abstract"] == "This is the abstract."
    assert parsed["metadata"]["year"] == 2024
    assert parsed["metadata"]["doi"] == "10.1000/example"
    assert parsed["metadata"]["venue"] == "Journal X"
    assert parsed["references"][0]["title"] == "Referenced Work"
    assert parsed["references"][0]["authors"] == [{"name": "Bob Li"}]
    assert parsed["references"][0]["year"] == 2020
    assert parsed["references"][0]["grobid_bibl_id"] == "b0"
    assert parsed["citation_contexts"][0]["grobid_bibl_id"] == "b0"
    assert parsed["citation_contexts"][0]["marker"] == "[1]"
    assert parsed["citation_contexts"][0]["section"] == "Introduction"
    assert parsed["sections"] == [
        {
            "source": "grobid",
            "part": "body",
            "ordinal": 1,
            "title": "Introduction",
            "section_type": "introduction",
            "section_path": ["Introduction"],
            "section_path_key": "body/introduction/001/introduction",
            "xml_id": None,
            "coords": [],
        }
    ]
    assert parsed["callouts"][0]["type"] == "bibr"
    assert parsed["callouts"][0]["target"] == "b0"


class FakeResponse:
    text = TEI

    def raise_for_status(self) -> None:
        return None


class FakeHttp:
    def __init__(self) -> None:
        self.posts = []

    def post(self, url, files=None, data=None, timeout=None):
        self.posts.append({"url": url, "files": files, "data": data, "timeout": timeout})
        return FakeResponse()


class FakeScalarResult:
    def __init__(self, rows) -> None:
        self.rows = rows

    def all(self):
        return self.rows


class FakeDb:
    def __init__(self, evidence) -> None:
        self.evidence = evidence
        self.added = []

    def scalars(self, statement):
        return FakeScalarResult(self.evidence)

    def add(self, item) -> None:
        self.added.append(item)


def test_process_pdf_requests_ids_sentences_and_coordinates(tmp_path) -> None:
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    http = FakeHttp()
    service = GrobidService(db=None, settings=Settings(_env_file=None), http_client=http)

    assert service._process_pdf(pdf) == TEI

    data = http.posts[0]["data"]
    assert ("includeRawCitations", "1") in data
    assert ("generateIDs", "1") in data
    assert ("segmentSentences", "1") in data
    assert ("teiCoordinates", "biblStruct") in data


def test_parse_tei_ignores_bibr_refs_inside_list_bibl() -> None:
    service = GrobidService(db=None, settings=Settings(_env_file=None))
    tei = TEI.replace(
        "<note type=\"raw_reference\">Bob Li. Referenced Work. Conf Y, 2020.</note>",
        "<note type=\"raw_reference\">Bob Li. Referenced Work. Conf Y, 2020. "
        "<ref type=\"bibr\" target=\"#b0\">[1]</ref></note>",
    )

    parsed = service.parse_tei(tei)

    assert len(parsed["references"]) == 1
    assert len(parsed["citation_contexts"]) == 1


def test_replace_contexts_records_alignment_provenance() -> None:
    evidence = [
        EvidenceUnit(
            evidence_id="ev_1",
            paper_id="paper_1",
            page=2,
            section="introduction",
            modality="text",
            content="Prior work is important.",
            exclude_from_retrieval=False,
            render_policy="visible",
        )
    ]
    reference = PaperReference(
        reference_id="paper_1_ref_1",
        paper_id="paper_1",
        ordinal=1,
        grobid_bibl_id="b0",
    )
    db = FakeDb(evidence)
    rows = [
        {
            "grobid_bibl_id": "b0",
            "section": "Introduction",
            "marker": "[1]",
            "context_text": "Prior work is important.",
            "metadata": {"source": "grobid"},
        }
    ]

    contexts = GrobidService(db=db, settings=Settings(_env_file=None))._replace_contexts(
        "paper_1", rows, [reference]
    )

    metadata = contexts[0].context_metadata
    assert metadata["reference_id"] == "paper_1_ref_1"
    assert metadata["reference_ordinal"] == 1
    assert metadata["matched_evidence_id"] == "ev_1"
    assert metadata["alignment_method"] == "exact"
    assert metadata["alignment_score"] == 1.0
