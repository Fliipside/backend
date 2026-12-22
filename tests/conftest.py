from collections.abc import Iterator
from pathlib import Path
from typing import Any, BinaryIO, Mapping

import fakeredis
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import Settings
from app.core.errors import ObjectNotFoundError
from app.db.base import Base
from app.main import create_app
from app.services import email_code


VOICEPRINT = {"engine": "pyannote", "vector": [0.25] * 256}
ANALYSIS_DATA = {
    "speakers": [
        {"speaker": "me", "role": "me", "speech_seconds": 12.5},
        {"speaker": "A", "role": "customer", "speech_seconds": 8.0},
    ],
    "utterances": [
        {"start": 0.0, "end": 2.5, "speaker": "me", "role": "me", "text": "안녕하세요"},
        {"start": 2.6, "end": 4.0, "speaker": "A", "role": "customer", "text": "네"},
    ],
}


def ai_ok(data: Any) -> dict[str, Any]:
    return {"success": True, "code": "SUCCESS", "message": "ok", "data": data}


class FakeObjectStorage:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.content_types: dict[str, str | None] = {}

    async def upload(self, key: str, content: BinaryIO, content_type: str | None) -> None:
        self.objects[key] = content.read()
        self.content_types[key] = content_type

    async def download(self, key: str, destination: BinaryIO) -> None:
        if key not in self.objects:
            raise ObjectNotFoundError
        destination.write(self.objects[key])

    async def delete(self, key: str) -> None:
        self.objects.pop(key, None)
        self.content_types.pop(key, None)

    def presigned_get_url(self, key: str, expires_in: int) -> str:
        return f"https://storage.test/{key}?expires={expires_in}"


def mark_email_verified(client: TestClient, email: str) -> None:
    """Let a test sign up without going through the emailed code."""
    client.portal.call(
        email_code.mark_email_verified,
        client.app.state.redis_client,
        email.strip().lower(),
        client.app.state.settings,
    )


class FakeEmailSender:
    def __init__(self) -> None:
        self.sent: list[dict[str, str | None]] = []
        self.error: Exception | None = None

    async def send(
            self,
            to: str,
            subject: str,
            text: str,
            html: str | None = None,
    ) -> None:
        if self.error is not None:
            raise self.error
        self.sent.append({"to": to, "subject": subject, "text": text, "html": html})


class FakeAIClient:
    """Records multipart calls and returns queued responses or raises queued errors."""

    def __init__(self, *responses: Any) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def post_multipart(
            self,
            path: str,
            files: Mapping[str, tuple[str, BinaryIO, str | None]],
            data: Mapping[str, str] | None = None,
            timeout: float | None = None,
    ) -> dict[str, Any]:
        self.calls.append({
            "path": path,
            "files": {
                name: (filename, content.read(), content_type)
                for name, (filename, content, content_type) in files.items()
            },
            "data": dict(data) if data else None,
            "timeout": timeout,
        })
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


@pytest.fixture
def fake_storage() -> FakeObjectStorage:
    return FakeObjectStorage()


# 아래 sessionmaker·client는 기본값이다. 다른 설정이 필요한 테스트 파일은 같은 이름의 fixture를 정의해 덮어쓴다.

@pytest.fixture
def sessionmaker(tmp_path: Path) -> async_sessionmaker:
    """A fresh SQLite database for each test."""
    path = tmp_path / "test.db"
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    engine.dispose()
    return async_sessionmaker(
        create_async_engine(f"sqlite+aiosqlite:///{path}", poolclass=NullPool),
        expire_on_commit=False,
    )


@pytest.fixture
def client(sessionmaker: async_sessionmaker) -> Iterator[TestClient]:
    settings = Settings(
        postgres_host="",
        postgres_db="",
        postgres_user="",
        postgres_password="",
        redis_url="",
        ai_service_url="",
        jwt_secret_key="test-secret-key-with-enough-length-1234",
    )
    app = create_app(settings)

    with TestClient(app) as test_client:
        app.state.db_sessionmaker = sessionmaker
        app.state.redis_client = fakeredis.aioredis.FakeRedis(decode_responses=True)
        yield test_client


def auth_header(client: TestClient, email: str = "user@example.com") -> dict[str, str]:
    """Sign up and log in a user, returning the Authorization header."""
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
