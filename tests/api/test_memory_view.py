import asyncio
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.v1.memory_view import get_now
from app.models.interaction import Interaction
from app.models.memory import CustomerMemory
from app.models.user import User
from tests.api.test_customer import auth_header, client, create, sessionmaker  # noqa: F401
from tests.conftest import ai_ok


KST = timezone(timedelta(hours=9))
GRAPH = {"nodes": [{"id": "company", "type": "company", "group": "company", "label": "x"}], "edges": []}


class FakeGraphClient:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def build_memory_graph(self, state: dict, company: str) -> dict:
        self.calls.append({"state": state, "company": company})
        return ai_ok(GRAPH)


def promise(fact_id: str, conversation: str, owner: str = "me", due: str | None = None, **extra) -> dict:
    return {"id": fact_id, "conversation_id": conversation, "type": "promise", "said_by": "me",
            "content": f"{fact_id} 내용", "source_utterance_ids": [], "owner": owner, "due_text": None,
            "due_at": due, "status": "open", "resolved_in": None, "supersedes": None, "superseded_by": None,
            **extra}


def conversation(interaction_id: str) -> dict:
    return {"id": interaction_id, "kind": "meeting", "occurred_at": "2026-12-03T10:00:00+09:00", "title": "t"}


def person(person_id: str, *conversations: str) -> dict:
    return {"id": person_id, "name": None, "surname": None, "title": None, "role_in_deal": "unknown",
            "appearances": [[c, "A"] for c in conversations], "inferred_in": []}


def setup(client: TestClient, sessionmaker: async_sessionmaker) -> dict[str, Any]:
    emails = ["me@example.com", "mate@example.com", "other@example.com", "solo@example.com"]
    headers = {email.split("@")[0]: auth_header(client, email) for email in emails}
    customers = {
        "me": create(client, headers["me"], company_name="노바테크").json()["data"]["customer_id"],
        "mate": create(client, headers["mate"], company_name="에버라인").json()["data"]["customer_id"],
        "other": create(client, headers["other"], company_name="에버라인").json()["data"]["customer_id"],
    }
    team, other_team = uuid4(), uuid4()

    async def seed() -> dict[str, Any]:
        async with sessionmaker() as session:
            users = {u.email.split("@")[0]: u.id for u in (await session.execute(select(User))).scalars()}
            await session.execute(update(User).where(User.id.in_([users["me"], users["mate"]])).values(team_id=team))
            await session.execute(update(User).where(User.id == users["other"]).values(team_id=other_team))

            def interaction(who: str, at: datetime) -> Interaction:
                row = Interaction(customer_id=customers[who], owner_user_id=users[who], kind="meeting",
                                  title=f"{who} 미팅", occurred_at=at.astimezone(UTC))
                session.add(row)
                return row

            # 00:30 KST on Dec 1 is still Nov 30 in UTC: the calendar must use the Korean day.
            mine = interaction("me", datetime(2026, 12, 1, 0, 30, tzinfo=KST))
            shared = interaction("mate", datetime(2026, 12, 3, 10, tzinfo=KST))
            hidden = interaction("mate", datetime(2026, 12, 4, 10, tzinfo=KST))
            others = interaction("other", datetime(2026, 12, 5, 10, tzinfo=KST))
            await session.flush()
            ids = {name: str(row.id) for name, row in
                   {"mine": mine, "shared": shared, "hidden": hidden, "other": others}.items()}
            session.add_all([
                CustomerMemory(owner_user_id=users["me"], company_name="노바테크", state={
                    "conversations": [conversation(ids["mine"])], "people": [person("p1", ids["mine"])],
                    "facts": [promise("f1", ids["mine"], due="2026-12-05"),
                              promise("f2", ids["mine"], owner="customer", due="2026-12-20"),
                              promise("f3", ids["mine"], status="done"),
                              promise("f4", ids["mine"], due_text="다음에")],
                }),
                CustomerMemory(owner_user_id=users["mate"], company_name="에버라인", state={
                    "conversations": [conversation(ids["shared"]), conversation(ids["hidden"])],
                    "people": [person("tp1", ids["shared"], ids["hidden"]), person("tp2", ids["hidden"])],
                    "facts": [promise("tf1", ids["shared"], due="2026-12-08", status="done",
                                      resolved_in=ids["hidden"], said_by="tp1"),
                              promise("tf2", ids["hidden"], due="2026-12-09", said_by="tp2")],
                }),
                CustomerMemory(owner_user_id=users["mate"], company_name="비공유사", state={
                    "conversations": [conversation(ids["hidden"])], "people": [],
                    "facts": [promise("nf1", ids["hidden"], due="2026-12-10")],
                }),
                CustomerMemory(owner_user_id=users["other"], company_name="에버라인", state={
                    "conversations": [conversation(ids["other"])], "people": [],
                    "facts": [promise("of1", ids["other"], due="2026-12-10")],
                }),
            ])
            await session.commit()
            return ids

    ids = asyncio.run(seed())
    record = {"title": "공유", "date": "2026-12-03", "kind": "미팅",
              "fields": dict.fromkeys(("need", "price", "promise", "timing", "signal", "decision"), "")}
    put = "/api/v1/team/records/{}"
    assert client.put(put.format(ids["shared"]), headers=headers["mate"],
                      json={**record, "customer_id": customers["mate"]}).status_code == 200
    # A record id naming someone else's interaction must not reveal it.
    assert client.put(put.format(ids["other"]), headers=headers["mate"],
                      json={**record, "customer_id": customers["mate"]}).status_code == 200
    assert client.put(put.format(ids["other"]), headers=headers["other"],
                      json={**record, "customer_id": customers["other"]}).status_code == 200
    return {"headers": headers, "ids": ids}


def test_calendar_shows_own_and_teammates_shared_items(client: TestClient, sessionmaker: async_sessionmaker) -> None:
    data = setup(client, sessionmaker)
    headers, ids = data["headers"], data["ids"]
    path = "/api/v1/calendar?from=2026-12-01&to=2026-12-31"

    response = client.get(path, headers=headers["me"])
    assert response.status_code == 200
    items = response.json()["data"]["items"]
    assert [(i["type"], i["id"], i["date"], i["owned_by_me"]) for i in items] == [
        ("interaction", ids["mine"], "2026-12-01", True),
        ("interaction", ids["shared"], "2026-12-03", False),
        ("promise_due", "f1", "2026-12-05", True),
        # done in a conversation not shared, so it still looks open to the teammate (as ai does)
        ("promise_due", "tf1", "2026-12-08", False),
        ("promise_due", "f2", "2026-12-20", True),
    ]
    assert items[3]["status"] == "open" and items[3]["company"] == "에버라인"
    assert items[4]["promise_owner"] == "customer"

    # other team: only its own items
    other = client.get(path, headers=headers["other"]).json()["data"]["items"]
    assert [i["id"] for i in other] == [ids["other"], "of1"]
    assert client.get(path, headers=headers["solo"]).json()["data"]["items"] == []
    assert client.get("/api/v1/calendar?from=2026-12-02&to=2026-12-04", headers=headers["me"]).json()[
        "data"]["items"][0]["id"] == ids["shared"]

    assert client.get(path).status_code == 401
    assert client.get("/api/v1/calendar?from=2026-12-02", headers=headers["me"]).status_code == 422
    assert client.get("/api/v1/calendar?from=2026-12-02&to=2026-12-01", headers=headers["me"]).status_code == 400
    assert client.get("/api/v1/calendar?from=2026-01-01&to=2027-01-01", headers=headers["me"]).status_code == 200
    assert client.get("/api/v1/calendar?from=2026-01-01&to=2027-01-02", headers=headers["me"]).status_code == 400


def test_next_actions_are_my_open_promises_with_overdue(client: TestClient, sessionmaker: async_sessionmaker) -> None:
    data = setup(client, sessionmaker)
    headers = data["headers"]
    client.app.dependency_overrides[get_now] = lambda: datetime(2026, 12, 5, 16, tzinfo=UTC)  # Dec 6 KST
    path = "/api/v1/next-actions"

    actions = client.get(path, headers=headers["me"]).json()["data"]["actions"]
    assert [(a["fact_id"], a["overdue"]) for a in actions] == [("f1", True), ("f4", False)]
    assert actions[1]["due_text"] == "다음에"
    # the teammate's own promise is theirs; my shared view never adds it to my list
    mate = client.get(path, headers=headers["mate"]).json()["data"]["actions"]
    assert [(a["fact_id"], a["company"]) for a in mate] == [("tf2", "에버라인"), ("nf1", "비공유사")]
    assert client.get(path, headers=headers["solo"]).json()["data"]["actions"] == []
    assert client.get(path).status_code == 401


def test_relationship_graph_sends_only_what_the_viewer_may_see(
    client: TestClient, sessionmaker: async_sessionmaker,
) -> None:
    data = setup(client, sessionmaker)
    headers, ids = data["headers"], data["ids"]
    ai = FakeGraphClient()
    client.app.state.ai_client = ai
    path = "/api/v1/customers/relationship-graph?company="

    response = client.get(path + "노바테크", headers=headers["me"])
    assert response.status_code == 200
    assert response.json()["data"] == GRAPH
    assert ai.calls[-1]["company"] == "노바테크"
    assert [f["id"] for f in ai.calls[-1]["state"]["facts"]] == ["f1", "f2", "f3", "f4"]

    # teammate's memory, cut down to the shared conversation before it reaches ai
    assert client.get(path + "에버라인", headers=headers["me"]).status_code == 200
    state = ai.calls[-1]["state"]
    assert [c["id"] for c in state["conversations"]] == [ids["shared"]]
    assert state["people"] == [{**person("tp1", ids["shared"])}]
    [fact] = state["facts"]
    assert (fact["id"], fact["status"], fact["resolved_in"], fact["said_by"]) == ("tf1", "open", None, "tp1")
    assert ids["hidden"] not in str(state) and ids["other"] not in str(state)

    calls = len(ai.calls)
    assert client.get(path + "비공유사", headers=headers["me"]).json()["code"] == "MEMORY_NOT_FOUND"
    assert client.get(path + "에버라인", headers=headers["solo"]).status_code == 404
    assert client.get(path + "노바테크", headers=headers["other"]).status_code == 404
    assert len(ai.calls) == calls
    assert client.get(path + "노바테크").status_code == 401
    assert client.get("/api/v1/customers/relationship-graph", headers=headers["me"]).status_code == 422
