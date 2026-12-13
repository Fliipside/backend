import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import fakeredis
import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.clients.ai import AIServiceClient
from app.clients.job_queue import RedisJobQueue
from app.core.config import Settings
from app.core.errors import AIServiceConnectionError, AIServiceUpstreamError
from app.db.base import Base
from app.models.customer import Customer
from app.models.interaction import Interaction
from app.models.memory import (
    CustomerMemory,
    MemoryChunk,
    MemoryConversation,
    MemoryFact,
    MemoryIngestJob,
    MemoryPerson,
)
from app.models.user import User
from app.models.voice import VoiceAnalysisJob
from app.workers.memory_ingest import MemoryIngestWorker
from tests.conftest import ANALYSIS_DATA, ai_ok


TEST_DB = os.environ.get("MEMORY_TEST_DATABASE_URL")
TEST_REDIS = os.environ.get("MEMORY_TEST_REDIS_URL")
needs_postgres = pytest.mark.skipif(
    not (TEST_DB and TEST_REDIS),
    reason="Set MEMORY_TEST_DATABASE_URL and MEMORY_TEST_REDIS_URL for the migrated test database and Redis.",
)


async def seed(sessions, owner_id):
    async with sessions.begin() as session:
        session.add(User(id=owner_id, email=f"{owner_id}@example.test", password_hash="x", nickname="tester"))
        await session.flush()
        customer = Customer(owner_user_id=owner_id, company_name="노바테크", name="김민준")
        session.add(customer)
        await session.flush()
        jobs = []
        for day in (1, 2):
            interaction = Interaction(
                customer_id=customer.id, owner_user_id=owner_id,
                kind="call", title=f"통화 {day}", occurred_at=datetime(2026, 11, day, tzinfo=UTC),
            )
            session.add(interaction)
            await session.flush()
            voice = VoiceAnalysisJob(
                user_id=owner_id, interaction_id=interaction.id, status="succeeded",
                object_key=f"test/{day}", original_filename="test.wav", file_size=1,
                result={"speakers": [], "utterances": [
                    {"start": 0, "end": 3, "speaker": "me", "role": "me", "text": "자료를 보내겠습니다."},
                ]},
            )
            session.add(voice)
            await session.flush()
            job = MemoryIngestJob(voice_job_id=voice.id, interaction_id=interaction.id)
            session.add(job)
            await session.flush()
            jobs.append(job)
    return jobs


@needs_postgres
def test_memory_ingest_recovers_and_commits_once():
    async def run():
        engine = create_async_engine(TEST_DB)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        owner_id = uuid4()
        redis = Redis.from_url(TEST_REDIS, decode_responses=True)
        queue = RedisJobQueue(redis, f"memory-test:{owner_id}")
        first, second = await seed(sessions, owner_id)
        first_id, second_id = str(first.interaction_id), str(second.interaction_id)
        fact_id = f"{first_id}-F01"
        modes = iter(["throttle", "interrupt", "first", "second"])
        extracted = []

        async def ai_handler(request):
            body = json.loads(request.content)
            if request.url.path == "/api/v1/memory/chunks":
                [utterance] = body["utterances"]
                assert body["context"]["company"] == "노바테크"
                data = {"model": "test:bge-m3", "chunks": [{
                    "text": utterance["text"], "embed_text": f"노바테크 | {utterance['text']}",
                    "start": 0, "end": 3, "utterance_ids": [utterance["id"]],
                    "vector": [1.0] + [0.0] * 1023,
                }]}
            else:
                assert request.url.path == "/api/v1/memory/extract"
                mode = next(modes)
                if mode == "throttle":
                    return httpx.Response(429, json={"code": "LLM_UNAVAILABLE"}, headers={"Retry-After": "3600"})
                if mode == "interrupt":
                    raise asyncio.CancelledError
                conversation = body["conversation"]
                extracted.append(conversation["id"])
                [utterance] = conversation["utterances"]
                assert utterance["id"] == f"{conversation['id']}-0001"
                if mode == "first":
                    assert body["memory"] == {"conversations": [], "people": [], "facts": []}
                    person = {"id": f"{first_id}-P1", "name": "김민준", "title": None, "role_in_deal": "unknown",
                              "appearances": [[first_id, "A"]]}
                    fact = {"id": fact_id, "conversation_id": first_id, "type": "promise", "said_by": "me",
                            "content": "자료 전달", "status": "open", "source_utterance_ids": [utterance["id"]]}
                else:
                    assert [item["id"] for item in body["memory"]["conversations"]] == [first_id]
                    [person] = body["memory"]["people"]
                    person["appearances"].append([second_id, "A"])
                    [fact] = body["memory"]["facts"]
                    fact.update(status="done", resolved_in=second_id)
                data = {"model": "test:llm", "people": [person], "facts": [fact]}
            return httpx.Response(200, json={"success": True, "data": data})

        try:
            async with httpx.AsyncClient(
                base_url="http://ai.test/api/v1/", transport=httpx.MockTransport(ai_handler),
            ) as http:
                settings = Settings()
                worker = MemoryIngestWorker(sessions, queue, AIServiceClient(http), settings)
                # The newer job arrives first; the earlier DB row has no Redis delivery.
                await queue.enqueue(str(second.id))
                await worker.reconcile()
                await worker.run_once()
                await worker.run_once()
                async with sessions.begin() as session:
                    job = await session.get(MemoryIngestJob, first.id)
                    assert job.status == "queued" and job.attempts == 1
                    assert job.retry_at > datetime.now(UTC) + timedelta(minutes=59)
                    assert await session.get(MemoryConversation, first.id) is None
                await queue.enqueue(str(first.id))
                await queue.enqueue(str(second.id))
                await worker.run_once()
                await worker.run_once()
                assert await redis.zscore(queue.delayed_key, str(first.id)) is not None

                # Redis loses its delayed list. Once the DB retry is due, reconciliation restores it.
                await redis.delete(queue.delayed_key)
                async with sessions.begin() as session:
                    job = await session.get(MemoryIngestJob, first.id)
                    job.retry_at = datetime.now(UTC) - timedelta(seconds=1)
                await worker.reconcile()
                with pytest.raises(asyncio.CancelledError):
                    await worker.run_once()
                async with sessions() as session:
                    job = await session.get(MemoryIngestJob, first.id)
                    assert job.status == "processing" and job.attempts == 2
                    assert await session.get(MemoryConversation, first.id) is None

                resumed = MemoryIngestWorker(sessions, queue, AIServiceClient(http), settings)
                await resumed.reconcile()
                await resumed.run_once()
                await resumed.reconcile()
                await resumed.run_once()
                await queue.enqueue(str(first.id))
                await resumed.run_once()

            assert extracted == [first_id, second_id]
            async with sessions() as session:
                for source, attempts in ((first, 2), (second, 1)):
                    job = await session.get(MemoryIngestJob, source.id)
                    assert (job.status, job.attempts, job.retry_at, job.error_code) == ("succeeded", attempts, None, None)
                    assert job.finished_at is not None
                    conversation = await session.get(MemoryConversation, job.id)
                    assert (conversation.extraction_model, conversation.embedding_model) == ("test:llm", "test:bge-m3")
                    assert (await session.execute(
                        select(func.vector_dims(MemoryChunk.vector), MemoryChunk.utterance_ids)
                        .where(MemoryChunk.job_id == source.id)
                    )).one() == (1024, [f"{source.interaction_id}-0001"])

                fact = await session.get(MemoryFact, fact_id)
                assert (fact.source_job_id, fact.data["status"], fact.data["resolved_in"]) == (first.id, "done", second_id)
                person = await session.get(MemoryPerson, f"{first_id}-P1")
                assert person.data["appearances"] == [[first_id, "A"], [second_id, "A"]]
                view = await session.get(CustomerMemory, (owner_id, "노바테크"))
                assert [item["id"] for item in view.state["conversations"]] == [first_id, second_id]
                assert (view.state["people"], view.state["facts"]) == ([person.data], [fact.data])
        finally:
            async with sessions.begin() as session:
                await session.execute(delete(User).where(User.id == owner_id))
            await redis.delete(queue.pending_key, queue.delayed_key, queue.processing_key)
            await redis.aclose()
            await engine.dispose()

    asyncio.run(run())


USER_ID = uuid4()
OLD_STATE = {
    "conversations": [{"id": "c0", "kind": "call", "occurred_at": "2026-01-01T00:00:00+00:00", "title": "첫 통화"}],
    "people": [{"id": "c0-P1", "name": "김민준", "title": "과장", "role_in_deal": "unknown", "appearances": []}],
    "facts": [{"id": "c0-F01", "conversation_id": "c0", "type": "requirement", "said_by": "c0-P1",
               "content": "보안 인증 필요", "source_utterance_ids": ["u0"]}],
}


class FakeAIClient:
    """Chunks always succeed; extract_memory returns or raises the given responses in order."""

    def __init__(self, *responses) -> None:
        self.responses = list(responses)
        self.calls = []

    async def post_json(self, path, body, timeout=None):
        assert path == "memory/chunks"
        return ai_ok({"model": "e", "chunks": [
            {"text": u["text"], "embed_text": u["text"], "start": u["start"], "end": u["end"],
             "utterance_ids": [u["id"]], "vector": [1.0] + [0.0] * 1023}
            for u in body["utterances"]
        ]})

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
    return async_sessionmaker(
        create_async_engine(f"sqlite+aiosqlite:///{path}", poolclass=NullPool), expire_on_commit=False,
    )


def make_worker(sessionmaker, ai_client) -> MemoryIngestWorker:
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    return MemoryIngestWorker(
        sessionmaker, RedisJobQueue(redis, "test-memory"), ai_client,
        Settings(memory_ingest_max_attempts=3, memory_ingest_retry_base_seconds=10, ai_extract_timeout_seconds=540),
    )


async def seed_one(sessionmaker, state=None):
    async with sessionmaker.begin() as session:
        session.add(User(id=USER_ID, email="a@b.c", password_hash="x", nickname="n"))
        await session.flush()
        customer = Customer(owner_user_id=USER_ID, company_name="노바테크", name="김민준")
        session.add(customer)
        await session.flush()
        interaction = Interaction(
            customer_id=customer.id, owner_user_id=USER_ID,
            kind="meeting", title="2차 미팅", occurred_at=datetime(2026, 2, 1, 1, tzinfo=UTC),
        )
        session.add(interaction)
        await session.flush()
        voice = VoiceAnalysisJob(
            user_id=USER_ID, interaction_id=interaction.id, object_key="k", original_filename="m.m4a",
            content_type="audio/mp4", file_size=1, status="succeeded", result=ANALYSIS_DATA,
        )
        session.add(voice)
        if state is not None:
            session.add(CustomerMemory(owner_user_id=USER_ID, company_name="노바테크", state=state))
        await session.flush()
        job = MemoryIngestJob(voice_job_id=voice.id, interaction_id=interaction.id)
        session.add(job)
        await session.flush()
        return job.id, str(interaction.id)


async def load(sessionmaker, model, key):
    async with sessionmaker() as session:
        return await session.get(model, key)


def test_adds_extraction_to_existing_customer_memory(sessionmaker) -> None:
    async def run_test() -> None:
        job_id, conversation_id = await seed_one(sessionmaker, OLD_STATE)
        person = {"id": f"{conversation_id}-P1", "name": None, "title": None, "role_in_deal": "procurement",
                  "appearances": [[conversation_id, "A"]]}
        fact = {"id": f"{conversation_id}-F01", "conversation_id": conversation_id, "type": "promise",
                "said_by": "me", "content": "견적서 송부", "owner": "me", "status": "open",
                "source_utterance_ids": [f"{conversation_id}-0001"]}
        ai_client = FakeAIClient(ai_ok({"model": "m", "people": [person], "facts": [fact]}))

        assert await make_worker(sessionmaker, ai_client).process(job_id) is None

        [call] = ai_client.calls
        assert (call["company"], call["timeout"]) == ("노바테크", 540)
        assert call["conversation"]["id"] == conversation_id
        state = (await load(sessionmaker, CustomerMemory, (USER_ID, "노바테크"))).state
        assert [item["id"] for item in state["conversations"]] == ["c0", conversation_id]
        assert state["people"][0] == OLD_STATE["people"][0]
        assert state["people"][1].items() >= person.items()
        assert state["facts"][0] == OLD_STATE["facts"][0]
        assert state["facts"][1].items() >= fact.items()
        job = await load(sessionmaker, MemoryIngestJob, job_id)
        assert (job.status, job.attempts, job.error_code) == ("succeeded", 1, None)

    asyncio.run(run_test())


def test_first_conversation_starts_from_empty_state(sessionmaker) -> None:
    async def run_test() -> None:
        job_id, _ = await seed_one(sessionmaker)
        ai_client = FakeAIClient(ai_ok({"model": "m", "people": [], "facts": []}))

        await make_worker(sessionmaker, ai_client).process(job_id)

        assert ai_client.calls[0]["state"] == {"conversations": [], "people": [], "facts": []}
        memory = await load(sessionmaker, CustomerMemory, (USER_ID, "노바테크"))
        assert len(memory.state["conversations"]) == 1

    asyncio.run(run_test())


def test_transient_error_requeues_and_counts_attempt(sessionmaker) -> None:
    async def run_test() -> None:
        job_id, _ = await seed_one(sessionmaker)
        worker = make_worker(sessionmaker, FakeAIClient(AIServiceConnectionError(), AIServiceConnectionError()))

        first = await worker.process(job_id)
        async with sessionmaker.begin() as session:
            (await session.get(MemoryIngestJob, job_id)).retry_at = None  # the retry is due
        second = await worker.process(job_id)

        assert (first, second) == (10, 20)
        job = await load(sessionmaker, MemoryIngestJob, job_id)
        assert (job.status, job.attempts, job.error_code) == ("queued", 2, "AI_SERVICE_UNAVAILABLE")
        assert await load(sessionmaker, CustomerMemory, (USER_ID, "노바테크")) is None

    asyncio.run(run_test())


@pytest.mark.parametrize(("response", "code"), [
    (AIServiceUpstreamError(status_code=422, code="VALIDATION_ERROR"), "VALIDATION_ERROR"),
    (ai_ok({"people": "x"}), "AI_SERVICE_BAD_RESPONSE"),
])
def test_permanent_error_marks_failed(sessionmaker, response, code) -> None:
    async def run_test() -> None:
        job_id, _ = await seed_one(sessionmaker)

        assert await make_worker(sessionmaker, FakeAIClient(response)).process(job_id) is None

        job = await load(sessionmaker, MemoryIngestJob, job_id)
        assert (job.status, job.attempts, job.error_code) == ("failed", 1, code)
        assert job.finished_at is not None

    asyncio.run(run_test())


def test_run_once_retries_later_through_queue(sessionmaker) -> None:
    async def run_test() -> None:
        job_id, _ = await seed_one(sessionmaker)
        worker = make_worker(sessionmaker, FakeAIClient(AIServiceConnectionError()))
        await worker._queue.enqueue(str(job_id))

        await worker.run_once()

        assert await worker._queue._redis.zcard(worker._queue.delayed_key) == 1

    asyncio.run(run_test())
