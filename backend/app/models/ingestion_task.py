from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class IngestionTask(Base):
    __tablename__ = "ingestion_tasks"

    task_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    paper_id: Mapped[str | None] = mapped_column(ForeignKey("papers.paper_id"), index=True)
    status: Mapped[str] = mapped_column(String(50), default="pending")
    stage: Mapped[str | None] = mapped_column(String(100))
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    paper = relationship("Paper", back_populates="ingestion_tasks")

