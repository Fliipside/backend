import asyncio
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID, uuid4

import fakeredis
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import Settings
from app.db.base import Base
from app.main import create_app
from app.models.customer import Customer
from app.models.user import User
from tests.conftest import mark_email_verified


CUSTOMER = {
    "company_name": "노바테크",
    "industry": "IT·솔루션",
    "name": "김민준",
    "department": "사업개발팀",
    "title": "부장",
}


@pytest.fixture
def sessionmaker(tmp_path: Path) -> async_sessionmaker:
    path = tmp_path / "customer.db"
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


def create(client: TestClient, headers: dict[str, str], **overrides):
    return client.post(
        "/api/v1/customers",
        headers=headers,
        json={**CUSTOMER, **overrides},
    )


def stored_customers(sessionmaker: async_sessionmaker) -> list[Customer]:
    async def fetch() -> list[Customer]:
        async with sessionmaker() as session:
            return list((await session.execute(select(Customer))).scalars())

    return asyncio.run(fetch())


def test_create_stores_customer_for_current_user(
    client: TestClient,
    sessionmaker: async_sessionmaker,
) -> None:
    headers = auth_header(client)

    response = create(client, headers)

    assert response.status_code == 201
    body = response.json()
    assert body["code"] == "CREATED"
    data = body["data"]
    assert isinstance(data["customer_id"], int)
    assert {key: data[key] for key in CUSTOMER} == CUSTOMER
    assert data["create_at"] and data["update_at"]
    assert "owner_user_id" not in data

    [customer] = stored_customers(sessionmaker)
    assert customer.id == data["customer_id"]
    me = client.get("/api/v1/auth/me", headers=headers).json()["data"]
    assert str(customer.owner_user_id) == me["id"]


def test_create_accepts_only_required_fields(client: TestClient) -> None:
    response = client.post(
        "/api/v1/customers",
        headers=auth_header(client),
        json={"company_name": "노바테크", "name": "김민준"},
    )

    assert response.status_code == 201
    data = response.json()["data"]
    assert data["industry"] is None
    assert data["department"] is None
    assert data["title"] is None


def test_create_strips_whitespace_and_stores_blank_optional_as_null(
    client: TestClient,
) -> None:
    response = create(
        client,
        auth_header(client),
        company_name="  노바테크 ",
        name=" 김민준 ",
        industry="   ",
        department="",
        title=" 부장 ",
    )

    assert response.status_code == 201
    data = response.json()["data"]
    assert data["company_name"] == "노바테크"
    assert data["name"] == "김민준"
    assert data["industry"] is None
    assert data["department"] is None
    assert data["title"] == "부장"


@pytest.mark.parametrize(
    "overrides",
    [
        {"company_name": None},
        {"company_name": "   "},
        {"name": ""},
        {"company_name": "가" * 101},
        {"name": "가" * 51},
        {"industry": "가" * 101},
        {"department": "가" * 101},
        {"title": "가" * 51},
    ],
)
def test_create_rejects_invalid_values(
    client: TestClient,
    sessionmaker: async_sessionmaker,
    overrides: dict,
) -> None:
    response = create(client, auth_header(client), **overrides)

    assert response.status_code == 422
    assert response.json()["code"] == "INVALID_REQUEST"
    assert stored_customers(sessionmaker) == []


def test_create_rejects_missing_required_field(client: TestClient) -> None:
    response = client.post(
        "/api/v1/customers",
        headers=auth_header(client),
        json={"company_name": "노바테크"},
    )

    assert response.status_code == 422


def test_all_endpoints_require_login(client: TestClient) -> None:
    for response in (
        client.post("/api/v1/customers", json=CUSTOMER),
        client.get("/api/v1/customers"),
        client.get("/api/v1/customers/1"),
        client.patch("/api/v1/customers/1", json={"name": "이서연"}),
    ):
        assert response.status_code == 401
        assert response.json()["code"] == "UNAUTHORIZED"


def test_list_returns_own_customers_newest_first(client: TestClient) -> None:
    headers = auth_header(client)
    other = auth_header(client, "other@example.com")
    first = create(client, headers, name="첫째").json()["data"]["customer_id"]
    create(client, other, name="남의 고객")
    second = create(client, headers, name="둘째").json()["data"]["customer_id"]

    response = client.get("/api/v1/customers", headers=headers)

    assert response.status_code == 200
    customers = response.json()["data"]["customers"]
    assert [c["customer_id"] for c in customers] == [second, first]
    assert [c["name"] for c in customers] == ["둘째", "첫째"]


def test_list_is_empty_without_customers(client: TestClient) -> None:
    response = client.get("/api/v1/customers", headers=auth_header(client))

    assert response.status_code == 200
    assert response.json()["data"] == {"customers": []}


def test_get_returns_own_customer(client: TestClient) -> None:
    headers = auth_header(client)
    created = create(client, headers).json()["data"]

    response = client.get(
        f"/api/v1/customers/{created['customer_id']}",
        headers=headers,
    )

    assert response.status_code == 200
    assert response.json()["data"] == created


def test_unknown_and_other_users_customer_return_the_same_404(
    client: TestClient,
    sessionmaker: async_sessionmaker,
) -> None:
    customer_id = create(client, auth_header(client)).json()["data"]["customer_id"]
    other = auth_header(client, "other@example.com")

    responses = [
        client.get(f"/api/v1/customers/{customer_id}", headers=other),
        client.patch(
            f"/api/v1/customers/{customer_id}",
            headers=other,
            json={"name": "바꿔치기"},
        ),
        client.get(f"/api/v1/customers/{customer_id + 1}", headers=other),
        client.patch(
            f"/api/v1/customers/{customer_id + 1}",
            headers=other,
            json={"name": "바꿔치기"},
        ),
    ]

    for response in responses:
        assert response.status_code == 404
        assert response.json() == responses[0].json()
    assert responses[0].json()["code"] == "CUSTOMER_NOT_FOUND"
    [customer] = stored_customers(sessionmaker)
    assert customer.name == CUSTOMER["name"]


@pytest.mark.parametrize("customer_id", ["0", "-1", "abc", str(2**31)])
def test_id_outside_integer_range_is_rejected(
    client: TestClient,
    customer_id: str,
) -> None:
    response = client.get(
        f"/api/v1/customers/{customer_id}",
        headers=auth_header(client),
    )

    assert response.status_code == 422


def test_patch_changes_only_given_fields(client: TestClient) -> None:
    headers = auth_header(client)
    created = create(client, headers).json()["data"]

    response = client.patch(
        f"/api/v1/customers/{created['customer_id']}",
        headers=headers,
        json={"department": "전략기획팀", "title": " 이사 "},
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data == {
        **created,
        "department": "전략기획팀",
        "title": "이사",
        "update_at": data["update_at"],
    }
    assert data["update_at"] >= created["update_at"]
    fetched = client.get(
        f"/api/v1/customers/{created['customer_id']}",
        headers=headers,
    )
    assert fetched.json()["data"] == data


def test_patch_clears_optional_field_with_null_or_blank(client: TestClient) -> None:
    headers = auth_header(client)
    customer_id = create(client, headers).json()["data"]["customer_id"]

    response = client.patch(
        f"/api/v1/customers/{customer_id}",
        headers=headers,
        json={"industry": None, "department": ""},
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["industry"] is None
    assert data["department"] is None
    assert data["title"] == CUSTOMER["title"]


@pytest.mark.parametrize(
    "payload",
    [
        {"company_name": None},
        {"name": None},
        {"company_name": "  "},
        {"name": ""},
        {"name": "가" * 51},
    ],
)
def test_patch_rejects_invalid_values(
    client: TestClient,
    sessionmaker: async_sessionmaker,
    payload: dict,
) -> None:
    headers = auth_header(client)
    customer_id = create(client, headers).json()["data"]["customer_id"]

    response = client.patch(
        f"/api/v1/customers/{customer_id}",
        headers=headers,
        json=payload,
    )

    assert response.status_code == 422
    [customer] = stored_customers(sessionmaker)
    assert customer.company_name == CUSTOMER["company_name"]
    assert customer.name == CUSTOMER["name"]


def test_patch_with_empty_body_changes_nothing(client: TestClient) -> None:
    headers = auth_header(client)
    created = create(client, headers).json()["data"]

    response = client.patch(
        f"/api/v1/customers/{created['customer_id']}",
        headers=headers,
        json={},
    )

    assert response.status_code == 200
    assert response.json()["data"] == created


# --- contact, stage and extra columns ---


def test_create_and_read_contact_stage_and_extra(client: TestClient) -> None:
    headers = auth_header(client)
    created = create(
        client,
        headers,
        phone=" 010-2345-6789 ",
        email="jh.jung@everline.co.kr",
        stage="proposal",
        extra={"지역": "서울", "비고": "ERP 연동이 선정 이유"},
    ).json()["data"]

    assert created["phone"] == "010-2345-6789"
    assert created["email"] == "jh.jung@everline.co.kr"
    assert created["stage"] == "proposal"
    assert created["extra"] == {"지역": "서울", "비고": "ERP 연동이 선정 이유"}
    fetched = client.get(f"/api/v1/customers/{created['customer_id']}", headers=headers)
    assert fetched.json()["data"] == created


def test_new_fields_default_to_first_stage_and_empty(client: TestClient) -> None:
    data = create(client, auth_header(client)).json()["data"]

    assert data["phone"] is None
    assert data["email"] is None
    assert data["stage"] == "relationship"
    assert data["extra"] == {}


@pytest.mark.parametrize(
    "overrides",
    [
        {"phone": "전화번호"},
        {"email": "not-an-email"},
        {"stage": "제안 검토"},
        {"extra": {"": "이름 없는 열"}},
        {"extra": {f"열{i}": "값" for i in range(51)}},
    ],
)
def test_create_rejects_bad_contact_stage_or_extra(client: TestClient, overrides: dict) -> None:
    response = create(client, auth_header(client), **overrides)

    assert response.status_code == 422


def test_patch_changes_stage_contact_and_replaces_extra(client: TestClient) -> None:
    headers = auth_header(client)
    customer_id = create(client, headers, extra={"지역": "서울"}).json()["data"]["customer_id"]

    response = client.patch(
        f"/api/v1/customers/{customer_id}",
        headers=headers,
        json={"stage": "negotiation", "phone": "010-9999-0000", "extra": {"지역": "부산"}},
    )

    data = response.json()["data"]
    assert data["stage"] == "negotiation"
    assert data["phone"] == "010-9999-0000"
    assert data["extra"] == {"지역": "부산"}


@pytest.mark.parametrize("field", ["stage", "extra"])
def test_patch_rejects_null_stage_or_extra(client: TestClient, field: str) -> None:
    headers = auth_header(client)
    customer_id = create(client, headers).json()["data"]["customer_id"]

    response = client.patch(f"/api/v1/customers/{customer_id}", headers=headers, json={field: None})

    assert response.status_code == 422


# --- import ---


def import_rows(client: TestClient, headers: dict[str, str], rows: list[dict]):
    return client.post("/api/v1/customers/import", headers=headers, json={"customers": rows})


def test_import_adds_valid_rows_and_says_why_others_are_skipped(client: TestClient) -> None:
    headers = auth_header(client)
    create(client, headers)  # 노바테크 김민준 already exists

    response = import_rows(
        client,
        headers,
        [
            {"company_name": "에버라인", "name": "정지훈", "stage": "proposal", "extra": {"지역": "서울"}},
            {"company_name": "노바테크", "name": "김민준"},
            {"company_name": "한빛물산", "name": ""},
            {"company_name": "모노스튜디오", "name": "한소희", "email": "잘못된 메일"},
            {"company_name": "에버라인", "name": "정지훈"},
            {"company_name": " 루미나헬스 ", "name": "오세린", "phone": "010-7777-8888"},
        ],
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert [c["company_name"] for c in data["created"]] == ["에버라인", "루미나헬스"]
    assert data["created"][0]["extra"] == {"지역": "서울"}
    assert data["skipped"] == [
        {"index": 1, "reason": "이미 등록된 고객이에요"},
        {"index": 2, "reason": "담당자가 비어 있어요"},
        {"index": 3, "reason": "이메일 값이 올바르지 않아요"},
        {"index": 4, "reason": "파일 안에서 중복된 고객이에요"},
    ]
    names = [c["company_name"] for c in client.get("/api/v1/customers", headers=headers).json()["data"]["customers"]]
    assert sorted(names) == ["노바테크", "루미나헬스", "에버라인"]


def test_import_tells_same_name_people_apart_by_email(client: TestClient) -> None:
    headers = auth_header(client)
    create(client, headers, email="a@nova.kr")

    data = import_rows(
        client,
        headers,
        [
            {"company_name": "노바테크", "name": "김민준", "email": "b@nova.kr"},
            {"company_name": "노바테크", "name": "김민준", "email": "A@NOVA.KR"},
        ],
    ).json()["data"]

    assert len(data["created"]) == 1
    assert data["skipped"] == [{"index": 1, "reason": "이미 등록된 고객이에요"}]


def test_import_stores_deals_with_the_customer(client: TestClient) -> None:
    headers = auth_header(client)

    data = import_rows(
        client,
        headers,
        [
            {"company_name": "에버라인", "name": "정지훈", "deal": {"outcome": "won", "amount": 18000000, "reason": "ERP 연동"}},
            {"company_name": "모노스튜디오", "name": "한소희", "deal": {"outcome": "maybe"}},
        ],
    ).json()["data"]

    assert data["skipped"] == [{"index": 1, "reason": "거래 이력 값이 올바르지 않아요"}]
    customer_id = data["created"][0]["customer_id"]
    deals = client.get(f"/api/v1/customers/{customer_id}/deals", headers=headers).json()["data"]["deals"]
    assert [(d["outcome"], d["amount"], d["reason"]) for d in deals] == [("won", 18000000, "ERP 연동")]


def test_import_only_sees_the_users_own_customers(client: TestClient) -> None:
    create(client, auth_header(client, "other@example.com"))

    data = import_rows(client, auth_header(client), [{"company_name": "노바테크", "name": "김민준"}]).json()["data"]

    assert len(data["created"]) == 1 and data["skipped"] == []


@pytest.mark.parametrize("rows", [[], [{"company_name": "회사", "name": "이름"}] * 1001])
def test_import_needs_1_to_1000_rows(client: TestClient, rows: list[dict]) -> None:
    assert import_rows(client, auth_header(client), rows).status_code == 422


# --- delete ---


def test_delete_removes_the_customer_and_its_deals(
    client: TestClient,
    sessionmaker: async_sessionmaker,
) -> None:
    headers = auth_header(client)
    customer_id = create(client, headers).json()["data"]["customer_id"]
    client.post(f"/api/v1/customers/{customer_id}/deals", headers=headers, json={"outcome": "lost"})

    response = client.delete(f"/api/v1/customers/{customer_id}", headers=headers)

    assert response.status_code == 200
    assert client.get(f"/api/v1/customers/{customer_id}", headers=headers).status_code == 404
    assert stored_customers(sessionmaker) == []

    async def deal_count() -> int:
        from app.models.customer import CustomerDeal

        async with sessionmaker() as session:
            return len(list((await session.execute(select(CustomerDeal))).scalars()))

    assert asyncio.run(deal_count()) == 0


def test_cannot_delete_or_read_deals_of_someone_elses_customer(
    client: TestClient,
    sessionmaker: async_sessionmaker,
) -> None:
    customer_id = create(client, auth_header(client)).json()["data"]["customer_id"]
    other = auth_header(client, "other@example.com")

    for response in [
        client.delete(f"/api/v1/customers/{customer_id}", headers=other),
        client.get(f"/api/v1/customers/{customer_id}/deals", headers=other),
        client.post(f"/api/v1/customers/{customer_id}/deals", headers=other, json={"outcome": "won"}),
    ]:
        assert response.status_code == 404
        assert response.json()["code"] == "CUSTOMER_NOT_FOUND"
    assert len(stored_customers(sessionmaker)) == 1


# --- deals ---


def test_deals_are_added_and_listed_newest_first(client: TestClient) -> None:
    headers = auth_header(client)
    customer_id = create(client, headers).json()["data"]["customer_id"]
    url = f"/api/v1/customers/{customer_id}/deals"

    first = client.post(url, headers=headers, json={"outcome": "lost", "amount": 9000000, "reason": " 예산 축소 "})
    client.post(url, headers=headers, json={"outcome": "won", "closed_on": "2026-11-30"})

    assert first.status_code == 201
    assert first.json()["data"]["reason"] == "예산 축소"
    deals = client.get(url, headers=headers).json()["data"]["deals"]
    assert [d["outcome"] for d in deals] == ["won", "lost"]
    assert deals[0]["closed_on"] == "2026-11-30"


@pytest.mark.parametrize(
    "deal",
    [{}, {"outcome": "수주"}, {"outcome": "won", "amount": -1}, {"outcome": "won", "reason": "가" * 501}],
)
def test_deal_rejects_bad_values(client: TestClient, deal: dict) -> None:
    headers = auth_header(client)
    customer_id = create(client, headers).json()["data"]["customer_id"]

    response = client.post(f"/api/v1/customers/{customer_id}/deals", headers=headers, json=deal)

    assert response.status_code == 422


def test_new_endpoints_require_login(client: TestClient) -> None:
    for method, url in [
        ("post", "/api/v1/customers/import"),
        ("delete", "/api/v1/customers/1"),
        ("get", "/api/v1/customers/1/deals"),
        ("post", "/api/v1/customers/1/deals"),
    ]:
        assert getattr(client, method)(url).status_code == 401


def test_import_skips_a_row_with_a_nul_character_and_keeps_the_rest(client: TestClient) -> None:
    headers = auth_header(client)

    response = import_rows(
        client,
        headers,
        [
            {"company_name": "에버\u0000라인", "name": "정지훈"},
            {"company_name": "모노스튜디오", "name": "한소희", "extra": {"비고": "보류\u0000"}},
            {"company_name": "루미나헬스", "name": "오세린"},
        ],
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert [c["company_name"] for c in data["created"]] == ["루미나헬스"]
    assert [s["index"] for s in data["skipped"]] == [0, 1]
    assert data["skipped"][0]["reason"] == "고객사 값이 올바르지 않아요"


def test_nul_characters_are_rejected_when_adding_or_changing_a_customer(client: TestClient) -> None:
    headers = auth_header(client)
    created = create(client, headers).json()["data"]

    added = client.post(
        "/api/v1/customers",
        headers=headers,
        json={"company_name": "노바테크", "name": "김\u0000민준"},
    )
    changed = client.patch(
        f"/api/v1/customers/{created['customer_id']}",
        headers=headers,
        json={"email": "a\u0000@b.kr"},
    )

    assert added.status_code == 422
    assert changed.status_code == 422


def test_extra_names_that_match_after_trimming_are_rejected(client: TestClient) -> None:
    headers = auth_header(client)

    added = client.post(
        "/api/v1/customers",
        headers=headers,
        json={"company_name": "노바테크", "name": "김민준", "extra": {"지역": "서울", " 지역 ": "부산"}},
    )
    imported = import_rows(
        client,
        headers,
        [{"company_name": "에버라인", "name": "정지훈", "extra": {"비고": "a", "비고 ": "b"}}],
    )

    assert added.status_code == 422
    assert imported.json()["data"]["skipped"] == [{"index": 0, "reason": "추가 정보 값이 올바르지 않아요"}]


def test_team_records_require_approved_membership_and_respect_withdrawal(
    client: TestClient, sessionmaker: async_sessionmaker,
) -> None:
    path = "/api/v1/team/records"
    owner = auth_header(client, "owner@example.com")
    teammate = auth_header(client, "teammate@example.com")
    same_company = auth_header(client, "unapproved@example.com")
    other_team = auth_header(client, "other-team@example.com")
    customer = create(client, owner).json()["data"]["customer_id"]
    payload = {
        "customer_id": customer,
        "lines": [{"time": "00:05", "speaker": "Owner", "text": "Transcript"}],
        "title": "공유할 미팅",
        "date": "2026-12-09",
        "kind": "미팅",
        "fields": dict.fromkeys(("need", "price", "promise", "timing", "signal", "decision"), ""),
    }

    async def set_team(*emails: str, team_id: UUID) -> None:
        async with sessionmaker() as session:
            await session.execute(update(User).where(User.email.in_(emails)).values(team_id=team_id))
            await session.commit()

    assert client.get(path).status_code == 401
    assert client.put(f"{path}/meeting-1", headers=owner, json=payload).status_code == 403
    team_id = uuid4()
    asyncio.run(set_team("owner@example.com", "teammate@example.com", team_id=team_id))
    asyncio.run(set_team("other-team@example.com", team_id=uuid4()))

    assert client.get(path, headers=teammate).json()["data"]["records"] == []
    assert client.put(f"{path}/meeting-1", headers=teammate, json=payload).status_code == 404
    assert client.put(f"{path}/meeting-1", headers=owner, json=payload).status_code == 200
    payload["title"] = "수정된 미팅"
    assert client.put(f"{path}/meeting-1", headers=owner, json=payload).status_code == 200
    response = client.get(path, headers=teammate)
    assert response.headers["cache-control"] == "no-store"
    [record] = response.json()["data"]["records"]
    assert "lines" not in record
    detail = f"{path}/{record['owner_id']}/{record['record_id']}"
    assert client.get(detail).status_code == 401
    assert client.get(detail, headers=teammate).json()["data"]["lines"] == payload["lines"]
    assert client.get(detail, headers=same_company).status_code == 404
    assert client.get(detail, headers=other_team).status_code == 404
    assert record["title"] == "수정된 미팅"
    assert record["customer_name"] == CUSTOMER["name"]
    assert not record["owned_by_me"]
    assert client.get(path, headers=owner).json()["data"]["records"][0]["owned_by_me"]
    assert client.get(path, headers=same_company).json()["data"] == {"team_member": False, "records": [], "next_cursor": None}
    assert client.get(path, headers=other_team).json()["data"] == {"team_member": True, "records": [], "next_cursor": None}

    asyncio.run(set_team("owner@example.com", team_id=uuid4()))
    assert client.get(path, headers=teammate).json()["data"]["records"] == []
    assert client.get(detail, headers=teammate).status_code == 404
    asyncio.run(set_team("owner@example.com", team_id=team_id))
    assert client.delete(f"{path}/meeting-1", headers=teammate).status_code == 200
    assert len(client.get(path, headers=teammate).json()["data"]["records"]) == 1
    assert client.delete(f"{path}/meeting-1", headers=owner).status_code == 200
    assert client.delete(f"{path}/meeting-1", headers=owner).status_code == 200
    assert client.get(path, headers=teammate).json()["data"]["records"] == []
    assert client.get(detail, headers=teammate).status_code == 404



def test_team_records_paginate_by_date_owner_and_record_id(
    client: TestClient, sessionmaker: async_sessionmaker,
) -> None:
    path = "/api/v1/team/records"
    first = auth_header(client, "first@example.com")
    second = auth_header(client, "second@example.com")

    async def set_team() -> None:
        async with sessionmaker() as session:
            await session.execute(update(User).values(team_id=uuid4()))
            await session.commit()

    asyncio.run(set_team())
    expected = []
    for headers in (first, second):
        customer_id = create(client, headers).json()["data"]["customer_id"]
        owner_id = client.get("/api/v1/auth/me", headers=headers).json()["data"]["id"]
        for i in range(11):
            record_id = ("meeting-" + str(i)).ljust(100, "x")
            record_date = "2026-12-08" if i == 0 else "2026-12-09"
            payload = {
                "customer_id": customer_id,
                "title": "공유 미팅",
                "date": record_date,
                "kind": "미팅",
                "fields": dict.fromkeys(("need", "price", "promise", "timing", "signal", "decision"), ""),
            }
            assert client.put(f"{path}/{record_id}", headers=headers, json=payload).status_code == 200
            expected.append((record_date, owner_id, record_id))

    default_page = client.get(path, headers=first).json()["data"]
    assert len(default_page["records"]) == 20
    assert default_page["next_cursor"]
    assert client.get(path, headers=first, params={"limit": 51}).status_code == 422
    assert client.get(path, headers=first, params={"limit": 0}).status_code == 422
    assert client.get(path, headers=first, params={"cursor": "bad-cursor"}).status_code == 422

    actual = []
    params = {"limit": 3}
    for _ in range(8):
        response = client.get(path, headers=first, params=params)
        assert response.status_code == 200
        data = response.json()["data"]
        assert len(data["records"]) <= 3
        actual.extend((r["date"], r["owner_id"], r["record_id"]) for r in data["records"])
        if data["next_cursor"] is None:
            break
        params["cursor"] = data["next_cursor"]
    assert data["next_cursor"] is None
    assert actual == sorted(expected, key=lambda row: (-int(row[0][-2:]), row[1], row[2]))
