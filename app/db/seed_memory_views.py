"""Put fake customers, conversations and customer memories into one existing account.

    python -m app.db.seed_memory_views --owner-email <email> --fixture ../data/fixtures/memory_views.json

Dates are day offsets from today (Korean day), so the data always spans the last and next two weeks.
Running it again adds nothing: customers are found by (owner, company_name, name), interactions keep
the fixture id (their time is moved to today's offsets), and each company memory is replaced whole.
"""
import argparse
import asyncio
import copy
import json
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.models.interaction import Interaction
from app.repositories import customer as customer_repository
from app.repositories.memory import save_customer_memory
from app.repositories.user import get_user_by_email

KST = ZoneInfo("Asia/Seoul")


async def seed_memory_views(
        session: AsyncSession,
        owner_email: str,
        fixture: dict,
        today: date | None = None,
) -> dict[str, int]:
    """Upsert the fixture for an existing account and return how many customers and interactions were new."""
    user = await get_user_by_email(session, owner_email.strip().lower())
    if user is None:
        # Never create the account here.
        raise LookupError(f"사용자가 없습니다: {owner_email}")
    owner_user_id = user.id
    today = today or datetime.now(KST).date()
    owned = await customer_repository.list_user_customers(session, owner_user_id)
    customer_ids: dict[str, int] = {}
    added = {"customers": 0, "interactions": 0}
    for seed in fixture["customers"]:
        match = next((c for c in owned if c.company_name == seed["company_name"] and c.name == seed["name"]), None)
        if match is None:
            fields = {k: v for k, v in seed.items() if k != "key"}
            match = await customer_repository.create_customer(session, owner_user_id=owner_user_id, **fields)
            added["customers"] += 1
        customer_ids[seed["key"]] = match.id

    interactions = {}
    for item in fixture["interactions"]:
        day = today + timedelta(days=item["day_offset"])
        occurred_at = datetime.combine(day, time.fromisoformat(item["time"]), KST).astimezone(timezone.utc)
        interaction_id = UUID(item["id"])
        row = await session.get(Interaction, interaction_id)
        if row is None:
            # Built here, not with create_interaction, to keep the fixture id so a rerun finds this row.
            session.add(Interaction(
                id=interaction_id,
                customer_id=customer_ids[item["customer"]],
                owner_user_id=owner_user_id,
                kind=item["kind"],
                title=item["title"],
                occurred_at=occurred_at,
            ))
            await session.flush()
            added["interactions"] += 1
        elif row.owner_user_id != owner_user_id:
            raise ValueError(f"다른 사용자의 대화 id입니다: {interaction_id}")
        else:
            row.occurred_at = occurred_at
        interactions[item["id"]] = item | {"occurred_at": occurred_at.astimezone(KST).isoformat()}

    for memory in fixture["customer_memories"]:
        # Conversation ids are interaction ids, as the memory ingest worker stores them.
        conversations = [
            {"id": i, "kind": interactions[i]["kind"], "occurred_at": interactions[i]["occurred_at"],
             "title": interactions[i]["title"]}
            for i in memory["conversations"]
        ]
        facts = copy.deepcopy(memory["facts"])
        for fact in facts:
            offset = fact.pop("due_offset", None)
            if offset is not None:
                fact["due_at"] = (today + timedelta(days=offset)).isoformat()
        await save_customer_memory(
            session,
            owner_user_id=owner_user_id,
            company_name=memory["company_name"],
            state={"conversations": conversations, "people": memory["people"], "facts": facts},
        )
    await session.commit()
    return added


async def main() -> None:
    parser = argparse.ArgumentParser(description="관계 기억 화면용 가짜 데이터를 한 계정에 넣습니다.")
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
            try:
                added = await seed_memory_views(session, args.owner_email, fixture)
            except (LookupError, ValueError) as exc:
                raise SystemExit(str(exc)) from exc
    finally:
        await engine.dispose()
    print(f"고객 {added['customers']}명, 대화 {added['interactions']}건을 새로 넣고 고객사 기억을 갱신했습니다.")


if __name__ == "__main__":
    asyncio.run(main())
