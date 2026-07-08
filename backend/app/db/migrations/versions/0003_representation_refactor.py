"""representation refactor

Revision ID: 0003_representation_refactor
Revises: 0002_structure_and_citations
Create Date: 2026-07-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = "0003_representation_refactor"
down_revision: str | None = "0002_structure_and_citations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(
        "citation_contexts_evidence_id_fkey", "citation_contexts", type_="foreignkey"
    )
    op.drop_index("ix_evidence_embeddings_evidence_id", table_name="evidence_embeddings")
    op.drop_table("evidence_embeddings")
    op.drop_index("ix_evidence_units_block_type", table_name="evidence_units")
    op.drop_index("ix_evidence_units_modality", table_name="evidence_units")
    op.drop_index("ix_evidence_units_paper_id", table_name="evidence_units")
    op.drop_table("evidence_units")

    op.create_table(
        "evidence_units",
        sa.Column("evidence_id", sa.String(length=96), nullable=False),
        sa.Column("paper_id", sa.String(length=64), nullable=False),
        sa.Column("page", sa.Integer(), nullable=True),
        sa.Column("section", sa.Text(), nullable=True),
        sa.Column("modality", sa.String(length=50), nullable=False),
        sa.Column("block_type", sa.String(length=50), nullable=True),
        sa.Column("block_order", sa.Integer(), nullable=True),
        sa.Column("exclude_from_retrieval", sa.Boolean(), nullable=False),
        sa.Column("render_policy", sa.String(length=50), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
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
        "evidence_representations",
        sa.Column("representation_id", sa.String(length=128), nullable=False),
        sa.Column("evidence_id", sa.String(length=96), nullable=False),
        sa.Column("repr_type", sa.String(length=50), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("model_name", sa.String(length=100), nullable=True),
        sa.Column("prompt_version", sa.String(length=100), nullable=True),
        sa.Column("text_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=50), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("indexable", sa.Boolean(), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["evidence_id"], ["evidence_units.evidence_id"]),
        sa.PrimaryKeyConstraint("representation_id"),
    )
    op.create_index(
        "ix_evidence_representations_evidence_id",
        "evidence_representations",
        ["evidence_id"],
    )
    op.create_index(
        "ix_evidence_representations_repr_type",
        "evidence_representations",
        ["repr_type"],
    )
    op.create_index(
        "ix_evidence_representations_text_hash",
        "evidence_representations",
        ["text_hash"],
    )
    op.create_index(
        "ix_evidence_representations_status",
        "evidence_representations",
        ["status"],
    )
    op.create_index(
        "ix_evidence_representations_is_active",
        "evidence_representations",
        ["is_active"],
    )
    op.create_index(
        "ix_evidence_representations_indexable",
        "evidence_representations",
        ["indexable"],
    )

    op.create_table(
        "evidence_embeddings",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("representation_id", sa.String(length=128), nullable=False),
        sa.Column("embedding_model", sa.String(length=100), nullable=False),
        sa.Column("text_hash", sa.String(length=64), nullable=False),
        sa.Column("embedding_dim", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=50), nullable=False),
        sa.Column("embedding", Vector(1024), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(
            ["representation_id"], ["evidence_representations.representation_id"]
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "representation_id", "embedding_model", name="uq_embedding_representation_model"
        ),
    )
    op.create_index(
        "ix_evidence_embeddings_representation_id",
        "evidence_embeddings",
        ["representation_id"],
    )
    op.create_index("ix_evidence_embeddings_text_hash", "evidence_embeddings", ["text_hash"])

    op.create_foreign_key(
        "citation_contexts_evidence_id_fkey",
        "citation_contexts",
        "evidence_units",
        ["evidence_id"],
        ["evidence_id"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "citation_contexts_evidence_id_fkey", "citation_contexts", type_="foreignkey"
    )
    op.drop_index("ix_evidence_embeddings_text_hash", table_name="evidence_embeddings")
    op.drop_index("ix_evidence_embeddings_representation_id", table_name="evidence_embeddings")
    op.drop_table("evidence_embeddings")
    op.drop_index("ix_evidence_representations_indexable", table_name="evidence_representations")
    op.drop_index("ix_evidence_representations_is_active", table_name="evidence_representations")
    op.drop_index("ix_evidence_representations_status", table_name="evidence_representations")
    op.drop_index("ix_evidence_representations_text_hash", table_name="evidence_representations")
    op.drop_index("ix_evidence_representations_repr_type", table_name="evidence_representations")
    op.drop_index("ix_evidence_representations_evidence_id", table_name="evidence_representations")
    op.drop_table("evidence_representations")
    op.drop_index("ix_evidence_units_block_type", table_name="evidence_units")
    op.drop_index("ix_evidence_units_modality", table_name="evidence_units")
    op.drop_index("ix_evidence_units_paper_id", table_name="evidence_units")
    op.drop_table("evidence_units")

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
    op.create_foreign_key(
        "citation_contexts_evidence_id_fkey",
        "citation_contexts",
        "evidence_units",
        ["evidence_id"],
        ["evidence_id"],
    )
