"""Create the self-host schema from the SQLAlchemy models.

Revision ID: 0001_self_host
Revises:
Create Date: 2026-12-09

"""

from alembic import op

revision = "0001_self_host"
down_revision = None
branch_labels = None
depends_on = None


def _metadata():
    import src.models  # noqa: F401
    import src.models.ec2  # noqa: F401
    from src.models.declarative_base import Base

    return Base.metadata


def upgrade() -> None:
    """Create tables defined by the application models."""
    _metadata().create_all(bind=op.get_bind())


def downgrade() -> None:
    """Drop tables defined by the application models."""
    _metadata().drop_all(bind=op.get_bind())
