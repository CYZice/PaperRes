from app.core.config import Settings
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
            "section_path": ["Introduction"],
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
