"""Self-host startup and the routes a fresh local server must answer."""

import os
import sqlite3
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_env_example_allowed_hosts_parse(tmp_path, monkeypatch):
    """Comma-separated ALLOWED_HOSTS from .env.example must load."""
    target = tmp_path / ".env"
    target.write_text((REPO_ROOT / ".env.example").read_text())
    for key in ("ALLOWED_HOSTS", "DATABASE_URL", "HOST", "PORT", "CORS_ORIGINS"):
        monkeypatch.delenv(key, raising=False)

    from src.config.settings import Settings

    loaded = Settings(_env_file=target)
    assert loaded.ALLOWED_HOSTS == ["localhost", "127.0.0.1"]
    assert loaded.DATABASE_URL.startswith("sqlite")


def test_allowed_hosts_json_list_still_parses(monkeypatch):
    monkeypatch.delenv("ALLOWED_HOSTS", raising=False)
    from src.config.settings import Settings

    loaded = Settings(ALLOWED_HOSTS='["localhost", "127.0.0.1"]')
    assert loaded.ALLOWED_HOSTS == ["localhost", "127.0.0.1"]


def test_bind_address_defaults_to_loopback(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for key in ("HOST", "PORT", "API_HOST", "API_PORT"):
        monkeypatch.delenv(key, raising=False)
    from main import resolve_bind_address

    assert resolve_bind_address() == ("127.0.0.1", 8000)


def test_bind_address_reads_dotenv_host_and_port(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("HOST=127.0.0.1\nPORT=8765\n")
    for key in ("HOST", "PORT", "API_HOST", "API_PORT"):
        monkeypatch.delenv(key, raising=False)
    from main import resolve_bind_address

    assert resolve_bind_address() == ("127.0.0.1", 8765)


def test_alembic_upgrade_head_uses_database_url(tmp_path):
    """alembic upgrade head follows DATABASE_URL and creates the app tables."""
    db_path = tmp_path / "bleujs.db"
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite:///{db_path}"
    env["ALLOWED_HOSTS"] = "localhost,127.0.0.1"
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    assert "mongodb" not in combined.lower()
    assert db_path.exists()
    with sqlite3.connect(db_path) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
    assert {"users", "subscription_plans", "subscriptions", "alembic_version"} <= tables


def test_health_models_chat_and_register(client):
    """Documented routes answer. Unauthenticated model and chat calls are 401."""
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "healthy"

    unauth_models = client.get("/api/v1/models")
    assert unauth_models.status_code == 401, unauth_models.text
    assert "function" not in unauth_models.text

    unauth_chat = client.post(
        "/api/v1/chat",
        json={"messages": [{"role": "user", "content": "hi"}], "max_tokens": 16},
    )
    assert unauth_chat.status_code == 401, unauth_chat.text
    assert "function" not in unauth_chat.text

    bad_token = client.get(
        "/api/v1/models",
        headers={"Authorization": "Bearer not-a-real-token"},
    )
    assert bad_token.status_code == 401, bad_token.text

    email = "selfhost-qa@example.com"
    password = "test-password-1"
    created = client.post(
        "/api/v1/register",
        json={"email": email, "password": password, "full_name": "Self Host"},
    )
    assert created.status_code < 500, created.text
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["email"] == email
    assert "password" not in body
    assert "hashed_password" not in body
    assert "plan_type" not in created.text or "UserCreate" not in created.text

    unknown = client.post(
        "/api/v1/register",
        json={
            "email": "bad-plan@example.com",
            "password": password,
            "plan_type": "not-a-plan",
        },
    )
    assert unknown.status_code == 400, unknown.text

    privileged = client.post(
        "/api/v1/register",
        json={
            "email": "admin-wannabe@example.com",
            "password": password,
            "is_admin": True,
            "is_superuser": True,
        },
    )
    assert privileged.status_code == 200, privileged.text
    privileged_body = privileged.json()
    assert privileged_body["is_admin"] is False
    assert privileged_body["is_superuser"] is False

    token = client.post(
        "/api/v1/token",
        data={"username": email, "password": password},
    )
    assert token.status_code == 200, token.text
    headers = {"Authorization": f"Bearer {token.json()['access_token']}"}

    models = client.get("/api/v1/models", headers=headers)
    assert models.status_code == 200, models.text
    assert models.json()["models"]

    chat = client.post(
        "/api/v1/chat",
        headers=headers,
        json={
            "messages": [{"role": "user", "content": "Say hi"}],
            "max_tokens": 16,
        },
    )
    assert chat.status_code == 200, chat.text
    assert chat.json()["content"]


@pytest.mark.asyncio
async def test_social_auth_registers_new_user_and_signs_in_existing(db, monkeypatch):
    """GitHub sign-in creates a subscription trial, then finds the same user."""
    from src.models.subscription import Subscription, SubscriptionPlan
    from src.models.user import User
    from src.services.auth_service import AuthService

    column_names = {column.name for column in User.__table__.columns}
    assert "plan" not in column_names
    assert "trial_end_date" not in column_names
    assert "is_verified" not in column_names

    service = AuthService(db)

    async def fake_github(token: str) -> dict:
        assert token == "github-token"
        return {"email": "social@example.com", "name": "Social User"}

    monkeypatch.setattr(service, "get_github_user", fake_github)

    created = await service.social_auth("github", "github-token", db)
    assert created.email == "social@example.com"
    assert created.full_name == "Social User"

    user = db.query(User).filter(User.email == "social@example.com").one()
    assert user.hashed_password
    subscription = db.query(Subscription).filter(Subscription.user_id == user.id).one()
    plan = (
        db.query(SubscriptionPlan)
        .filter(SubscriptionPlan.id == subscription.plan_id)
        .one()
    )
    assert plan.plan_type == "cor-e"
    assert subscription.status == "active"
    assert subscription.end_date - subscription.start_date == timedelta(days=30)
    assert (
        await service.authenticate_user("social@example.com", "github-token", db)
        is None
    )

    signed_in = await service.social_auth("github", "github-token", db)
    assert signed_in.id == created.id
    assert db.query(User).filter(User.email == "social@example.com").count() == 1
    assert db.query(Subscription).filter(Subscription.user_id == user.id).count() == 1


@pytest.fixture
def client(db):
    """Override the product app database with the per-test SQLite session."""
    from src.database import get_db
    from src.main import app

    def override_get_db():
        try:
            yield db
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
