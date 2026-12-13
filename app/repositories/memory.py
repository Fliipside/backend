from datetime import datetime
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.interaction import Interaction
from app.models.memory import (
    CustomerMemory,
    MemoryChunk,
    MemoryConversation,
    MemoryFact,
    MemoryIngestJob,
    MemoryIngestStatus,
    MemoryPerson,
)
from app.schemas.memory import ChunksResult, ConversationRef, ExtractionResult


async def get_memory_ingest_job(
        session: AsyncSession,
        job_id: UUID,
) -> MemoryIngestJob | None:
    return await session.get(MemoryIngestJob, job_id)


async def get_memory_ingest_job_by_voice_job(
        session: AsyncSession,
        voice_job_id: UUID,
) -> MemoryIngestJob | None:
    result = await session.execute(
        select(MemoryIngestJob).where(MemoryIngestJob.voice_job_id == voice_job_id)
    )
    return result.scalar_one_or_none()


async def create_memory_ingest_job(
        session: AsyncSession,
        *,
        voice_job_id: UUID,
        interaction_id: UUID,
) -> MemoryIngestJob | None:
    """Add a queued row. Returns None when this voice job already has one."""
    if await get_memory_ingest_job_by_voice_job(session, voice_job_id) is not None:
        return None
    job = MemoryIngestJob(
        voice_job_id=voice_job_id,
        interaction_id=interaction_id,
        status=MemoryIngestStatus.QUEUED,
        attempts=0,
    )
    session.add(job)
    await session.flush()
    return job


async def list_queued_job_ids(session: AsyncSession) -> list[UUID]:
    result = await session.execute(
        select(MemoryIngestJob.id)
        .where(MemoryIngestJob.status == MemoryIngestStatus.QUEUED)
        .order_by(MemoryIngestJob.create_at)
    )
    return list(result.scalars())


def _unfinished_jobs():
    return (
        select(MemoryIngestJob.id)
        .join(Interaction, Interaction.id == MemoryIngestJob.interaction_id)
        .where(MemoryIngestJob.status.in_([MemoryIngestStatus.QUEUED, MemoryIngestStatus.PROCESSING]))
    )


async def list_ready_job_ids(session: AsyncSession, now: datetime) -> list[UUID]:
    # Consider the oldest unfinished conversation before filtering by retry time.
    # Later conversations need its changes to people, facts and promises.
    ranked = _unfinished_jobs().add_columns(
        MemoryIngestJob.retry_at,
        Interaction.occurred_at,
        func.row_number().over(
            partition_by=Interaction.customer_id,
            order_by=(Interaction.occurred_at, MemoryIngestJob.create_at, MemoryIngestJob.id),
        ).label("rank"),
    ).subquery()
    result = await session.scalars(
        select(ranked.c.id)
        .where(ranked.c.rank == 1, or_(ranked.c.retry_at.is_(None), ranked.c.retry_at <= now))
        .order_by(ranked.c.occurred_at, ranked.c.id)
        .limit(100)
    )
    return list(result)


async def oldest_unfinished_job_id(session: AsyncSession, customer_id: int) -> UUID | None:
    return await session.scalar(
        _unfinished_jobs()
        .where(Interaction.customer_id == customer_id)
        .order_by(Interaction.occurred_at, MemoryIngestJob.create_at, MemoryIngestJob.id)
        .limit(1)
    )


async def load_memory(session: AsyncSession, customer_id: int) -> dict:
    stored = (
        select(MemoryConversation.job_id, Interaction)
        .join(MemoryIngestJob, MemoryIngestJob.id == MemoryConversation.job_id)
        .join(Interaction, Interaction.id == MemoryIngestJob.interaction_id)
        .where(Interaction.customer_id == customer_id)
        .order_by(Interaction.occurred_at, Interaction.id)
    )
    conversations = [
        ConversationRef(
            id=str(interaction.id), kind=interaction.kind,
            occurred_at=interaction.occurred_at, title=interaction.title,
        ).model_dump(mode="json")
        for _, interaction in await session.execute(stored)
    ]
    customer_jobs = stored.with_only_columns(MemoryConversation.job_id).order_by(None)
    people = await session.scalars(
        select(MemoryPerson.data).where(MemoryPerson.source_job_id.in_(customer_jobs)).order_by(MemoryPerson.id)
    )
    facts = await session.scalars(
        select(MemoryFact.data).where(MemoryFact.source_job_id.in_(customer_jobs)).order_by(MemoryFact.id)
    )
    return {"conversations": conversations, "people": list(people), "facts": list(facts)}


async def save_memory(
        session: AsyncSession,
        job_id: UUID,
        extraction: ExtractionResult,
        chunks: ChunksResult,
) -> None:
    session.add(MemoryConversation(
        job_id=job_id, extraction_model=extraction.model, embedding_model=chunks.model,
    ))
    await session.flush()
    for model, items in ((MemoryPerson, extraction.people), (MemoryFact, extraction.facts)):
        if items:
            insert_rows = insert(model).values([
                {"id": item.id, "source_job_id": job_id, "data": item.model_dump(mode="json")}
                for item in items
            ])
            await session.execute(insert_rows.on_conflict_do_update(
                index_elements=[model.id], set_={"data": insert_rows.excluded.data},
            ))
    session.add_all([
        MemoryChunk(job_id=job_id, position=position, **chunk.model_dump())
        for position, chunk in enumerate(chunks.chunks)
    ])


EMPTY_MEMORY_STATE = {"conversations": [], "people": [], "facts": []}


async def get_customer_memory(
        session: AsyncSession,
        owner_user_id: UUID,
        company_name: str,
) -> CustomerMemory | None:
    return await session.get(CustomerMemory, (owner_user_id, company_name))


async def list_customer_memories(
        session: AsyncSession,
        owner_user_ids: list[UUID],
) -> list[CustomerMemory]:
    result = await session.execute(
        select(CustomerMemory).where(CustomerMemory.owner_user_id.in_(owner_user_ids))
    )
    return list(result.scalars())


async def save_customer_memory(
        session: AsyncSession,
        *,
        owner_user_id: UUID,
        company_name: str,
        state: dict,
) -> CustomerMemory:
    """Insert or replace the whole state for (owner, company)."""
    memory = await get_customer_memory(session, owner_user_id, company_name)
    if memory is None:
        memory = CustomerMemory(owner_user_id=owner_user_id, company_name=company_name, state=state)
        session.add(memory)
    else:
        memory.state = state
    await session.flush()
    return memory
