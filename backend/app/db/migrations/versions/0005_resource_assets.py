"""resource assets

Revision ID: 0005_resource_assets
Revises: 0004_parse_stability
Create Date: 2026-07-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_resource_assets"
down_revision: str | None = "0004_parse_stability"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "resource_assets",
        sa.Column("asset_id", sa.String(length=128), nullable=False),
        sa.Column("paper_id", sa.String(length=64), nullable=False),
        sa.Column("evidence_id", sa.String(length=96), nullable=True),
        sa.Column("asset_type", sa.String(length=50), nullable=False),
        sa.Column("variant", sa.String(length=50), nullable=False),
        sa.Column("mime_type", sa.String(length=100), nullable=False),
        sa.Column("relative_path", sa.Text(), nullable=True),
        sa.Column("content_text", sa.Text(), nullable=True),
        sa.Column("source_page", sa.Integer(), nullable=True),
        sa.Column("bbox_normalized", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("file_name", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["evidence_id"], ["evidence_units.evidence_id"]),
        sa.ForeignKeyConstraint(["paper_id"], ["papers.paper_id"]),
        sa.PrimaryKeyConstraint("asset_id"),
        sa.UniqueConstraint(
            "paper_id",
            "evidence_id",
            "asset_type",
            "variant",
            name="uq_resource_assets_evidence_variant",
        ),
    )
    op.create_index("ix_resource_assets_paper_id", "resource_assets", ["paper_id"])
    op.create_index("ix_resource_assets_evidence_id", "resource_assets", ["evidence_id"])
    op.create_index("ix_resource_assets_asset_type", "resource_assets", ["asset_type"])
    op.create_index("ix_resource_assets_variant", "resource_assets", ["variant"])
    op.create_index(
        "uq_resource_assets_paper_variant_null_evidence",
        "resource_assets",
        ["paper_id", "asset_type", "variant"],
        unique=True,
        postgresql_where=sa.text("evidence_id IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_resource_assets_paper_variant_null_evidence", table_name="resource_assets")
    op.drop_index("ix_resource_assets_variant", table_name="resource_assets")
    op.drop_index("ix_resource_assets_asset_type", table_name="resource_assets")
    op.drop_index("ix_resource_assets_evidence_id", table_name="resource_assets")
    op.drop_index("ix_resource_assets_paper_id", table_name="resource_assets")
    op.drop_table("resource_assets")
