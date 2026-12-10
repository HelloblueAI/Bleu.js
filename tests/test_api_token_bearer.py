"""Bearer auth for API tokens created by POST /api/v1/tokens.

The CLI sends that key as ``Authorization: Bearer`` to ``GET /api/v1/models``
and the other inference routes. It does not list, create, or revoke tokens.
Revocation sets ``is_active`` to ``inactive``. New tokens store
``expires_at``. NULL ``expires_at`` is a legacy row and stays valid.
Expired and wrongly signed JWTs stay rejected. Inactive users are rejected
for both credential types.
"""

import uuid
from datetime import datetime, timedelta, timezone

import jwt
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from src.config.settings import Settings
from src.config.settings import settings as app_settings
from src.models.subscription import APIToken
from src.models.user import User
from src.services.auth_service import ALGORITHM, SECRET_KEY, AuthService


def _register_and_login(client: TestClient) -> dict:
    email = f"api-token-{uuid.uuid4().hex[:8]}@example.com"
    password = "test-password-1"
    created = client.post(
        "/api/v1/register",
        json={"email": email, "password": password, "full_name": "API Token User"},
    )
    assert created.status_code == 200, created.text
    login = client.post(
        "/api/v1/token",
        data={"username": email, "password": password},
    )
    assert login.status_code == 200, login.text
    access_token = login.json()["access_token"]
    return {
        "email": email,
        "password": password,
        "user_id": created.json()["id"],
        "jwt": access_token,
        "jwt_headers": {"Authorization": f"Bearer {access_token}"},
    }


def _mint_api_token(client: TestClient, jwt_headers: dict) -> dict:
    minted = client.post(
        "/api/v1/tokens",
        json={"name": "cli"},
        headers=jwt_headers,
    )
    assert minted.status_code == 200, minted.text
    body = minted.json()
    raw = body["token"]
    return {
        "id": body["id"],
        "token": raw,
        "headers": {"Authorization": f"Bearer {raw}"},
    }


def test_api_token_on_me_returns_that_user(client: TestClient):
    """An active API token is accepted on GET /api/v1/me for its owner."""
    account = _register_and_login(client)
    api_token = _mint_api_token(client, account["jwt_headers"])

    me = client.get("/api/v1/me", headers=api_token["headers"])
    assert me.status_code == 200, me.text
    body = me.json()
    assert body["id"] == account["user_id"]
    assert body["email"] == account["email"]


def test_api_token_on_models_returns_200(client: TestClient):
    """An active API token is accepted on GET /api/v1/models."""
    account = _register_and_login(client)
    api_token = _mint_api_token(client, account["jwt_headers"])

    models = client.get("/api/v1/models", headers=api_token["headers"])
    assert models.status_code == 200, models.text
    assert models.json()["models"]


def test_revoked_api_token_is_401(client: TestClient):
    """A revoked API token is rejected on /me and /models."""
    account = _register_and_login(client)
    api_token = _mint_api_token(client, account["jwt_headers"])
    revoked = client.post(
        f"/api/v1/tokens/{api_token['id']}/revoke",
        headers=account["jwt_headers"],
    )
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["is_active"] == "inactive"

    me = client.get("/api/v1/me", headers=api_token["headers"])
    models = client.get("/api/v1/models", headers=api_token["headers"])
    assert me.status_code == 401, me.text
    assert models.status_code == 401, models.text


def test_invalid_api_token_is_401(client: TestClient):
    """Garbage and unknown bleujs_ bearers are rejected."""
    for raw in ("not-a-real-token", "bleujs_not_a_stored_token"):
        headers = {"Authorization": f"Bearer {raw}"}
        me = client.get("/api/v1/me", headers=headers)
        models = client.get("/api/v1/models", headers=headers)
        assert me.status_code == 401, me.text
        assert models.status_code == 401, models.text


def test_jwt_still_authenticates_me_and_models(client: TestClient):
    """Login JWTs still work on /me and /models, including after an API token exists."""
    account = _register_and_login(client)
    _mint_api_token(client, account["jwt_headers"])

    me = client.get("/api/v1/me", headers=account["jwt_headers"])
    assert me.status_code == 200, me.text
    assert me.json()["id"] == account["user_id"]
    assert me.json()["email"] == account["email"]

    models = client.get("/api/v1/models", headers=account["jwt_headers"])
    assert models.status_code == 200, models.text
    assert models.json()["models"]


def test_expired_and_bad_signature_jwt_still_401(client: TestClient):
    """Expiry and signature checks on JWTs are unchanged."""
    account = _register_and_login(client)
    expired = AuthService().create_access_token(
        {"sub": account["user_id"]},
        expires_delta=timedelta(minutes=-5),
    )
    forged = jwt.encode(
        {"sub": account["user_id"]},
        "not-the-server-secret-and-long-enough",
        algorithm=ALGORITHM,
    )
    # A compact JWT signed with the server secret but a swapped payload fails
    # verification. Build one the same way PyJWT would, then break the signature.
    signed = jwt.encode(
        {"sub": account["user_id"]},
        SECRET_KEY,
        algorithm=ALGORITHM,
    )
    header, payload, signature = signed.split(".")
    tampered = f"{header}.{payload}.{signature[:-4]}xxxx"

    for raw in (expired, forged, tampered):
        headers = {"Authorization": f"Bearer {raw}"}
        me = client.get("/api/v1/me", headers=headers)
        models = client.get("/api/v1/models", headers=headers)
        assert me.status_code == 401, me.text
        assert models.status_code == 401, models.text


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _assert_about_days(raw: str, days: int, started: datetime) -> None:
    expires = _as_utc(datetime.fromisoformat(raw))
    delta = expires - started
    assert (
        timedelta(days=days) - timedelta(seconds=5)
        <= delta
        <= timedelta(days=days, minutes=2)
    )


def _token_ids(client: TestClient, headers: dict) -> set[str]:
    listed = client.get("/api/v1/tokens", headers=headers)
    assert listed.status_code == 200, listed.text
    return {row["id"] for row in listed.json()}


def test_api_token_expire_days_defaults_to_90():
    """The setting matches the login-token style and defaults to 90 days."""
    assert Settings.model_fields["API_TOKEN_EXPIRE_DAYS"].default == 90


def test_inactive_user_rejected_for_jwt_and_api_token(client: TestClient, db: Session):
    """A deactivated account cannot log in or call /me or /models."""
    account = _register_and_login(client)
    api_token = _mint_api_token(client, account["jwt_headers"])
    refresh = AuthService().create_refresh_token({"sub": account["user_id"]})
    active_refresh = client.post("/api/v1/refresh", params={"token": refresh})
    assert active_refresh.status_code == 200, active_refresh.text
    assert active_refresh.json()["token_type"] == "bearer"

    user = db.query(User).filter(User.id == account["user_id"]).one()
    user.is_active = False
    db.commit()

    wrong = client.post(
        "/api/v1/token",
        data={"username": account["email"], "password": "not-the-password"},
    )
    assert wrong.status_code == 401, wrong.text
    assert wrong.json()["detail"] == "Incorrect username or password"

    login = client.post(
        "/api/v1/token",
        data={"username": account["email"], "password": account["password"]},
    )
    assert login.status_code == 401, login.text
    assert login.json()["detail"] == "Inactive user"
    assert "access_token" not in login.json()

    refreshed = client.post("/api/v1/refresh", params={"token": refresh})
    assert refreshed.status_code == 401, refreshed.text
    assert refreshed.json()["detail"] == "Inactive user"

    for headers in (account["jwt_headers"], api_token["headers"]):
        me = client.get("/api/v1/me", headers=headers)
        models = client.get("/api/v1/models", headers=headers)
        assert me.status_code == 401, me.text
        assert models.status_code == 401, models.text
        assert me.json()["detail"] == "Inactive user"
        assert models.json()["detail"] == "Inactive user"


def test_api_token_expiry_future_legacy_null_and_past(client: TestClient, db: Session):
    """Future and NULL tokens work. A past expires_at is 401 on /me and /models."""
    account = _register_and_login(client)
    api_token = _mint_api_token(client, account["jwt_headers"])
    created = client.get("/api/v1/tokens", headers=account["jwt_headers"])
    assert created.status_code == 200, created.text
    assert created.json()[0]["expires_at"]

    row = db.query(APIToken).filter(APIToken.id == api_token["id"]).one()
    row.expires_at = datetime.now(timezone.utc) + timedelta(days=2)
    db.commit()
    me = client.get("/api/v1/me", headers=api_token["headers"])
    models = client.get("/api/v1/models", headers=api_token["headers"])
    assert me.status_code == 200, me.text
    assert models.status_code == 200, models.text

    row = db.query(APIToken).filter(APIToken.id == api_token["id"]).one()
    row.expires_at = None
    db.commit()
    me = client.get("/api/v1/me", headers=api_token["headers"])
    models = client.get("/api/v1/models", headers=api_token["headers"])
    assert me.status_code == 200, me.text
    assert models.status_code == 200, models.text

    row = db.query(APIToken).filter(APIToken.id == api_token["id"]).one()
    row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db.commit()
    me = client.get("/api/v1/me", headers=api_token["headers"])
    models = client.get("/api/v1/models", headers=api_token["headers"])
    assert me.status_code == 401, me.text
    assert models.status_code == 401, models.text
    assert me.json()["detail"] == "Token has expired"
    assert models.json()["detail"] == "Token has expired"


def test_api_token_ttl_setting_and_requested_expiry(client: TestClient, monkeypatch):
    """The TTL setting is the default and the cap. Shorter requests are kept."""
    monkeypatch.setattr(app_settings, "API_TOKEN_EXPIRE_DAYS", 12)
    account = _register_and_login(client)
    before = datetime.now(timezone.utc)
    minted = client.post(
        "/api/v1/tokens",
        json={"name": "default-ttl"},
        headers=account["jwt_headers"],
    )
    assert minted.status_code == 200, minted.text
    _assert_about_days(minted.json()["expires_at"], 12, before)

    before = datetime.now(timezone.utc)
    shorter = client.post(
        "/api/v1/tokens",
        json={"name": "short", "expires_in_days": 3},
        headers=account["jwt_headers"],
    )
    assert shorter.status_code == 200, shorter.text
    _assert_about_days(shorter.json()["expires_at"], 3, before)
    short_headers = {"Authorization": f"Bearer {shorter.json()['token']}"}
    assert client.get("/api/v1/me", headers=short_headers).status_code == 200

    existing = _token_ids(client, account["jwt_headers"])
    over = client.post(
        "/api/v1/tokens",
        json={"name": "too-long", "expires_in_days": 13},
        headers=account["jwt_headers"],
    )
    zero = client.post(
        "/api/v1/tokens",
        json={"name": "zero", "expires_in_days": 0},
        headers=account["jwt_headers"],
    )
    assert over.status_code == 400, over.text
    assert "cannot exceed 12" in over.json()["detail"]
    assert zero.status_code == 400, zero.text
    assert zero.json()["detail"] == "expires_in_days must be a positive integer"
    assert _token_ids(client, account["jwt_headers"]) == existing


def test_api_token_cannot_list_create_or_revoke_other_tokens(client: TestClient):
    """API tokens cannot list, mint, or revoke a different token.

    A login JWT can. The token in use can still revoke itself. The CLI only
    sends the key to inference routes, so this does not change those calls.
    """
    account = _register_and_login(client)
    api_token = _mint_api_token(client, account["jwt_headers"])
    other = _mint_api_token(client, account["jwt_headers"])
    before = _token_ids(client, account["jwt_headers"])

    listed = client.get("/api/v1/tokens", headers=api_token["headers"])
    assert listed.status_code == 403, listed.text
    assert listed.json()["detail"] == (
        "Listing API tokens requires a login session. "
        "API tokens cannot manage credentials."
    )

    created = client.post(
        "/api/v1/tokens",
        json={"name": "from-api-token"},
        headers=api_token["headers"],
    )
    assert created.status_code == 403, created.text
    assert "login session" in created.json()["detail"]
    assert _token_ids(client, account["jwt_headers"]) == before

    rotated = client.post(
        f"/api/v1/tokens/{other['id']}/rotate",
        headers=api_token["headers"],
    )
    assert rotated.status_code == 403, rotated.text

    denied = client.post(
        f"/api/v1/tokens/{other['id']}/revoke",
        headers=api_token["headers"],
    )
    assert denied.status_code == 403, denied.text
    assert "login session" in denied.json()["detail"]
    assert client.get("/api/v1/me", headers=other["headers"]).status_code == 200

    jwt_created = client.post(
        "/api/v1/tokens",
        json={"name": "from-jwt"},
        headers=account["jwt_headers"],
    )
    assert jwt_created.status_code == 200, jwt_created.text
    assert jwt_created.json()["expires_at"]

    self_revoked = client.post(
        f"/api/v1/tokens/{api_token['id']}/revoke",
        headers=api_token["headers"],
    )
    assert self_revoked.status_code == 200, self_revoked.text
    assert self_revoked.json()["is_active"] == "inactive"
    assert client.get("/api/v1/me", headers=api_token["headers"]).status_code == 401


def test_jwt_lists_tokens_api_token_does_not(client: TestClient):
    """GET /api/v1/tokens requires the same login session as create and rotate."""
    account = _register_and_login(client)
    api_token = _mint_api_token(client, account["jwt_headers"])

    listed = client.get("/api/v1/tokens", headers=account["jwt_headers"])
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert len(body) == 1
    assert body[0]["id"] == api_token["id"]
    assert "token" not in body[0]
    assert body[0]["token_prefix"]

    denied = client.get("/api/v1/tokens", headers=api_token["headers"])
    assert denied.status_code == 403, denied.text
    assert denied.json()["detail"] == (
        "Listing API tokens requires a login session. "
        "API tokens cannot manage credentials."
    )
    assert client.get("/api/v1/me", headers=api_token["headers"]).status_code == 200


def test_expires_in_days_rejects_coercion_and_keeps_cap(
    client: TestClient, db: Session
):
    """Strict ints from 1 through the 90-day cap work. Coerced values do not.

    Omitted and null use API_TOKEN_EXPIRE_DAYS. Bool, numeric strings, floats,
    and non-numeric strings are HTTP 400 and insert no row. 0, -5, and 91
    stay 400. A missing name is still 422.
    """
    assert app_settings.API_TOKEN_EXPIRE_DAYS == 90
    account = _register_and_login(client)

    before = datetime.now(timezone.utc)
    omitted = client.post(
        "/api/v1/tokens",
        json={"name": "omitted"},
        headers=account["jwt_headers"],
    )
    assert omitted.status_code == 200, omitted.text
    _assert_about_days(omitted.json()["expires_at"], 90, before)

    before = datetime.now(timezone.utc)
    explicit_null = client.post(
        "/api/v1/tokens",
        json={"name": "null-days", "expires_in_days": None},
        headers=account["jwt_headers"],
    )
    assert explicit_null.status_code == 200, explicit_null.text
    _assert_about_days(explicit_null.json()["expires_at"], 90, before)

    before = datetime.now(timezone.utc)
    at_cap = client.post(
        "/api/v1/tokens",
        json={"name": "cap", "expires_in_days": 90},
        headers=account["jwt_headers"],
    )
    assert at_cap.status_code == 200, at_cap.text
    _assert_about_days(at_cap.json()["expires_at"], 90, before)

    before = datetime.now(timezone.utc)
    one_day = client.post(
        "/api/v1/tokens",
        json={"name": "one-day", "expires_in_days": 1},
        headers=account["jwt_headers"],
    )
    assert one_day.status_code == 200, one_day.text
    _assert_about_days(one_day.json()["expires_at"], 1, before)

    existing = _token_ids(client, account["jwt_headers"])
    stored = db.query(APIToken).filter(APIToken.user_id == account["user_id"]).count()
    rejected = (
        ({"name": "bool", "expires_in_days": True}, "positive integer"),
        ({"name": "numeric-str", "expires_in_days": "7"}, "positive integer"),
        ({"name": "float", "expires_in_days": 1.5}, "positive integer"),
        ({"name": "text", "expires_in_days": "abc"}, "positive integer"),
        ({"name": "zero", "expires_in_days": 0}, "positive integer"),
        ({"name": "negative", "expires_in_days": -5}, "positive integer"),
        ({"name": "over-cap", "expires_in_days": 91}, "cannot exceed 90"),
    )
    for payload, detail in rejected:
        response = client.post(
            "/api/v1/tokens",
            json=payload,
            headers=account["jwt_headers"],
        )
        assert response.status_code == 400, response.text
        assert detail in response.json()["detail"]
    assert _token_ids(client, account["jwt_headers"]) == existing
    assert (
        db.query(APIToken).filter(APIToken.user_id == account["user_id"]).count()
        == stored
    )

    missing_name = client.post(
        "/api/v1/tokens",
        json={"expires_in_days": 7},
        headers=account["jwt_headers"],
    )
    assert missing_name.status_code == 422, missing_name.text
