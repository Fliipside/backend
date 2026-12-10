"""Memory ingest worker: one analyzed conversation -> customer memory (people, facts).

Run with: python -m app.workers.memory_ingest

Run exactly one worker process. Jobs for the same customer must not run at the
same time, because each one rewrites the whole stored state.
"""
import asyncio
import copy
import logging
import signal
from datetime import UTC
from uuid import UUID

import httpx
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.clients.ai import AIServiceClient
from app.clients.job_queue import RedisJobQueue
from app.core.config import Settings, get_settings
from app.core.errors import AIServiceBadResponseError
from app.models.customer import Customer
from app.models.interaction import Interaction
from app.models.memory import MEMORY_INGEST_QUEUE, MemoryIngestStatus
from app.repositories import memory as memory_repository
from app.repositories import voice as voice_repository
from app.services.voice import unwrap_ai_data
from app.workers.voice_analysis import (
    DEQUEUE_TIMEOUT_SECONDS,
    JobFailure,
    JobOutcome,
    _elapsed_seconds,
    _now,
    classify_error,
)


logger = logging.getLogger(__name__)


def _upsert_by_id(items: list[dict], updates: list[dict]) -> list[dict]:
    """Same id replaces the stored item in place; a new id is appended."""
    merged = {item["id"]: item for item in items}
    merged.update({item["id"]: item for item in updates})
    return list(merged.values())


def merge_memory(state: dict, conversation: dict, result: object) -> dict:
    """Apply one ExtractResult to the stored MemoryState."""
    if not isinstance(result, dict):
        raise AIServiceBadResponseError
    people, facts = result.get("people"), result.get("facts")
    if not isinstance(people, list) or not isinstance(facts, list):
        raise AIServiceBadResponseError
    if not all(isinstance(item, dict) and "id" in item for item in people + facts):
        raise AIServiceBadResponseError
    ref = {key: conversation[key] for key in ("id", "kind", "occurred_at", "title")}
    return {
        **state,
        "conversations": _upsert_by_id(state.get("conversations", []), [ref]),
        "people": _upsert_by_id(state.get("people", []), people),
        "facts": _upsert_by_id(state.get("facts", []), facts),
    }


def _conversation(interaction: Interaction, voice_result: dict) -> dict:
    occurred_at = interaction.occurred_at
    if occurred_at.tzinfo is None:
        # ai reads a time without an offset as Korean time; ours are UTC.
        occurred_at = occurred_at.replace(tzinfo=UTC)
    return {
        "id": str(interaction.id),
        "kind": interaction.kind,
        "occurred_at": occurred_at.isoformat(),
        "title": interaction.title,
        "utterances": [
            {"id": f"u{index}", **utterance}
            for index, utterance in enumerate(voice_result.get("utterances", []))
        ],
    }


class MemoryIngestWorker:
    def __init__(
            self,
            *,
            sessionmaker: async_sessionmaker,
            queue: RedisJobQueue,
            ai_client: AIServiceClient,
            settings: Settings,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._queue = queue
        self._ai_client = ai_client
        self._settings = settings

    async def reconcile(self) -> None:
        """Recover ids from a stopped worker and re-queue unfinished jobs Redis lost."""
        recovered = await self._queue.recover_processing()
        async with self._sessionmaker() as session:
            job_ids = await memory_repository.list_queued_job_ids(session)
        requeued = 0
        for job_id in job_ids:
            if not await self._queue.contains(str(job_id)):
                await self._queue.enqueue(str(job_id))
                requeued += 1
        logger.info(
            "Memory ingest queue reconciled: recovered=%d requeued=%d",
            recovered,
            requeued,
        )

    async def run_once(self, timeout_seconds: float = DEQUEUE_TIMEOUT_SECONDS) -> bool:
        """Handle at most one job. Returns False when the queue was empty."""
        await self._queue.promote_due()
        job_id = await self._queue.dequeue(timeout_seconds)
        if job_id is None:
            return False

        try:
            outcome = await self.process(UUID(job_id))
        except Exception:
            logger.exception("Memory ingest job %s crashed", job_id)
            await self._queue.retry_later(
                job_id,
                self._settings.voice_analysis_retry_base_seconds,
            )
            return True

        if outcome.retry_after_seconds is None:
            await self._queue.ack(job_id)
        else:
            await self._queue.retry_later(job_id, outcome.retry_after_seconds)
        return True

    async def run(self, stop: asyncio.Event) -> None:
        await self.reconcile()
        while not stop.is_set():
            await self.run_once()

    async def process(self, job_id: UUID) -> JobOutcome:
        # shortcut: reuses the voice_analysis_* retry settings; add memory_ingest_* ones if they must differ.
        settings = self._settings
        async with self._sessionmaker() as session:
            job = await memory_repository.get_memory_ingest_job(session, job_id)
            if job is None or job.status in MemoryIngestStatus.TERMINAL:
                return JobOutcome()

            if job.attempts >= settings.voice_analysis_max_attempts:
                self._mark_failed(job, JobFailure("WORKER_INTERRUPTED", retryable=False))
                await session.commit()
                return JobOutcome()

            voice_job = await voice_repository.get_voice_analysis_job(session, job.voice_job_id)
            interaction = await session.get(Interaction, job.interaction_id)
            customer = (
                await session.get(Customer, interaction.customer_id) if interaction else None
            )
            if voice_job is None or voice_job.result is None or customer is None:
                self._mark_failed(job, JobFailure("INTERNAL_ERROR", retryable=False))
                await session.commit()
                return JobOutcome()

            memory = await memory_repository.get_customer_memory(
                session, customer.owner_user_id, customer.company_name
            )
            state = copy.deepcopy(
                memory.state if memory else memory_repository.EMPTY_MEMORY_STATE
            )
            owner_user_id = customer.owner_user_id
            company_name = customer.company_name
            conversation = _conversation(interaction, voice_job.result)

            job.status = MemoryIngestStatus.PROCESSING
            job.attempts += 1
            job.started_at = job.started_at or _now()
            await session.commit()
            attempt = job.attempts

        # No DB transaction is held during the long ai call.
        try:
            payload = await self._ai_client.extract_memory(
                company_name,
                conversation,
                state,
                timeout=settings.ai_extract_timeout_seconds,
            )
            new_state = merge_memory(state, conversation, unwrap_ai_data(payload))
        except Exception as exc:
            failure = classify_error(exc)
            if failure.code == "INTERNAL_ERROR":
                logger.exception("Memory ingest job %s failed unexpectedly", job_id)
            else:
                logger.warning(
                    "Memory ingest job %s attempt %d failed: %s",
                    job_id,
                    attempt,
                    failure.code,
                )
            return await self._record_failure(job_id, failure, attempt)

        async with self._sessionmaker() as session:
            job = await memory_repository.get_memory_ingest_job(session, job_id)
            if job is None:
                return JobOutcome()
            await memory_repository.save_customer_memory(
                session,
                owner_user_id=owner_user_id,
                company_name=company_name,
                state=new_state,
            )
            job.status = MemoryIngestStatus.SUCCEEDED
            job.error_code = None
            job.error_message = None
            job.finished_at = _now()
            await session.commit()
        logger.info("Memory ingest job %s succeeded", job_id)
        return JobOutcome()

    async def _record_failure(
            self,
            job_id: UUID,
            failure: JobFailure,
            attempt: int,
    ) -> JobOutcome:
        settings = self._settings
        if not failure.counts_attempt:
            attempt -= 1
        async with self._sessionmaker() as session:
            job = await memory_repository.get_memory_ingest_job(session, job_id)
            if job is None:
                return JobOutcome()
            if failure.counts_attempt:
                retry = failure.retryable and attempt < settings.voice_analysis_max_attempts
            else:
                retry = failure.retryable and (
                    _elapsed_seconds(job.started_at)
                    < settings.voice_analysis_busy_max_wait_seconds
                )
            job.attempts = attempt
            if retry:
                job.status = MemoryIngestStatus.QUEUED
                job.error_code = failure.code
                job.error_message = failure.message
            else:
                self._mark_failed(job, failure)
            await session.commit()

        if not retry:
            return JobOutcome()
        delay = failure.retry_after_seconds
        if delay is None:
            delay = settings.voice_analysis_retry_base_seconds * 2 ** max(attempt - 1, 0)
        return JobOutcome(retry_after_seconds=delay)

    @staticmethod
    def _mark_failed(job, failure: JobFailure) -> None:
        job.status = MemoryIngestStatus.FAILED
        job.error_code = failure.code
        job.error_message = failure.message
        job.finished_at = _now()


async def main() -> None:
    settings = get_settings()
    missing = [
        name
        for name, value in {
            "PostgreSQL": settings.database_url,
            "REDIS_URL": settings.redis_url,
            "AI_SERVICE_URL": settings.ai_service_url,
        }.items()
        if not value
    ]
    if missing:
        raise RuntimeError(f"Memory ingest worker requires: {', '.join(missing)}")

    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    http_client = httpx.AsyncClient(
        base_url=settings.ai_service_url,
        timeout=settings.ai_service_timeout_seconds,
    )
    worker = MemoryIngestWorker(
        sessionmaker=async_sessionmaker(engine, expire_on_commit=False),
        queue=RedisJobQueue(redis, MEMORY_INGEST_QUEUE),
        ai_client=AIServiceClient(http_client),
        settings=settings,
    )

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    logger.info("Memory ingest worker started")
    try:
        await worker.run(stop)
    finally:
        await http_client.aclose()
        await redis.aclose()
        await engine.dispose()
        logger.info("Memory ingest worker stopped")


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    asyncio.run(main())
