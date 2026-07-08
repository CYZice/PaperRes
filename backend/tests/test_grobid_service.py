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
