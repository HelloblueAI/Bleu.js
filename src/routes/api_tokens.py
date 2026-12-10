from typing import List

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from src.database import get_db
from src.models.subscription import (
    APITokenCreate,
    APITokenCreateResponse,
    APITokenResponse,
)
from src.services.api_token_service import APITokenService
from src.services.auth_service import (
    AuthContext,
    get_auth_context_dep,
    require_jwt_session,
)

router = APIRouter()

_REVOKE_OTHER_DENIED = (
    "Revoking another API token requires a login session. "
    "API tokens can revoke only themselves."
)


def get_token_service(db: Session = Depends(get_db)) -> APITokenService:
    return APITokenService(db)


@router.post("/tokens", response_model=APITokenCreateResponse)
async def create_token(
    token_data: APITokenCreate,
    ctx: AuthContext = Depends(require_jwt_session("Creating API tokens")),
    token_service: APITokenService = Depends(get_token_service),
    db: Session = Depends(get_db),
) -> APITokenCreateResponse:
    """Create a new API token. The raw token is returned only once; store it securely.

    An API token cannot call this route. The CLI and SDK authenticate API
    calls with a token; they do not create tokens.
    """
    result = await token_service.create_token(ctx.user, token_data)
    db.commit()
    return result


@router.get("/tokens", response_model=List[APITokenResponse])
async def get_tokens(
    ctx: AuthContext = Depends(require_jwt_session("Listing API tokens")),
    token_service: APITokenService = Depends(get_token_service),
) -> List[APITokenResponse]:
    """Get all API tokens for the current user.

    An API token cannot call this route. Listing credential metadata requires
    a login session, the same rule as creating or rotating a token.
    """
    return await token_service.get_user_tokens(ctx.user)


@router.post("/tokens/{token_id}/revoke", response_model=APITokenResponse)
async def revoke_token(
    token_id: str,
    ctx: AuthContext = Depends(get_auth_context_dep),
    token_service: APITokenService = Depends(get_token_service),
    db: Session = Depends(get_db),
) -> APITokenResponse:
    """Revoke an API token.

    A login session can revoke any of that user's tokens. An API token can
    revoke only itself, so a leaked key can be retired without letting it
    disable the owner's other keys.
    """
    if ctx.credential_type != "jwt" and ctx.api_token_id != token_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=_REVOKE_OTHER_DENIED,
        )
    result = await token_service.revoke_token(token_id, ctx.user)
    db.commit()
    return result


@router.post("/tokens/{token_id}/rotate", response_model=APITokenResponse)
async def rotate_token(
    token_id: str,
    ctx: AuthContext = Depends(require_jwt_session("Rotating API tokens")),
    token_service: APITokenService = Depends(get_token_service),
    db: Session = Depends(get_db),
) -> APITokenResponse:
    """Rotate (regenerate) an API token.

    Rotation replaces the secret, so it requires a login session. An API
    token cannot rotate itself or any other token.
    """
    result = await token_service.rotate_token(token_id, ctx.user)
    db.commit()
    return result
