"""GitHub social sign-in when the profile email is private.

HTTP calls are mocked. These tests do not reach api.github.com.
"""

import sys
from datetime import timedelta

import httpx
import pytest
from fastapi import HTTPException

from src.models.subscription import Subscription, SubscriptionPlan
from src.models.user import User
from src.schemas.user import UserCreate
from src.services.auth_service import (
    _GITHUB_EMAILS_URL,
    _GITHUB_USER_URL,
    AuthService,
    github_noreply_email,
)

_REMOVED_USER_FIELDS = ("plan", "is_verified", "trial_end_date")
_TOKEN = "github-token"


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
    _assert_no_removed_user_fields(user)
