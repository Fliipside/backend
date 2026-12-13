import asyncio
import json
from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.db.base import Base
from app.db.seed_memory_views import seed_memory_views
from app.models.customer import Customer
from app.models.interaction import Interaction
from app.models.memory import CustomerMemory
from app.models.user import User

# The shared fixture lives outside the repo (flipside/data); checked too when it is there.
FIXTURE_PATH = Path(__file__).resolve().parents[2].parents[2] / "data/fixtures/memory_views.json"
OWNER_EMAIL = "a@b.c"


def inline_fixture() -> dict:
    interaction_id = str(uuid4())
    return {
        "customers": [{"key": "c1", "company_name": "가상상사", "name": "테스트", "industry": None,
                       "department": None, "title": None}],
        "interactions": [{"id": interaction_id, "customer": "c1", "kind": "call", "title": "통화",
                          "day_offset": -1, "time": "09:00"}],
        "customer_memories": [{
            "company_name": "가상상사",
            "conversations": [interaction_id],
            "people": [],
            "facts": [{"id": "f1", "conversation_id": interaction_id, "type": "promise", "said_by": "me",
                       "content": "자료 전달", "source_utterance_ids": [], "owner": "me",
                       "due_offset": 2, "status": "open"}],
        }],
    }


@pytest.fixture
def sessionmaker(tmp_path: Path) -> async_sessionmaker:
    path = tmp_path / "seed.db"
    sync_engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(sync_engine)
    sync_engine.dispose()
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}", poolclass=NullPool)
    return async_sessionmaker(engine, expire_on_commit=False)


async def counts(sessionmaker: async_sessionmaker) -> tuple[int, int, int]:
    async with sessionmaker() as session:
        return tuple([
            await session.scalar(select(func.count()).select_from(model))
            for model in (Customer, Interaction, CustomerMemory)
        ])


FIXTURES = [inline_fixture()]
if FIXTURE_PATH.exists():
    FIXTURES.append(json.loads(FIXTURE_PATH.read_text(encoding="utf-8")))


@pytest.mark.parametrize("fixture", FIXTURES)
def test_seed_twice_keeps_row_counts(sessionmaker: async_sessionmaker, fixture: dict) -> None:
    async def run() -> None:
        async with sessionmaker() as session:
            session.add(User(id=uuid4(), email=OWNER_EMAIL, password_hash="x", nickname="n"))
            await session.commit()
        async with sessionmaker() as session:
            first = await seed_memory_views(session, OWNER_EMAIL, fixture, today=date(2026, 12, 10))
        after_first = await counts(sessionmaker)
        async with sessionmaker() as session:
            second = await seed_memory_views(session, OWNER_EMAIL, fixture, today=date(2026, 12, 17))
        assert first == {"customers": len(fixture["customers"]), "interactions": len(fixture["interactions"])}
        assert second == {"customers": 0, "interactions": 0}
        assert await counts(sessionmaker) == after_first == (
            len(fixture["customers"]), len(fixture["interactions"]), len(fixture["customer_memories"]))

        # The second run moved dates to its own today.
        async with sessionmaker() as session:
            memory = await session.get(CustomerMemory, (
                await session.scalar(select(User.id)), fixture["customer_memories"][0]["company_name"]))
            dated = [f for f in memory.state["facts"] if "due_at" in f]
            assert dated and all("due_offset" not in f for f in memory.state["facts"])
            offset = next(f["due_offset"] for f in fixture["customer_memories"][0]["facts"] if "due_offset" in f)
            assert dated[0]["due_at"] == date.fromordinal(date(2026, 12, 17).toordinal() + offset).isoformat()

    asyncio.run(run())


def test_seed_fails_for_unknown_email(sessionmaker: async_sessionmaker) -> None:
    async def run() -> None:
        async with sessionmaker() as session:
            await seed_memory_views(session, "missing@b.c", inline_fixture())

    with pytest.raises(LookupError):
        asyncio.run(run())
    assert asyncio.run(counts(sessionmaker)) == (0, 0, 0)
