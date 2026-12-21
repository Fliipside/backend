from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import fakeredis
import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import Settings
from app.db.base import Base
from app.main import create_app
from app.services import livekit as livekit_service
from tests.conftest import mark_email_verified


LIVEKIT_URL = "wss://livekit.example.com"
LIVEKIT_API_KEY = "APItestkey"
LIVEKIT_API_SECRET = "test-livekit-secret-with-enough-length-1234"
TOKEN_URL = "/api/v1/livekit/token"


@pytest.fixture
def sessionmaker(tmp_path: Path) -> async_sessionmaker:
    path = tmp_path / "livekit.db"
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    engine.dispose()
    return async_sessionmaker(
        create_async_engine(f"sqlite+aiosqlite:///{path}", poolclass=NullPool),
        expire_on_commit=False,
    )


def make_client(
    sessionmaker: async_sessionmaker,
    **livekit: str | int,
) -> Iterator[TestClient]:
    values: dict[str, str | int] = {
        "livekit_url": LIVEKIT_URL,
        "livekit_api_key": LIVEKIT_API_KEY,
        "livekit_api_secret": LIVEKIT_API_SECRET,
        "livekit_token_expire_seconds": 600,
        **livekit,
    }
    settings = Settings(
        postgres_host="",
        postgres_db="",
        postgres_user="",
        postgres_password="",
        redis_url="",
        ai_service_url="",
        jwt_secret_key="test-secret-key-with-enough-length-1234",
        **values,
    )
    app = create_app(settings)

    with TestClient(app) as test_client:
        app.state.db_sessionmaker = sessionmaker
        app.state.redis_client = fakeredis.aioredis.FakeRedis(decode_responses=True)
        yield test_client


@pytest.fixture
def client(sessionmaker: async_sessionmaker) -> Iterator[TestClient]:
    yield from make_client(sessionmaker)


@pytest.fixture
def unconfigured_client(sessionmaker: async_sessionmaker) -> Iterator[TestClient]:
    yield from make_client(
        sessionmaker,
        livekit_url="",
        livekit_api_key="",
        livekit_api_secret="",
    )


def auth_header(client: TestClient, email: str = "user@example.com") -> dict[str, str]:
    mark_email_verified(client, email)
    client.post(
        "/api/v1/auth/signup",
        json={
            "email": email,
            "password": "password1234",
            "nickname": "tester",
            "name": "홍길동",
            "phone": "010-1234-5678",
            "company": "Flipside",
        },
    )
    response = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "password1234"},
    )
    return {"Authorization": f"Bearer {response.json()['data']['access_token']}"}


def decode(token: str) -> dict:
    return jwt.decode(token, LIVEKIT_API_SECRET, algorithms=["HS256"])


def test_issue_token_returns_room_token_for_current_user(client: TestClient) -> None:
    headers = auth_header(client)

    response = client.post(TOKEN_URL, headers=headers, json={"room_name": "room-1"})

    assert response.status_code == 200
    body = response.json()
    assert body["success"] is True
    assert body["code"] == "SUCCESS"
    data = body["data"]
    me = client.get("/api/v1/auth/me", headers=headers).json()["data"]
    assert data["url"] == LIVEKIT_URL
    assert data["room_name"] == "room-1"
    assert data["identity"] == me["id"]
    assert data["expires_in"] == 600

    claims = decode(data["token"])
    assert claims["iss"] == LIVEKIT_API_KEY
    assert claims["sub"] == me["id"]
    assert claims["name"] == "tester"
    assert claims["exp"] - claims["nbf"] == 600
    assert claims["video"] == {
        "room": "room-1",
        "roomJoin": True,
        "canPublish": True,
        "canSubscribe": True,
        "canPublishData": True,
    }


def test_issue_token_is_not_signed_with_the_login_secret(client: TestClient) -> None:
    response = client.post(
        TOKEN_URL,
        headers=auth_header(client),
        json={"room_name": "room-1"},
    )

    with pytest.raises(jwt.InvalidSignatureError):
        jwt.decode(
            response.json()["data"]["token"],
            "test-secret-key-with-enough-length-1234",
            algorithms=["HS256"],
        )


def test_issue_token_gives_each_user_their_own_identity(client: TestClient) -> None:
    first = client.post(
        TOKEN_URL,
        headers=auth_header(client, "a@example.com"),
        json={"room_name": "shared"},
    ).json()["data"]
    second = client.post(
        TOKEN_URL,
        headers=auth_header(client, "b@example.com"),
        json={"room_name": "shared"},
    ).json()["data"]

    assert first["identity"] != second["identity"]
    assert decode(first["token"])["video"]["room"] == "shared"
    assert decode(second["token"])["video"]["room"] == "shared"


def test_issue_token_strips_room_name_whitespace(client: TestClient) -> None:
    response = client.post(
        TOKEN_URL,
        headers=auth_header(client),
        json={"room_name": "  room-1 "},
    )

    assert response.status_code == 200
    assert response.json()["data"]["room_name"] == "room-1"


def test_issue_token_requires_login(client: TestClient) -> None:
    response = client.post(TOKEN_URL, json={"room_name": "room-1"})

    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHORIZED"


def test_issue_token_rejects_invalid_access_token(client: TestClient) -> None:
    response = client.post(
        TOKEN_URL,
        headers={"Authorization": "Bearer not-a-token"},
        json={"room_name": "room-1"},
    )

    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHORIZED"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"room_name": ""},
        {"room_name": "   "},
        {"room_name": "room 1"},
        {"room_name": "방"},
        {"room_name": "room/1"},
        {"room_name": "a" * 129},
        {"room_name": 1},
    ],
)
def test_issue_token_rejects_invalid_room_name(
    client: TestClient,
    payload: dict,
) -> None:
    response = client.post(TOKEN_URL, headers=auth_header(client), json=payload)

    assert response.status_code == 422
    assert response.json()["code"] == "INVALID_REQUEST"


def test_issue_token_returns_503_when_livekit_is_not_configured(
    unconfigured_client: TestClient,
) -> None:
    response = unconfigured_client.post(
        TOKEN_URL,
        headers=auth_header(unconfigured_client),
        json={"room_name": "room-1"},
    )

    assert response.status_code == 503
    body = response.json()
    assert body["code"] == "SERVICE_UNAVAILABLE"
    assert body["message"] == "LiveKit is not configured"
    assert body["data"] is None


MEETINGS_URL = "/api/v1/livekit/meetings"
JOIN_URL = "/api/v1/livekit/meetings/join"


def create_meeting(client: TestClient, headers: dict[str, str]) -> dict:
    response = client.post(MEETINGS_URL, headers=headers)
    assert response.status_code == 201
    return response.json()["data"]


def test_create_meeting_returns_invite_code_and_host_token(client: TestClient) -> None:
    headers = auth_header(client)

    response = client.post(MEETINGS_URL, headers=headers)

    assert response.status_code == 201
    body = response.json()
    assert body["code"] == "CREATED"
    data = body["data"]
    me = client.get("/api/v1/auth/me", headers=headers).json()["data"]
    assert len(data["invite_code"]) == 8
    assert data["invite_code"].isupper() or data["invite_code"].isdigit()
    assert data["invite_expires_in"] == 86400
    assert data["room_name"].startswith("meeting-")
    assert data["identity"] == me["id"]
    assert data["url"] == LIVEKIT_URL
    claims = decode(data["token"])
    assert claims["sub"] == me["id"]
    assert claims["video"]["room"] == data["room_name"]


def test_create_meeting_makes_a_new_room_each_time(client: TestClient) -> None:
    headers = auth_header(client)

    first = create_meeting(client, headers)
    second = create_meeting(client, headers)

    assert first["invite_code"] != second["invite_code"]
    assert first["room_name"] != second["room_name"]


def test_create_meeting_requires_login(client: TestClient) -> None:
    response = client.post(MEETINGS_URL)

    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHORIZED"


def test_create_meeting_returns_503_when_livekit_is_not_configured(
    unconfigured_client: TestClient,
) -> None:
    response = unconfigured_client.post(
        MEETINGS_URL,
        headers=auth_header(unconfigured_client),
    )

    assert response.status_code == 503
    assert response.json()["code"] == "SERVICE_UNAVAILABLE"


def test_guest_joins_meeting_with_invite_code(client: TestClient) -> None:
    meeting = create_meeting(client, auth_header(client))

    response = client.post(
        JOIN_URL,
        json={"invite_code": meeting["invite_code"], "name": "  게스트 "},
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["room_name"] == meeting["room_name"]
    assert data["identity"].startswith("guest-")
    assert data["url"] == LIVEKIT_URL
    claims = decode(data["token"])
    assert claims["name"] == "게스트"
    assert claims["sub"] == data["identity"]
    assert claims["video"]["room"] == meeting["room_name"]
    assert claims["video"]["roomJoin"] is True


def test_guests_get_different_identities(client: TestClient) -> None:
    code = create_meeting(client, auth_header(client))["invite_code"]

    first = client.post(JOIN_URL, json={"invite_code": code, "name": "A"})
    second = client.post(JOIN_URL, json={"invite_code": code, "name": "A"})

    assert first.json()["data"]["identity"] != second.json()["data"]["identity"]


def test_join_accepts_lowercase_spaces_and_hyphens(client: TestClient) -> None:
    meeting = create_meeting(client, auth_header(client))
    code = meeting["invite_code"]
    typed = f" {code[:4].lower()}-{code[4:].lower()} "

    response = client.post(JOIN_URL, json={"invite_code": typed, "name": "게스트"})

    assert response.status_code == 200
    assert response.json()["data"]["room_name"] == meeting["room_name"]


def test_member_joins_with_own_identity_and_nickname(client: TestClient) -> None:
    code = create_meeting(client, auth_header(client, "host@example.com"))["invite_code"]
    headers = auth_header(client, "member@example.com")

    response = client.post(JOIN_URL, headers=headers, json={"invite_code": code})

    assert response.status_code == 200
    data = response.json()["data"]
    me = client.get("/api/v1/auth/me", headers=headers).json()["data"]
    assert data["identity"] == me["id"]
    assert decode(data["token"])["name"] == "tester"


def test_join_rejects_unknown_invite_code(client: TestClient) -> None:
    response = client.post(JOIN_URL, json={"invite_code": "ZZZZZZZZ", "name": "게스트"})

    assert response.status_code == 404
    body = response.json()
    assert body["code"] == "MEETING_NOT_FOUND"
    assert body["message"] == "초대코드가 올바르지 않거나 만료되었습니다."


def test_join_rejects_invite_code_after_it_expires(client: TestClient) -> None:
    code = create_meeting(client, auth_header(client))["invite_code"]
    # 만료되면 Redis가 키를 지우므로, 키를 지워 만료를 흉내 낸다.
    redis = client.app.state.redis_client
    client.portal.call(redis.delete, f"livekit:invite:{code}")

    response = client.post(JOIN_URL, json={"invite_code": code, "name": "게스트"})

    assert response.status_code == 404


def test_create_meeting_sets_invite_expiry(sessionmaker: async_sessionmaker) -> None:
    for client in make_client(sessionmaker, livekit_invite_expire_seconds=120):
        meeting = create_meeting(client, auth_header(client))
        redis = client.app.state.redis_client
        ttl = client.portal.call(redis.ttl, f"livekit:invite:{meeting['invite_code']}")

        assert meeting["invite_expires_in"] == 120
        assert 0 < ttl <= 120


def test_guest_must_give_a_name(client: TestClient) -> None:
    code = create_meeting(client, auth_header(client))["invite_code"]

    response = client.post(JOIN_URL, json={"invite_code": code})

    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_REQUEST"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"invite_code": ""},
        {"invite_code": "   "},
        {"invite_code": "A" * 33},
        {"invite_code": "ABCDEFGH", "name": ""},
        {"invite_code": "ABCDEFGH", "name": "a" * 31},
    ],
)
def test_join_rejects_invalid_payload(client: TestClient, payload: dict) -> None:
    response = client.post(JOIN_URL, json=payload)

    assert response.status_code == 422
    assert response.json()["code"] == "INVALID_REQUEST"


def test_join_rejects_invalid_access_token(client: TestClient) -> None:
    code = create_meeting(client, auth_header(client))["invite_code"]

    response = client.post(
        JOIN_URL,
        headers={"Authorization": "Bearer not-a-token"},
        json={"invite_code": code, "name": "게스트"},
    )

    assert response.status_code == 401


def test_join_returns_503_when_livekit_is_not_configured(
    unconfigured_client: TestClient,
) -> None:
    response = unconfigured_client.post(
        JOIN_URL,
        json={"invite_code": "ABCDEFGH", "name": "게스트"},
    )

    assert response.status_code == 503
    assert response.json()["code"] == "SERVICE_UNAVAILABLE"


SCHEDULED_URL = "/api/v1/livekit/meetings/scheduled"
NOW = datetime(2026, 12, 10, 5, 0, tzinfo=timezone.utc)  # 2026-12-10 14:00 KST


@pytest.fixture
def frozen_now(monkeypatch: pytest.MonkeyPatch) -> datetime:
    monkeypatch.setattr(livekit_service, "_now", lambda: NOW)
    return NOW


def utc(value: str) -> datetime:
    # SQLite gives times back without an offset; they are stored in UTC.
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def add_customer(client: TestClient, headers: dict[str, str]) -> int:
    response = client.post(
        "/api/v1/customers",
        headers=headers,
        json={"company_name": "노바테크", "name": "김민준"},
    )
    assert response.status_code == 201
    return response.json()["data"]["customer_id"]


def schedule(
    client: TestClient,
    headers: dict[str, str],
    at: datetime,
    title: str = "ERP 연동 기술 검토",
    customer_id: int | None = None,
) -> dict:
    response = client.post(
        SCHEDULED_URL,
        headers=headers,
        json={"title": title, "customer_id": customer_id, "scheduled_at": at.isoformat()},
    )
    assert response.status_code == 201, response.json()
    return response.json()["data"]


def listed(client: TestClient, headers: dict[str, str], status: str, **params) -> dict:
    response = client.get(MEETINGS_URL, headers=headers, params={"status": status, **params})
    assert response.status_code == 200, response.json()
    assert response.headers["cache-control"] == "no-store"
    return response.json()["data"]


def test_schedule_meeting_saves_it_with_customer_company(client: TestClient) -> None:
    headers = auth_header(client)
    customer_id = add_customer(client, headers)

    response = client.post(
        SCHEDULED_URL,
        headers=headers,
        json={
            "title": "  ERP 연동 기술 검토 ",
            "customer_id": customer_id,
            "scheduled_at": "2026-12-10T14:00:00+09:00",
        },
    )

    assert response.status_code == 201
    body = response.json()
    assert body["code"] == "CREATED"
    data = body["data"]
    assert data["title"] == "ERP 연동 기술 검토"
    assert data["customer_id"] == customer_id
    assert data["customer_company"] == "노바테크"
    assert data["customer_name"] == "김민준"
    assert utc(data["scheduled_at"]) == NOW
    assert data["started_at"] is None
    assert data["ended_at"] is None


def test_schedule_meeting_without_customer(client: TestClient) -> None:
    data = schedule(client, auth_header(client), NOW)

    assert data["customer_id"] is None
    assert data["customer_company"] is None


def test_schedule_meeting_rejects_another_users_customer(client: TestClient) -> None:
    other_customer = add_customer(client, auth_header(client, "other@example.com"))
    headers = auth_header(client)

    for customer_id in (other_customer, 999):
        response = client.post(
            SCHEDULED_URL,
            headers=headers,
            json={"title": "미팅", "customer_id": customer_id, "scheduled_at": NOW.isoformat()},
        )
        assert response.status_code == 404
        assert response.json()["code"] == "CUSTOMER_NOT_FOUND"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"scheduled_at": "2026-12-10T14:00:00+09:00"},
        {"title": "   ", "scheduled_at": "2026-12-10T14:00:00+09:00"},
        {"title": "a" * 201, "scheduled_at": "2026-12-10T14:00:00+09:00"},
        {"title": "미팅"},
        {"title": "미팅", "scheduled_at": "2026-12-10T14:00:00"},
        {"title": "미팅", "scheduled_at": "내일"},
        {"title": "미팅", "scheduled_at": "2026-12-10T14:00:00+09:00", "customer_id": 0},
        {"title": "미팅", "scheduled_at": "2026-12-10T14:00:00+09:00", "customer_id": "nova"},
    ],
)
def test_schedule_meeting_rejects_invalid_payload(client: TestClient, payload: dict) -> None:
    response = client.post(SCHEDULED_URL, headers=auth_header(client), json=payload)

    assert response.status_code == 422
    assert response.json()["code"] == "INVALID_REQUEST"


def test_list_splits_meetings_at_the_current_time(client: TestClient, frozen_now: datetime) -> None:
    headers = auth_header(client)
    second = timedelta(seconds=1)
    just_passed = schedule(client, headers, frozen_now - second, "방금 지난 미팅")
    due_now = schedule(client, headers, frozen_now, "지금 시작할 미팅")
    later = schedule(client, headers, frozen_now + timedelta(days=1), "내일 미팅")
    soon = schedule(client, headers, frozen_now + second, "곧 시작할 미팅")
    ended_early = schedule(client, headers, frozen_now + timedelta(days=2), "미리 끝낸 미팅")
    older = schedule(client, headers, frozen_now - timedelta(days=3), "지난주 미팅")
    assert client.post(f"{MEETINGS_URL}/{ended_early['meeting_id']}/end", headers=headers).status_code == 200

    upcoming = listed(client, headers, "upcoming")
    past = listed(client, headers, "past")

    # 예정: 끝나지 않았고 예약 시각이 지나지 않은 미팅, 가까운 순. 지금 시각과 같으면 아직 예정이다.
    assert [m["meeting_id"] for m in upcoming["items"]] == [
        due_now["meeting_id"], soon["meeting_id"], later["meeting_id"],
    ]
    # 지난: 끝났거나 예약 시각이 지난 미팅, 최신순.
    assert [m["meeting_id"] for m in past["items"]] == [
        ended_early["meeting_id"], just_passed["meeting_id"], older["meeting_id"],
    ]
    assert (upcoming["total"], past["total"]) == (3, 3)


def test_list_pages_like_the_history_list(client: TestClient, frozen_now: datetime) -> None:
    headers = auth_header(client)
    for hours in (1, 2, 3):
        schedule(client, headers, frozen_now + timedelta(hours=hours), f"{hours}시간 뒤")

    first = listed(client, headers, "upcoming", page=1, size=2)
    last = listed(client, headers, "upcoming", page=2, size=2)

    assert [m["title"] for m in first["items"]] == ["1시간 뒤", "2시간 뒤"]
    assert (first["page"], first["size"], first["total"], first["has_next"]) == (1, 2, 3, True)
    assert [m["title"] for m in last["items"]] == ["3시간 뒤"]
    assert last["has_next"] is False
    assert listed(client, headers, "upcoming")["size"] == 20


def test_list_shows_only_my_meetings(client: TestClient, frozen_now: datetime) -> None:
    schedule(client, auth_header(client, "other@example.com"), frozen_now + timedelta(hours=1))
    schedule(client, auth_header(client, "other@example.com"), frozen_now - timedelta(hours=1))
    headers = auth_header(client)

    assert listed(client, headers, "upcoming")["items"] == []
    assert listed(client, headers, "past")["total"] == 0


def test_list_keeps_meeting_when_customer_is_deleted(client: TestClient, frozen_now: datetime) -> None:
    headers = auth_header(client)
    customer_id = add_customer(client, headers)
    schedule(client, headers, frozen_now + timedelta(hours=1), customer_id=customer_id)

    assert client.delete(f"/api/v1/customers/{customer_id}", headers=headers).status_code == 200

    items = listed(client, headers, "upcoming")["items"]
    assert len(items) == 1
    assert items[0]["customer_company"] is None


def test_instant_meeting_is_not_listed(client: TestClient) -> None:
    headers = auth_header(client)
    create_meeting(client, headers)

    assert listed(client, headers, "upcoming")["total"] == 0
    assert listed(client, headers, "past")["total"] == 0


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"status": "done"},
        {"status": "upcoming", "page": 0},
        {"status": "upcoming", "page": 10_001},
        {"status": "upcoming", "size": 0},
        {"status": "upcoming", "size": 101},
    ],
)
def test_list_rejects_invalid_query(client: TestClient, params: dict) -> None:
    response = client.get(MEETINGS_URL, headers=auth_header(client), params=params)

    assert response.status_code == 422
    assert response.json()["code"] == "INVALID_REQUEST"


def test_start_scheduled_meeting_opens_room_with_invite_code(
    client: TestClient,
    frozen_now: datetime,
) -> None:
    headers = auth_header(client)
    meeting = schedule(client, headers, frozen_now + timedelta(minutes=5))

    response = client.post(f"{MEETINGS_URL}/{meeting['meeting_id']}/start", headers=headers)

    assert response.status_code == 200
    data = response.json()["data"]
    me = client.get("/api/v1/auth/me", headers=headers).json()["data"]
    assert data["meeting_id"] == meeting["meeting_id"]
    assert utc(data["started_at"]) == frozen_now
    assert data["room_name"].startswith("meeting-")
    assert data["identity"] == me["id"]
    assert decode(data["token"])["video"]["room"] == data["room_name"]
    assert len(data["invite_code"]) == 8

    guest = client.post(JOIN_URL, json={"invite_code": data["invite_code"], "name": "게스트"})
    assert guest.json()["data"]["room_name"] == data["room_name"]
    # 미리 시작해도 예약 시각 전이면 예정 목록에 남는다.
    [item] = listed(client, headers, "upcoming")["items"]
    assert utc(item["started_at"]) == frozen_now
    assert "room_name" not in item


def test_starting_again_reuses_the_room_and_first_start_time(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = auth_header(client)
    meeting = schedule(client, headers, NOW)
    url = f"{MEETINGS_URL}/{meeting['meeting_id']}/start"
    monkeypatch.setattr(livekit_service, "_now", lambda: NOW)
    first = client.post(url, headers=headers).json()["data"]
    monkeypatch.setattr(livekit_service, "_now", lambda: NOW + timedelta(minutes=10))

    second = client.post(url, headers=headers).json()["data"]

    assert second["room_name"] == first["room_name"]
    assert second["invite_code"] != first["invite_code"]
    assert utc(second["started_at"]) == NOW


def test_end_meeting_records_end_time_once(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    headers = auth_header(client)
    meeting = schedule(client, headers, NOW + timedelta(days=1))
    url = f"{MEETINGS_URL}/{meeting['meeting_id']}/end"
    monkeypatch.setattr(livekit_service, "_now", lambda: NOW)
    first = client.post(url, headers=headers)
    monkeypatch.setattr(livekit_service, "_now", lambda: NOW + timedelta(hours=1))

    again = client.post(url, headers=headers)

    assert first.status_code == 200
    assert first.json()["data"]["meeting_id"] == meeting["meeting_id"]
    assert utc(first.json()["data"]["ended_at"]) == NOW
    assert utc(again.json()["data"]["ended_at"]) == NOW
    assert [m["meeting_id"] for m in listed(client, headers, "past")["items"]] == [meeting["meeting_id"]]


def test_ended_meeting_cannot_start(client: TestClient) -> None:
    headers = auth_header(client)
    meeting_id = schedule(client, headers, NOW)["meeting_id"]
    client.post(f"{MEETINGS_URL}/{meeting_id}/end", headers=headers)

    response = client.post(f"{MEETINGS_URL}/{meeting_id}/start", headers=headers)

    assert response.status_code == 409
    assert response.json()["code"] == "MEETING_ALREADY_ENDED"


@pytest.mark.parametrize("action", ["start", "end"])
def test_another_users_meeting_is_not_found(client: TestClient, action: str) -> None:
    meeting_id = schedule(client, auth_header(client, "other@example.com"), NOW)["meeting_id"]
    headers = auth_header(client)

    for target in (meeting_id, str(uuid4())):
        response = client.post(f"{MEETINGS_URL}/{target}/{action}", headers=headers)
        assert response.status_code == 404
        assert response.json()["code"] == "SCHEDULED_MEETING_NOT_FOUND"

    # 남의 미팅은 바뀌지 않는다.
    other = auth_header(client, "other@example.com")
    [item] = listed(client, other, "past")["items"] or listed(client, other, "upcoming")["items"]
    assert item["started_at"] is None and item["ended_at"] is None


@pytest.mark.parametrize("action", ["start", "end"])
def test_meeting_action_rejects_invalid_meeting_id(client: TestClient, action: str) -> None:
    response = client.post(f"{MEETINGS_URL}/not-a-uuid/{action}", headers=auth_header(client))

    assert response.status_code == 422
    assert response.json()["code"] == "INVALID_REQUEST"


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", SCHEDULED_URL),
        ("get", f"{MEETINGS_URL}?status=upcoming"),
        ("post", f"{MEETINGS_URL}/{uuid4()}/start"),
        ("post", f"{MEETINGS_URL}/{uuid4()}/end"),
    ],
)
def test_meeting_list_endpoints_require_login(client: TestClient, method: str, path: str) -> None:
    response = getattr(client, method)(path)

    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHORIZED"


def test_start_scheduled_meeting_returns_503_when_livekit_is_not_configured(
    unconfigured_client: TestClient,
) -> None:
    headers = auth_header(unconfigured_client)
    meeting_id = schedule(unconfigured_client, headers, NOW)["meeting_id"]

    response = unconfigured_client.post(f"{MEETINGS_URL}/{meeting_id}/start", headers=headers)

    assert response.status_code == 503
    [item] = listed(unconfigured_client, headers, "past")["items"] or listed(
        unconfigured_client, headers, "upcoming"
    )["items"]
    assert item["started_at"] is None
