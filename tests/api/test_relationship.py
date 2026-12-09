import asyncio
from uuid import UUID, uuid4

import fakeredis.aioredis
import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_current_user
from app.core.config import Settings
from app.main import create_app
from app.models.user import User
from app.schemas.voice import VoiceAnalysisResult
from tests.workers.test_memory_ingest import db, seed, worker, AI, VOICE


class GraphAI:
    def __init__(self):
        self.calls = []

    async def post_json(self, path, payload, timeout=None):
        self.calls.append((path, payload))
        if path == "memory/timeline":
            return {
                "success": True,
                "data": {
                    "entries": [
                        {"conversation_id": c["id"]}
                        for c in payload["memory"]["conversations"]
                    ],
                    "upcoming": [],
                },
            }
        return {
            "success": True,
            "data": {
                "nodes": [
                    {"id": p["id"], "label": p.get("name") or "미상"}
                    for p in payload["memory"]["people"]
                ],
                "edges": [],
            },
        }


@pytest.fixture
def setup(db):
    jid, cid, owner, _ = asyncio.run(seed(db))
    asyncio.run(worker(db, AI()).process(jid))
    app = create_app(
        Settings(
            postgres_host="",
            postgres_db="",
            postgres_user="",
            postgres_password="",
            redis_url="",
            ai_service_url="",
            jwt_secret_key="test-secret-key-with-enough-length-1234",
        )
    )
    current = {"id": owner}
    app.dependency_overrides[get_current_user] = lambda: User(
        id=current["id"], email="a@b.c", nickname="n", password_hash="x"
    )
    ai = GraphAI()
    with TestClient(app) as client:
        app.state.db_sessionmaker = db
        app.state.ai_client = ai
        app.state.redis_client = fakeredis.aioredis.FakeRedis(decode_responses=True)
        yield client, cid, jid, current, ai


def test_graph_loads_saved_memory_and_never_exposes_voiceprints(setup):
    client, cid, jid, current, ai = setup
    response = client.get(f"/api/v1/relationship/customers/{cid}/graph")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["memory_revision"] == 1 and data["memory_status"] == "ready"
    assert len(data["nodes"]) == 1
    assert "voiceprint" not in str(data)
    assert ai.calls[0][1]["memory"]["people"][0]["voiceprint"] == VOICE
    assert (
        client.get(f"/api/v1/relationship/customers/{cid}/timeline").status_code == 200
    )
    assert (
        client.post("/api/v1/relationship/infer", json={"customer_id": cid}).status_code
        == 200
    )


def test_other_account_cannot_read_graph_status_or_job(setup):
    client, cid, jid, current, ai = setup
    current["id"] = uuid4()
    for path in [f"customers/{cid}/graph", f"customers/{cid}/status", f"jobs/{jid}"]:
        assert client.get("/api/v1/relationship/" + path).status_code == 404
    assert not ai.calls


def test_relationship_requires_authentication(setup):
    client, cid, _, _, ai = setup
    client.app.dependency_overrides.pop(get_current_user)
    assert client.get(f"/api/v1/relationship/customers/{cid}/graph").status_code == 401
    assert not ai.calls


def test_legacy_messages_cannot_bypass_customer_authorization(setup):
    client, _, _, _, _ = setup
    assert (
        client.post(
            "/api/v1/relationship/infer",
            json={"messages": [{"speaker": "A", "text": "x"}]},
        ).status_code
        == 422
    )


def test_voice_result_preserves_print_and_null_is_compatible():
    raw = {
        "speakers": [
            {
                "speaker": "A",
                "role": "customer",
                "speech_seconds": 4,
                "voiceprint": VOICE,
            }
        ],
        "utterances": [],
    }
    parsed = VoiceAnalysisResult.model_validate(raw).model_dump(mode="json")
    assert parsed["speakers"][0]["voiceprint"] == VOICE
    raw["speakers"][0].pop("voiceprint")
    assert VoiceAnalysisResult.model_validate(raw).speakers[0].voiceprint is None


def test_failed_job_retry_has_a_cooldown_and_cannot_be_repeated(setup, db):
    from app.models.memory import MemoryIngestJob
    from datetime import datetime, UTC, timedelta

    client, cid, jid, _, _ = setup

    async def failure():
        async with db() as s:
            job = await s.get(MemoryIngestJob, jid)
            job.status = "failed"
            job.retry_after_at = datetime.now(UTC) + timedelta(minutes=15)
            await s.commit()

    client.portal.call(failure)
    response = client.post(f"/api/v1/relationship/jobs/{jid}/retry")
    assert (
        response.status_code == 409
        and response.json()["code"] == "MEMORY_RETRY_NOT_READY"
    )

    async def unlock():
        async with db() as s:
            job = await s.get(MemoryIngestJob, jid)
            job.retry_after_at = None
            await s.commit()

    client.portal.call(unlock)
    assert client.post(f"/api/v1/relationship/jobs/{jid}/retry").status_code == 202
    assert client.post(f"/api/v1/relationship/jobs/{jid}/retry").status_code == 409


def test_pending_voice_analysis_marks_memory_as_processing(setup, db):
    from app.models.voice import VoiceAnalysisJob

    client, cid, _, _, _ = setup

    async def pending():
        async with db() as s:
            result = await s.execute(__import__("sqlalchemy").select(VoiceAnalysisJob))
            voice = result.scalars().first()
            voice.status = "processing"
            await s.commit()

    client.portal.call(pending)
    response = client.get(f"/api/v1/relationship/customers/{cid}/status")
    assert response.status_code == 200
    assert response.json()["data"]["memory_status"] == "processing"
    assert response.json()["data"]["pending_voice_jobs"] == 1


def test_rebuild_status_exposes_old_complete_graph_until_recovery_finishes(setup, db):
    from app.models.memory import CustomerMemory, MemoryIngestJob

    client, cid, _, _, _ = setup
    original = client.get(f"/api/v1/relationship/customers/{cid}/graph").json()["data"][
        "nodes"
    ]

    async def schedule():
        old, _, _, _ = await seed(db, cid, day=1)
        await worker(db, AI()).process(old)

    client.portal.call(schedule)
    status = client.get(f"/api/v1/relationship/customers/{cid}/status").json()["data"]
    assert (
        status["memory_rebuilding"] is True and status["memory_status"] == "processing"
    )
    graph = client.get(f"/api/v1/relationship/customers/{cid}/graph").json()["data"]
    assert graph["nodes"] == original and graph["memory_rebuilding"] is True

    async def failure():
        async with db() as s:
            m = await s.get(CustomerMemory, cid)
            head = await s.get(MemoryIngestJob, UUID(m.rebuild_remaining[0]))
            head.status = "failed"
            await s.commit()

    client.portal.call(failure)
    status = client.get(f"/api/v1/relationship/customers/{cid}/status").json()["data"]
    assert status["memory_status"] == "partial" and status["memory_rebuilding"] is True
