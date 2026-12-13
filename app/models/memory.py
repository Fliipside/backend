from datetime import datetime
from uuid import UUID, uuid4

from pgvector.sqlalchemy import Vector
from sqlalchemy import JSON, DateTime, Float, ForeignKey, Integer, String, Text, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


# Redis queue name. Only memory_ingest_jobs.id goes in; the consumer reads
# voice_job_id and interaction_id from that row.
MEMORY_INGEST_QUEUE = "flipside:memory-ingest"
MEMORY_VECTOR_DIMENSIONS = 1024  # AI service's default BAAI/bge-m3

json_column = JSON().with_variant(JSONB(), "postgresql")


class MemoryIngestStatus:
    QUEUED = "queued"
    PROCESSING = "processing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"

    TERMINAL = frozenset({SUCCEEDED, FAILED})


class MemoryIngestJob(Base):
    """Turning one analyzed conversation into memory (extraction, search vectors).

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
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MemoryConversation(Base):
    __tablename__ = "memory_conversations"

    # The source job provides voice_job_id and interaction_id (the AI conversation id).
    job_id: Mapped[UUID] = mapped_column(
        ForeignKey("memory_ingest_jobs.id", ondelete="CASCADE"), primary_key=True,
    )
    extraction_model: Mapped[str] = mapped_column(Text, nullable=False)
    embedding_model: Mapped[str] = mapped_column(Text, nullable=False)


class MemoryPerson(Base):
    __tablename__ = "memory_people"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    source_job_id: Mapped[UUID] = mapped_column(
        ForeignKey("memory_conversations.job_id", ondelete="CASCADE"), index=True,
    )
    data: Mapped[dict] = mapped_column(json_column, nullable=False)


class MemoryFact(Base):
    __tablename__ = "memory_facts"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    source_job_id: Mapped[UUID] = mapped_column(
        ForeignKey("memory_conversations.job_id", ondelete="CASCADE"), index=True,
    )
    data: Mapped[dict] = mapped_column(json_column, nullable=False)


class MemoryChunk(Base):
    __tablename__ = "memory_chunks"

    job_id: Mapped[UUID] = mapped_column(
        ForeignKey("memory_conversations.job_id", ondelete="CASCADE"), primary_key=True,
    )
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    embed_text: Mapped[str] = mapped_column(Text, nullable=False)
    start: Mapped[float] = mapped_column(Float, nullable=False)
    end: Mapped[float] = mapped_column(Float, nullable=False)
    utterance_ids: Mapped[list[str]] = mapped_column(json_column, nullable=False)
    vector: Mapped[list[float]] = mapped_column(
        Vector(MEMORY_VECTOR_DIMENSIONS).with_variant(JSON(), "sqlite"), nullable=False,
    )


class CustomerMemory(Base):
    """AI MemoryState (conversations, people, facts) for one owner and company.

    The calendar, next-action and relationship-graph APIs read this table.
    """

    __tablename__ = "customer_memories"

    owner_user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    company_name: Mapped[str] = mapped_column(String(100), primary_key=True)
    state: Mapped[dict] = mapped_column(JSONB, nullable=False)
    update_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
