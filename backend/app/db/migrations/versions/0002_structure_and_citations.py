"""structure and citations

Revision ID: 0002_structure_and_citations
Revises: 0001_initial_schema
Create Date: 2026-07-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_structure_and_citations"
down_revision: str | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "paper_references",
        sa.Column("reference_id", sa.String(length=96), nullable=False),
        sa.Column("paper_id", sa.String(length=64), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("raw_text", sa.Text(), nullable=True),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("authors", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("year", sa.Integer(), nullable=True),
        sa.Column("venue", sa.Text(), nullable=True),
        sa.Column("doi", sa.String(length=255), nullable=True),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("grobid_bibl_id", sa.String(length=100), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["paper_id"], ["papers.paper_id"]),
        sa.PrimaryKeyConstraint("reference_id"),
        sa.UniqueConstraint("paper_id", "ordinal", name="uq_paper_references_paper_ordinal"),
    )
    op.create_index("ix_paper_references_paper_id", "paper_references", ["paper_id"])
    op.create_index("ix_paper_references_doi", "paper_references", ["doi"])
    op.create_index("ix_paper_references_grobid_bibl_id", "paper_references", ["grobid_bibl_id"])

    op.create_table(
        "citation_contexts",
        sa.Column("context_id", sa.String(length=96), nullable=False),
        sa.Column("paper_id", sa.String(length=64), nullable=False),
        sa.Column("reference_id", sa.String(length=96), nullable=True),
        sa.Column("evidence_id", sa.String(length=96), nullable=True),
        sa.Column("page", sa.Integer(), nullable=True),
        sa.Column("section", sa.Text(), nullable=True),
        sa.Column("marker", sa.String(length=100), nullable=True),
        sa.Column("context_text", sa.Text(), nullable=False),
        sa.Column("metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["evidence_id"], ["evidence_units.evidence_id"]),
        sa.ForeignKeyConstraint(["paper_id"], ["papers.paper_id"]),
        sa.ForeignKeyConstraint(["reference_id"], ["paper_references.reference_id"]),
        sa.PrimaryKeyConstraint("context_id"),
    )
    op.create_index("ix_citation_contexts_paper_id", "citation_contexts", ["paper_id"])
    op.create_index("ix_citation_contexts_reference_id", "citation_contexts", ["reference_id"])


def downgrade() -> None:
    op.drop_index("ix_citation_contexts_reference_id", table_name="citation_contexts")
    op.drop_index("ix_citation_contexts_paper_id", table_name="citation_contexts")
    op.drop_table("citation_contexts")
    op.drop_index("ix_paper_references_grobid_bibl_id", table_name="paper_references")
    op.drop_index("ix_paper_references_doi", table_name="paper_references")
    op.drop_index("ix_paper_references_paper_id", table_name="paper_references")
    op.drop_table("paper_references")
