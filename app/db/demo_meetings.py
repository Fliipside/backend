"""Put the demo dataset's video meetings into one account.

    python -m app.db.demo_meetings --owner-email demo@flipside.com --fixture ../data/fixtures/flipside-demo.json

The account must already have the dataset's customers (same email, company and contact name).
Running it again adds nothing: each meeting keeps the id from the dataset.
"""
import argparse
import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.models.meeting import Meeting
from app.repositories import customer as customer_repository
from app.repositories import meeting as meeting_repository
from app.repositories.user import get_user_by_email


def _utc(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value).astimezone(timezone.utc)


async def seed_demo_meetings(session: AsyncSession, owner_user_id: UUID, fixture: dict) -> int:
    """Add the fixture's video_meetings to the owner and return how many were new."""
    owned = await customer_repository.list_user_customers(session, owner_user_id)
    customer_ids = {}
    for seed in fixture["customers"]:
        match = next(
            (c for c in owned
             if c.email == seed["email"] and c.company_name == seed["company_name"] and c.name == seed["name"]),
            None,
        )
        if match is None:
            raise ValueError(f"고객이 없습니다: {seed['company_name']} {seed['name']} <{seed['email']}>")
        customer_ids[seed["id"]] = match.id

    added = 0
    meetings = fixture["video_meetings"]
    for item in [*meetings["upcoming"], *meetings["past"]]:
        meeting_id = UUID(item["meeting_id"])
        if await session.get(Meeting, meeting_id) is not None:
            continue
        await meeting_repository.create_meeting(
            session,
            meeting_id=meeting_id,
            owner_user_id=owner_user_id,
            customer_id=customer_ids[item["customer_id"]],
            title=item["title"],
            scheduled_at=_utc(item["scheduled_at"]),
            started_at=_utc(item["started_at"]),
            ended_at=_utc(item["ended_at"]),
        )
        added += 1
    await session.commit()
    return added


async def main() -> None:
    parser = argparse.ArgumentParser(description="데모 화상 미팅을 한 계정에 넣습니다.")
    parser.add_argument("--owner-email", required=True)
    parser.add_argument("--fixture", required=True, type=Path)
    args = parser.parse_args()
    fixture = json.loads(args.fixture.read_text(encoding="utf-8"))

    url = get_settings().database_url
    if url is None:
        raise SystemExit("POSTGRES_* 설정이 없습니다.")
    engine = create_async_engine(url)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            user = await get_user_by_email(session, args.owner_email.strip().lower())
            if user is None:
                raise SystemExit(f"사용자가 없습니다: {args.owner_email}")
            added = await seed_demo_meetings(session, user.id, fixture)
    finally:
        await engine.dispose()
    print(f"데모 미팅 {added}건을 추가했습니다.")


if __name__ == "__main__":
    asyncio.run(main())
