import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import select

from bot.main_types import BotProtocol
from bot.models import AuditLog, DiscordUser, Guild, GuildMember, RoleBinding

_PERMISSIONS = (
    "activity.manage",
    "activity.attendance",
    "activity.results",
    "activity.economy",
    "activity.storage",
    "activity.audit",
)


class AdminCog(commands.Cog):
    def __init__(self, bot: BotProtocol) -> None:
        self.bot = bot

    @app_commands.command(
        name="rol_permisos",
        description="Concede o revoca un permiso del bot para un rol.",
    )
    @app_commands.guild_only()
    @app_commands.choices(
        permiso=[app_commands.Choice(name=value, value=value) for value in _PERMISSIONS],
        accion=[
            app_commands.Choice(name="Conceder", value="grant"),
            app_commands.Choice(name="Revocar", value="revoke"),
        ],
    )
    async def set_role_permission(
        self,
        interaction: discord.Interaction,
        rol: discord.Role,
        permiso: app_commands.Choice[str],
        accion: app_commands.Choice[str],
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "Este comando solo funciona dentro de un servidor.", ephemeral=True
            )
            return
        if not isinstance(interaction.user, discord.Member) or not (
            interaction.user.guild_permissions.administrator
        ):
            await interaction.response.send_message(
                "Solo un administrador del servidor puede configurar roles.",
                ephemeral=True,
            )
            return

        guild_id = interaction.guild.id
        async with self.bot.database.sessions() as session, session.begin():
            guild = await session.get(Guild, guild_id)
            if guild is None:
                session.add(Guild(discord_guild_id=guild_id, name=interaction.guild.name))
                await session.flush()
            discord_user = await session.get(DiscordUser, interaction.user.id)
            if discord_user is None:
                session.add(DiscordUser(discord_user_id=interaction.user.id))
                await session.flush()
            actor = await session.scalar(
                select(GuildMember).where(
                    GuildMember.guild_id == guild_id,
                    GuildMember.discord_user_id == interaction.user.id,
                )
            )
            if actor is None:
                actor = GuildMember(
                    guild_id=guild_id, discord_user_id=interaction.user.id
                )
                session.add(actor)
                await session.flush()
            binding = await session.scalar(
                select(RoleBinding).where(
                    RoleBinding.guild_id == guild_id,
                    RoleBinding.discord_role_id == rol.id,
                    RoleBinding.permission_code == permiso.value,
                )
            )
            if accion.value == "grant" and binding is None:
                binding = RoleBinding(
                    guild_id=guild_id,
                    discord_role_id=rol.id,
                    permission_code=permiso.value,
                )
                session.add(binding)
                await session.flush()
            elif accion.value == "revoke" and binding is not None:
                await session.delete(binding)
                await session.flush()
            session.add(
                AuditLog(
                    guild_id=guild_id,
                    actor_member_id=actor.id,
                    action=f"permission.{accion.value}",
                    entity_type="role_binding",
                    entity_id=binding.id if binding is not None else rol.id,
                    before_json=(
                        f'{{"role_id": {rol.id}, "permission": "{permiso.value}"}}'
                        if accion.value == "revoke" and binding is not None
                        else None
                    ),
                    after_json=(
                        f'{{"role_id": {rol.id}, "permission": "{permiso.value}"}}'
                        if accion.value == "grant"
                        else None
                    ),
                    reason="Configuración de permisos del servidor",
                )
            )
        verb = "concedido" if accion.value == "grant" else "revocado"
        await interaction.response.send_message(
            f"Permiso `{permiso.value}` {verb} para {rol.mention}.",
            ephemeral=True,
        )

    @app_commands.command(
        name="configurar_zona_horaria",
        description="Define la zona horaria del servidor para informes.",
    )
    @app_commands.guild_only()
    async def set_timezone(
        self, interaction: discord.Interaction, zona_iana: str
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "Este comando solo funciona dentro de un servidor.", ephemeral=True
            )
            return
        if not isinstance(interaction.user, discord.Member) or not (
            interaction.user.guild_permissions.administrator
        ):
            await interaction.response.send_message(
                "Solo un administrador puede configurar la zona horaria.",
                ephemeral=True,
            )
            return
        try:
            await self.bot.activity_service.set_guild_timezone(
                guild_id=interaction.guild.id,
                guild_name=interaction.guild.name,
                actor_user_id=interaction.user.id,
                timezone_name=zona_iana,
            )
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.send_message(
            f"Zona horaria configurada: `{zona_iana}`.", ephemeral=True
        )


async def setup(bot: BotProtocol) -> None:
    await bot.add_cog(AdminCog(bot))
