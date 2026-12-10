"""Subscription model."""

import uuid
from datetime import datetime
from enum import Enum

from fastapi import HTTPException, status
from pydantic import BaseModel, ConfigDict, field_validator
from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import relationship

from src.models.base import Base


class PlanType(str, Enum):
    """Subscription plan types."""

    COR_E = "cor-e"
    ENTERPRISE = "enterprise"


class SubscriptionStatus(str, Enum):
    """Subscription status types."""

    ACTIVE = "active"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    PENDING = "pending"


class APIToken(Base):
    """API Token model."""

    __tablename__ = "api_tokens"
    __table_args__ = {"extend_existing": True}

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String(36), ForeignKey("users.id"), nullable=False)
    name = Column(String(255), nullable=False)
    token_hash = Column(
        String(255), nullable=False, unique=True
    )  # SHA-256 of raw token
    token_prefix = Column(String(20), nullable=True)  # e.g. "...abc1" for display only
    is_active = Column(String(10), default="active")
    # NULL means the row predates expiry and does not expire on its own.
    # New tokens always store a timezone-aware timestamp.
    expires_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships
    user = relationship("src.models.user.User", back_populates="api_tokens")

    def __repr__(self):
        return f"<APIToken(id={self.id}, name='{self.name}', user_id={self.user_id})>"

    def to_dict(self):
        """Full dict (avoid in API responses; use to_safe_dict or to_create_response)."""
        return {
            "id": str(self.id),
            "user_id": str(self.user_id),
            "name": self.name,
            "token_hash": self.token_hash,
            "token_prefix": self.token_prefix or "****",
            "is_active": self.is_active,
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }

    def to_safe_dict(self):
        """For list/revoke/rotate: never include secret."""
        return {
            "id": str(self.id),
            "user_id": str(self.user_id),
            "name": self.name,
            "token_prefix": self.token_prefix or "****",
            "is_active": self.is_active,
            "expires_at": self.expires_at,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    def to_create_response(self, raw_token: str):
        """One-time create response including raw token."""
        return APITokenCreateResponse(
            id=str(self.id),
            user_id=str(self.user_id),
            name=self.name,
            token=raw_token,
            token_prefix=self.token_prefix or "****",
            is_active=self.is_active,
            expires_at=self.expires_at,
            created_at=self.created_at,
            updated_at=self.updated_at,
        )


class SubscriptionPlan(Base):
    """Subscription plan model."""

    __tablename__ = "subscription_plans"
    __table_args__ = {"extend_existing": True}

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String(255), nullable=False)
    plan_type = Column(String(50), nullable=False)
    price = Column(Integer, nullable=False)  # Price in cents
    api_calls_limit = Column(Integer, nullable=False)
    features = Column(Text, nullable=True)  # JSON string of features
    is_active = Column(String(10), default="active")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships
    subscriptions = relationship(
        "src.models.subscription.Subscription", back_populates="plan"
    )

    def __repr__(self):
        return (
            f"<SubscriptionPlan(id={self.id}, name='{self.name}', "
            f"plan_type='{self.plan_type}')>"
        )


class Subscription(Base):
    """Subscription model."""

    __tablename__ = "subscriptions"
    __table_args__ = {"extend_existing": True}

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String(36), ForeignKey("users.id"), nullable=False)
    plan_id = Column(String(36), ForeignKey("subscription_plans.id"), nullable=False)
    status = Column(String(50), default="active")
    start_date = Column(DateTime, default=datetime.utcnow)
    end_date = Column(DateTime, nullable=True)
    api_calls_used = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships
    user = relationship("src.models.user.User", back_populates="subscriptions")
    plan = relationship(
        "src.models.subscription.SubscriptionPlan", back_populates="subscriptions"
    )

    def __repr__(self):
        return (
            f"<Subscription(id={self.id}, user_id={self.user_id}, "
            f"status='{self.status}')>"
        )

    # Aliases for APIService/dashboard (expect current_period_*, api_calls_limit, rate_limit, plan_type)
    @property
    def current_period_start(self):
        return self.start_date

    @property
    def current_period_end(self):
        return self.end_date

    @property
    def api_calls_limit(self):
        return self.plan.api_calls_limit if self.plan else 0

    @property
    def rate_limit(self):
        return getattr(self.plan, "rate_limit", None) or 100

    @property
    def plan_type(self):
        return self.plan.plan_type if self.plan else None

    def to_dict(self):
        """Convert subscription to dictionary."""
        return {
            "id": str(self.id),
            "user_id": str(self.user_id),
            "plan_id": str(self.plan_id),
            "status": self.status,
            "start_date": self.start_date.isoformat() if self.start_date else None,
            "end_date": self.end_date.isoformat() if self.end_date else None,
            "api_calls_used": self.api_calls_used,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


# Pydantic models for API
class APITokenBase(BaseModel):
    """Base API token model."""

    name: str

    model_config = ConfigDict(from_attributes=True)


_EXPIRES_IN_DAYS_TYPE_DETAIL = "expires_in_days must be a positive integer"


class APITokenCreate(APITokenBase):
    """API token creation model.

    ``expires_in_days`` overrides ``API_TOKEN_EXPIRE_DAYS`` when it is shorter.
    A longer value is rejected. Omitted values use the setting. New tokens
    always store ``expires_at``; null is reserved for rows created before the
    column existed.

    The field is a strict integer. JSON ``true``, numeric strings, and floats
    are rejected here with HTTP 400 so Pydantic cannot coerce them into an
    int before the service applies the 1..cap range check.
    """

    expires_in_days: int | None = None

    @field_validator("expires_in_days", mode="before")
    @classmethod
    def expires_in_days_must_be_strict_int(cls, value: object) -> int | None:
        """Keep only a real int or null. ``bool`` is an ``int`` subclass."""
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=_EXPIRES_IN_DAYS_TYPE_DETAIL,
            )
        return value


class APITokenUpdate(BaseModel):
    """API token update model."""

    name: str | None = None
    is_active: str | None = None

    model_config = ConfigDict(from_attributes=True)


class APITokenResponse(APITokenBase):
    """API token list/revoke/rotate response. Never includes full token (only token_prefix)."""

    id: str
    user_id: str
    token_prefix: str
    is_active: str
    expires_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class APITokenCreateResponse(APITokenBase):
    """Returned only once when creating a token. Includes raw token; save it, it won't be shown again."""

    id: str
    user_id: str
    token: str
    token_prefix: str
    is_active: str
    expires_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class SubscriptionPlanBase(BaseModel):
    """Base subscription plan model."""

    name: str
    plan_type: PlanType
    price: int
    api_calls_limit: int
    features: str | None = None

    model_config = ConfigDict(from_attributes=True)


class SubscriptionPlanCreate(SubscriptionPlanBase):
    """Subscription plan creation model."""

    pass


class SubscriptionPlanUpdate(BaseModel):
    """Subscription plan update model."""

    name: str | None = None
    plan_type: PlanType | None = None
    price: int | None = None
    api_calls_limit: int | None = None
    features: str | None = None
    is_active: str | None = None

    model_config = ConfigDict(from_attributes=True)


class SubscriptionPlanResponse(SubscriptionPlanBase):
    """Subscription plan response model."""

    id: str
    is_active: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class SubscriptionBase(BaseModel):
    """Base subscription model."""

    user_id: str
    plan_id: str
    status: SubscriptionStatus
    start_date: datetime
    end_date: datetime | None = None
    api_calls_used: int = 0

    model_config = ConfigDict(from_attributes=True)


class SubscriptionCreate(SubscriptionBase):
    """Subscription creation model."""

    pass


class SubscriptionUpdate(BaseModel):
    """Subscription update model."""

    plan_id: str | None = None
    status: SubscriptionStatus | None = None
    end_date: datetime | None = None
    api_calls_used: int | None = None

    model_config = ConfigDict(from_attributes=True)


class SubscriptionResponse(SubscriptionBase):
    """Subscription response model."""

    id: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)
