"""GitHub social sign-in when the profile email is private.

HTTP calls are mocked. These tests do not reach api.github.com.
"""

import sys
from datetime import timedelta

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy.orm import sessionmaker

from src.models.subscription import Subscription, SubscriptionPlan
from src.models.user import User
from src.schemas.user import UserCreate
from src.services.auth_service import (
    _GITHUB_EMAILS_URL,
    _GITHUB_USER_URL,
    AuthService,
    NormalizedEmail,
    github_noreply_email,
    is_github_noreply_email,
)

# plan and trial_end_date are not User columns. is_verified is a real column.
_REMOVED_USER_FIELDS = ("plan", "trial_end_date")
_TOKEN = "github-token"


def test_postgres_normalized_email_does_not_strip_the_letter_v():
    """PostgreSQL must not treat E'\\v' as a vertical tab. That escape is 'v'."""
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.sql import column, select

    sql = str(
        select(NormalizedEmail(column("email"))).compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    ).lower()
    assert "\\v" not in sql
    assert "chr(11)" in sql
    assert "v" not in sql


class _JsonResponse:
    def __init__(self, status_code: int, payload: object) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> object:
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class _GitHubClient:
    """Stand-in for httpx.AsyncClient. Records URL and headers, no network."""

    def __init__(self, routes: dict[str, object]) -> None:
        self.routes = routes
        self.calls: list[tuple[str, dict[str, str]]] = []

    async def __aenter__(self) -> "_GitHubClient":
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False

    async def get(
        self, url: str, headers: dict[str, str] | None = None
    ) -> _JsonResponse:
        self.calls.append((url, dict(headers or {})))
        route = self.routes.get(url)
        if route is None:
            raise AssertionError(f"unexpected GitHub request {url}")
        if isinstance(route, Exception):
            raise route
        status_code, payload = route
        return _JsonResponse(status_code, payload)


def _install_github(
    monkeypatch: pytest.MonkeyPatch, routes: dict[str, object]
) -> list[_GitHubClient]:
    created: list[_GitHubClient] = []

    def factory(*args: object, **kwargs: object) -> _GitHubClient:
        client = _GitHubClient(routes)
        created.append(client)
        return client

    # src.services.__init__ assigns auth_service = None, which hides the module
    # attribute. Patch the loaded module so get_github_user uses this client.
    module = sys.modules[AuthService.__module__]
    monkeypatch.setattr(module.httpx, "AsyncClient", factory)
    return created


def _calls(clients: list[_GitHubClient]) -> list[tuple[str, dict[str, str]]]:
    calls = [call for client in clients for call in client.calls]
    assert calls, "expected a GitHub request"
    assert {headers["Authorization"] for _, headers in calls} == {f"Bearer {_TOKEN}"}
    return calls


def _profile(
    email: str | None, *, github_id: int, login: str, name: str
) -> dict[str, object]:
    return {"id": github_id, "login": login, "name": name, "email": email}


def _assert_no_removed_user_fields(user: User) -> None:
    """Social sign-in must not set columns User does not have."""
    columns = {column.name for column in User.__table__.columns}
    for name in _REMOVED_USER_FIELDS:
        assert name not in columns
        assert name not in user.__dict__


def _assert_core_trial(db, user_id: str) -> None:
    subscription = db.query(Subscription).filter(Subscription.user_id == user_id).one()
    plan = (
        db.query(SubscriptionPlan)
        .filter(SubscriptionPlan.id == subscription.plan_id)
        .one()
    )
    assert plan.plan_type == "cor-e"
    assert subscription.status == "active"
    assert subscription.end_date - subscription.start_date == timedelta(days=30)


@pytest.mark.asyncio
async def test_github_public_email_is_used_without_email_api(db, monkeypatch):
    """A public profile email is stored as-is and does not call /user/emails."""
    routes = {
        _GITHUB_USER_URL: (
            200,
            _profile(
                "public@example.com",
                github_id=101,
                login="public-user",
                name="Public User",
            ),
        )
    }
    clients = _install_github(monkeypatch, routes)
    service = AuthService(db)

    created = await service.social_auth("github", _TOKEN, db)

    calls = _calls(clients)
    assert [url for url, _headers in calls] == [_GITHUB_USER_URL]
    assert created.email == "public@example.com"
    assert created.full_name == "Public User"
    user = db.query(User).filter(User.email == "public@example.com").one()
    assert user.github_id == "101"
    assert user.is_verified is True
    _assert_no_removed_user_fields(user)
    _assert_core_trial(db, user.id)


@pytest.mark.asyncio
async def test_github_private_email_uses_primary_verified_address(db, monkeypatch):
    """Null profile email: primary verified address wins, unverified is ignored."""
    routes = {
        _GITHUB_USER_URL: (
            200,
            _profile(None, github_id=202, login="private-user", name="Private User"),
        ),
        _GITHUB_EMAILS_URL: (
            200,
            [
                {
                    "email": "unverified@example.com",
                    "primary": False,
                    "verified": False,
                },
                {
                    "email": "other-verified@example.com",
                    "primary": False,
                    "verified": True,
                },
                {
                    "email": "primary-verified@example.com",
                    "primary": True,
                    "verified": True,
                },
            ],
        ),
    }
    clients = _install_github(monkeypatch, routes)
    service = AuthService(db)

    created = await service.social_auth("github", _TOKEN, db)

    calls = _calls(clients)
    assert [url for url, _headers in calls] == [_GITHUB_USER_URL, _GITHUB_EMAILS_URL]
    assert created.email == "primary-verified@example.com"
    assert created.full_name == "Private User"
    assert db.query(User).filter(User.email == "unverified@example.com").count() == 0
    assert (
        db.query(User).filter(User.email == "other-verified@example.com").count() == 0
    )
    user = db.query(User).filter(User.email == "primary-verified@example.com").one()
    assert user.github_id == "202"
    assert user.is_verified is True
    _assert_no_removed_user_fields(user)
    _assert_core_trial(db, user.id)


@pytest.mark.asyncio
async def test_github_private_email_uses_any_verified_address(db, monkeypatch):
    """When the primary address is unverified, use another verified address."""
    routes = {
        _GITHUB_USER_URL: (
            200,
            _profile(None, github_id=203, login="any-verified", name=None),
        ),
        _GITHUB_EMAILS_URL: (
            200,
            [
                {
                    "email": "unverified-primary@example.com",
                    "primary": True,
                    "verified": False,
                },
                {
                    "email": "fallback-verified@example.com",
                    "primary": False,
                    "verified": True,
                },
            ],
        ),
    }
    _install_github(monkeypatch, routes)
    service = AuthService(db)

    created = await service.social_auth("github", _TOKEN, db)

    assert created.email == "fallback-verified@example.com"
    assert created.full_name == "any-verified"
    user = db.query(User).filter(User.email == created.email).one()
    assert user.github_id == "203"
    assert user.is_verified is True
    _assert_no_removed_user_fields(user)
    assert (
        db.query(User).filter(User.email == "unverified-primary@example.com").count()
        == 0
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("login", "emails_route"),
    [
        (
            "scope-missing",
            (403, {"message": "Resource not accessible by integration"}),
        ),
        ("empty-list", (200, [])),
        (
            "unverified-only",
            (
                200,
                [
                    {
                        "email": "unverified-only@example.com",
                        "primary": True,
                        "verified": False,
                    }
                ],
            ),
        ),
        ("not-found", (404, {"message": "Not Found"})),
    ],
)
async def test_github_private_email_falls_back_to_noreply(
    db, monkeypatch, login, emails_route
):
    """No verified address: use {id}+{login}@users.noreply.github.com."""
    github_id = 404
    routes = {
        _GITHUB_USER_URL: (
            200,
            _profile(None, github_id=github_id, login=login, name="No Reply"),
        ),
        _GITHUB_EMAILS_URL: emails_route,
    }
    clients = _install_github(monkeypatch, routes)
    service = AuthService(db)

    created = await service.social_auth("github", _TOKEN, db)

    calls = _calls(clients)
    assert [url for url, _headers in calls] == [_GITHUB_USER_URL, _GITHUB_EMAILS_URL]
    expected = github_noreply_email(github_id, login)
    assert expected == f"{github_id}+{login}@users.noreply.github.com"
    assert created.email == expected
    user = db.query(User).filter(User.email == expected).one()
    assert user.github_username == login
    assert user.github_id == str(github_id)
    assert user.is_verified is False
    _assert_no_removed_user_fields(user)
    _assert_core_trial(db, user.id)
    unverified = db.query(User).filter(User.email == "unverified-only@example.com")
    assert unverified.count() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("login", "emails_route"),
    [
        ("request-failed", httpx.ConnectError("network down")),
        ("server-error", (500, {"message": "server error"})),
        ("bad-json", (200, ValueError("bad json"))),
        ("rate-limited", (403, {"message": "API rate limit exceeded"})),
        ("forbidden-bad-json", (403, ValueError("bad json"))),
    ],
)
async def test_github_email_lookup_failure_does_not_create_account(
    db, monkeypatch, login, emails_route
):
    """A failed lookup must not mint a second user under the noreply address."""
    github_id = 808
    routes = {
        _GITHUB_USER_URL: (
            200,
            _profile(None, github_id=github_id, login=login, name="Retry"),
        ),
        _GITHUB_EMAILS_URL: emails_route,
    }
    _install_github(monkeypatch, routes)
    service = AuthService(db)

    with pytest.raises(HTTPException) as exc:
        await service.social_auth("github", _TOKEN, db)

    assert exc.value.status_code == 503
    expected = github_noreply_email(github_id, login)
    assert db.query(User).filter(User.email == expected).count() == 0


@pytest.mark.asyncio
async def test_github_noreply_sign_in_matches_the_account_it_created(db, monkeypatch):
    """A later noreply sign-in for the same login reuses that account."""
    github_id = 909
    login = "noreply-return"
    routes = {
        _GITHUB_USER_URL: (
            200,
            _profile(None, github_id=github_id, login=login, name="No Reply"),
        ),
        _GITHUB_EMAILS_URL: (
            403,
            {"message": "Resource not accessible by integration"},
        ),
    }
    _install_github(monkeypatch, routes)
    service = AuthService(db)

    created = await service.social_auth("github", _TOKEN, db)
    signed_in = await service.social_auth("github", _TOKEN, db)

    expected = github_noreply_email(github_id, login)
    assert created.email == expected
    assert signed_in.id == created.id
    assert db.query(User).filter(User.email == expected).count() == 1
    user = db.query(User).filter(User.email == expected).one()
    assert user.github_username == login
    assert user.github_id == str(github_id)
    assert user.is_verified is False
    _assert_no_removed_user_fields(user)


@pytest.mark.asyncio
async def test_github_noreply_does_not_open_a_preregistered_account(db, monkeypatch):
    """A password account on the predictable noreply address is not signed into."""
    github_id = 606
    login = "squatted"
    email = github_noreply_email(github_id, login)
    existing = User(
        email=email,
        full_name="Squatter",
        hashed_password="chosen-by-someone-else",
        is_active=True,
    )
    db.add(existing)
    db.commit()
    db.refresh(existing)
    routes = {
        _GITHUB_USER_URL: (
            200,
            _profile(None, github_id=github_id, login=login, name="Real User"),
        ),
        _GITHUB_EMAILS_URL: (200, []),
    }
    _install_github(monkeypatch, routes)
    service = AuthService(db)

    with pytest.raises(HTTPException) as exc:
        await service.social_auth("github", _TOKEN, db)

    assert exc.value.status_code == 409
    assert db.query(User).filter(User.email == email).count() == 1
    saved = db.query(User).filter(User.id == existing.id).one()
    assert saved.github_username is None
    assert saved.github_id is None
    assert (
        db.query(Subscription).filter(Subscription.user_id == existing.id).count() == 0
    )


@pytest.mark.asyncio
async def test_register_rejects_github_noreply_address(db):
    """Direct registration cannot claim an address GitHub sign-in would trust."""
    email = github_noreply_email(707, "registered-noreply")
    service = AuthService(db)

    with pytest.raises(HTTPException) as exc:
        await service.create_user(
            UserCreate(email=email, password="test-password-1"),
            db,
        )

    assert exc.value.status_code == 400
    assert db.query(User).filter(User.email == email).count() == 0


@pytest.mark.asyncio
async def test_github_private_email_returning_user_matches_existing_account(
    db, monkeypatch
):
    """A later private-email sign-in finds the account and does not duplicate it."""
    email = "returning-private@example.com"
    existing = User(
        email=email,
        full_name="Existing User",
        hashed_password="not-the-github-token",
        is_active=True,
    )
    db.add(existing)
    db.commit()
    db.refresh(existing)
    subscriptions_before = (
        db.query(Subscription).filter(Subscription.user_id == existing.id).count()
    )
    routes = {
        _GITHUB_USER_URL: (
            200,
            _profile(None, github_id=505, login="returning-user", name="Existing User"),
        ),
        _GITHUB_EMAILS_URL: (
            200,
            [{"email": email, "primary": True, "verified": True}],
        ),
    }
    _install_github(monkeypatch, routes)
    service = AuthService(db)

    signed_in = await service.social_auth("github", _TOKEN, db)
    signed_in_again = await service.social_auth("github", _TOKEN, db)

    assert signed_in.id == existing.id
    assert signed_in_again.id == existing.id
    assert signed_in.email == email
    assert db.query(User).filter(User.email == email).count() == 1
    noreply = github_noreply_email(505, "returning-user")
    assert db.query(User).filter(User.email == noreply).count() == 0
    assert (
        db.query(Subscription).filter(Subscription.user_id == existing.id).count()
        == subscriptions_before
    )
    user = db.query(User).filter(User.id == existing.id).one()
    assert user.github_id == "505"
    assert user.is_verified is False
    _assert_no_removed_user_fields(user)


@pytest.mark.asyncio
async def test_mixed_case_register_then_github_links_same_account(db, monkeypatch):
    """Register Public@Example.com, then GitHub Public@Example.com is that user."""
    service = AuthService(db)
    created = await service.create_user(
        UserCreate(
            email="Public@Example.com",
            password="test-password-1",
            full_name="Public",
        ),
        db,
    )
    stored = db.query(User).one()
    assert stored.email == "public@example.com"
    assert stored.is_verified is False
    assert created.id == stored.id

    routes = {
        _GITHUB_USER_URL: (
            200,
            _profile(
                "public@Example.com",
                github_id=101,
                login="public-user",
                name="Public User",
            ),
        )
    }
    _install_github(monkeypatch, routes)

    linked = await service.social_auth("github", _TOKEN, db)

    assert linked.id == created.id
    assert db.query(User).count() == 1
    saved = db.query(User).one()
    assert saved.email == "public@example.com"
    assert saved.github_id == "101"
    signed_in = await service.authenticate_user(
        "  PUBLIC@example.com  ", "test-password-1", db
    )
    assert signed_in is not None
    assert signed_in.id == created.id


@pytest.mark.asyncio
async def test_legacy_mixed_case_row_matches_login_and_github(db, monkeypatch):
    """A stored mixed-case address still matches login and GitHub sign-in."""
    password = "test-password-1"
    service = AuthService(db)
    existing = User(
        email="Public@Example.com",
        hashed_password=service.get_password_hash(password),
        is_active=True,
    )
    db.add(existing)
    db.commit()
    db.refresh(existing)

    signed_in = await service.authenticate_user("public@example.com", password, db)
    assert signed_in is not None
    assert signed_in.id == existing.id
    assert (
        await service.authenticate_user("PUBLIC@example.com", "wrong-password", db)
        is None
    )

    with pytest.raises(HTTPException) as duplicate:
        await service.create_user(
            UserCreate(email="PUBLIC@example.com", password=password),
            db,
        )
    assert duplicate.value.status_code == 400
    assert db.query(User).count() == 1

    routes = {
        _GITHUB_USER_URL: (
            200,
            _profile(
                "PUBLIC@EXAMPLE.COM",
                github_id=303,
                login="public-user",
                name="Public User",
            ),
        )
    }
    _install_github(monkeypatch, routes)
    linked = await service.social_auth("github", _TOKEN, db)

    assert linked.id == existing.id
    assert db.query(User).count() == 1
    saved = db.query(User).filter(User.id == existing.id).one()
    assert saved.email == "Public@Example.com"
    assert saved.github_id == "303"


@pytest.mark.asyncio
async def test_register_rejects_uppercase_github_noreply_address(db):
    """Noreply rejection stays a 400 when the domain and local part are uppercase."""
    email = github_noreply_email(707, "registered-noreply").upper()
    service = AuthService(db)

    with pytest.raises(HTTPException) as exc:
        await service.create_user(
            UserCreate(email=email, password="test-password-1"),
            db,
        )

    assert exc.value.status_code == 400
    assert db.query(User).count() == 0


@pytest.mark.asyncio
async def test_noreply_then_public_email_keeps_the_same_user(db, monkeypatch):
    """A later verified email for the same GitHub id does not open a second row."""
    github_id = 4242
    login = "later-public"
    _install_github(
        monkeypatch,
        {
            _GITHUB_USER_URL: (
                200,
                _profile(None, github_id=github_id, login=login, name="Later Public"),
            ),
            _GITHUB_EMAILS_URL: (200, []),
        },
    )
    service = AuthService(db)

    created = await service.social_auth("github", _TOKEN, db)

    assert is_github_noreply_email(created.email)
    assert created.is_verified is False
    stored = db.query(User).one()
    assert stored.github_id == str(github_id)
    assert stored.is_verified is False

    _install_github(
        monkeypatch,
        {
            _GITHUB_USER_URL: (
                200,
                _profile(
                    "Public@Example.com",
                    github_id=github_id,
                    login=login,
                    name="Later Public",
                ),
            )
        },
    )
    signed_in = await service.social_auth("github", _TOKEN, db)

    assert signed_in.id == created.id
    assert db.query(User).count() == 1
    assert db.query(User).filter(User.email == "public@example.com").count() == 0
    saved = db.query(User).one()
    assert saved.github_id == str(github_id)
    assert saved.is_verified is False
    assert is_github_noreply_email(saved.email)


@pytest.mark.asyncio
async def test_legacy_noreply_row_links_by_github_username(db, monkeypatch):
    """A pre-github_id noreply row is owned by github_username, then stores the id."""
    github_id = 5150
    login = "legacy-noreply"
    email = github_noreply_email(github_id, login)
    existing = User(
        email=email,
        full_name="Legacy",
        hashed_password="already-hashed",
        is_active=True,
        github_username=login,
    )
    db.add(existing)
    db.commit()
    db.refresh(existing)
    _install_github(
        monkeypatch,
        {
            _GITHUB_USER_URL: (
                200,
                _profile(None, github_id=github_id, login=login, name="Legacy"),
            ),
            _GITHUB_EMAILS_URL: (200, []),
        },
    )
    service = AuthService(db)

    signed_in = await service.social_auth("github", _TOKEN, db)

    assert signed_in.id == existing.id
    assert db.query(User).count() == 1
    saved = db.query(User).filter(User.id == existing.id).one()
    assert saved.github_id == str(github_id)
    assert saved.github_username == login


@pytest.mark.asyncio
async def test_github_id_conflict_returns_409(db, monkeypatch):
    """Email match does not take over an account linked to another GitHub id."""
    existing = User(
        email="public@example.com",
        full_name="Already Linked",
        hashed_password="not-used",
        is_active=True,
        github_id="111",
    )
    db.add(existing)
    db.commit()
    db.refresh(existing)
    _install_github(
        monkeypatch,
        {
            _GITHUB_USER_URL: (
                200,
                _profile(
                    "Public@Example.com",
                    github_id=222,
                    login="other-user",
                    name="Other",
                ),
            )
        },
    )
    service = AuthService(db)

    with pytest.raises(HTTPException) as exc:
        await service.social_auth("github", _TOKEN, db)

    assert exc.value.status_code == 409
    assert exc.value.detail == "Email is already linked to a different GitHub account"
    assert db.query(User).count() == 1
    saved = db.query(User).filter(User.id == existing.id).one()
    assert saved.github_id == "111"


@pytest.mark.asyncio
async def test_colliding_emails_are_not_merged(db, monkeypatch):
    """Two rows that differ only by case are not signed into or combined."""
    password = "test-password-1"
    service = AuthService(db)
    db.add_all(
        [
            User(
                email="Public@Example.com",
                hashed_password=service.get_password_hash(password),
                is_active=True,
            ),
            User(
                email="public@example.com",
                hashed_password=service.get_password_hash(password),
                is_active=True,
            ),
        ]
    )
    db.commit()
    assert await service.authenticate_user("public@example.com", password, db) is None

    _install_github(
        monkeypatch,
        {
            _GITHUB_USER_URL: (
                200,
                _profile(
                    "Public@Example.com",
                    github_id=777,
                    login="either",
                    name="Either",
                ),
            )
        },
    )
    with pytest.raises(HTTPException) as exc:
        await service.social_auth("github", _TOKEN, db)

    assert exc.value.status_code == 409
    assert exc.value.detail == "Email matches more than one account"
    rows = db.query(User).order_by(User.email).all()
    assert len(rows) == 2
    assert {row.github_id for row in rows} == {None}
    assert {row.email for row in rows} == {"Public@Example.com", "public@example.com"}


@pytest.mark.asyncio
async def test_padded_email_collision_does_not_use_only_the_unpadded_row(
    db, monkeypatch
):
    """A padded address left beside the canonical one is not signed into alone."""
    password = "test-password-1"
    service = AuthService(db)
    db.add_all(
        [
            User(
                email=" public@example.com ",
                hashed_password=service.get_password_hash(password),
                is_active=True,
            ),
            User(
                email="public@example.com",
                hashed_password=service.get_password_hash("other-password"),
                is_active=True,
            ),
            User(
                email="\tpublic@example.com\n",
                hashed_password=service.get_password_hash(password),
                is_active=True,
            ),
        ]
    )
    db.commit()

    assert await service.authenticate_user("public@example.com", password, db) is None
    assert (
        await service.authenticate_user("  PUBLIC@example.com  ", password, db) is None
    )
    _install_github(
        monkeypatch,
        {
            _GITHUB_USER_URL: (
                200,
                _profile(
                    "Public@Example.com",
                    github_id=778,
                    login="padded",
                    name="Padded",
                ),
            )
        },
    )
    with pytest.raises(HTTPException) as exc:
        await service.social_auth("github", _TOKEN, db)

    assert exc.value.status_code == 409
    assert exc.value.detail == "Email matches more than one account"
    rows = db.query(User).all()
    assert len(rows) == 3
    assert {row.github_id for row in rows} == {None}


@pytest.mark.asyncio
async def test_legacy_padded_email_matches_login_and_github(db, monkeypatch):
    """One padded legacy address matches the normalized login and GitHub email."""
    password = "test-password-1"
    service = AuthService(db)
    existing = User(
        email="  Public@Example.com  ",
        hashed_password=service.get_password_hash(password),
        is_active=True,
    )
    db.add(existing)
    db.commit()
    db.refresh(existing)

    signed_in = await service.authenticate_user("public@example.com", password, db)
    assert signed_in is not None
    assert signed_in.id == existing.id
    assert signed_in.email == "  Public@Example.com  "

    with pytest.raises(HTTPException) as duplicate:
        await service.create_user(
            UserCreate(email="PUBLIC@example.com", password=password),
            db,
        )
    assert duplicate.value.status_code == 400

    _install_github(
        monkeypatch,
        {
            _GITHUB_USER_URL: (
                200,
                _profile(
                    "Public@Example.com",
                    github_id=779,
                    login="padded-one",
                    name="Padded One",
                ),
            )
        },
    )
    linked = await service.social_auth("github", _TOKEN, db)

    assert linked.id == existing.id
    assert db.query(User).count() == 1
    saved = db.query(User).one()
    assert saved.email == "  Public@Example.com  "
    assert saved.github_id == "779"


@pytest.mark.asyncio
async def test_verify_email_persists_across_a_fresh_session(db):
    """verify_email writes is_verified, and a new session still sees it."""
    service = AuthService(db)
    created = await service.create_user(
        UserCreate(email="Verify@Example.com", password="test-password-1"),
        db,
    )
    assert created.is_verified is False
    stored = db.query(User).one()
    assert stored.email == "verify@example.com"
    assert stored.is_verified is False
    token = service.create_access_token(
        data={"sub": "Verify@Example.com"},
        expires_delta=timedelta(hours=1),
    )

    assert await service.verify_email(token, db) is True

    db.expire_all()
    reloaded = db.query(User).filter(User.id == stored.id).one()
    assert reloaded.is_verified is True
    fresh = sessionmaker(bind=db.get_bind())()
    try:
        again = fresh.query(User).filter(User.id == stored.id).one()
        assert again.is_verified is True
        assert again.email == "verify@example.com"
    finally:
        fresh.close()
