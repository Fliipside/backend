"""Consume conversation memory jobs with python -m app.workers.memory_ingest."""

import asyncio
import logging
import math
import signal
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.clients.ai import AIServiceClient
from app.clients.job_queue import RedisJobQueue
from app.core.config import Settings, get_settings
from app.core.errors import (
    AIServiceBadResponseError,
    AIServiceConnectionError,
    AIServiceError,
    AIServiceTimeoutError,
    AIServiceUpstreamError,
)
from app.models.customer import Customer
from app.models.interaction import Interaction
from app.models.memory import MEMORY_INGEST_QUEUE, MemoryIngestJob, MemoryIngestStatus
from app.models.voice import VoiceAnalysisJob, VoiceAnalysisStatus
from app.repositories import memory as repository
from app.schemas.memory import Conversation, MemoryUtterance
from app.schemas.voice import VoiceAnalysisResult
from app.services.memory import extract_memory, merge_memory


logger = logging.getLogger(__name__)
RECONCILE_SECONDS = 5.0
# A session-level lock for the memory consumer, held across its short transactions.
WORKER_LOCK = 6844746833545901397


class InvalidTranscript(ValueError):
    pass


def build_conversation(voice: VoiceAnalysisJob, interaction: Interaction) -> Conversation:
    if (voice.status != VoiceAnalysisStatus.SUCCEEDED
            or voice.interaction_id != interaction.id
            or voice.user_id != interaction.owner_user_id):
        raise InvalidTranscript
    result = VoiceAnalysisResult.model_validate(voice.result)
    return Conversation(
        # Same id as interactions.id: team sharing and the memory view APIs match on it.
        id=str(interaction.id), title=interaction.title, kind=interaction.kind,
        occurred_at=interaction.occurred_at,
        utterances=[
            MemoryUtterance(id=f"{interaction.id}-{position:04d}", **utterance.model_dump())
            for position, utterance in enumerate(result.utterances, start=1)
            if utterance.text.strip()
        ],
    )


def ai_failure(exc: AIServiceError | ValidationError) -> tuple[str, bool, float | None]:
    if isinstance(exc, AIServiceUpstreamError):
        code = (exc.code or "AI_SERVICE_ERROR")[:64]
        retryable = (exc.status_code == 429 or 500 <= exc.status_code < 600) and not code.endswith("_NOT_CONFIGURED")
        delay = exc.retry_after_seconds
        return code, retryable, delay if delay is not None and math.isfinite(delay) else None
    if isinstance(exc, AIServiceTimeoutError):
        return "AI_SERVICE_TIMEOUT", True, None
    if isinstance(exc, AIServiceConnectionError):
        return "AI_SERVICE_UNAVAILABLE", True, None
    return "AI_SERVICE_BAD_RESPONSE", False, None


class MemoryIngestWorker:
    def __init__(
            self,
            sessions: async_sessionmaker,
            queue: RedisJobQueue,
            ai: AIServiceClient,
            settings: Settings,
    ) -> None:
        self._sessions = sessions
        self._queue = queue
        self._ai = ai
        self._settings = settings

    async def reconcile(self) -> None:
        # This worker is the only consumer and reconciles between jobs. Any ID
        # still in processing here was moved by a command whose reply was lost.
        await self._queue.recover_processing()
        async with self._sessions() as session:
            ids = await repository.list_ready_job_ids(session, datetime.now(UTC))
        for job_id in ids:
            if not await self._queue.contains(str(job_id)):
                await self._queue.enqueue(str(job_id))

    async def run(self, stop: asyncio.Event) -> None:
        reconcile_at = 0.0
        loop = asyncio.get_running_loop()
        while not stop.is_set():
            try:
                if loop.time() >= reconcile_at:
                    await self.reconcile()
                    reconcile_at = loop.time() + RECONCILE_SECONDS
                await self.run_once()
            except RedisError:
                logger.warning("Memory ingest Redis unavailable; retrying", exc_info=True)
                reconcile_at = 0.0
                await wait_to_retry(stop)

    async def run_once(self) -> None:
        await self._queue.promote_due()
        raw_id = await self._queue.dequeue(RECONCILE_SECONDS)
        if raw_id is None:
            return
        try:
            job_id = UUID(raw_id)
        except ValueError:
            logger.warning("Discarding invalid memory ingest queue entry")
            await self._queue.ack(raw_id)
            return
        delay = await self.process(job_id)
        if delay is None:
            await self._queue.ack(raw_id)
        else:
            await self._queue.retry_later(raw_id, delay)

    async def process(self, job_id: UUID) -> float | None:
        async with self._sessions.begin() as session:
            row = (await session.execute(
                select(MemoryIngestJob, VoiceAnalysisJob, Interaction, Customer)
                .join(VoiceAnalysisJob, VoiceAnalysisJob.id == MemoryIngestJob.voice_job_id)
                .join(Interaction, Interaction.id == MemoryIngestJob.interaction_id)
                .join(Customer, Customer.id == Interaction.customer_id)
                .where(MemoryIngestJob.id == job_id)
            )).one_or_none()
            if row is None:
                return None
            job, voice, interaction, customer = row
            now = datetime.now(UTC)
            if job.status in MemoryIngestStatus.TERMINAL or (job.retry_at and job.retry_at > now):
                return None
            if await repository.oldest_unfinished_job_id(session, customer.id) != job_id:
                return None

            # A crash while processing resumes the same attempt. Only a recorded
            # AI failure schedules a new attempt and consumes the retry budget.
            if job.status == MemoryIngestStatus.QUEUED:
                job.attempts += 1
            job.status = MemoryIngestStatus.PROCESSING
            job.started_at = job.started_at or now
            job.retry_at = None
            job.error_code = job.error_message = None
            try:
                if customer.owner_user_id != interaction.owner_user_id or not customer.company_name.strip():
                    raise InvalidTranscript
                conversation = build_conversation(voice, interaction)
            except (InvalidTranscript, ValidationError):
                job.status = MemoryIngestStatus.FAILED
                job.error_code = "INVALID_TRANSCRIPT"
                job.error_message = "기억 처리에 사용할 대화록 또는 고객 정보가 올바르지 않습니다."
                job.finished_at = now
                return None

            company = customer.company_name
            owner_user_id = customer.owner_user_id
            memory = await repository.load_memory(session, customer.id)

        # The worker's PostgreSQL session still holds the advisory lock. No
        # transaction is open while the model runs.
        try:
            extraction, chunks = await extract_memory(self._ai, self._settings, company, conversation, memory)
        except (AIServiceError, ValidationError) as exc:
            return await self.record_failure(job_id, *ai_failure(exc))

        async with self._sessions.begin() as session:
            job = await session.get(MemoryIngestJob, job_id, with_for_update=True)
            if job is None:
                return None
            await repository.save_memory(session, job_id, extraction, chunks)
            stored = await repository.get_customer_memory(session, owner_user_id, company)
            await repository.save_customer_memory(
                session, owner_user_id=owner_user_id, company_name=company,
                state=merge_memory(
                    stored.state if stored else repository.EMPTY_MEMORY_STATE, conversation, extraction,
                ),
            )
            job.status = MemoryIngestStatus.SUCCEEDED
            job.finished_at = datetime.now(UTC)
        logger.info("Memory ingest job %s succeeded", job_id)
        return None

    async def record_failure(
            self, job_id: UUID, code: str, retryable: bool, retry_after: float | None,
    ) -> float | None:
        async with self._sessions.begin() as session:
            job = await session.get(MemoryIngestJob, job_id, with_for_update=True)
            if job is None:
                return None
            job.error_code = code
            job.error_message = "AI 서비스의 대화 기억 처리 요청에 실패했습니다."
            now = datetime.now(UTC)
            logger.warning("Memory ingest job %s attempt %d: %s", job_id, job.attempts, code)
            if retryable and job.attempts < self._settings.memory_ingest_max_attempts:
                delay = retry_after
                if delay is None:
                    delay = self._settings.memory_ingest_retry_base_seconds * 2 ** max(job.attempts - 1, 0)
                delay = min(delay, 86400)
                job.status = MemoryIngestStatus.QUEUED
                job.retry_at = now + timedelta(seconds=delay)
                return delay
            job.status = MemoryIngestStatus.FAILED
            job.finished_at = now
            return None


async def wait_to_retry(stop: asyncio.Event) -> None:
    try:
        await asyncio.wait_for(stop.wait(), timeout=RECONCILE_SECONDS)
    except TimeoutError:
        pass


async def main() -> None:
    settings = get_settings()
    if not (settings.database_url and settings.redis_url and settings.ai_service_url):
        raise RuntimeError("Memory ingest worker requires PostgreSQL, REDIS_URL and AI_SERVICE_URL")

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    # Closing the physical connection releases the advisory lock even on errors.
    # Bind all work to it so a disconnect aborts the old worker's writes.
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    try:
        async with (
            Redis.from_url(
                settings.redis_url, decode_responses=True, socket_connect_timeout=5, socket_timeout=10,
            ) as redis,
            httpx.AsyncClient(base_url=settings.ai_service_url, timeout=settings.ai_service_timeout_seconds) as http,
        ):
            while not stop.is_set():
                try:
                    async with engine.connect() as connection:
                        locked = await connection.scalar(
                            text("SELECT pg_try_advisory_lock(:key)"), {"key": WORKER_LOCK},
                        )
                        await connection.commit()
                        if not locked:
                            logger.info("Another memory ingest worker owns the database lock")
                        else:
                            logger.info("Memory ingest worker started")
                            worker = MemoryIngestWorker(
                                async_sessionmaker(connection, expire_on_commit=False),
                                RedisJobQueue(redis, MEMORY_INGEST_QUEUE),
                                AIServiceClient(http),
                                settings,
                            )
                            await worker.run(stop)
                except DBAPIError as exc:
                    if not exc.connection_invalidated:
                        raise
                    logger.warning("Memory ingest database connection lost; reconnecting")
                except OSError:
                    logger.warning("Memory ingest database unavailable; reconnecting")
                await wait_to_retry(stop)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    asyncio.run(main())
