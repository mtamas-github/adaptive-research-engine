import asyncio

from alembic import context
from sqlalchemy import pool
from sqlalchemy.ext.asyncio import create_async_engine

from research_engine.config import Settings
from research_engine.db.models import Base

config = context.config


def configure(connection):
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        include_schemas=True,
        version_table_schema="research",
        compare_type=True,
        include_name=lambda name, type_, parent: (
            name == "research" if type_ == "schema" else name != "alembic_version"
        ),
    )
    with context.begin_transaction():
        context.run_migrations()


async def run():
    engine = create_async_engine(Settings().database_url, poolclass=pool.NullPool)
    async with engine.connect() as connection:
        from sqlalchemy import text

        await connection.execute(text("CREATE SCHEMA IF NOT EXISTS research"))
        await connection.execute(text("CREATE SCHEMA IF NOT EXISTS checkpoints"))
        await connection.execute(text("SET search_path TO public"))
        await connection.commit()
        connection.dialect.default_schema_name = "public"
        await connection.run_sync(configure)
    await engine.dispose()


if context.is_offline_mode():
    context.configure(
        url=Settings().database_url,
        target_metadata=Base.metadata,
        literal_binds=True,
        version_table_schema="research",
    )
    with context.begin_transaction():
        context.run_migrations()
else:
    asyncio.run(run())
