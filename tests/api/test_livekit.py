from collections.abc import Iterator
from pathlib import Path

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
