import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.clients.ai import AIServiceClient
from app.clients.job_queue import RedisJobQueue
from app.core.config import Settings
from app.models.customer import Customer
from app.models.interaction import Interaction
from app.models.memory import MemoryChunk, MemoryConversation, MemoryFact, MemoryIngestJob, MemoryPerson
from app.models.user import User
from app.models.voice import VoiceAnalysisJob
from app.workers.memory_ingest import MemoryIngestWorker


TEST_DB = os.environ.get("MEMORY_TEST_DATABASE_URL")
TEST_REDIS = os.environ.get("MEMORY_TEST_REDIS_URL")
pytestmark = pytest.mark.skipif(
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


def test_memory_ingest_recovers_and_commits_once():
    async def run():
        engine = create_async_engine(TEST_DB)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        owner_id = uuid4()
        redis = Redis.from_url(TEST_REDIS, decode_responses=True)
        queue = RedisJobQueue(redis, f"memory-test:{owner_id}")
        first, second = await seed(sessions, owner_id)
        first_id, second_id = str(first.voice_job_id), str(second.voice_job_id)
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
                    )).one() == (1024, [f"{source.voice_job_id}-0001"])

                fact = await session.get(MemoryFact, fact_id)
                assert (fact.source_job_id, fact.data["status"], fact.data["resolved_in"]) == (first.id, "done", second_id)
                person = await session.get(MemoryPerson, f"{first_id}-P1")
                assert person.data["appearances"] == [[first_id, "A"], [second_id, "A"]]
        finally:
            async with sessions.begin() as session:
                await session.execute(delete(User).where(User.id == owner_id))
            await redis.delete(queue.pending_key, queue.delayed_key, queue.processing_key)
            await redis.aclose()
            await engine.dispose()

    asyncio.run(run())
