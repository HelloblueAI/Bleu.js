import os
from logging.config import fileConfig

from dotenv import load_dotenv
from sqlalchemy import create_engine, pool

from alembic import context

# DATABASE_URL in the environment wins over .env. The example file uses SQLite.
load_dotenv(override=False)

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)


def database_url() -> str:
    """URL for migrations. Matches the self-host example when unset."""
    return os.getenv("DATABASE_URL", "sqlite:///./bleujs.db")


def _load_metadata():
    """Import models so create_all / autogenerate see every table."""
    import src.models  # noqa: F401
    import src.models.ec2  # noqa: F401
    from src.models.declarative_base import Base

    return Base.metadata


target_metadata = _load_metadata()


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = database_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=url.startswith("sqlite"),
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    url = database_url()
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    connectable = create_engine(
        url,
        poolclass=pool.NullPool,
        connect_args=connect_args,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=url.startswith("sqlite"),
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
