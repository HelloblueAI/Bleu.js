"""Add github_id and is_verified, and lowercase non-colliding emails.

Revision ID: 0002_github_verified
Revises: 0001_self_host
Create Date: 2026-12-10

Email normalization
-------------------
Each stored address is rewritten with strip() then lower() only when that
normalized value belongs to exactly one row. A collision is two or more rows
whose stripped, lowercased addresses are equal, for example
``Public@Example.com`` and ``public@example.com``. Those rows are left as they
are. They are not merged, and one of them is not deleted to make the unique
constraint accept a lowercase rewrite.

Sign-in strips edge whitespace and lowercases, using the same key as this
grouping, so a single mixed-case or padded row still matches. When a
collision group was left in place, more than one row matches and the caller
refuses to pick or combine them. A padded row is not ignored in favor of the
unpadded one.

Downgrade drops ``github_id`` and ``is_verified``. It does not restore the
original email casing.

``0001_self_host`` creates tables from the current models, so a fresh database
already has these columns. This revision adds them only when they are missing,
which is the database stamped at ``0001_self_host`` before this change.
"""

import logging

import sqlalchemy as sa

from alembic import op

revision = "0002_github_verified"
down_revision = "0001_self_host"
branch_labels = None
depends_on = None

_GITHUB_ID_INDEX = "ix_users_github_id"
logger = logging.getLogger("alembic.runtime.migration")


def _column_names(inspector, table: str) -> set[str]:
    return {column["name"] for column in inspector.get_columns(table)}


def _github_id_is_unique(inspector) -> bool:
    """True when a unique index or unique constraint already covers github_id."""
    for index in inspector.get_indexes("users"):
        columns = list(index.get("column_names") or [])
        if index.get("unique") and columns == ["github_id"]:
            return True
    try:
        constraints = inspector.get_unique_constraints("users")
    except NotImplementedError:
        constraints = []
    for constraint in constraints:
        if list(constraint.get("column_names") or []) == ["github_id"]:
            return True
    return False


def lowercase_user_emails(connection) -> dict[str, int]:
    """Lowercase addresses that would not collide. Do not merge the ones that would.

    A group of two or more rows is left unchanged, including rows that are
    already lowercase. Rewriting one of them would either violate the unique
    constraint or destroy the other account. Blank addresses are skipped.
    """
    rows = connection.execute(sa.text("SELECT id, email FROM users")).fetchall()
    groups: dict[str, list[tuple[object, str]]] = {}
    for row in rows:
        user_id, email = row[0], row[1]
        if not isinstance(email, str):
            continue
        normalized = email.strip().lower()
        if not normalized:
            continue
        groups.setdefault(normalized, []).append((user_id, email))

    rewritten = 0
    collision_groups = 0
    for normalized, group in groups.items():
        if len(group) != 1:
            collision_groups += 1
            continue
        user_id, email = group[0]
        if email == normalized:
            continue
        connection.execute(
            sa.text("UPDATE users SET email = :email WHERE id = :id"),
            {"email": normalized, "id": user_id},
        )
        rewritten += 1

    if collision_groups:
        logger.info(
            "email normalization left %s colliding groups unchanged and did not merge them",
            collision_groups,
        )
    logger.info("email normalization rewrote %s user emails", rewritten)
    return {"rewritten": rewritten, "collision_groups": collision_groups}


def upgrade() -> None:
    """Add the identity columns when missing, then normalize safe emails."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = _column_names(inspector, "users")
    if "github_id" not in columns:
        op.add_column(
            "users",
            sa.Column("github_id", sa.String(length=64), nullable=True),
        )
    # Inspect before the add. A missing column has no unique index, so the
    # index is created after add_column. A fresh database already has the
    # unique constraint from create_all and does not get a second index.
    if not _github_id_is_unique(inspector):
        op.create_index(_GITHUB_ID_INDEX, "users", ["github_id"], unique=True)
    if "is_verified" not in columns:
        op.add_column(
            "users",
            sa.Column(
                "is_verified",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
        )
    lowercase_user_emails(bind)


def downgrade() -> None:
    """Drop the identity columns. Original email casing is not restored."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    indexes = {index["name"] for index in inspector.get_indexes("users")}
    if _GITHUB_ID_INDEX in indexes:
        op.drop_index(_GITHUB_ID_INDEX, table_name="users")
    columns = _column_names(inspector, "users")
    with op.batch_alter_table("users") as batch:
        if "github_id" in columns:
            batch.drop_column("github_id")
        if "is_verified" in columns:
            batch.drop_column("is_verified")
