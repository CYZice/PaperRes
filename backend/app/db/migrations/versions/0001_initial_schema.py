"""initial schema

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-07-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "papers",
        sa.Column("paper_id", sa.String(length=64), nullable=False),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("authors", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("year", sa.Integer(), nullable=True),
        sa.Column("doi", sa.String(length=255), nullable=True),
        sa.Column("arxiv_id", sa.String(length=100), nullable=True),
        sa.Column("venue", sa.Text(), nullable=True),
        sa.Column("abstract", sa.Text(), nullable=True),
        sa.Column("source_type", sa.String(length=50), nullable=True),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("pdf_path", sa.Text(), nullable=True),
        sa.Column("metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("paper_id"),
    )
    op.create_index("ix_papers_doi", "papers", ["doi"])
    op.create_index("ix_papers_arxiv_id", "papers", ["arxiv_id"])
    op.create_table(
        "ingestion_tasks",
        sa.Column("task_id", sa.String(length=64), nullable=False),
        sa.Column("paper_id", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=50), nullable=False),
        sa.Column("stage", sa.String(length=100), nullable=True),
        sa.Column("progress", sa.Float(), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["paper_id"], ["papers.paper_id"]),
        sa.PrimaryKeyConstraint("task_id"),
    )
    op.create_index("ix_ingestion_tasks_paper_id", "ingestion_tasks", ["paper_id"])
    op.create_table(
        "evidence_units",
        sa.Column("evidence_id", sa.String(length=96), nullable=False),
        sa.Column("paper_id", sa.String(length=64), nullable=False),
        sa.Column("page", sa.Integer(), nullable=True),
        sa.Column("section", sa.Text(), nullable=True),
        sa.Column("modality", sa.String(length=50), nullable=False),
        sa.Column("block_type", sa.String(length=50), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("text_proxy", sa.Text(), nullable=False),
        sa.Column("bbox", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("asset_path", sa.Text(), nullable=True),
        sa.Column("parser", sa.String(length=50), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["paper_id"], ["papers.paper_id"]),
        sa.PrimaryKeyConstraint("evidence_id"),
    )
    op.create_index("ix_evidence_units_paper_id", "evidence_units", ["paper_id"])
    op.create_index("ix_evidence_units_modality", "evidence_units", ["modality"])
    op.create_index("ix_evidence_units_block_type", "evidence_units", ["block_type"])
    op.create_table(
        "evidence_embeddings",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("evidence_id", sa.String(length=96), nullable=False),
        sa.Column("embedding_model", sa.String(length=100), nullable=False),
        sa.Column("embedding", Vector(1024), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["evidence_id"], ["evidence_units.evidence_id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_evidence_embeddings_evidence_id", "evidence_embeddings", ["evidence_id"])


def downgrade() -> None:
    op.drop_index("ix_evidence_embeddings_evidence_id", table_name="evidence_embeddings")
    op.drop_table("evidence_embeddings")
    op.drop_index("ix_evidence_units_block_type", table_name="evidence_units")
    op.drop_index("ix_evidence_units_modality", table_name="evidence_units")
    op.drop_index("ix_evidence_units_paper_id", table_name="evidence_units")
    op.drop_table("evidence_units")
    op.drop_index("ix_ingestion_tasks_paper_id", table_name="ingestion_tasks")
    op.drop_table("ingestion_tasks")
    op.drop_index("ix_papers_arxiv_id", table_name="papers")
    op.drop_index("ix_papers_doi", table_name="papers")
    op.drop_table("papers")
