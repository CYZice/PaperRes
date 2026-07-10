"""v1 contract reset baseline.

Revision ID: 0001_v1_baseline
Revises:
"""

from collections.abc import Sequence

from alembic import op

# Import every mapped model before Base.metadata is evaluated.
from app.models import citation_context, evidence_embedding, evidence_representation
from app.models import evidence_unit, ingestion_task, paper, paper_content, paper_reference, resource_asset
from app.db.base import Base

revision: str = "0001_v1_baseline"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    Base.metadata.create_all(bind=op.get_bind())


def downgrade() -> None:
    Base.metadata.drop_all(bind=op.get_bind())
