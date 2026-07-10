from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class Paper(Base):
    __tablename__ = "papers"

    paper_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    paper_uid: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    title: Mapped[str | None] = mapped_column(Text)
    authors: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    year: Mapped[int | None] = mapped_column(Integer)
    doi: Mapped[str | None] = mapped_column(String(255), index=True)
    arxiv_id: Mapped[str | None] = mapped_column(String(100), index=True)
    venue: Mapped[str | None] = mapped_column(Text)
    abstract: Mapped[str | None] = mapped_column(Text)
    source_type: Mapped[str | None] = mapped_column(String(50))
    source_provenance: Mapped[str | None] = mapped_column(String(50), index=True)
    source_url: Mapped[str | None] = mapped_column(Text)
    pdf_path: Mapped[str | None] = mapped_column(Text)
    pdf_sha256: Mapped[str | None] = mapped_column(String(64))
    publication_type: Mapped[str | None] = mapped_column(String(50), index=True)
    language: Mapped[str | None] = mapped_column(String(20), index=True)
    keywords: Mapped[list[str] | None] = mapped_column(JSONB)
    storage_status: Mapped[str | None] = mapped_column(String(50), index=True)
    parse_status: Mapped[str | None] = mapped_column(String(50), index=True)
    evidence_status: Mapped[str | None] = mapped_column(String(50), index=True)
    embedding_status: Mapped[str | None] = mapped_column(String(50), index=True)
    multimodal_status: Mapped[str | None] = mapped_column(String(50), index=True)
    paper_quality: Mapped[str | None] = mapped_column(String(50), index=True)
    paper_metadata: Mapped[dict[str, Any] | None] = mapped_column("metadata", JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    evidence_units = relationship("EvidenceUnit", back_populates="paper")
    ingestion_tasks = relationship("IngestionTask", back_populates="paper")
