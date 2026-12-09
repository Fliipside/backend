"""Consume voice results into customer memory. DB leases serialize paid calls per customer."""

import asyncio
import copy
import logging
import signal
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
from pydantic import ValidationError
from redis.asyncio import Redis
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.clients.ai import AIServiceClient
from app.clients.job_queue import RedisJobQueue
from app.core.config import Settings, get_settings
from app.core.errors import (
    AIServiceError,
    AIServiceTimeoutError,
    AIServiceBadResponseError,
)
from app.models.customer import Customer
from app.models.interaction import Interaction
from app.models.memory import (
    CustomerMemory,
    MemoryIngestJob,
    MemoryIngestStatus,
    MEMORY_INGEST_QUEUE,
)
from app.models.voice import VoiceAnalysisJob, VoiceAnalysisStatus
from app.repositories import memory as repository
from app.schemas.memory import ExtractionDelta
from app.schemas.voice import VoiceAnalysisResult
from app.services.memory_state import (
    empty_state,
    merge_state,
    rebuild_seed,
    canonicalize_people,
    finish_rebuild,
    extraction_cache,
    published_extraction,
)

logger = logging.getLogger(__name__)


def now():
    return datetime.now(UTC)


def aware(value):
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


@dataclass
class Outcome:
    retry_after_seconds: float | None = None


@dataclass
class Claim:
    job_id: UUID
    customer_id: int
    owner_id: UUID
    token: UUID
    revision: int
    payload: dict
    expires_at: datetime
    cached: dict | None


class MemoryIngestWorker:
    def __init__(
        self,
        *,
        sessionmaker,
        queue: RedisJobQueue,
        ai_client: AIServiceClient,
        settings: Settings,
    ):
        self.sessions = sessionmaker
        self.queue = queue
        self.ai = ai_client
        self.settings = settings
        self.timeout = max(750.0, settings.ai_extract_timeout_seconds)
        self.lease_seconds = max(
            settings.memory_ingest_lease_seconds, self.timeout + 60
        )

    @staticmethod
    def fail(job, code, message):
        job.status = MemoryIngestStatus.FAILED
        job.error_code, job.error_message = code, message
        job.finished_at = now()

    async def reconcile(self, recover=False):
        if recover:
            await self.queue.recover_processing()
        async with self.sessions() as session:
            ids = await repository.list_unfinished_memory_ids(session)
        for jid in ids:
            if not await self.queue.contains(str(jid)):
                await self.queue.enqueue(str(jid))

    async def run_once(self, timeout_seconds=5):
        await self.queue.promote_due()
        value = await self.queue.dequeue(timeout_seconds)
        if value is None:
            return False
        try:
            result = await self.process(UUID(value))
        except Exception:
            # A persisted AI result is reused after a DB interruption; never log its body.
            logger.exception("Memory job %s interrupted", value)
            await self.queue.retry_later(value, 5)
            return True
        if result.retry_after_seconds is None:
            await self.queue.ack(value)
        else:
            await self.queue.retry_later(value, result.retry_after_seconds)
        return True

    async def run(self, stop):
        await self.reconcile(recover=True)
        last = asyncio.get_running_loop().time()
        while not stop.is_set():
            await self.run_once()
            if asyncio.get_running_loop().time() - last >= 30:
                await self.reconcile()
                last = asyncio.get_running_loop().time()

    async def _claim(self, jid):
        async with self.sessions() as session:
            job = await session.get(MemoryIngestJob, jid)
            if job is None or job.status in MemoryIngestStatus.TERMINAL:
                return None
            interaction = await session.get(Interaction, job.interaction_id)
            voice = await session.get(VoiceAnalysisJob, job.voice_job_id)
            customer = (
                await session.get(Customer, interaction.customer_id)
                if interaction
                else None
            )
            if (
                not customer
                or not voice
                or voice.interaction_id != job.interaction_id
                or voice.user_id != interaction.owner_user_id
                or customer.owner_user_id != interaction.owner_user_id
            ):
                self.fail(
                    job, "INVALID_CONTEXT", "고객과 녹음의 소유 정보가 맞지 않습니다."
                )
                await session.commit()
                return None
            if voice.status != VoiceAnalysisStatus.SUCCEEDED:
                if voice.status == VoiceAnalysisStatus.FAILED:
                    self.fail(
                        job, "VOICE_ANALYSIS_FAILED", "음성 분석이 완료되지 않았습니다."
                    )
                    await session.commit()
                    return None
                return Outcome(5)
            memory = await repository.ensure_customer_memory(
                session, customer.id, customer.owner_user_id
            )
            # The initial job read may predate another worker's commit. Lock the customer,
            # then reload both the snapshot (repository) and job before any decision.
            await session.refresh(job)
            if job.status in MemoryIngestStatus.TERMINAL:
                return None
            state = copy.deepcopy(
                memory.rebuild_state
                if memory.rebuild_state is not None
                else memory.state or empty_state()
            )
            cid = str(interaction.id)
            if any(c["id"] == cid for c in state["conversations"]):
                job.status = MemoryIngestStatus.SUCCEEDED
                job.finished_at = now()
                await session.commit()
                return None
            # Recover a saved response even if the original worker stopped before applying it.
            if (
                job.extraction_result is not None
                and job.base_revision == memory.revision
                and memory.lease_job_id == jid
                and memory.lease_token == job.lease_token
            ):
                return Claim(
                    jid,
                    customer.id,
                    customer.owner_user_id,
                    job.lease_token,
                    memory.revision,
                    {},
                    aware(memory.lease_expires_at),
                    job.extraction_result,
                )
            # Never invoke AI again automatically after a potentially paid interrupted call.
            if job.status == MemoryIngestStatus.PROCESSING:
                if memory.lease_expires_at and aware(memory.lease_expires_at) > now():
                    return Outcome(5)
                self.fail(
                    job,
                    "WORKER_INTERRUPTED",
                    "처리가 중단됐습니다. 상태를 확인한 뒤 다시 시도해 주세요.",
                )
                await session.commit()
                return None
            if memory.rebuild_remaining is not None:
                # A failed replay step blocks later steps until explicitly retried.
                # Already completed steps and the published snapshot remain intact.
                if not memory.rebuild_remaining or memory.rebuild_remaining[0] != str(
                    jid
                ):
                    return Outcome(5)
            if memory.rebuild_remaining is None:
                # Process known pending conversations chronologically, including earlier voice work.
                first = await session.execute(
                    select(MemoryIngestJob.id)
                    .join(Interaction, MemoryIngestJob.interaction_id == Interaction.id)
                    .where(
                        Interaction.customer_id == customer.id,
                        MemoryIngestJob.status.in_(["queued", "processing"]),
                    )
                    .order_by(
                        Interaction.occurred_at,
                        MemoryIngestJob.create_at,
                        MemoryIngestJob.id,
                    )
                    .limit(1)
                )
                if first.scalar_one_or_none() != jid:
                    return Outcome(5)
                earlier_voice = await session.execute(
                    select(VoiceAnalysisJob.id)
                    .join(
                        Interaction, VoiceAnalysisJob.interaction_id == Interaction.id
                    )
                    .where(
                        Interaction.customer_id == customer.id,
                        Interaction.occurred_at < interaction.occurred_at,
                        VoiceAnalysisJob.status.in_(["queued", "processing"]),
                    )
                    .limit(1)
                )
                if earlier_voice.scalar_one_or_none():
                    return Outcome(5)
            if (
                memory.rebuild_state is None
                and state["conversations"]
                and aware(interaction.occurred_at)
                <= max(
                    aware(datetime.fromisoformat(c["occurred_at"]))
                    for c in state["conversations"]
                )
            ):
                if memory.lease_expires_at and aware(memory.lease_expires_at) > now():
                    return Outcome(5)
                await self._start_rebuild(session, memory, job)
                await session.commit()
                await self.reconcile()
                return Outcome(1)
            try:
                analysis = VoiceAnalysisResult.model_validate(voice.result)
                if not analysis.utterances:
                    raise ValueError("empty transcript")
            except (ValidationError, ValueError):
                self.fail(
                    job, "INVALID_VOICE_RESULT", "녹음의 분석 결과가 올바르지 않습니다."
                )
                await session.commit()
                return None
            token = uuid4()
            expires = now() + timedelta(seconds=self.lease_seconds)
            acquired = await session.execute(
                update(CustomerMemory)
                .where(
                    CustomerMemory.customer_id == customer.id,
                    CustomerMemory.owner_user_id == customer.owner_user_id,
                    CustomerMemory.revision == memory.revision,
                    or_(
                        CustomerMemory.lease_token.is_(None),
                        CustomerMemory.lease_expires_at <= now(),
                    ),
                )
                .values(lease_token=token, lease_job_id=jid, lease_expires_at=expires)
                .execution_options(synchronize_session=False)
            )
            if acquired.rowcount != 1:
                await session.rollback()
                return Outcome(5)
            conversation = {
                "id": cid,
                "kind": interaction.kind,
                "title": interaction.title,
                "occurred_at": aware(interaction.occurred_at).isoformat(),
                "voices": {
                    s.speaker: s.voiceprint.model_dump(mode="json")
                    for s in analysis.speakers
                    if s.voiceprint
                },
                "utterances": [
                    u.model_dump(mode="json") | {"id": f"{cid}-U{n}"}
                    for n, u in enumerate(analysis.utterances, 1)
                ],
            }
            payload = {
                "company": customer.company_name,
                "memory": state,
                "conversation": conversation,
            }
            if job.stored_extraction is not None:
                payload["extraction"] = copy.deepcopy(job.stored_extraction)
            job.status = MemoryIngestStatus.PROCESSING
            job.lease_token = token
            job.base_revision = memory.revision
            job.extraction_result = None
            job.attempts += 1
            job.started_at = now()
            job.finished_at = None
            job.error_code = job.error_message = None
            job.retry_after_at = expires
            revision = memory.revision
            await session.commit()
            return Claim(
                jid,
                customer.id,
                customer.owner_user_id,
                token,
                revision,
                payload,
                expires,
                None,
            )

    async def _start_rebuild(self, session, memory, requested):
        rows = (
            await session.execute(
                select(MemoryIngestJob, Interaction, VoiceAnalysisJob)
                .join(Interaction, MemoryIngestJob.interaction_id == Interaction.id)
                .join(
                    VoiceAnalysisJob,
                    MemoryIngestJob.voice_job_id == VoiceAnalysisJob.id,
                )
                .where(
                    Interaction.customer_id == memory.customer_id,
                    Interaction.owner_user_id == memory.owner_user_id,
                    MemoryIngestJob.status.in_(["queued", "succeeded"]),
                )
                .order_by(
                    Interaction.occurred_at,
                    MemoryIngestJob.create_at,
                    MemoryIngestJob.id,
                )
            )
        ).all()
        # A rebuild needs the transcript of every previously published conversation.
        available = {
            str(i.id) for j, i, v in rows if v.status == "succeeded" and v.result
        }
        if any(c["id"] not in available for c in memory.state.get("conversations", [])):
            self.fail(
                requested,
                "MEMORY_REBUILD_SOURCE_MISSING",
                "기억 재구성에 필요한 과거 대화록이 없습니다.",
            )
            return
        rows = [(j, i, v) for j, i, v in rows if v.status == "succeeded" and v.result]
        memory.rebuild_state = rebuild_seed(memory.state)
        memory.rebuild_remaining = [str(j.id) for j, _, _ in rows]
        memory.lease_token = memory.lease_job_id = memory.lease_expires_at = None
        # Old successes reuse durable data. Never pay to extract them again.
        # The reconciliation endpoint only checks version/completion relationships.
        for j, interaction, _ in rows:
            if j.status == "succeeded" and j.stored_extraction is None:
                j.stored_extraction = published_extraction(
                    memory.state, str(interaction.id)
                )
            j.status = "queued"
            j.extraction_result = None
            j.lease_token = None
            j.base_revision = None
            j.retry_after_at = None
            j.error_code = j.error_message = None
            j.finished_at = None

    async def process(self, jid):
        claim = await self._claim(jid)
        if claim is None:
            return Outcome()
        if isinstance(claim, Outcome):
            return claim
        if claim.cached is None:
            try:
                envelope = await asyncio.wait_for(
                    self.ai.post_json(
                        (
                            "memory/reconcile"
                            if "extraction" in claim.payload
                            else "memory/extract"
                        ),
                        claim.payload,
                        timeout=self.timeout,
                    ),
                    timeout=self.timeout,
                )
                if envelope.get("success") is not True:
                    raise AIServiceBadResponseError
                delta = ExtractionDelta.model_validate(envelope.get("data"))
            except (
                AIServiceError,
                TimeoutError,
                ValidationError,
                ValueError,
                TypeError,
            ) as exc:
                code = (
                    "AI_SERVICE_TIMEOUT"
                    if isinstance(exc, (TimeoutError, AIServiceTimeoutError))
                    else "MEMORY_EXTRACTION_FAILED"
                )
                async with self.sessions() as session:
                    job = await session.get(MemoryIngestJob, jid)
                    if (
                        job is not None
                        and job.lease_token == claim.token
                        and job.status == "processing"
                    ):
                        self.fail(
                            job,
                            code,
                            "기억 추출에 실패했습니다. 중복 비용 방지를 위해 자동 재호출하지 않습니다.",
                        )
                        # Keep the lease until the old request is certainly past its time limit.
                        await session.commit()
                logger.warning("Memory job %s failed: %s", jid, code)
                return Outcome()
            # Persist the paid response before attempting the state update.
            async with self.sessions() as session:
                job = await session.get(MemoryIngestJob, jid)
                memory = await repository.get_customer_memory(
                    session, claim.customer_id, claim.owner_id, for_update=True
                )
                if (
                    job is None
                    or memory is None
                    or job.lease_token != claim.token
                    or memory.lease_token != claim.token
                    or memory.revision != claim.revision
                    or job.status != "processing"
                ):
                    return Outcome()
                job.extraction_result = delta.model_dump(mode="json")
                await session.commit()
        else:
            delta = ExtractionDelta.model_validate(claim.cached)
        await self._apply(claim, delta)
        return Outcome()

    async def _apply(self, claim, delta):
        async with self.sessions() as session:
            job = await session.get(MemoryIngestJob, claim.job_id)
            memory = await repository.get_customer_memory(
                session, claim.customer_id, claim.owner_id, for_update=True
            )
            if job is None or memory is None or job.status == "succeeded":
                return
            if (
                memory.lease_token != claim.token
                or memory.revision != claim.revision
                or job.lease_token != claim.token
            ):
                return
            interaction = await session.get(Interaction, job.interaction_id)
            voice = await session.get(VoiceAnalysisJob, job.voice_job_id)
            analysis = VoiceAnalysisResult.model_validate(voice.result)
            conversation = {
                "id": str(interaction.id),
                "kind": interaction.kind,
                "title": interaction.title,
                "occurred_at": aware(interaction.occurred_at).isoformat(),
                "utterances": [
                    u.model_dump(mode="json") | {"id": f"{interaction.id}-U{n}"}
                    for n, u in enumerate(analysis.utterances, 1)
                ],
            }
            original_delta = delta
            try:
                working = (
                    memory.rebuild_state
                    if memory.rebuild_state is not None
                    else memory.state
                )
                if memory.rebuild_state is not None:
                    working, delta = canonicalize_people(memory.state, working, delta)
                state = merge_state(working, conversation, delta)
            except ValueError:
                self.fail(
                    job,
                    "INVALID_MEMORY_RESULT",
                    "AI 기억 결과의 참조 정보가 올바르지 않습니다.",
                )
                await session.execute(
                    update(CustomerMemory)
                    .where(
                        CustomerMemory.customer_id == claim.customer_id,
                        CustomerMemory.lease_token == claim.token,
                    )
                    .values(lease_token=None, lease_job_id=None, lease_expires_at=None)
                )
                await session.commit()
                return
            values = dict(
                revision=claim.revision + 1,
                lease_token=None,
                lease_job_id=None,
                lease_expires_at=None,
            )
            if memory.rebuild_state is not None:
                if not memory.rebuild_remaining or memory.rebuild_remaining[0] != str(
                    claim.job_id
                ):
                    raise ValueError("Rebuild cursor does not match the claimed job")
                remaining = memory.rebuild_remaining[1:]
                if remaining:
                    values.update(rebuild_state=state, rebuild_remaining=remaining)
                else:
                    values.update(
                        state=finish_rebuild(state),
                        rebuild_state=None,
                        rebuild_remaining=None,
                    )
            else:
                values["state"] = state
            applied = await session.execute(
                update(CustomerMemory)
                .where(
                    CustomerMemory.customer_id == claim.customer_id,
                    CustomerMemory.owner_user_id == claim.owner_id,
                    CustomerMemory.revision == claim.revision,
                    CustomerMemory.lease_token == claim.token,
                )
                .values(**values)
                .execution_options(synchronize_session=False)
            )
            if applied.rowcount != 1:
                await session.rollback()
                return
            job.status = MemoryIngestStatus.SUCCEEDED
            job.finished_at = now()
            job.error_code = job.error_message = None
            job.retry_after_at = None
            # Preserve the first successful extraction for future replays. Review-only
            # responses must not replace that original content or cause extraction again.
            if job.stored_extraction is None:
                job.stored_extraction = extraction_cache(
                    original_delta, str(interaction.id)
                )
            job.extraction_result = None
            await session.commit()


async def main():
    settings = get_settings()
    if (
        not settings.database_url
        or not settings.redis_url
        or not settings.ai_service_url
    ):
        raise RuntimeError(
            "Memory worker requires PostgreSQL, Redis and AI_SERVICE_URL"
        )
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    http = httpx.AsyncClient(
        base_url=settings.ai_service_url, timeout=settings.ai_service_timeout_seconds
    )
    worker = MemoryIngestWorker(
        sessionmaker=async_sessionmaker(engine, expire_on_commit=False),
        queue=RedisJobQueue(redis, MEMORY_INGEST_QUEUE),
        ai_client=AIServiceClient(http),
        settings=settings,
    )
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    try:
        await worker.ai.check_memory_contract()
        await worker.run(stop)
    finally:
        await http.aclose()
        await redis.aclose()
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
