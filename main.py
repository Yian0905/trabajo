import asyncio
import logging

import discord
from discord import app_commands
from discord.ext import commands

from bot.config import settings
from bot.database import Database
from bot.services.activities import ActivityService

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


class GuildBot(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        super().__init__(command_prefix="$", intents=intents)
        self.database = Database(settings.database_url)
        self.activity_service = ActivityService(self.database.sessions)

    async def setup_hook(self) -> None:
        await self.load_extension("bot.cogs.activities")
        await self.load_extension("bot.cogs.admin")
        await self.database.check_schema()
        synced = await self.tree.sync()
        logger.info("Bot conectado; %s comandos slash sincronizados.", len(synced))

    async def close(self) -> None:
        await self.database.dispose()
        await super().close()


bot = GuildBot()


@bot.tree.error
async def on_app_command_error(
    interaction: discord.Interaction,
    error: app_commands.AppCommandError,
) -> None:
    if isinstance(error, app_commands.CommandInvokeError):
        logger.error(
            "Error ejecutando /%s",
            interaction.command.qualified_name if interaction.command else "unknown",
            exc_info=error.original,
        )
    else:
        logger.warning("Error de comando Discord: %s", error)

    message = "No se pudo completar la operación. Revisa los permisos y vuelve a intentarlo."
    if interaction.response.is_done():
        await interaction.followup.send(message, ephemeral=True)
    else:
        await interaction.response.send_message(message, ephemeral=True)


async def run() -> None:
    if not settings.discord_token:
        raise RuntimeError(
            "Falta DISCORD_TOKEN. Configúrala como variable de entorno "
            "o define TOKEN en bot_config.py."
        )
    async with bot:
        await bot.start(settings.discord_token)


if __name__ == "__main__":
    asyncio.run(run())

