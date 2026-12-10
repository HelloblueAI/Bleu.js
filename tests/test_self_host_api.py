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


def _run_alembic(db_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite:///{db_path}"
    env["ALLOWED_HOSTS"] = "localhost,127.0.0.1"
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _user_columns(db_path: Path) -> dict[str, sqlite3.Row]:
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        return {row["name"]: row for row in conn.execute("PRAGMA table_info(users)")}


def _github_id_is_unique(db_path: Path) -> bool:
    with sqlite3.connect(db_path) as conn:
        for index in conn.execute("PRAGMA index_list(users)"):
            if index[2] != 1:
                continue
            name = index[1]
            if not isinstance(name, str) or not name.replace("_", "").isalnum():
                continue
            info = conn.execute(f'PRAGMA index_info("{name}")').fetchall()
            if any(column[2] == "github_id" for column in info):
                return True
    return False


def test_alembic_upgrade_head_uses_database_url(tmp_path):
    """alembic upgrade head follows DATABASE_URL and creates the app tables."""
    db_path = tmp_path / "bleujs.db"
    result = _run_alembic(db_path, "upgrade", "head")
    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    assert "mongodb" not in combined.lower()
    assert db_path.exists()
    with sqlite3.connect(db_path) as conn:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    assert {"users", "subscription_plans", "subscriptions", "alembic_version"} <= tables
    columns = _user_columns(db_path)
    assert columns["github_id"]["notnull"] == 0
    assert columns["is_verified"]["notnull"] == 1
    assert _github_id_is_unique(db_path)


def test_alembic_upgrade_existing_schema_skips_email_collisions(tmp_path):
    """An already-stamped database gains the columns and does not merge emails.

    Rows whose lowercased addresses collide stay as stored. A single mixed-case
    or padded address is rewritten. github_id stays null and is_verified is false.
    """
    db_path = tmp_path / "existing.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE)"
        )
        conn.executemany(
            "INSERT INTO users (id, email) VALUES (?, ?)",
            [
                ("1", "Solo@Example.com"),
                ("2", "  Padded@Example.com  "),
                ("3", "Keep@Example.com"),
                ("4", "keep@example.com"),
            ],
        )
        conn.execute(
            "CREATE TABLE alembic_version ("
            "version_num VARCHAR(32) NOT NULL, "
            "CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))"
        )
        conn.execute(
            "INSERT INTO alembic_version (version_num) VALUES ('0001_self_host')"
        )

    result = _run_alembic(db_path, "upgrade", "head")
    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    with sqlite3.connect(db_path) as conn:
        emails = dict(conn.execute("SELECT id, email FROM users"))
        verified = dict(conn.execute("SELECT id, is_verified FROM users"))
        github_ids = dict(conn.execute("SELECT id, github_id FROM users"))
        version = conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    assert emails == {
        "1": "solo@example.com",
        "2": "padded@example.com",
        "3": "Keep@Example.com",
        "4": "keep@example.com",
    }
    assert set(verified.values()) == {0}
    assert set(github_ids.values()) == {None}
    # Head is the expiry revision. It no-ops when api_tokens is absent.
    assert version == "0003_api_token_expiry"
    columns = _user_columns(db_path)
    assert columns["github_id"]["notnull"] == 0
    assert columns["is_verified"]["notnull"] == 1
    assert _github_id_is_unique(db_path)


def test_alembic_downgrade_drops_identity_columns(tmp_path):
    """Downgrade to the initial revision removes github_id and is_verified.

    Head is 0003_api_token_expiry, so one step back would only drop
    expires_at. This targets 0001_self_host.
    """
    db_path = tmp_path / "downgrade.db"
    upgraded = _run_alembic(db_path, "upgrade", "head")
    assert upgraded.returncode == 0, upgraded.stdout + upgraded.stderr
    downgraded = _run_alembic(db_path, "downgrade", "0001_self_host")
    assert downgraded.returncode == 0, downgraded.stdout + downgraded.stderr
    columns = _user_columns(db_path)
    assert "github_id" not in columns
    assert "is_verified" not in columns


def _api_token_columns(db_path: Path) -> dict[str, sqlite3.Row]:
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("PRAGMA table_info(api_tokens)").fetchall()
    return {row["name"]: row for row in rows}


def test_alembic_api_token_expiry_upgrade_and_downgrade(tmp_path):
    """expires_at is nullable, drops on downgrade, and comes back on upgrade.

    A fresh database already has the column from create_all. Downgrade one
    step removes it and stays on 0002. Upgrade then adds it, which is the
    path for a database created before the column existed. NULL is accepted.
    """
    db_path = tmp_path / "expiry.db"
    upgraded = _run_alembic(db_path, "upgrade", "head")
    assert upgraded.returncode == 0, upgraded.stdout + upgraded.stderr
    assert _api_token_columns(db_path)["expires_at"]["notnull"] == 0
    with sqlite3.connect(db_path) as conn:
        version = conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    assert version == "0003_api_token_expiry"

    downgraded = _run_alembic(db_path, "downgrade", "-1")
    assert downgraded.returncode == 0, downgraded.stdout + downgraded.stderr
    assert "expires_at" not in _api_token_columns(db_path)
    with sqlite3.connect(db_path) as conn:
        version = conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
        user_columns = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
    assert version == "0002_github_verified"
    assert {"github_id", "is_verified"} <= user_columns

    again = _run_alembic(db_path, "upgrade", "head")
    assert again.returncode == 0, again.stdout + again.stderr
    assert _api_token_columns(db_path)["expires_at"]["notnull"] == 0
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO api_tokens (id, user_id, name, token_hash, expires_at) "
            "VALUES ('legacy', 'user', 'old', 'hash-legacy', NULL)"
        )
        stored = conn.execute(
            "SELECT expires_at FROM api_tokens WHERE id = 'legacy'"
        ).fetchone()[0]
    assert stored is None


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
    assert "is_verified" in column_names
    assert "github_id" in column_names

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
