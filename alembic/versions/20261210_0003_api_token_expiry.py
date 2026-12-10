"""Add nullable expires_at on api_tokens.

Revision ID: 0003_api_token_expiry
Revises: 0002_github_verified
Create Date: 2026-12-10

New API tokens store a timezone-aware ``expires_at``. Rows that already
exist keep NULL, and NULL means the token does not expire. Revocation is
unchanged (``is_active`` ``inactive``). Dropping the column on downgrade
discards any stored deadlines.

``0001_self_host`` creates tables from the current models, so a fresh
database already has ``expires_at``. This revision adds the column only
when ``api_tokens`` exists and the column is missing. A database stamped
at ``0001_self_host`` with only a ``users`` table (the email-normalization
upgrade path) has no ``api_tokens`` table; this revision then does nothing
and still advances the version.

``DateTime(timezone=True)`` is ``TIMESTAMP WITH TIME ZONE`` on PostgreSQL
and ``DATETIME`` on SQLite. The column is nullable on both, with no server
default, so existing rows stay NULL.
"""

import sqlalchemy as sa

from alembic import op

revision = "0003_api_token_expiry"
down_revision = "0002_github_verified"
branch_labels = None
depends_on = None


def _has_expires_at(inspector) -> bool:
    columns = {column["name"] for column in inspector.get_columns("api_tokens")}
    return "expires_at" in columns


def upgrade() -> None:
    """Add expires_at when api_tokens exists and the column is absent."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("api_tokens"):
        return
    if _has_expires_at(inspector):
        return
    op.add_column(
        "api_tokens",
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    """Drop expires_at. Tokens go back to having no deadline column."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("api_tokens"):
        return
    if not _has_expires_at(inspector):
        return
    with op.batch_alter_table("api_tokens") as batch:
        batch.drop_column("expires_at")
