"""evidence representation fts

Revision ID: 0006_evidence_representation_fts
Revises: 0005_resource_assets
Create Date: 2026-07-10
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006_evidence_representation_fts"
down_revision: str | None = "0005_resource_assets"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_evidence_representations_text_fts
        ON evidence_representations
        USING gin (to_tsvector('english', coalesce(text, '')))
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_evidence_representations_text_fts")
