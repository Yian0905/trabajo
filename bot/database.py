from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from bot.models import Base


class Database:
    def __init__(self, database_url: str) -> None:
        self.engine = create_async_engine(database_url, pool_pre_ping=True)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def check_schema(self) -> None:
        async with self.engine.connect() as connection:
            missing_tables = await connection.run_sync(
                lambda sync_connection: sorted(
                    set(Base.metadata.tables)
                    - set(inspect(sync_connection).get_table_names())
                )
            )
        if missing_tables:
            raise RuntimeError(
                f"Faltan tablas {', '.join(missing_tables)}. Ejecuta "
                "'alembic upgrade head' desde la carpeta del proyecto."
            )

    async def create_schema_for_tests(self) -> None:
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    async def dispose(self) -> None:
        await self.engine.dispose()
