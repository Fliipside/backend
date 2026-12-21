import asyncio
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.db.base import Base
from app.db.demo_meetings import seed_demo_meetings
from app.models.meeting import Meeting
from app.repositories.customer import create_customer
from app.repositories.user import create_user


FIXTURE = {
    "customers": [
        {"id": "nova", "company_name": "노바테크", "name": "김민준", "email": "erp@nova.example"},
    ],
    "video_meetings": {
        "upcoming": [{
            "meeting_id": "32ee41e4-25f7-5f02-bc28-0fe88eba61ad", "title": "ERP 연동 기술 검토",
            "customer_id": "nova", "scheduled_at": "2026-12-10T14:00:00+09:00",
            "started_at": None, "ended_at": None,
        }],
        "past": [{
            "meeting_id": "94db4a39-e1ac-5a13-b1b1-ff0bf5883009", "title": "ERP 연동 요구사항 미팅",
            "customer_id": "nova", "scheduled_at": "2026-12-01T10:00:00+09:00",
            "started_at": "2026-12-01T10:00:00+09:00", "ended_at": "2026-12-01T10:00:50+09:00",
        }],
    },
}


def run(tmp_path: Path, email: str) -> tuple[int, int, int]:
    path = tmp_path / "demo.db"
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    engine.dispose()
    sessionmaker = async_sessionmaker(
        create_async_engine(f"sqlite+aiosqlite:///{path}", poolclass=NullPool),
        expire_on_commit=False,
    )

    async def scenario() -> tuple[int, int, int]:
        async with sessionmaker() as session:
            user = await create_user(
                session, email="demo@example.com", password_hash="x", nickname="데모",
                name="이지원", phone="010-0000-0000", company="Flipside",
            )
            await create_customer(
                session, owner_user_id=user.id, company_name="노바테크", industry=None,
                name="김민준", department=None, title=None, email=email,
            )
            await session.commit()
            first = await seed_demo_meetings(session, user.id, FIXTURE)
            second = await seed_demo_meetings(session, user.id, FIXTURE)
            count = await session.scalar(select(func.count()).select_from(Meeting))
            return first, second, count

    return asyncio.run(scenario())


def test_seed_adds_meetings_once(tmp_path: Path) -> None:
    assert run(tmp_path, "erp@nova.example") == (2, 0, 2)


def test_seed_adds_nothing_when_a_customer_does_not_match(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="노바테크"):
        run(tmp_path, "someone@nova.example")
