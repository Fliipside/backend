from datetime import UTC, datetime
from uuid import UUID
import logging

from pydantic import ValidationError
from sqlalchemy import select

from app.core.errors import AppError, CustomerNotFoundError, AIServiceBadResponseError
from app.models.memory import MemoryIngestJob, MEMORY_INGEST_QUEUE
from app.models.interaction import Interaction
from app.models.voice import VoiceAnalysisJob
from app.repositories import customer as customers, memory as memories
from app.schemas.memory import GraphData, TimelineData, MemoryJobResponse
from app.services.memory_state import empty_state

logger = logging.getLogger(__name__)


async def owned_customer(session, customer_id, user):
    customer = await customers.get_user_customer(
        session, customer_id=customer_id, owner_user_id=user.id
    )
    if customer is None:
        raise CustomerNotFoundError
    return customer


async def snapshot(session, customer_id, user):
    customer = await owned_customer(session, customer_id, user)
    memory = await memories.get_customer_memory(session, customer_id, user.id)
    jobs = (
        (
            await session.execute(
                select(MemoryIngestJob)
                .join(Interaction, MemoryIngestJob.interaction_id == Interaction.id)
                .where(
                    Interaction.customer_id == customer_id,
                    Interaction.owner_user_id == user.id,
                )
            )
        )
        .scalars()
        .all()
    )
    voice_jobs = (
        (
            await session.execute(
                select(VoiceAnalysisJob)
                .join(Interaction, VoiceAnalysisJob.interaction_id == Interaction.id)
                .where(
                    Interaction.customer_id == customer_id,
                    Interaction.owner_user_id == user.id,
                )
            )
        )
        .scalars()
        .all()
    )
    pending_voice = sum(j.status in ("queued", "processing") for j in voice_jobs)
    failed_voice = sum(j.status == "failed" for j in voice_jobs)
    pending = pending_voice + sum(j.status in ("queued", "processing") for j in jobs)
    failed = failed_voice + sum(j.status == "failed" for j in jobs)
    return (
        customer.company_name,
        memory.state if memory else empty_state(),
        {
            "memory_rebuilding": bool(memory and memory.rebuild_state is not None),
            "memory_revision": memory.revision if memory else 0,
            "memory_status": (
                "partial"
                if memory and memory.rebuild_state is not None and failed
                else (
                    "processing"
                    if pending
                    else (
                        "partial"
                        if failed
                        else "ready" if memory and memory.revision else "empty"
                    )
                )
            ),
            "pending_jobs": pending,
            "failed_jobs": failed,
            "pending_voice_jobs": pending_voice,
        },
    )


async def infer_relationship(request, user, session, ai_client):
    company, state, metadata = await snapshot(session, request.customer_id, user)
    # Release the DB read transaction before waiting for an external service.
    await session.commit()
    payload = {"company": company, "memory": state}
    if request.as_of:
        payload["as_of"] = request.as_of.isoformat()
    response = await ai_client.post_json("memory/graph", payload)
    try:
        if response.get("success") is not True:
            raise ValueError("upstream failure")
        graph = GraphData.model_validate(response.get("data")).model_dump()
        nodes = {n["id"] for n in graph["nodes"]}
        if any(e["from"] not in nodes or e["to"] not in nodes for e in graph["edges"]):
            raise ValueError("dangling edge")
    except (ValidationError, KeyError, ValueError, TypeError) as exc:
        raise AIServiceBadResponseError from exc
    return graph | metadata


async def timeline(customer_id, as_of, user, session, ai_client):
    company, state, metadata = await snapshot(session, customer_id, user)
    await session.commit()
    payload = {"company": company, "memory": state}
    if as_of:
        payload["as_of"] = as_of.isoformat()
    response = await ai_client.post_json("memory/timeline", payload)
    try:
        if response.get("success") is not True:
            raise ValueError("upstream failure")
        result = TimelineData.model_validate(response.get("data")).model_dump()
    except (ValidationError, ValueError, TypeError) as exc:
        raise AIServiceBadResponseError from exc
    return result | metadata


async def owned_job(session, job_id, user):
    result = await session.execute(
        select(MemoryIngestJob)
        .join(Interaction, MemoryIngestJob.interaction_id == Interaction.id)
        .where(MemoryIngestJob.id == job_id, Interaction.owner_user_id == user.id)
    )
    job = result.scalar_one_or_none()
    if job is None:
        raise AppError(
            status_code=404,
            code="MEMORY_JOB_NOT_FOUND",
            message="기억 처리 작업을 찾을 수 없습니다.",
        )
    await owned_customer(
        session, (await session.get(Interaction, job.interaction_id)).customer_id, user
    )
    return job


def job_response(job):
    return MemoryJobResponse(
        id=str(job.id),
        interaction_id=str(job.interaction_id),
        status=job.status,
        attempts=job.attempts,
        error_code=job.error_code,
        error_message=job.error_message,
        retry_after_at=job.retry_after_at.isoformat() if job.retry_after_at else None,
    )


async def retry_job(job_id, user, session, queue):
    job = await owned_job(session, job_id, user)
    if job.status != "failed":
        raise AppError(
            status_code=409,
            code="MEMORY_JOB_NOT_FAILED",
            message="실패한 작업만 다시 시도할 수 있습니다.",
        )
    boundary = job.retry_after_at
    if boundary and (
        boundary.replace(tzinfo=UTC) if boundary.tzinfo is None else boundary
    ) > datetime.now(UTC):
        raise AppError(
            status_code=409,
            code="MEMORY_RETRY_NOT_READY",
            message="이전 요청의 종료 대기 시간이 남아 있습니다.",
        )
    # Compare-and-set: concurrent retry requests cannot enqueue multiple paid jobs.
    from sqlalchemy import update

    claimed = await session.execute(
        update(MemoryIngestJob)
        .where(MemoryIngestJob.id == job_id, MemoryIngestJob.status == "failed")
        .values(
            status="queued",
            extraction_result=None,
            error_code=None,
            error_message=None,
            finished_at=None,
        )
        .execution_options(synchronize_session=False)
    )
    if claimed.rowcount != 1:
        await session.rollback()
        raise AppError(
            status_code=409,
            code="MEMORY_JOB_NOT_FAILED",
            message="이미 다시 등록된 작업입니다.",
        )
    await session.commit()
    try:
        await queue.enqueue(str(job_id))
    except Exception:
        logger.warning(
            "Memory queue unavailable; reconciliation will recover job %s", job_id
        )
    await session.refresh(job)
    return job_response(job)
