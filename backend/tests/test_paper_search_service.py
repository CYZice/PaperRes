from app.core.config import Settings
from app.services.paper_search_service import PaperSearchService, normalized_identifier, search_terms


def test_search_terms_preserve_latin_and_cjk_phrase_recall():
    terms = search_terms("固态电解质 Solid Electrolyte")

    assert "固态" in terms
    assert "电解" in terms
    assert "electrolyte" in terms


def test_identifier_normalization_handles_doi_urls_and_arxiv_prefixes():
    assert normalized_identifier("https://doi.org/10.1000/ABC") == "10.1000/abc"
    assert normalized_identifier("arXiv:2401.00001") == "2401.00001"


def test_paper_search_service_initializes_request_metrics():
    assert PaperSearchService(None, Settings(app_env="test")).metrics == {}
