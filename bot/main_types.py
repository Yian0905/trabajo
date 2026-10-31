from typing import Protocol

from sqlalchemy.ext.asyncio import async_sessionmaker

from bot.services.activities import ActivityService


class DatabaseProtocol(Protocol):
    sessions: async_sessionmaker


class BotProtocol(Protocol):
    database: DatabaseProtocol
    activity_service: ActivityService

    async def add_cog(self, cog: object) -> None: ...
