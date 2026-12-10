"""The unused module-level ``get_current_user`` still rejects inactive accounts."""

import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from src.middleware.auth import create_access_token, get_current_user
from src.models.user import User


def test_legacy_get_current_user_rejects_inactive_user(db: Session):
    """An inactive account is 401 Inactive user with a Bearer challenge."""
    user = User(
        id=str(uuid.uuid4()),
        email=f"legacy-auth-{uuid.uuid4().hex[:8]}@example.com",
        hashed_password="hashed_password",
        full_name="Legacy Auth User",
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    token = create_access_token({"sub": str(user.id)})
    current = get_current_user(token=token, db=db)
    assert current.id == user.id
    assert current.is_active is True

    user.is_active = False
    db.commit()
    db.refresh(user)

    with pytest.raises(HTTPException) as exc_info:
        get_current_user(token=token, db=db)
    assert exc_info.value.status_code == 401
    assert exc_info.value.detail == "Inactive user"
    assert exc_info.value.headers == {"WWW-Authenticate": "Bearer"}
