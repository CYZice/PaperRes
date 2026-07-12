import inspect
from types import SimpleNamespace

from app.services.evidence_builder import EvidenceBuilderService


def test_evidence_delete_removes_citation_context_reference_first():
    calls = []

    class Db:
        def execute(self, statement):
            calls.append(str(statement))

        def scalars(self, _statement):
            return SimpleNamespace(all=lambda: [])

        def delete(self, _row):
            pass

    service = EvidenceBuilderService(Db(), SimpleNamespace(storage_root="."))
    service._delete_evidence(SimpleNamespace(evidence_id="ev_1"))

    assert "citation_contexts.evidence_id" in calls[0]


def test_full_rebuild_flushes_before_recreating_deterministic_evidence_ids():
    source = inspect.getsource(EvidenceBuilderService.build_for_paper)

    assert "self._delete_all(paper.paper_id)\n            self.db.flush()" in source
