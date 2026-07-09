"""parse stability

Revision ID: 0004_parse_stability
Revises: 0003_representation_refactor
Create Date: 2026-07-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_parse_stability"
down_revision: str | None = "0003_representation_refactor"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("papers", sa.Column("pdf_sha256", sa.String(length=64), nullable=True))
    op.create_index(
        "uq_papers_pdf_sha256",
        "papers",
        ["pdf_sha256"],
        unique=True,
        postgresql_where=sa.text("pdf_sha256 IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_papers_pdf_sha256", table_name="papers")
    op.drop_column("papers", "pdf_sha256")
