from pathlib import Path


def test_v1_baseline_is_explicit_and_does_not_follow_runtime_orm_metadata():
    source = (Path(__file__).parents[1] / "app/db/migrations/versions/0001_v1_baseline.py").read_text(encoding="utf-8")

    assert "Base.metadata.create_all" not in source
    assert 'op.create_table(\n        "papers"' in source
    assert "Vector(1024)" in source


def test_pdf_hash_migration_cleans_duplicates_before_adding_constraint():
    source = (Path(__file__).parents[1] / "app/db/migrations/versions/0002_pdf_sha256_unique.py").read_text(encoding="utf-8")

    assert "duplicates AS" in source
    assert source.index("DELETE FROM citation_contexts") < source.index("op.create_unique_constraint")


def test_workflow_runs_are_a_dedicated_persistent_table():
    source = (Path(__file__).parents[1] / "app/db/migrations/versions/0003_workflow_runs.py").read_text(
        encoding="utf-8"
    )

    assert '"workflow_runs"' in source
    assert '"request_payload"' in source
    assert '"result_payload"' in source
