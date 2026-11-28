import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy.engine import Connection

from dispatch.config import get_settings
from dispatch.db.models import Base
from dispatch.db.session import create_migrations_engine

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Our models' metadata, for autogenerate — alembic diffs this against the
# live database to produce migration scripts.
target_metadata = Base.metadata

# Deliberately NOT using alembic.ini's sqlalchemy.url or async_engine_from_config:
# the real connection string must never live in a file checked into git, and
# the engine needs our ssl/connect_args + IPv4-DNS workaround (docs/adr/0004)
# which async_engine_from_config has no clean way to carry. We reuse
# dispatch.db.session.create_migrations_engine() directly, which connects as
# the table-OWNER role (DATABASE_URL) — DDL and RLS policy management need
# ownership privileges the app's own least-privilege role doesn't have. See
# docs/adr/0005.


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """Create our own Engine (same factory the app uses) and associate a
    connection with the migration context.
    """
    connectable = create_migrations_engine(get_settings())

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""

    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
