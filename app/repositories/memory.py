from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.memory import MemoryIngestJob, MemoryIngestStatus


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


async def get_customer_memory(session, customer_id, owner_user_id, *, for_update=False):
    from app.models.memory import CustomerMemory

    statement = select(CustomerMemory).where(
        CustomerMemory.customer_id == customer_id,
        CustomerMemory.owner_user_id == owner_user_id,
    )
    if for_update:
        statement = statement.with_for_update().execution_options(
            populate_existing=True
        )
    result = await session.execute(statement)
    return result.scalar_one_or_none()


async def ensure_customer_memory(session, customer_id, owner_user_id):
    from app.models.memory import CustomerMemory
    from app.services.memory_state import empty_state

    # Native ON CONFLICT avoids losing a race between workers creating the same snapshot.
    if session.bind.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    await session.execute(
        insert(CustomerMemory)
        .values(
            customer_id=customer_id,
            owner_user_id=owner_user_id,
            state=empty_state(),
            revision=0,
        )
        .on_conflict_do_nothing(index_elements=["customer_id"])
    )
    return await get_customer_memory(
        session, customer_id, owner_user_id, for_update=True
    )


async def list_unfinished_memory_ids(session):
    result = await session.execute(
        select(MemoryIngestJob.id).where(
            MemoryIngestJob.status.in_(
                [MemoryIngestStatus.QUEUED, MemoryIngestStatus.PROCESSING]
            )
        )
    )
    return list(result.scalars())
