import os
from collections import Counter
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import Settings
from app.core.security import create_access_token
from app.db.base import Base
from app.main import create_app
from app.models.administration import AdminAuditEvent
from app.models.customer import Customer
from app.models.user import User


def test_administration_workflow_isolates_companies_and_revokes_access(tmp_path):
    database_path = tmp_path / "administration.db"
    postgres_url = os.environ.get("TEAM_ADMIN_TEST_DATABASE_URL")
    database_url = postgres_url or f"sqlite+aiosqlite:///{database_path}"
    settings = Settings(
        postgres_host="", postgres_db="", postgres_user="", postgres_password="",
        ai_service_url="", redis_url="",
        jwt_secret_key="test-secret-key-with-enough-length-1234",
    )
    app = create_app(settings)
    async_engine = create_async_engine(database_url)
    sessionmaker = async_sessionmaker(async_engine)

    async def seed_users():
        if postgres_url is None:
            async with async_engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
        users = [
            User(email=f"{name}-{uuid4()}@example.test", nickname=name, password_hash="unused",
                 is_platform_admin=name == "operator", is_active=name != "inactive")
            for name in ("operator", "manager", "member", "teammate", "outsider", "inactive")
        ]
        async with sessionmaker() as session:
            session.add_all(users)
            await session.flush()
            ids = [user.id for user in users]
            await session.commit()
            return ids

    async def seed_customer(owner_id):
        async with sessionmaker() as session:
            customer = Customer(owner_user_id=owner_id, company_name="Customer", name="Contact")
            session.add(customer)
            await session.flush()
            customer_id = customer.id
            await session.commit()
            return customer_id

    async def audit_events(actor_ids):
        async with sessionmaker() as session:
            return list(await session.scalars(
                select(AdminAuditEvent).where(AdminAuditEvent.actor_id.in_(actor_ids)),
            ))

    with TestClient(app) as client:
        app.state.db_sessionmaker = sessionmaker
        operator, manager, member, teammate, outsider, inactive = client.portal.call(seed_users)
        headers = {
            user_id: {"Authorization": f"Bearer {create_access_token(user_id, settings)}"}
            for user_id in (operator, manager, member, teammate, outsider, inactive)
        }

        def auth(user_id):
            return headers[user_id]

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
        assert assign(alpha, teammate, False).status_code == 200

        def platform_team(company_id, user_id):
            return f"{companies}/{company_id}/members/{user_id}/team"

        def company_team(user_id):
            return f"{members}/{user_id}/team"

        def change_team(path, actor, team_id, expected_status=200):
            response = client.put(path, headers=auth(actor), json={"team_id": team_id})
            assert response.status_code == expected_status, response.text
            if expected_status == 200:
                assert response.json()["data"]["team_id"] == team_id
            return response.json()

        old_team, new_team = str(uuid4()), str(uuid4())
        member_path = company_team(member)
        assert client.put(member_path, json={"team_id": old_team}).status_code == 401
        assert change_team(member_path, inactive, old_team, 403)["code"] == "INACTIVE_USER"
        assert change_team(member_path, member, old_team, 403)["code"] == "ADMIN_FORBIDDEN"
        assert change_team(member_path, operator, old_team, 403)["code"] == "ADMIN_FORBIDDEN"
        assert change_team(platform_team(alpha, member), manager, old_team, 403)["code"] == "ADMIN_FORBIDDEN"
        for target in (outsider, operator, uuid4()):
            assert change_team(company_team(target), manager, old_team, 404)["code"] == "ACCOUNT_NOT_FOUND"
        assert change_team(platform_team(beta, member), operator, old_team, 404)["code"] == "ACCOUNT_NOT_FOUND"
        assert change_team(platform_team(uuid4(), member), operator, old_team, 404)["code"] == "COMPANY_NOT_FOUND"
        for payload in ({}, {"team_id": "invalid"}, {"team_id": old_team, "is_company_admin": True}):
            assert client.put(member_path, headers=manager_headers, json=payload).status_code == 422

        assert change_team(member_path, manager, old_team)["data"]["is_company_admin"] is False
        change_team(platform_team(alpha, teammate), operator, old_team)
        change_team(platform_team(beta, outsider), operator, old_team)
        change_team(member_path, manager, old_team)
        roster = client.get(members, headers=manager_headers).json()["data"]["items"]
        assert {entry["id"]: entry["team_id"] for entry in roster} == {
            str(manager): None, str(member): old_team, str(teammate): old_team,
        }
        records = "/api/v1/team/records"
        payload = {
            "customer_id": client.portal.call(seed_customer, member),
            "title": "공유 미팅",
            "date": "2026-12-09",
            "kind": "미팅",
            "fields": dict.fromkeys(("need", "price", "promise", "timing", "signal", "decision"), ""),
            "lines": [{"time": "00:01", "speaker": "담당자", "text": "공유 내용"}],
        }
        assert client.put(f"{records}/shared", headers=auth(member), json=payload).status_code == 200
        payload["customer_id"] = client.portal.call(seed_customer, teammate)
        assert client.put(f"{records}/shared", headers=auth(teammate), json=payload).status_code == 200

        def check_records(viewer, visible_owners, *, team_member=True):
            response = client.get(records, headers=auth(viewer))
            assert response.status_code == 200
            data = response.json()["data"]
            assert data["team_member"] is team_member
            assert {record["owner_id"] for record in data["records"]} == {str(owner) for owner in visible_owners}
            for owner in (member, teammate):
                detail = client.get(f"{records}/{owner}/shared", headers=auth(viewer))
                if owner in visible_owners:
                    assert detail.status_code == 200
                    assert detail.json()["data"]["lines"] == payload["lines"]
                else:
                    assert detail.status_code == 404
                    assert detail.json()["code"] == "TEAM_RECORD_NOT_FOUND"

        check_records(member, {member, teammate})
        check_records(teammate, {member, teammate})
        check_records(outsider, set())
        change_team(member_path, manager, new_team)
        check_records(member, set())
        check_records(teammate, {teammate})
        change_team(member_path, manager, old_team)
        check_records(member, {member, teammate})
        change_team(platform_team(alpha, member), operator, None)
        change_team(platform_team(alpha, member), operator, None)
        check_records(member, set(), team_member=False)
        check_records(teammate, {teammate})

        change_team(member_path, manager, old_team)
        assert assign(beta, member, False).json()["data"]["team_id"] is None
        check_records(member, set(), team_member=False)
        check_records(teammate, {teammate})
        change_team(platform_team(beta, member), operator, old_team)
        check_records(outsider, set())
        check_records(member, set())

        assert assign(alpha, manager, False).status_code == 200
        assert client.get(members, headers=manager_headers).status_code == 403
        assert change_team(company_team(teammate), manager, None, 403)["code"] == "ADMIN_FORBIDDEN"
        events = client.portal.call(audit_events, (operator, manager))
        actions = [event.action for event in events]
        assert actions.count("company_created") == 2
        assert actions.count("company_membership_updated") == 6
        team_events = [event for event in events if event.action == "team_membership_updated"]
        assert len(team_events) == 8
        assert Counter(
            (event.actor_id, str(event.company_id), event.details["previous_team_id"], event.details["team_id"])
            for event in team_events if event.user_id == member
        ) == Counter([
            (manager, alpha, None, old_team),
            (manager, alpha, old_team, new_team),
            (manager, alpha, new_team, old_team),
            (operator, alpha, old_team, None),
            (manager, alpha, None, old_team),
            (operator, beta, None, old_team),
        ])
        company_move = next(
            event for event in events
            if event.action == "company_membership_updated"
            and event.user_id == member and str(event.company_id) == beta
        )
        assert company_move.details == {
            "previous_company_id": alpha,
            "previous_is_company_admin": False,
            "is_company_admin": False,
            "previous_team_id": old_team,
            "team_id": None,
        }
        client.portal.call(async_engine.dispose)
