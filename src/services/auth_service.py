import logging
import secrets
import smtplib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from email.mime.text import MIMEText
from typing import Any, Literal

import httpx
import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from passlib.context import CryptContext
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.sql.functions import FunctionElement
from sqlalchemy.types import String as SqlString

from src.config.settings import settings
from src.database import get_db
from src.models.subscription import PlanType, Subscription, SubscriptionPlan
from src.models.user import User
from src.schemas.user import UserCreate, UserResponse
from src.services.api_token_service import _FAILURE_EXPIRED, APITokenService
from src.utils.base_classes import BaseService

logger = logging.getLogger(__name__)

_DEFAULT_TRIAL_DAYS = 30
_PLAN_ALIASES = {
    "core": PlanType.COR_E.value,
    "cor-e": PlanType.COR_E.value,
    "cor_e": PlanType.COR_E.value,
    "enterprise": PlanType.ENTERPRISE.value,
}


def normalize_plan_type(value: str | None) -> str:
    """Map a registration plan name onto a stored plan_type."""
    raw = (value or PlanType.COR_E.value).strip().lower()
    return _PLAN_ALIASES.get(raw, raw)


def ensure_default_plans(db: Session) -> None:
    """Insert the local COR-E and Enterprise plans when the table is empty of them."""
    defaults = (
        ("COR-E", PlanType.COR_E.value, 0, 100000),
        ("Enterprise", PlanType.ENTERPRISE.value, 0, 100000),
    )
    existing = {row[0] for row in db.query(SubscriptionPlan.plan_type).all()}
    created = False
    for name, plan_type, price, api_calls_limit in defaults:
        if plan_type in existing:
            continue
        db.add(
            SubscriptionPlan(
                name=name,
                plan_type=plan_type,
                price=price,
                api_calls_limit=api_calls_limit,
            )
        )
        created = True
    if created:
        db.flush()


def require_plan(db: Session, plan_type: str | None) -> SubscriptionPlan:
    """Return a seeded plan, creating the local defaults when they are missing."""
    ensure_default_plans(db)
    plan = (
        db.query(SubscriptionPlan)
        .filter(SubscriptionPlan.plan_type == normalize_plan_type(plan_type))
        .first()
    )
    if plan is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid plan type"
        )
    return plan


def add_trial_subscription(
    db: Session, user: User, plan: SubscriptionPlan
) -> Subscription:
    """Store the trial on the subscription, which is where plan and dates live."""
    now = datetime.now(UTC)
    subscription = Subscription(
        user_id=user.id,
        plan_id=plan.id,
        status="active",
        start_date=now,
        end_date=now + timedelta(days=_DEFAULT_TRIAL_DAYS),
    )
    db.add(subscription)
    return subscription


_GITHUB_USER_URL = "https://api.github.com/user"
_GITHUB_EMAILS_URL = "https://api.github.com/user/emails"
_GITHUB_NOREPLY_DOMAIN = "users.noreply.github.com"


def github_noreply_email(user_id: object, login: object) -> str:
    """GitHub's private noreply address, ``{id}+{login}@users.noreply.github.com``."""
    if user_id is None or not isinstance(login, str) or not login.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="GitHub account did not include an email address",
        )
    return f"{user_id}+{login.strip()}@{_GITHUB_NOREPLY_DOMAIN}"


def is_github_noreply_email(email: object) -> bool:
    """True for ``*@users.noreply.github.com``, which GitHub does not deliver."""
    if not isinstance(email, str) or "@" not in email:
        return False
    local, _, domain = email.rpartition("@")
    return bool(local.strip()) and domain.lower() == _GITHUB_NOREPLY_DOMAIN


def normalize_email(email: str) -> str:
    """Strip surrounding whitespace and lowercase the whole address."""
    return email.strip().lower()


class NormalizedEmail(FunctionElement):
    """SQL form of ``normalize_email`` for SQLite and PostgreSQL.

    ``str.strip`` removes edge whitespace, then ``str.lower`` folds case.
    ``lower(email)`` alone would miss a padded row, so a collision the
    migration refused to merge (``public@example.com`` and
    `` public@example.com ``) would sign in as only the unpadded account.
    """

    type = SqlString()
    inherit_cache = True


# ASCII whitespace str.strip() removes, as code points. PostgreSQL E'\v' is the
# letter v, not a vertical tab, so both dialects build the set with chr/char.
_EDGE_WHITESPACE_CODES = (32, 9, 10, 13, 11, 12)


def _edge_whitespace_sql(function_name: str) -> str:
    return "||".join(f"{function_name}({code})" for code in _EDGE_WHITESPACE_CODES)


@compiles(NormalizedEmail)
def _compile_normalized_email(element, compiler, **kw):
    email = compiler.process(element.clauses, **kw)
    return f"lower(trim({email}))"


@compiles(NormalizedEmail, "sqlite")
def _compile_normalized_email_sqlite(element, compiler, **kw):
    email = compiler.process(element.clauses, **kw)
    return f"lower(trim({email}, {_edge_whitespace_sql('char')}))"


@compiles(NormalizedEmail, "postgresql")
def _compile_normalized_email_postgresql(element, compiler, **kw):
    email = compiler.process(element.clauses, **kw)
    return f"lower(btrim({email}, {_edge_whitespace_sql('chr')}))"


def github_account_id(raw: object) -> str | None:
    """GitHub's numeric account id as a decimal string.

    Booleans are rejected: ``bool`` is a subclass of ``int``, and ``str(True)``
    is not an account id.
    """
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int):
        return str(raw)
    if isinstance(raw, str):
        text = raw.strip()
        return text or None
    return None


def matching_users_by_email(db: Session, email: str) -> list[User]:
    """Case-insensitive email match. Does not merge colliding rows.

    The comparison strips edge whitespace and lowercases, same as
    ``normalize_email`` and the data migration. A legacy mixed-case or
    space-padded address still matches. When two stored addresses normalize
    to the same value, both rows are returned and the caller must not pick
    one or combine them. The migration leaves those groups unchanged.
    """
    normalized = normalize_email(email)
    if not normalized:
        return []
    return (
        db.query(User)
        .filter(NormalizedEmail(User.email) == normalized)
        .order_by(User.id)
        .all()
    )


def _github_owns_noreply(user: User, github_id: str | None, login: object) -> bool:
    """Whether this GitHub login already owns a noreply row.

    ``github_id`` is the owner when it is set. Rows created before that column
    existed are owned when ``github_username`` equals the GitHub login.
    """
    if user.github_id:
        return github_id is not None and user.github_id == github_id
    return isinstance(login, str) and user.github_username == login


def _attach_github_id(
    db: Session,
    user: User,
    email: str,
    github_id: str | None,
    login: object,
) -> None:
    """Link ``github_id`` onto an email-matched user, or reject the link.

    A noreply address is linked only when this login already owns the row.
    An account whose ``github_id`` is a different GitHub user is a conflict.
    A null ``github_id`` is filled in. Nothing is written on conflict.
    """
    if is_github_noreply_email(email) and not _github_owns_noreply(
        user, github_id, login
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="GitHub noreply address is already registered",
        )
    if user.github_id and user.github_id != github_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email is already linked to a different GitHub account",
        )
    if github_id and user.github_id is None:
        user.github_id = github_id
        db.commit()
        db.refresh(user)


def _github_emails_definitively_unavailable(response: httpx.Response) -> bool:
    """True when this token cannot read a verified address.

    Missing ``user:email`` scope is 401, 403, or 404. A 403 that is only a
    rate limit is not definitive: treating it as "no email" would mint a
    second account. Transport errors and other status codes are handled by
    the caller and must not fall through to the noreply address.
    """
    if response.status_code in (401, 404):
        return True
    if response.status_code != 403:
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    message = body.get("message", "") if isinstance(body, dict) else ""
    return "rate limit" not in str(message).lower()


def _github_email_lookup_failed() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="GitHub email lookup failed",
    )


def select_verified_github_email(addresses: object) -> str | None:
    """Return the primary verified address, otherwise the first verified one.

    Unverified addresses are ignored. ``GET /user`` leaves ``email`` null when
    the user keeps it private; ``GET /user/emails`` is what still lists the
    verified addresses.
    """
    if not isinstance(addresses, list):
        return None
    verified: list[tuple[bool, str]] = []
    for entry in addresses:
        if not isinstance(entry, dict) or entry.get("verified") is not True:
            continue
        raw = entry.get("email")
        if not isinstance(raw, str) or not raw.strip():
            continue
        verified.append((entry.get("primary") is True, raw.strip()))
    for is_primary, address in verified:
        if is_primary:
            return address
    if not verified:
        return None
    return verified[0][1]


# Security configuration from settings
SECRET_KEY = settings.JWT_SECRET_KEY
ALGORITHM = settings.JWT_ALGORITHM
ACCESS_TOKEN_EXPIRE_MINUTES = settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES
REFRESH_SECRET_KEY = settings.JWT_SECRET_KEY  # Using same secret key for refresh tokens

# pbkdf2_sha256 is built into passlib. The [server] extra does not install
# bcrypt, and passlib's bcrypt backend is what made registration fail.
pwd_context = CryptContext(schemes=["pbkdf2_sha256"], deprecated="auto")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="token")


def inactive_user_exception() -> HTTPException:
    """401 for an account that is not allowed to authenticate.

    ``AuthMiddleware`` and ``APIService.validate_api_key`` already reject an
    inactive account with 401. The password, JWT, or API token identified a
    row, but that credential is not usable. 403 in this API means an
    authenticated caller lacks a resource, such as a subscription or
    permission to manage other tokens. FastAPI's tutorial uses 400 for
    "Inactive user"; this repo's auth code uses 401 and that detail.
    """
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Inactive user",
        headers={"WWW-Authenticate": "Bearer"},
    )


@dataclass(frozen=True)
class AuthContext:
    """User resolved from a bearer, plus which kind of credential it was.

    ``credential_type`` is ``jwt`` for a login access token and ``api_token``
    for a ``bleujs_`` key. ``api_token_id`` is set only for an API token, so
    that token can revoke itself without a login session.
    """

    user: UserResponse
    credential_type: Literal["jwt", "api_token"]
    api_token_id: str | None = None


def _is_compact_jwt(token: str) -> bool:
    """True for a compact JWT (header.payload.signature).

    API tokens are ``bleujs_`` plus URL-safe characters and never use this
    shape, so a bearer that looks like a JWT is not also tried as an API token.
    """
    parts = token.split(".")
    return len(parts) == 3 and all(parts)


def create_access_token(data: dict, expires_delta: timedelta | None = None) -> str:
    """Create access token for backward compatibility."""
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.now(timezone.utc) + expires_delta
    else:
        expire = datetime.now(timezone.utc) + timedelta(minutes=15)
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify password for backward compatibility."""
    return pwd_context.verify(plain_password, hashed_password)


class AuthService(BaseService):
    def __init__(self, db: Session | None = None):
        self.pwd_context = pwd_context
        self.oauth2_scheme = oauth2_scheme
        self.db = db
        self.refresh_token: str | None = None

    def verify_password(self, plain_password: str, hashed_password: str) -> bool:
        return self.pwd_context.verify(plain_password, hashed_password)

    def get_password_hash(self, password: str) -> str:
        return self.pwd_context.hash(password)

    def create_access_token(
        self, data: dict, expires_delta: timedelta | None = None
    ) -> str:
        to_encode = data.copy()
        if expires_delta:
            expire = datetime.now(timezone.utc) + expires_delta
        else:
            expire = datetime.now(timezone.utc) + timedelta(minutes=15)
        to_encode.update({"exp": expire})
        encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
        return encoded_jwt

    def create_refresh_token(self, data: dict):
        to_encode = data.copy()
        expire = datetime.now(timezone.utc) + timedelta(days=7)
        to_encode.update({"exp": expire})
        encoded_jwt = jwt.encode(to_encode, REFRESH_SECRET_KEY, algorithm=ALGORITHM)
        return encoded_jwt

    async def verify_refresh_token(self, token: str):
        try:
            payload = jwt.decode(token, REFRESH_SECRET_KEY, algorithms=[ALGORITHM])
            if datetime.now(timezone.utc) > datetime.fromtimestamp(
                payload["exp"], timezone.utc
            ):
                raise HTTPException(status_code=401, detail="Refresh token has expired")
            return payload
        except jwt.InvalidTokenError:
            raise HTTPException(status_code=401, detail="Invalid refresh token")

    def _user_from_jwt(self, token: str) -> User | None:
        """User for a verified access token, or None when the JWT is rejected.

        Signature, expiry, and algorithm checks stay on ``jwt.decode``.
        """
        try:
            payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
            user_id: str | None = payload.get("sub")
            if user_id is None:
                return None
        except jwt.InvalidTokenError:
            return None
        return self.db.query(User).filter(User.id == user_id).first()

    async def resolve_bearer(self, token: str | None) -> AuthContext:
        """Resolve a JWT or API token and reject inactive accounts.

        Expired API tokens are 401 ``Token has expired``. A missing, revoked,
        or invalid bearer is 401 ``Could not validate credentials``. An
        identified account with ``is_active`` false is 401 ``Inactive user``
        for both credential types.
        """
        credentials_exception = HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )
        if not token:
            raise credentials_exception
        if _is_compact_jwt(token):
            user = self._user_from_jwt(token)
            if user is None:
                raise credentials_exception
            if not user.is_active:
                raise inactive_user_exception()
            return AuthContext(
                user=UserResponse.model_validate(user.to_response_dict()),
                credential_type="jwt",
            )
        resolution = await APITokenService(self.db).resolve_api_token(token)
        if resolution.failure == _FAILURE_EXPIRED:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token has expired",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if resolution.user is None or resolution.failure is not None:
            raise credentials_exception
        if not resolution.user.is_active:
            raise inactive_user_exception()
        return AuthContext(
            user=UserResponse.model_validate(resolution.user.to_response_dict()),
            credential_type="api_token",
            api_token_id=resolution.token_id,
        )

    async def get_current_user(self, token: str | None = None) -> UserResponse:
        """Get the current user from a JWT access token or an API token."""
        return (await self.resolve_bearer(token)).user

    async def create_user(self, user: UserCreate, db: Session) -> UserResponse:
        """Create a new user with a subscription on a seeded local plan."""
        email = normalize_email(user.email)
        if is_github_noreply_email(email):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="GitHub noreply addresses cannot be registered directly",
            )
        if matching_users_by_email(db, email):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email already registered",
            )

        plan = require_plan(db, user.plan_type)
        hashed_password = self.get_password_hash(user.password)
        db_user = User(
            email=email,
            username=user.username,
            hashed_password=hashed_password,
            full_name=user.full_name,
            is_active=user.is_active,
            # Public registration cannot grant privileges. UserCreate inherits
            # these fields from UserBase, and the defaults on the model are false.
            is_superuser=False,
            is_admin=False,
            is_verified=False,
        )
        db.add(db_user)
        db.flush()
        add_trial_subscription(db, db_user, plan)
        db.commit()
        db.refresh(db_user)

        await self.send_verification_email(email)

        return UserResponse.model_validate(db_user.to_response_dict())

    async def verify_email(self, token: str, db: Session) -> bool:
        try:
            payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
            email = payload.get("sub")
            if not isinstance(email, str) or not email.strip():
                return False

            matches = matching_users_by_email(db, email)
            # More than one row shares this address. Do not mark an arbitrary one.
            if len(matches) != 1:
                return False
            matches[0].is_verified = True
            db.commit()
            return True
        except jwt.InvalidTokenError:
            return False

    async def authenticate_user(
        self, email: str, password: str, db: Session
    ) -> User | None:
        if not isinstance(email, str) or not email.strip():
            return None
        matches = matching_users_by_email(db, email)
        # A collision is not one account. Refuse rather than sign in either row.
        if len(matches) != 1:
            return None
        user = matches[0]
        if not self.verify_password(password, user.hashed_password):
            return None
        return user

    async def social_auth(self, provider: str, token: str, db: Session) -> UserResponse:
        if provider == "github":
            user_data = await self.get_github_user(token)
        elif provider == "google":
            user_data = await self.get_google_user(token)
        else:
            raise HTTPException(status_code=400, detail="Unsupported provider")

        # Match GitHub by account id first, then by email. The id is stable
        # when a noreply account later exposes a verified address, so that
        # sign-in does not open a second row. Email match is case-insensitive.
        # A noreply row is reused only when this login owns it.
        raw_email = user_data.get("email")
        if not isinstance(raw_email, str) or not raw_email.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Provider account did not include an email address",
            )
        email = normalize_email(raw_email)
        github_id = (
            github_account_id(user_data.get("github_id"))
            if provider == "github"
            else None
        )
        login = user_data.get("login") if provider == "github" else None

        if github_id:
            by_github_id = db.query(User).filter(User.github_id == github_id).first()
            if by_github_id is not None:
                return UserResponse.model_validate(by_github_id.to_response_dict())

        matches = matching_users_by_email(db, email)
        if len(matches) > 1:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Email matches more than one account",
            )
        if matches:
            db_user = matches[0]
            if provider == "github":
                _attach_github_id(db, db_user, email, github_id, login)
            return UserResponse.model_validate(db_user.to_response_dict())

        # New user. The plan is SubscriptionPlan.plan_type and the trial is
        # Subscription.start_date/end_date, matching register. hashed_password
        # is NOT NULL, so store a hash the caller does not know. A verified
        # GitHub address is marked verified. The noreply fallback is not.
        plan = require_plan(db, PlanType.COR_E.value)
        github_username = login if isinstance(login, str) else None
        email_verified = (
            provider == "github"
            and user_data.get("email_verified") is True
            and not is_github_noreply_email(email)
        )
        db_user = User(
            email=email,
            full_name=user_data.get("name"),
            hashed_password=self.get_password_hash(secrets.token_urlsafe(32)),
            is_active=True,
            github_username=github_username,
            github_id=github_id,
            is_verified=email_verified,
        )
        db.add(db_user)
        db.flush()
        add_trial_subscription(db, db_user, plan)
        db.commit()
        db.refresh(db_user)

        return UserResponse.model_validate(db_user.to_response_dict())

    async def _lookup_github_verified_email(
        self, client: httpx.AsyncClient, headers: dict[str, str]
    ) -> str | None:
        """Verified address from ``GET /user/emails``, or None when GitHub has none.

        None means the token has no verified address (missing ``user:email``
        scope, an empty list, or only unverified addresses). The caller then
        uses the noreply address. A timeout, connection error, rate limit, or
        other unexpected response raises, so sign-in does not create a second
        account under a different email. Unverified addresses are never returned.
        """
        try:
            response = await client.get(_GITHUB_EMAILS_URL, headers=headers)
        except httpx.HTTPError:
            logger.warning("GitHub email lookup failed")
            raise _github_email_lookup_failed() from None
        if response.status_code == 200:
            try:
                payload = response.json()
            except ValueError:
                logger.warning("GitHub email lookup returned invalid JSON")
                raise _github_email_lookup_failed() from None
            if not isinstance(payload, list):
                logger.warning("GitHub email lookup returned an unexpected body")
                raise _github_email_lookup_failed() from None
            return select_verified_github_email(payload)
        if _github_emails_definitively_unavailable(response):
            logger.info(
                "GitHub email lookup returned %s; no verified address is available",
                response.status_code,
            )
            return None
        logger.warning("GitHub email lookup returned %s", response.status_code)
        raise _github_email_lookup_failed()

    async def get_github_user(self, token: str) -> dict:
        headers = {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient() as client:
            response = await client.get(_GITHUB_USER_URL, headers=headers)
            if response.status_code != 200:
                raise HTTPException(status_code=400, detail="Invalid GitHub token")

            user_data = response.json()
            email = user_data.get("email")
            email_verified = False
            if isinstance(email, str) and email.strip():
                # GitHub only lets an account publish an address it has verified.
                email = normalize_email(email)
                email_verified = not is_github_noreply_email(email)
            else:
                # Profile email is null when the user keeps it private.
                verified = await self._lookup_github_verified_email(client, headers)
                if verified:
                    email = normalize_email(verified)
                    email_verified = not is_github_noreply_email(email)
                else:
                    email = normalize_email(
                        github_noreply_email(
                            user_data.get("id"), user_data.get("login")
                        )
                    )
            return {
                "email": email,
                "name": user_data["name"] or user_data["login"],
                "login": user_data.get("login"),
                "github_id": github_account_id(user_data.get("id")),
                "email_verified": email_verified,
            }

    async def get_google_user(self, token: str) -> dict:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                "https://www.googleapis.com/oauth2/v3/userinfo",
                headers={"Authorization": f"Bearer {token}"},
            )
            if response.status_code != 200:
                raise HTTPException(status_code=400, detail="Invalid Google token")

            user_data = response.json()
            email = user_data["email"]
            if isinstance(email, str):
                email = normalize_email(email)
            return {"email": email, "name": user_data["name"]}

    async def send_verification_email(self, email: str):
        """Send email verification link to user.

        Registration still succeeds when SMTP is not configured. The example
        environment leaves SMTP credentials unset.
        """
        if not (settings.SMTP_USERNAME or "").strip():
            logger.info("SMTP is not configured; skipping verification email")
            return False
        try:
            # Create verification token
            token = self.create_access_token(
                data={"sub": email}, expires_delta=timedelta(hours=24)
            )

            # Create verification URL
            verification_url = f"{settings.BASE_URL}/verify-email?token={token}"

            # Email content
            subject = "Verify your Bleu.js account"
            body = f"""
            Welcome to Bleu.js!

            Please verify your email address by clicking the link below:
            {verification_url}

            This link will expire in 24 hours.

            If you did not create this account, please ignore this email.
            """

            # Send email using configured SMTP settings
            with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT) as server:
                server.starttls()
                # Fix: Ensure SMTP_USER and SMTP_PASSWORD are str, not Optional[str]
                server.login(str(settings.SMTP_USER), str(settings.SMTP_PASSWORD))

                msg = MIMEText(body)
                msg["Subject"] = subject
                msg["From"] = settings.SMTP_USER
                msg["To"] = email

                server.send_message(msg)

            logger.info(f"Verification email sent to {email}")
            return True
        except Exception as e:
            logger.error(f"Failed to send verification email to {email}: {str(e)}")
            return False

    def execute(self, *args, **kwargs) -> Any:
        """Execute authentication service operation.

        Args:
            *args: Variable length argument list
            **kwargs: Arbitrary keyword arguments

        Returns:
            Any: Result of the authentication operation
        """
        # Default implementation - can be overridden by subclasses
        return {"status": "authenticated", "service": "auth"}


async def get_auth_context_dep(
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
) -> AuthContext:
    """Resolve the bearer to a user and the credential type.

    Use ``Depends(get_auth_context_dep)`` when a route must tell a login
    session from an API token. Inactive users and expired API tokens are
    rejected here, before the route runs.
    """
    return await AuthService(db).resolve_bearer(token)


async def get_current_user_dep(
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
) -> UserResponse:
    """Resolve a JWT or API-token bearer to a user.

    Use ``Depends(get_current_user_dep)`` and do not call this function.
    Calling it used to return the unbound method, so routes saw a function
    and crashed with ``'function' object has no attribute 'id'``.
    A missing, revoked, expired, or invalid token is HTTP 401. An inactive
    account is HTTP 401 for both credential types.
    """
    return (await AuthService(db).resolve_bearer(token)).user


def require_jwt_session(action: str):
    """Dependency that rejects API-token bearers with 403.

    The CLI and SDK send API tokens to inference routes such as ``/models``
    and ``/chat``. Those routes keep using ``get_current_user_dep``. Token
    management that lists, mints, or replaces a credential uses this
    dependency so an API token cannot manage credentials.
    """

    async def _require_jwt(
        ctx: AuthContext = Depends(get_auth_context_dep),
    ) -> AuthContext:
        if ctx.credential_type != "jwt":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"{action} requires a login session. "
                    "API tokens cannot manage credentials."
                ),
            )
        return ctx

    return _require_jwt
