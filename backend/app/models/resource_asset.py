from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ResourceAsset(Base):
    __tablename__ = "resource_assets"
    __table_args__ = (
        UniqueConstraint(
            "paper_id",
            "evidence_id",
            "asset_type",
            "variant",
            name="uq_resource_assets_evidence_variant",
        ),
    )

    asset_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    paper_id: Mapped[str] = mapped_column(ForeignKey("papers.paper_id"), index=True)
    evidence_id: Mapped[str | None] = mapped_column(
        ForeignKey("evidence_units.evidence_id"), index=True
    )
    asset_type: Mapped[str] = mapped_column(String(50), index=True)
    variant: Mapped[str] = mapped_column(String(50), index=True)
    mime_type: Mapped[str] = mapped_column(String(100))
    relative_path: Mapped[str | None] = mapped_column(Text)
    content_text: Mapped[str | None] = mapped_column(Text)
    source_page: Mapped[int | None]
    bbox_normalized: Mapped[list[float] | None] = mapped_column(JSONB)
    file_name: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
