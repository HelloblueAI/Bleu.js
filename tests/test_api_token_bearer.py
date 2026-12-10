"""Bearer auth for API tokens created by POST /api/v1/tokens.

The CLI sends that key as ``Authorization: Bearer`` to ``GET /api/v1/models``.
Stored API tokens have no expiry column; revocation sets ``is_active`` to
``inactive``. Expired and wrongly signed JWTs stay rejected.
"""

import uuid
from datetime import timedelta

import jwt
from fastapi.testclient import TestClient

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
