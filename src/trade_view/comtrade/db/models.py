from datetime import datetime, date, timezone
from sqlalchemy import String, Integer, DateTime, Date, Text, Boolean, UniqueConstraint, Index
from sqlalchemy.orm import Mapped, mapped_column
from trade_view.comtrade.db.database import Base
from trade_view.comtrade.reporter_order import FALLBACK_RANK, rank_for_insert

def utcnow():
    return datetime.now(timezone.utc)

class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

class Availability(Base):
    __tablename__ = "availability"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    dataset_code: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    reporter_code: Mapped[int] = mapped_column(Integer, index=True)
    reporter_iso: Mapped[str | None] = mapped_column(String(10), nullable=True)
    reporter_desc: Mapped[str | None] = mapped_column(String(160), nullable=True)
    period: Mapped[str] = mapped_column(String(6), index=True)
    classification_code: Mapped[str] = mapped_column(String(12), index=True)
    api_classification: Mapped[str] = mapped_column(String(12), default="HS", server_default="HS")
    total_records: Mapped[int] = mapped_column(Integer, default=0)
    first_released: Mapped[str | None] = mapped_column(String(40), nullable=True)
    last_released: Mapped[str | None] = mapped_column(String(40), nullable=True)
    raw_json: Mapped[str] = mapped_column(Text, default="{}")
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

class CollectionTask(Base):
    __tablename__ = "collection_tasks"
    __table_args__ = (
        UniqueConstraint("task_key", name="uq_collection_task_key"),
        Index("ix_task_status_priority", "status", "priority", "created_at"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    task_key: Mapped[str] = mapped_column(String(300), nullable=False)
    parent_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    reporter_code: Mapped[int] = mapped_column(Integer, index=True)
    reporter_rank: Mapped[int] = mapped_column(Integer, default=rank_for_insert, server_default=str(FALLBACK_RANK))
    reporter_desc: Mapped[str | None] = mapped_column(String(160), nullable=True)
    availability_dataset_code: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    period: Mapped[str] = mapped_column(String(6), index=True)
    classification_code: Mapped[str] = mapped_column(String(12))
    api_classification: Mapped[str] = mapped_column(String(12), default="HS", server_default="HS")
    breakdown_mode: Mapped[str] = mapped_column(String(12), default="classic", server_default="classic")
    flow_code: Mapped[str | None] = mapped_column(String(8), nullable=True)
    partner_code: Mapped[str | None] = mapped_column(String(12), nullable=True)
    cmd_code: Mapped[str | None] = mapped_column(String(160), nullable=True)
    expected_records: Mapped[int] = mapped_column(Integer, default=0)
    returned_records: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(24), default="pending", index=True)
    priority: Mapped[int] = mapped_column(Integer, default=50)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    file_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

class ApiUsage(Base):
    __tablename__ = "api_usage"
    usage_date: Mapped[date] = mapped_column(Date, primary_key=True)
    calls: Mapped[int] = mapped_column(Integer, default=0)
    rows: Mapped[int] = mapped_column(Integer, default=0)
    errors: Mapped[int] = mapped_column(Integer, default=0)

class DataFile(Base):
    __tablename__ = "data_files"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    task_id: Mapped[int] = mapped_column(Integer, index=True)
    file_type: Mapped[str] = mapped_column(String(20))
    path: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    records: Mapped[int] = mapped_column(Integer, default=0)
    complete: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# Latest published month first, including tasks created by earlier releases.
latest_task_index = Index(
    "ix_task_queue_period", CollectionTask.status, CollectionTask.period.desc(),
    CollectionTask.priority, CollectionTask.created_at, CollectionTask.id,
)

reporter_task_index = Index(
    "ix_task_queue_reporter_rank", CollectionTask.status, CollectionTask.reporter_rank,
    CollectionTask.period.desc(), CollectionTask.priority, CollectionTask.created_at, CollectionTask.id,
)
