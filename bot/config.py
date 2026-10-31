import os
from dataclasses import dataclass


def _read_token() -> str:
    token = os.getenv("DISCORD_TOKEN")
    if token:
        return token
    try:
        import bot_config
    except ModuleNotFoundError as error:
        if error.name != "bot_config":
            raise
        return ""
    return getattr(bot_config, "TOKEN", "")


@dataclass(frozen=True)
class Settings:
    discord_token: str
    database_url: str


settings = Settings(
    discord_token=_read_token(),
    database_url=os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./guildbot.db"),
)
