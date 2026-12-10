from datetime import date
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import Settings
from app.core.security import create_access_token
from app.db.base import Base
from app.main import create_app
from app.models.administration import AdminAuditEvent
from app.models.customer import Customer
from app.models.team_record import TeamRecord
from app.models.user import User
from app.repositories.team_record import get_team_record


def test_administration_workflow_isolates_companies_and_revokes_access(tmp_path):
    database_path = tmp_path / "administration.db"
    database_url = f"sqlite:///{database_path}"
    engine = create_engine(database_url)
    Base.metadata.create_all(engine)
    settings = Settings(
        postgres_host="", postgres_db="", postgres_user="", postgres_password="",
        ai_service_url="", redis_url="",
        jwt_secret_key="test-secret-key-with-enough-length-1234",
    )
    app = create_app(settings)
    async_engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
    sessionmaker = async_sessionmaker(async_engine)

    async def seed_users():
        users = [
            User(email=f"{name}@example.test", nickname=name, password_hash="unused",
                 is_platform_admin=name == "operator", is_active=name != "inactive")
            for name in ("operator", "manager", "member", "outsider", "inactive")
        ]
        async with sessionmaker() as session:
            session.add_all(users)
            await session.flush()
            ids = [user.id for user in users]
            await session.commit()
            return ids

    async def seed_team_record(owner_id, viewer_id, outsider_id):
        team_id = uuid4()
        async with sessionmaker() as session:
            for user_id in (owner_id, viewer_id, outsider_id):
                user = await session.get(User, user_id)
                user.team_id = team_id
            customer = Customer(owner_user_id=owner_id, company_name="Customer", name="Contact")
            session.add(customer)
            await session.flush()
            session.add(TeamRecord(
                record_id="shared", owner_user_id=owner_id, team_id=team_id,
                customer_id=customer.id, record_date=date(2026, 12, 9), content={}, transcript=[],
            ))
            await session.commit()

    async def sees_record(viewer_id, owner_id):
        async with sessionmaker() as session:
            return await get_team_record(session, viewer_id, owner_id, "shared") is not None

    async def audit_actions():
        async with sessionmaker() as session:
            return list(await session.scalars(select(AdminAuditEvent.action)))

    with TestClient(app) as client:
        app.state.db_sessionmaker = sessionmaker
        operator, manager, member, outsider, inactive = client.portal.call(seed_users)

        def auth(user_id):
            return {"Authorization": f"Bearer {create_access_token(user_id, settings)}"}

        companies = "/api/v1/admin/companies"
        members = "/api/v1/company-admin/members"
        assert client.get(members).status_code == 401
        assert client.get(members, headers=auth(inactive)).json()["code"] == "INACTIVE_USER"
        assert client.get(members, headers=auth(operator)).status_code == 403
        assert client.post(companies, json={"name": "Alpha"}, headers=auth(manager)).status_code == 403
        assert client.post(companies, json={"name": " \u0000 "}, headers=auth(operator)).status_code == 422

        def create_company(name):
            response = client.post(companies, json={"name": name}, headers=auth(operator))
            assert response.status_code == 201
            return response.json()["data"]["id"]

        alpha = create_company("Alpha")
        beta = create_company("Beta")

        def assign(company, user_id, is_admin, actor=operator):
            return client.put(
                f"{companies}/{company}/members/{user_id}",
                json={"is_company_admin": is_admin},
                headers=auth(actor),
            )

        assert assign(alpha, manager, True).status_code == 200
        assert assign(alpha, member, False).status_code == 200
        assert assign(alpha, member, False).status_code == 200
        assert assign(beta, outsider, False, actor=manager).status_code == 403
        assert assign(beta, outsider, False).status_code == 200
        manager_headers = auth(manager)
        first = client.get(members, params={"limit": 1}, headers=manager_headers).json()["data"]
        second = client.get(
            members, params={"limit": 1, "cursor": first["next_cursor"]}, headers=manager_headers,
        ).json()["data"]
        assert {row["id"] for row in first["items"] + second["items"]} == {str(manager), str(member)}
        assert second["next_cursor"] is None
        assert "password_hash" not in first["items"][0]
        client.portal.call(seed_team_record, member, manager, outsider)
        assert client.portal.call(sees_record, manager, member)
        assert not client.portal.call(sees_record, outsider, member)
        assert assign(beta, member, False).status_code == 200
        assert not client.portal.call(sees_record, outsider, member)
        assert not client.portal.call(sees_record, manager, member)
        assert assign(alpha, manager, False).status_code == 200
        assert client.get(members, headers=manager_headers).status_code == 403
        actions = client.portal.call(audit_actions)
        assert actions.count("company_created") == 2
        assert actions.count("company_membership_updated") == 5
        client.portal.call(async_engine.dispose)
    engine.dispose()
