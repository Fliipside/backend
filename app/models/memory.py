from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    Uuid,
    JSON,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

# Redis queue name. Only memory_ingest_jobs.id goes in; the consumer reads
# voice_job_id and interaction_id from that row.
MEMORY_INGEST_QUEUE = "flipside:memory-ingest"


class MemoryIngestStatus:
    QUEUED = "queued"
    PROCESSING = "processing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"

    TERMINAL = frozenset({SUCCEEDED, FAILED})


class MemoryIngestJob(Base):
    """Turning one analyzed conversation into cumulative customer memory.

    The voice worker creates the row; a separate worker takes it from the queue.
    """

    __tablename__ = "memory_ingest_jobs"

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    # Unique: one voice analysis is ingested once. The transcript is read from this job.
    voice_job_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("voice_analysis_jobs.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    # Where the ingest result belongs.
    interaction_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("interactions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default=MemoryIngestStatus.QUEUED,
        index=True,
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(String(500))
    # Saved before applying the delta: a crash after the paid AI call can resume without billing again.
    extraction_result: Mapped[dict | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql")
    )
    # Durable extracted content for reuse; distinct from a pending paid response.
    stored_extraction: Mapped[dict | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql")
    )
    base_revision: Mapped[int | None] = mapped_column(Integer)
    lease_token: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    retry_after_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    create_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    update_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CustomerMemory(Base):
    """One owner-scoped customer card's complete AI memory, including opaque voiceprints."""

    __tablename__ = "customer_memories"
    __table_args__ = (
        ForeignKeyConstraint(
            ["customer_id", "owner_user_id"],
            ["customers.id", "customers.owner_user_id"],
            ondelete="CASCADE",
        ),
    )
    customer_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, index=True
    )
    state: Mapped[dict] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=False, default=dict
    )
    # Build history separately: readers keep seeing the last complete snapshot.
    rebuild_state: Mapped[dict | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql")
    )
    rebuild_remaining: Mapped[list | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql")
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lease_token: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    lease_job_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    update_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
