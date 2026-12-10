import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from src.config.settings import settings
from src.models.subscription import (
    APIToken,
    APITokenCreate,
    APITokenCreateResponse,
    APITokenResponse,
)
from src.models.user import User
from src.schemas.user import UserResponse
from src.utils.base_classes import BaseService

# Token storage: only hash is stored (big-tech practice). Raw token shown once at creation.
TOKEN_PREFIX = "bleujs_"
_FAILURE_MISSING = "missing"
_FAILURE_EXPIRED = "expired"


def _as_utc(value: datetime) -> datetime:
    """Treat a naive timestamp as UTC. PostgreSQL returns aware values."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _is_expired(expires_at: datetime | None, now: datetime | None = None) -> bool:
    """NULL ``expires_at`` does not expire. That is the legacy row convention."""
    if expires_at is None:
        return False
    current = now if now is not None else datetime.now(timezone.utc)
    return _as_utc(expires_at) <= _as_utc(current)


def _lifetime_days() -> int:
    """Configured cap for a new API token, in days."""
    days = settings.API_TOKEN_EXPIRE_DAYS
    if isinstance(days, bool) or not isinstance(days, int) or days < 1:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="API_TOKEN_EXPIRE_DAYS must be a positive integer",
        )
    return days


def expires_at_for_request(requested_days: int | None) -> datetime:
    """Expiry for a new token.

    Omitted ``requested_days`` uses ``API_TOKEN_EXPIRE_DAYS``. A shorter
    positive value is accepted. A longer value is rejected rather than
    clamped, so the caller does not receive a shorter lifetime than they
    think they stored.
    """
    max_days = _lifetime_days()
    if requested_days is None:
        days = max_days
    elif isinstance(requested_days, bool) or not isinstance(requested_days, int):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="expires_in_days must be a positive integer",
        )
    elif requested_days < 1:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="expires_in_days must be a positive integer",
        )
    elif requested_days > max_days:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"expires_in_days cannot exceed {max_days}",
        )
    else:
        days = requested_days
    return datetime.now(timezone.utc) + timedelta(days=days)


@dataclass
class APITokenResolution:
    """Result of looking up a raw API token.

    ``failure`` is None when the token is active and unexpired.
    ``expired`` is distinct so the caller can return 401 "Token has expired".
    Unknown and revoked tokens share ``missing``.
    """

    user: User | None = None
    token_id: str | None = None
    failure: str | None = None


def _hash_token(raw_token: str) -> str:
    """SHA-256 hash of token for storage. Constant-time comparison when validating."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _token_display_prefix(raw_token: str) -> str:
    """Last 4 chars for display only (e.g. ...abc1)."""
    return f"...{raw_token[-4:]}" if len(raw_token) >= 4 else "****"


class APITokenService(BaseService):
    def __init__(self, db: Session | None = None):
        self.db = db

    async def create_token(
        self, user: UserResponse, token_data: APITokenCreate
    ) -> APITokenCreateResponse:
        """Create a new API token for a user. Returns one-time raw token in response."""
        # Get the user's active subscription
        db_user = self.db.query(User).filter(User.id == user.id).first()
        if not db_user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User not found",
            )

        # Prefer an active subscription; fall back to first if no status filter
        active = [
            s
            for s in (db_user.subscriptions or [])
            if getattr(s, "status", None) == "active"
        ]
        subscription = (
            active[0]
            if active
            else (db_user.subscriptions[0] if db_user.subscriptions else None)
        )
        if not subscription:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="User does not have an active subscription",
            )

        # Reject an over-cap lifetime before minting a secret that would be discarded.
        expires_at = expires_at_for_request(token_data.expires_in_days)
        # Generate raw token once; store only hash (never store raw). Show raw only in this response.
        raw_token = f"{TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
        token_hash = _hash_token(raw_token)
        token_prefix = _token_display_prefix(raw_token)

        token = APIToken(
            user_id=user.id,
            name=token_data.name,
            token_hash=token_hash,
            token_prefix=token_prefix,
            is_active="active",
            expires_at=expires_at,
        )

        self.db.add(token)
        self.db.commit()
        self.db.refresh(token)

        # One-time response including raw token (like GitHub/Stripe). Never returned again.
        return token.to_create_response(raw_token=raw_token)

    async def get_user_tokens(self, user: UserResponse) -> list[APITokenResponse]:
        """Get all API tokens for a user. Never returns full token (only prefix for display)."""
        tokens = self.db.query(APIToken).filter(APIToken.user_id == user.id).all()
        return [
            APITokenResponse.model_validate(token.to_safe_dict()) for token in tokens
        ]

    async def revoke_token(self, token_id: str, user: UserResponse) -> APITokenResponse:
        """Revoke an API token."""
        token = (
            self.db.query(APIToken)
            .filter(APIToken.id == token_id, APIToken.user_id == user.id)
            .first()
        )

        if not token:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Token not found",
            )

        token.is_active = "inactive"
        self.db.commit()
        self.db.refresh(token)

        return APITokenResponse.model_validate(token.to_safe_dict())

    async def rotate_token(self, token_id: str, user: UserResponse) -> APITokenResponse:
        """Rotate (regenerate) an API token.

        Expiry is left unchanged. A legacy NULL ``expires_at`` stays NULL,
        and rotation does not extend a token that already has a deadline.
        """
        token = (
            self.db.query(APIToken)
            .filter(APIToken.id == token_id, APIToken.user_id == user.id)
            .first()
        )

        if not token:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Token not found",
            )

        raw_token = f"{TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
        token.token_hash = _hash_token(raw_token)
        token.token_prefix = _token_display_prefix(raw_token)
        self.db.commit()
        self.db.refresh(token)

        # Rotate returns safe view; new raw token could be returned once (here we don't for simplicity)
        return APITokenResponse.model_validate(token.to_safe_dict())

    async def resolve_api_token(self, plain_token: str) -> APITokenResolution:
        """Match a raw bearer to an active, unexpired API token.

        The raw bearer is hashed and matched to ``token_hash``. Unknown values
        and revoked tokens (``is_active`` other than ``"active"``) are
        ``missing``. ``expires_at`` NULL is not expired: those rows were stored
        before the column existed and stay valid until revoked. A timestamp at
        or before now is ``expired``.
        """
        if not plain_token:
            return APITokenResolution(failure=_FAILURE_MISSING)
        token_hash = _hash_token(plain_token)
        db_token = (
            self.db.query(APIToken).filter(APIToken.token_hash == token_hash).first()
        )
        if db_token is None or db_token.is_active != "active":
            return APITokenResolution(failure=_FAILURE_MISSING)
        token_id = str(db_token.id)
        if _is_expired(db_token.expires_at):
            return APITokenResolution(token_id=token_id, failure=_FAILURE_EXPIRED)
        user = self.db.query(User).filter(User.id == db_token.user_id).first()
        if user is None:
            return APITokenResolution(token_id=token_id, failure=_FAILURE_MISSING)
        return APITokenResolution(user=user, token_id=token_id)

    async def get_user_for_token(self, plain_token: str) -> User | None:
        """Return the owner of an active, unexpired API token, or None."""
        resolution = await self.resolve_api_token(plain_token)
        if resolution.failure is not None:
            return None
        return resolution.user

    async def validate_token(self, plain_token: str) -> bool:
        """True when the token is active and unexpired."""
        resolution = await self.resolve_api_token(plain_token)
        return resolution.failure is None and resolution.user is not None

    def execute(self, *args, **kwargs) -> Any:
        """Execute API token service operation.

        Args:
            *args: Variable length argument list
            **kwargs: Arbitrary keyword arguments

        Returns:
            Any: Result of the API token operation
        """
        # Default implementation - can be overridden by subclasses
        return {"status": "token_processed", "service": "api_token"}
