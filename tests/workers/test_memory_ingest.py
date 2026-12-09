import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import fakeredis.aioredis
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.clients.job_queue import RedisJobQueue
from app.core.config import Settings
from app.core.errors import AIServiceTimeoutError
from app.db.base import Base
from app.models.user import User
from app.models.customer import Customer
from app.models.interaction import Interaction
from app.models.voice import VoiceAnalysisJob
from app.models.memory import CustomerMemory, MemoryIngestJob
from app.workers.memory_ingest import MemoryIngestWorker

VOICE = {"engine": "pyannote", "vector": [0.25] * 256}


@pytest.fixture
def db(tmp_path):
    url = str(tmp_path / "memory.db")
    sync = create_engine("sqlite:///" + url)
    Base.metadata.create_all(sync)
    sync.dispose()
    engine = create_async_engine("sqlite+aiosqlite:///" + url, poolclass=NullPool)

    @event.listens_for(engine.sync_engine, "connect")
    def foreign_keys(connection, record):
        connection.execute("PRAGMA foreign_keys=ON")

    return async_sessionmaker(engine, expire_on_commit=False)


async def seed(db, customer_id=None, day=1, label="A", voice_status="succeeded"):
    async with db() as s:
        if customer_id is None:
            user = User(
                id=uuid4(),
                email=f"{uuid4()}@test.example",
                password_hash="x",
                nickname="n",
            )
            s.add(user)
            await s.flush()
            customer = Customer(
                owner_user_id=user.id, company_name="같은 이름 회사", name="담당자"
            )
            s.add(customer)
            await s.flush()
        else:
            customer = await s.get(Customer, customer_id)
        interaction = Interaction(
            customer_id=customer.id,
            owner_user_id=customer.owner_user_id,
            kind="meeting",
            title="회의",
            occurred_at=datetime(2026, 12, day, tzinfo=UTC),
        )
        s.add(interaction)
        await s.flush()
        voice = VoiceAnalysisJob(
            user_id=customer.owner_user_id,
            interaction_id=interaction.id,
            object_key="test",
            original_filename="test.wav",
            file_size=1,
            status=voice_status,
            result={
                "speakers": [
                    {
                        "speaker": label,
                        "role": "customer",
                        "speech_seconds": 5,
                        "voiceprint": VOICE,
                    }
                ],
                "utterances": [
                    {
                        "speaker": label,
                        "role": "customer",
                        "start": 0,
                        "end": 5,
                        "text": "정보입니다.",
                    }
                ],
            },
        )
        s.add(voice)
        await s.flush()
        job = MemoryIngestJob(
            voice_job_id=voice.id,
            interaction_id=interaction.id,
            status="queued",
            attempts=0,
        )
        s.add(job)
        await s.commit()
        return job.id, customer.id, customer.owner_user_id, str(interaction.id)


class AI:
    def __init__(self):
        self.calls = []
        self.paths = []

    async def post_json(self, path, payload, timeout=None):
        self.calls.append(payload)
        self.paths.append(path)
        if path == "memory/reconcile":
            return {
                "success": True,
                "data": __import__("copy").deepcopy(payload["extraction"]),
            }
        conv = payload["conversation"]
        cid = conv["id"]
        label = conv["utterances"][0]["speaker"]
        people = payload["memory"]["people"]
        person = (
            dict(people[0])
            if people
            else {
                "id": cid + "-P1",
                "appearances": [],
                "name": None,
                "title": None,
                "role_in_deal": "unknown",
                "voiceprint": VOICE,
                "identity_sources": [],
            }
        )
        person["appearances"] = [*person["appearances"], [cid, label]]
        if people:
            person["name"] = "김민수"
            person["title"] = "과장"
        return {
            "success": True,
            "data": {
                "model": "test",
                "people": [person],
                "facts": [
                    {
                        "id": cid + "-F1",
                        "conversation_id": cid,
                        "type": "requirement",
                        "said_by": person["id"],
                        "content": "요구사항",
                        "source_utterance_ids": [conv["utterances"][0]["id"]],
                    }
                ],
            },
        }


def worker(db, ai):
    return MemoryIngestWorker(
        sessionmaker=db,
        queue=RedisJobQueue(
            fakeredis.aioredis.FakeRedis(decode_responses=True), "test-memory"
        ),
        ai_client=ai,
        settings=Settings(
            postgres_host="", postgres_db="", postgres_user="", postgres_password=""
        ),
    )


async def state(db, cid):
    async with db() as s:
        return await s.get(CustomerMemory, cid)


async def job(db, jid):
    async with db() as s:
        return await s.get(MemoryIngestJob, jid)


def test_store_reload_voice_identity_and_enrich_same_person(db):
    async def run():
        a, cid, owner, conv1 = await seed(db)
        b, _, _, conv2 = await seed(db, cid, day=2, label="B")
        ai = AI()
        w = worker(db, ai)
        await w.process(a)
        await w.process(b)
        saved = await state(db, cid)
        assert saved.revision == 2
        assert len(saved.state["people"]) == 1
        p = saved.state["people"][0]
        assert p["name"] == "김민수" and p["title"] == "과장"
        assert p["appearances"] == [[conv1, "A"], [conv2, "B"]]
        assert p["voiceprint"] == VOICE and "identity_sources" in p
        assert ai.calls[1]["memory"]["people"][0]["voiceprint"] == VOICE
        assert ai.calls[1]["conversation"]["voices"]["B"] == VOICE
        assert len(saved.state["facts"]) == 2
        assert (await job(db, a)).status == (await job(db, b)).status == "succeeded"
        await w.process(b)
        assert len(ai.calls) == 2  # duplicate queue delivery never pays twice

    asyncio.run(run())


def test_customer_and_account_scopes_do_not_mix_even_with_same_company_name(db):
    async def run():
        a, c1, _, _ = await seed(db)
        b, c2, _, _ = await seed(db)
        ai = AI()
        w = worker(db, ai)
        await w.process(a)
        await w.process(b)
        assert ai.calls[1]["memory"]["people"] == []
        assert (await state(db, c1)).state["people"][0]["id"] != (
            await state(db, c2)
        ).state["people"][0]["id"]

    asyncio.run(run())


def test_pending_jobs_are_processed_by_conversation_date(db):
    async def run():
        early, cid, _, _ = await seed(db, day=1)
        late, _, _, _ = await seed(db, cid, day=2)
        ai = AI()
        w = worker(db, ai)
        assert (await w.process(late)).retry_after_seconds is not None
        assert not ai.calls
        await w.process(early)
        await w.process(late)
        assert len(ai.calls) == 2

    asyncio.run(run())


def test_concurrent_duplicate_delivery_has_only_one_ai_call(db):
    async def run():
        jid, cid, _, _ = await seed(db)
        entered = asyncio.Event()
        release = asyncio.Event()

        class SlowAI(AI):
            async def post_json(self, *args, **kwargs):
                entered.set()
                await release.wait()
                return await super().post_json(*args, **kwargs)

        ai = SlowAI()
        first = worker(db, ai)
        second = worker(db, ai)
        active = asyncio.create_task(first.process(jid))
        await entered.wait()
        result = await second.process(jid)
        assert result.retry_after_seconds is not None
        release.set()
        await active
        assert len(ai.calls) == 1 and (await state(db, cid)).revision == 1

    asyncio.run(run())


def test_paid_result_is_reused_after_crash_before_apply(db):
    async def run():
        jid, cid, _, _ = await seed(db)
        ai = AI()

        class Crash(MemoryIngestWorker):
            async def _apply(self, *args):
                raise RuntimeError("interrupted")

        original = worker(db, ai)
        broken = Crash(
            sessionmaker=db,
            queue=original.queue,
            ai_client=ai,
            settings=original.settings,
        )
        with pytest.raises(RuntimeError):
            await broken.process(jid)
        assert (await job(db, jid)).extraction_result is not None
        await original.process(jid)
        assert len(ai.calls) == 1 and (await state(db, cid)).revision == 1
        assert (await job(db, jid)).extraction_result is None

    asyncio.run(run())


def test_timeout_preserves_memory_and_does_not_automatically_retry(db):
    async def run():
        jid, cid, _, _ = await seed(db)

        class Timeout(AI):
            async def post_json(self, *args, **kwargs):
                self.calls.append("called")
                raise AIServiceTimeoutError

        ai = Timeout()
        w = worker(db, ai)
        await w.process(jid)
        await w.process(jid)
        assert len(ai.calls) == 1
        assert (await job(db, jid)).status == "failed"
        assert (await job(db, jid)).retry_after_at is not None
        assert (await state(db, cid)).revision == 0

    asyncio.run(run())


def test_foreign_conversation_in_delta_is_rejected_atomically(db):
    async def run():
        jid, cid, _, _ = await seed(db)

        class Bad(AI):
            async def post_json(self, *args, **kwargs):
                response = await super().post_json(*args, **kwargs)
                response["data"]["facts"][0]["conversation_id"] = "another-customer"
                return response

        await worker(db, Bad()).process(jid)
        saved = await state(db, cid)
        assert saved.revision == 0 and saved.state["people"] == []
        assert (await job(db, jid)).error_code == "INVALID_MEMORY_RESULT"

    asyncio.run(run())


def test_late_historical_upload_rebuilds_before_publishing(db):
    async def run():
        latest, cid, _, c2 = await seed(db, day=2)
        ai = AI()
        w = worker(db, ai)
        await w.process(latest)
        published = (await state(db, cid)).state
        person_id = published["people"][0]["id"]
        old, _, _, c1 = await seed(db, cid, day=1)
        assert (await w.process(old)).retry_after_seconds is not None
        assert (await state(db, cid)).state == published
        assert (await state(db, cid)).rebuild_remaining == [str(old), str(latest)]
        await w.process(old)
        assert (await state(db, cid)).state == published
        await w.process(latest)
        saved = await state(db, cid)
        assert saved.rebuild_state is None and saved.rebuild_remaining is None
        assert [c["id"] for c in saved.state["conversations"]] == [c1, c2]
        assert len(saved.state["facts"]) == 2
        assert len(saved.state["people"]) == 1
        assert saved.state["people"][0]["id"] == person_id
        assert saved.state["people"][0]["appearances"] == [[c1, "A"], [c2, "A"]]
        assert (
            (await job(db, old)).status == (await job(db, latest)).status == "succeeded"
        )
        assert len(ai.calls) == 3  # original + intentional chronological reconstruction
        await w.process(latest)
        assert len(ai.calls) == 3

    asyncio.run(run())


def test_deleting_customer_cascades_memory_and_ingest_jobs(db):
    async def run():
        jid, cid, _, _ = await seed(db)
        await worker(db, AI()).process(jid)
        async with db() as s:
            await s.delete(await s.get(Customer, cid))
            await s.commit()
        assert await state(db, cid) is None
        assert await job(db, jid) is None

    asyncio.run(run())


async def expire_failure(db, jid, cid):
    async with db() as s:
        m = await s.get(CustomerMemory, cid)
        m.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        j = await s.get(MemoryIngestJob, jid)
        j.retry_after_at = m.lease_expires_at
        await s.commit()


async def retry(db, jid, owner, w):
    from app.services.relationship import retry_job

    async with db() as s:
        return await retry_job(jid, await s.get(User, owner), s, w.queue)


def test_failed_first_meeting_can_be_retried_after_later_meeting(db):
    async def run():
        first, cid, owner, c1 = await seed(db, day=1)
        later, _, _, c2 = await seed(db, cid, day=2)

        class Timeout(AI):
            async def post_json(self, *a, **kw):
                raise AIServiceTimeoutError

        await worker(db, Timeout()).process(first)
        await expire_failure(db, first, cid)
        ai = AI()
        w = worker(db, ai)
        await w.process(later)
        assert (await retry(db, first, owner, w)).status == "queued"
        await w.process(first)  # schedule the rebuild
        await w.process(first)
        await w.process(later)
        saved = await state(db, cid)
        assert [c["id"] for c in saved.state["conversations"]] == [c1, c2]
        assert (
            (await job(db, first)).status
            == (await job(db, later)).status
            == "succeeded"
        )
        assert len(saved.state["facts"]) == 2

    asyncio.run(run())


def test_rebuild_failure_keeps_published_memory_and_resumes_at_failed_step(db):
    async def run():
        second, cid, owner, _ = await seed(db, day=2)
        ai = AI()
        w = worker(db, ai)
        await w.process(second)
        published = (await state(db, cid)).state
        first, _, _, _ = await seed(db, cid, day=1)
        await w.process(first)
        await w.process(first)

        class Timeout(AI):
            async def post_json(self, *a, **kw):
                raise AIServiceTimeoutError

        await worker(db, Timeout()).process(second)
        assert (await state(db, cid)).state == published
        assert (await state(db, cid)).rebuild_remaining == [str(second)]
        # A new worker loads the saved intermediate memory, without repeating step one.
        await expire_failure(db, second, cid)
        await retry(db, second, owner, w)
        fresh_ai = AI()
        fresh = worker(db, fresh_ai)
        await fresh.process(second)
        assert len(fresh_ai.calls) == 1
        assert len(fresh_ai.calls[0]["memory"]["conversations"]) == 1
        assert len((await state(db, cid)).state["conversations"]) == 2
        assert (await state(db, cid)).rebuild_state is None

    asyncio.run(run())


def test_new_older_upload_during_rebuild_does_not_deadlock_cursor(db):
    async def run():
        latest, cid, _, c3 = await seed(db, day=3)
        w = worker(db, AI())
        await w.process(latest)
        middle, _, _, c2 = await seed(db, cid, day=2)
        await w.process(middle)
        earliest, _, _, c1 = await seed(db, cid, day=1)
        assert (await w.process(earliest)).retry_after_seconds is not None
        await w.process(middle)
        await w.process(latest)
        await w.process(
            earliest
        )  # previous rebuild finished; include the additional upload
        await w.process(earliest)
        await w.process(middle)
        await w.process(latest)
        assert [c["id"] for c in (await state(db, cid)).state["conversations"]] == [
            c1,
            c2,
            c3,
        ]

    asyncio.run(run())


def test_rebuild_reuses_paid_response_after_crash_before_apply(db):
    async def run():
        latest, cid, _, _ = await seed(db, day=2)
        ai = AI()
        w = worker(db, ai)
        await w.process(latest)
        old, _, _, _ = await seed(db, cid, day=1)
        await w.process(old)

        class Crash(MemoryIngestWorker):
            async def _apply(self, *args):
                raise RuntimeError("interrupted")

        broken = Crash(
            sessionmaker=db, queue=w.queue, ai_client=ai, settings=w.settings
        )
        with pytest.raises(RuntimeError):
            await broken.process(old)
        assert len(ai.calls) == 2
        await w.process(old)
        assert len(ai.calls) == 2
        await w.process(latest)
        assert len(ai.calls) == 3 and (await state(db, cid)).rebuild_state is None

    asyncio.run(run())


def test_rebuild_restores_change_links_and_completed_promises(db):
    async def run():
        late, cid, _, c2 = await seed(db, day=2)

        class SalesAI(AI):
            async def post_json(self, path, payload, timeout=None):
                response = await super().post_json(path, payload, timeout)
                conv = payload["conversation"]
                early = conv["occurred_at"].startswith("2026-12-01")
                current = response["data"]["facts"][0]
                current["content"] = "수량 10개" if early else "수량 20개"
                if early:
                    promise = dict(
                        current,
                        id=conv["id"] + "-F2",
                        type="promise",
                        content="견적 전달",
                        status="open",
                        owner="me",
                    )
                    response["data"]["facts"].append(promise)
                else:
                    for previous in payload["memory"]["facts"]:
                        if previous["type"] == "requirement":
                            current["supersedes"] = previous["id"]
                            response["data"]["facts"].append(
                                dict(previous, superseded_by=current["id"])
                            )
                        elif previous["type"] == "promise":
                            response["data"]["facts"].append(
                                dict(previous, status="done", resolved_in=conv["id"])
                            )
                return response

        ai = SalesAI()
        w = worker(db, ai)
        await w.process(late)
        early, _, _, c1 = await seed(db, cid, day=1)
        await w.process(early)
        await w.process(early)
        await w.process(late)
        saved = (await state(db, cid)).state
        facts = {f["id"]: f for f in saved["facts"]}
        assert facts[c2 + "-F1"]["supersedes"] == c1 + "-F1"
        assert facts[c1 + "-F1"]["superseded_by"] == c2 + "-F1"
        assert (
            facts[c1 + "-F2"]["status"] == "done"
            and facts[c1 + "-F2"]["resolved_in"] == c2
        )
        assert saved["people"][0]["id"] == ai.calls[0]["conversation"]["id"] + "-P1"

    asyncio.run(run())


def test_rebuild_does_not_repeat_unrelated_failed_paid_jobs(db):
    async def run():
        failed, cid, _, _ = await seed(db, day=1)

        class Timeout(AI):
            async def post_json(self, *a, **kw):
                raise AIServiceTimeoutError

        await worker(db, Timeout()).process(failed)
        await expire_failure(db, failed, cid)
        late, _, _, _ = await seed(db, cid, day=3)
        ai = AI()
        w = worker(db, ai)
        await w.process(late)
        middle, _, _, _ = await seed(db, cid, day=2)
        await w.process(middle)
        assert str(failed) not in (await state(db, cid)).rebuild_remaining
        await w.process(middle)
        await w.process(late)
        assert (await job(db, failed)).status == "failed"
        assert len((await state(db, cid)).state["conversations"]) == 2

    asyncio.run(run())


def test_rebuild_preserves_voiceless_person_id_and_fact_speaker(db):
    async def run():
        late, cid, _, c2 = await seed(db, day=2)
        ai = AI()
        w = worker(db, ai)
        await w.process(late)
        async with db() as s:
            m = await s.get(CustomerMemory, cid)
            original = m.state["people"][0]["id"]
            data = __import__("copy").deepcopy(m.state)
            data["people"][0]["voiceprint"] = None
            data["people"][0]["name"] = None
            m.state = data
            await s.commit()
        old, _, _, _ = await seed(db, cid, day=1)
        await w.process(old)
        await w.process(old)
        await w.process(late)
        saved = (await state(db, cid)).state
        assert [p["id"] for p in saved["people"]] == [original]
        assert all(f["said_by"] == original for f in saved["facts"])

    asyncio.run(run())


def test_replay_reconciles_a_new_earlier_voice_to_original_voiceless_id():
    from app.services.memory_state import (
        canonicalize_people,
        merge_state,
        finish_rebuild,
    )
    from app.schemas.memory import ExtractionDelta

    canonical = {
        "id": "published-person",
        "name": None,
        "title": None,
        "role_in_deal": "unknown",
        "voiceprint": None,
        "appearances": [],
    }
    earlier = {
        "id": "earlier-person",
        "name": None,
        "title": None,
        "role_in_deal": "unknown",
        "voiceprint": VOICE,
        "appearances": [["first", "A"]],
    }
    published = {
        "people": [dict(canonical, appearances=[["second", "B"]])],
        "facts": [],
        "conversations": [],
    }
    working = {
        "people": [canonical, earlier],
        "conversations": [
            {
                "id": "first",
                "kind": "meeting",
                "title": "first",
                "occurred_at": "2026-12-01T00:00:00Z",
            }
        ],
        "facts": [
            {
                "id": "first-F1",
                "conversation_id": "first",
                "type": "requirement",
                "said_by": "earlier-person",
                "content": "first",
                "source_utterance_ids": ["first-U1"],
            }
        ],
    }
    delta = ExtractionDelta.model_validate(
        {
            "model": "test",
            "people": [dict(earlier, appearances=[["first", "A"], ["second", "B"]])],
            "facts": [
                {
                    "id": "second-F1",
                    "conversation_id": "second",
                    "type": "requirement",
                    "said_by": "earlier-person",
                    "content": "second",
                    "source_utterance_ids": ["second-U1"],
                }
            ],
        }
    )
    working, delta = canonicalize_people(published, working, delta)
    final = finish_rebuild(
        merge_state(
            working,
            {
                "id": "second",
                "kind": "meeting",
                "title": "second",
                "occurred_at": "2026-12-02T00:00:00Z",
                "utterances": [{"id": "second-U1"}],
            },
            delta,
        )
    )
    assert len(final["people"]) == 1 and final["people"][0]["id"] == "published-person"
    assert final["people"][0]["appearances"] == [["first", "A"], ["second", "B"]]
    assert all(f["said_by"] == "published-person" for f in final["facts"])
    assert working is not final


def test_history_repair_reuses_stored_content_without_extraction_call(db):
    async def run():
        late, cid, _, _ = await seed(db, day=2)
        ai = AI()
        w = worker(db, ai)
        await w.process(late)
        async with db() as s:
            j = await s.get(MemoryIngestJob, late)
            assert (
                j.stored_extraction
                and j.stored_extraction["people"][0]["voiceprint"] is None
            )
            cached = __import__("copy").deepcopy(j.stored_extraction)
            cached["facts"][0]["content"] = "DB에 보존한 원래 추출 내용"
            j.stored_extraction = cached
            await s.commit()
        old, _, _, _ = await seed(db, cid, day=1)
        await w.process(old)
        await w.process(old)
        await w.process(late)
        assert ai.paths == ["memory/extract", "memory/extract", "memory/reconcile"]
        assert any(
            f["content"] == "DB에 보존한 원래 추출 내용"
            for f in (await state(db, cid)).state["facts"]
        )
        assert (
            ai.calls[-1]["extraction"]["facts"][0]["content"]
            == "DB에 보존한 원래 추출 내용"
        )

    asyncio.run(run())


def test_legacy_success_without_cache_uses_published_facts_instead_of_extracting(db):
    async def run():
        late, cid, _, _ = await seed(db, day=2)
        ai = AI()
        w = worker(db, ai)
        await w.process(late)
        async with db() as s:
            j = await s.get(MemoryIngestJob, late)
            j.stored_extraction = None
            await s.commit()
        old, _, _, _ = await seed(db, cid, day=1)
        await w.process(old)
        await w.process(old)
        await w.process(late)
        assert ai.paths == ["memory/extract", "memory/extract", "memory/reconcile"]
        assert (await job(db, late)).stored_extraction["model"] == "stored-memory"
        assert len((await state(db, cid)).state["facts"]) == 2

    asyncio.run(run())


def test_failed_link_review_retries_only_review_not_saved_extraction(db):
    async def run():
        late, cid, owner, _ = await seed(db, day=2)
        w = worker(db, AI())
        await w.process(late)
        old, _, _, _ = await seed(db, cid, day=1)
        await w.process(old)
        await w.process(old)

        class Fail(AI):
            async def post_json(self, path, *a, **kw):
                assert path == "memory/reconcile"
                raise AIServiceTimeoutError

        await worker(db, Fail()).process(late)
        assert (await job(db, late)).stored_extraction is not None
        await expire_failure(db, late, cid)
        await retry(db, late, owner, w)
        fresh_ai = AI()
        await worker(db, fresh_ai).process(late)
        assert fresh_ai.paths == ["memory/reconcile"]
        assert (await state(db, cid)).rebuild_state is None

    asyncio.run(run())
