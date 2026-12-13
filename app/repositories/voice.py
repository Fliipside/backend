from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.customer import Customer
from app.models.interaction import Interaction
from app.models.voice import VoiceAnalysisJob, VoiceAnalysisStatus, Voiceprint


async def get_voiceprint(session: AsyncSession, user_id: UUID) -> Voiceprint | None:
    return await session.get(Voiceprint, user_id)


async def save_voiceprint(
        session: AsyncSession,
        *,
        user_id: UUID,
        engine: str,
        vector: list[float],
) -> Voiceprint:
    voiceprint = await get_voiceprint(session, user_id)
    if voiceprint is None:
        voiceprint = Voiceprint(user_id=user_id, engine=engine, vector=vector)
        session.add(voiceprint)
    else:
        voiceprint.engine = engine
        voiceprint.vector = vector
    await session.flush()
    return voiceprint


async def create_voice_analysis_job(
        session: AsyncSession,
        *,
        job_id: UUID,
        user_id: UUID,
        interaction_id: UUID,
        object_key: str,
        original_filename: str,
        content_type: str | None,
        file_size: int,
) -> VoiceAnalysisJob:
    job = VoiceAnalysisJob(
        id=job_id,
        user_id=user_id,
        interaction_id=interaction_id,
        status=VoiceAnalysisStatus.QUEUED,
        object_key=object_key,
        original_filename=original_filename,
        content_type=content_type,
        file_size=file_size,
        attempts=0,
    )
    session.add(job)
    await session.flush()
    return job


async def get_voice_analysis_job(
        session: AsyncSession,
        job_id: UUID,
) -> VoiceAnalysisJob | None:
    return await session.get(VoiceAnalysisJob, job_id)


async def get_user_voice_analysis_job(
        session: AsyncSession,
        *,
        job_id: UUID,
        user_id: UUID,
) -> tuple[VoiceAnalysisJob, Interaction | None] | None:
    """Return the job with its interaction (None for jobs that have none)."""
    result = await session.execute(
        select(VoiceAnalysisJob, Interaction)
        .outerjoin(Interaction, Interaction.id == VoiceAnalysisJob.interaction_id)
        .where(
            VoiceAnalysisJob.id == job_id,
            VoiceAnalysisJob.user_id == user_id,
        )
    )
    row = result.one_or_none()
    return None if row is None else (row[0], row[1])


async def list_user_voice_analysis_jobs(
        session: AsyncSession,
        *,
        user_id: UUID,
        customer_id: int | None,
        offset: int,
        limit: int,
) -> tuple[list[RowMapping], int]:
    """Return one page of the user's jobs, newest first, and the total count.

    Jobs without an interaction are listed only when no customer is given.
    The result column is not read, so a page stays small.
    """
    conditions = [VoiceAnalysisJob.user_id == user_id]
    if customer_id is not None:
        conditions.append(Interaction.customer_id == customer_id)

    total = (
        await session.execute(
            select(func.count())
            .select_from(VoiceAnalysisJob)
            .outerjoin(Interaction, Interaction.id == VoiceAnalysisJob.interaction_id)
            .where(*conditions)
        )
    ).scalar_one()

    statement = (
        select(
            VoiceAnalysisJob.id.label("job_id"),
            VoiceAnalysisJob.status,
            VoiceAnalysisJob.original_filename,
            VoiceAnalysisJob.error_code,
            VoiceAnalysisJob.error_message,
            VoiceAnalysisJob.create_at,
            VoiceAnalysisJob.finished_at,
            Interaction.id.label("interaction_id"),
            Interaction.customer_id,
            Interaction.kind,
            Interaction.title,
            Interaction.occurred_at,
            Customer.name.label("customer_name"),
            Customer.company_name.label("customer_company"),
        )
        .select_from(VoiceAnalysisJob)
        .outerjoin(Interaction, Interaction.id == VoiceAnalysisJob.interaction_id)
        .outerjoin(Customer, Customer.id == Interaction.customer_id)
        .where(*conditions)
        # id breaks ties so pages do not repeat or skip rows.
        .order_by(VoiceAnalysisJob.create_at.desc(), VoiceAnalysisJob.id.desc())
        .offset(offset)
        .limit(limit)
    )
    rows = (await session.execute(statement)).mappings().all()
    return list(rows), total


async def list_unfinished_job_ids(session: AsyncSession) -> list[UUID]:
    result = await session.execute(
        select(VoiceAnalysisJob.id)
        .where(VoiceAnalysisJob.status.not_in(VoiceAnalysisStatus.TERMINAL))
        .order_by(VoiceAnalysisJob.create_at)
    )
    return list(result.scalars())
