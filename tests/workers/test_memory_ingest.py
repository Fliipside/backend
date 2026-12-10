import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import fakeredis
import pytest
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.clients.job_queue import RedisJobQueue
from app.core.config import Settings
from app.core.errors import AIServiceConnectionError, AIServiceUpstreamError
from app.db.base import Base
from app.models.customer import Customer
from app.models.interaction import Interaction
from app.models.memory import CustomerMemory, MemoryIngestJob
from app.models.user import User
from app.models.voice import VoiceAnalysisJob
from app.workers.memory_ingest import MemoryIngestWorker
from tests.conftest import ANALYSIS_DATA, ai_ok


USER_ID = uuid4()
OLD_PERSON = {"id": "p1", "name": "김민준", "title": "과장", "role_in_deal": "unknown", "appearances": []}
OLD_FACT = {"id": "f1", "conversation_id": "c0", "type": "requirement", "said_by": "p1",
            "content": "보안 인증 필요", "source_utterance_ids": ["u0"]}
OLD_CONVERSATION = {"id": "c0", "kind": "call", "occurred_at": "2026-01-01T00:00:00+00:00", "title": "첫 통화"}


class FakeAIClient:
    def __init__(self, *responses: Any) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def extract_memory(self, company, conversation, state, timeout=None):
        self.calls.append({"company": company, "conversation": conversation, "state": state, "timeout": timeout})
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


@pytest.fixture
def sessionmaker(tmp_path: Path) -> async_sessionmaker:
    path = tmp_path / "worker.db"
    sync_engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(sync_engine)
    sync_engine.dispose()
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}", poolclass=NullPool)
    return async_sessionmaker(engine, expire_on_commit=False)


def make_worker(sessionmaker, ai_client) -> MemoryIngestWorker:
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    return MemoryIngestWorker(
        sessionmaker=sessionmaker,
        queue=RedisJobQueue(redis, "test-memory"),
        ai_client=ai_client,
        settings=Settings(
            postgres_host="", postgres_db="", postgres_user="", postgres_password="",
            voice_analysis_max_attempts=3,
            voice_analysis_retry_base_seconds=10,
            ai_extract_timeout_seconds=540,
        ),
    )


async def seed(sessionmaker, *, state: dict | None = None) -> tuple[UUID, UUID]:
    async with sessionmaker() as session:
        session.add(User(id=USER_ID, email="a@b.c", password_hash="x", nickname="n"))
        await session.flush()
        customer = Customer(owner_user_id=USER_ID, company_name="노바테크", name="김민준")
        session.add(customer)
        await session.flush()
        interaction_id = uuid4()
        session.add(Interaction(
            id=interaction_id, customer_id=customer.id, owner_user_id=USER_ID,
            kind="meeting", title="2차 미팅", occurred_at=datetime(2026, 2, 1, 1, tzinfo=UTC),
        ))
        voice_job_id = uuid4()
        session.add(VoiceAnalysisJob(
            id=voice_job_id, user_id=USER_ID, interaction_id=interaction_id,
            object_key="k", original_filename="m.m4a", content_type="audio/mp4",
            file_size=1, status="succeeded", result=ANALYSIS_DATA,
        ))
        if state is not None:
            session.add(CustomerMemory(owner_user_id=USER_ID, company_name="노바테크", state=state))
        job = MemoryIngestJob(voice_job_id=voice_job_id, interaction_id=interaction_id)
        session.add(job)
        await session.commit()
        return job.id, interaction_id


async def load(sessionmaker, model, key):
    async with sessionmaker() as session:
        return await session.get(model, key)


def test_merges_people_facts_and_conversation_by_id(sessionmaker) -> None:
    async def run_test() -> None:
        state = {"conversations": [OLD_CONVERSATION], "people": [OLD_PERSON], "facts": [OLD_FACT]}
        job_id, interaction_id = await seed(sessionmaker, state=state)
        changed_person = {**OLD_PERSON, "title": "부장"}
        new_person = {"id": "p2", "name": None, "title": None, "role_in_deal": "procurement", "appearances": []}
        new_fact = {"id": "f2", "conversation_id": str(interaction_id), "type": "promise", "said_by": "me",
                    "content": "견적서 송부", "source_utterance_ids": ["u0"]}
        ai_client = FakeAIClient(ai_ok({"model": "m", "people": [changed_person, new_person], "facts": [new_fact]}))

        outcome = await make_worker(sessionmaker, ai_client).process(job_id)

        assert outcome.retry_after_seconds is None
        call = ai_client.calls[0]
        assert call["company"] == "노바테크"
        assert call["timeout"] == 540
        assert call["state"] == state
        assert call["conversation"]["id"] == str(interaction_id)
        assert call["conversation"]["occurred_at"] == "2026-02-01T01:00:00+00:00"
        assert call["conversation"]["utterances"][1] == {"id": "u1", **ANALYSIS_DATA["utterances"][1]}

        memory = await load(sessionmaker, CustomerMemory, (USER_ID, "노바테크"))
        assert memory.state["people"] == [changed_person, new_person]
        assert memory.state["facts"] == [OLD_FACT, new_fact]
        assert memory.state["conversations"] == [OLD_CONVERSATION, {
            "id": str(interaction_id), "kind": "meeting",
            "occurred_at": "2026-02-01T01:00:00+00:00", "title": "2차 미팅",
        }]
        job = await load(sessionmaker, MemoryIngestJob, job_id)
        assert (job.status, job.attempts, job.error_code) == ("succeeded", 1, None)

    asyncio.run(run_test())


def test_first_conversation_starts_from_empty_state(sessionmaker) -> None:
    async def run_test() -> None:
        job_id, _ = await seed(sessionmaker)
        ai_client = FakeAIClient(ai_ok({"model": "m", "people": [], "facts": []}))

        await make_worker(sessionmaker, ai_client).process(job_id)

        assert ai_client.calls[0]["state"] == {"conversations": [], "people": [], "facts": []}
        memory = await load(sessionmaker, CustomerMemory, (USER_ID, "노바테크"))
        assert len(memory.state["conversations"]) == 1

    asyncio.run(run_test())


def test_transient_error_requeues_and_counts_attempt(sessionmaker) -> None:
    async def run_test() -> None:
        job_id, _ = await seed(sessionmaker)
        worker = make_worker(sessionmaker, FakeAIClient(AIServiceConnectionError(), AIServiceConnectionError()))

        first = await worker.process(job_id)
        second = await worker.process(job_id)

        assert (first.retry_after_seconds, second.retry_after_seconds) == (10, 20)
        job = await load(sessionmaker, MemoryIngestJob, job_id)
        assert (job.status, job.attempts, job.error_code) == ("queued", 2, "AI_SERVICE_UNAVAILABLE")
        assert await load(sessionmaker, CustomerMemory, (USER_ID, "노바테크")) is None

    asyncio.run(run_test())


def test_permanent_error_marks_failed(sessionmaker) -> None:
    async def run_test() -> None:
        job_id, _ = await seed(sessionmaker)
        error = AIServiceUpstreamError(status_code=422, code="VALIDATION_ERROR")

        outcome = await make_worker(sessionmaker, FakeAIClient(error)).process(job_id)

        assert outcome.retry_after_seconds is None
        job = await load(sessionmaker, MemoryIngestJob, job_id)
        assert (job.status, job.attempts, job.error_code) == ("failed", 1, "VALIDATION_ERROR")
        assert job.finished_at is not None

    asyncio.run(run_test())


def test_bad_extract_result_marks_failed(sessionmaker) -> None:
    async def run_test() -> None:
        job_id, _ = await seed(sessionmaker)

        await make_worker(sessionmaker, FakeAIClient(ai_ok({"people": "x"}))).process(job_id)

        job = await load(sessionmaker, MemoryIngestJob, job_id)
        assert (job.status, job.error_code) == ("failed", "AI_SERVICE_BAD_RESPONSE")

    asyncio.run(run_test())


def test_run_once_retries_later_through_queue(sessionmaker) -> None:
    async def run_test() -> None:
        job_id, _ = await seed(sessionmaker)
        worker = make_worker(sessionmaker, FakeAIClient(AIServiceConnectionError()))
        await worker._queue.enqueue(str(job_id))

        assert await worker.run_once(timeout_seconds=0.1) is True
        assert await worker._queue._redis.zcard(worker._queue.delayed_key) == 1

    asyncio.run(run_test())
