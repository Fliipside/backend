"""Run against a disposable migrated DB with MEMORY_TEST_POSTGRES=1.

SQLite cannot reproduce PostgreSQL's ON CONFLICT/read-lock behavior. These tests
must also run in the isolated server check before releasing this worker.
"""

import asyncio
import os

import pytest
from sqlalchemy import Select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.models.memory import CustomerMemory, MemoryIngestJob
from app.workers.memory_ingest import MemoryIngestWorker
from tests.workers.test_memory_ingest import AI, seed, worker, job, state

pytestmark = pytest.mark.skipif(
    os.environ.get("MEMORY_TEST_POSTGRES") != "1",
    reason="requires disposable PostgreSQL",
)


@pytest.fixture
def db():
    settings = get_settings()
    # Never run these tests against an application's database.
    assert settings.postgres_db == "memory_test"
    assert settings.postgres_host.startswith(
        "codex-memory-"
    ) or settings.postgres_host in ("127.0.0.1", "localhost")
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    return async_sessionmaker(engine, expire_on_commit=False)


def test_stale_queued_read_cannot_reclaim_a_completed_job(db):
    async def run():
        jid, cid, _, _ = await seed(db)
        queued_read = asyncio.Event()
        resume = asyncio.Event()
        memory_read = asyncio.Event()
        finish_read = asyncio.Event()
        entered = asyncio.Event()
        finish_ai = asyncio.Event()
        flags = {"job": False, "memory": False}

        class PausedSession(AsyncSession):
            async def get(self, entity, ident, **kwargs):
                result = await super().get(entity, ident, **kwargs)
                if entity is MemoryIngestJob and not flags["job"]:
                    flags["job"] = True
                    queued_read.set()
                    await resume.wait()
                return result

            async def execute(self, statement, *args, **kwargs):
                result = await super().execute(statement, *args, **kwargs)
                if (
                    isinstance(statement, Select)
                    and not flags["memory"]
                    and any(
                        d.get("entity") is CustomerMemory
                        for d in statement.column_descriptions
                    )
                ):
                    flags["memory"] = True
                    memory_read.set()
                    await finish_read.wait()
                return result

        class SlowAI(AI):
            async def post_json(self, *args, **kwargs):
                entered.set()
                await finish_ai.wait()
                return await super().post_json(*args, **kwargs)

        a1 = SlowAI()
        a2 = AI()
        first = worker(db, a1)
        sessions = async_sessionmaker(
            db.kw["bind"], class_=PausedSession, expire_on_commit=False
        )
        second = MemoryIngestWorker(
            sessionmaker=sessions,
            queue=first.queue,
            ai_client=a2,
            settings=first.settings,
        )
        stale = asyncio.create_task(second.process(jid))
        await queued_read.wait()
        active = asyncio.create_task(first.process(jid))
        await entered.wait()
        resume.set()
        await memory_read.wait()
        finish_ai.set()
        # With the fix the second reader holds a customer lock, so let it refresh
        # the job and release the lock. Before the fix this read was unlocked and
        # the first worker could finish before the stale reader acquired a lease.
        await asyncio.sleep(0.1)
        assert (
            not active.done()
        ), "The customer snapshot must stay locked until the second reader refreshes the job"
        finish_read.set()
        await asyncio.gather(active, stale)
        assert len(a1.calls) == 1 and not a2.calls
        assert (await job(db, jid)).status == "succeeded"
        assert (await state(db, cid)).revision == 1

    asyncio.run(asyncio.wait_for(run(), 20))


def test_parallel_deliveries_claim_one_paid_call(db):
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
        active = asyncio.create_task(first.process(jid))
        await entered.wait()
        others = await asyncio.gather(*(worker(db, ai).process(jid) for _ in range(5)))
        assert all(o.retry_after_seconds is not None for o in others)
        release.set()
        await active
        assert len(ai.calls) == 1 and (await state(db, cid)).revision == 1
        assert (await job(db, jid)).status == "succeeded"

    asyncio.run(asyncio.wait_for(run(), 20))


@pytest.mark.parametrize(
    "scenario",
    [
        "test_late_historical_upload_rebuilds_before_publishing",
        "test_failed_first_meeting_can_be_retried_after_later_meeting",
        "test_rebuild_failure_keeps_published_memory_and_resumes_at_failed_step",
        "test_new_older_upload_during_rebuild_does_not_deadlock_cursor",
        "test_rebuild_reuses_paid_response_after_crash_before_apply",
        "test_rebuild_restores_change_links_and_completed_promises",
        "test_rebuild_does_not_repeat_unrelated_failed_paid_jobs",
        "test_history_repair_reuses_stored_content_without_extraction_call",
        "test_legacy_success_without_cache_uses_published_facts_instead_of_extracting",
        "test_failed_link_review_retries_only_review_not_saved_extraction",
    ],
)
def test_history_recovery_on_postgres(db, scenario):
    from tests.workers import test_memory_ingest as cases

    getattr(cases, scenario)(db)
