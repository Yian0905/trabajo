import logging
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import select

from bot.main_types import BotProtocol
from bot.models import Activity, GuildMember
from bot.permissions import has_permission
from bot.services.activities import ActivityService

logger = logging.getLogger(__name__)


def _guild(interaction: discord.Interaction) -> discord.Guild:
    if interaction.guild is None:
        raise app_commands.CheckFailure("Este comando solo funciona dentro de un servidor.")
    return interaction.guild


def _parse_datetime(value: str) -> datetime:
    raw = value.strip()
    try:
        if "T" in raw:
            parsed = datetime.fromisoformat(raw)
        else:
            parts = raw.split()
            if len(parts) != 2:
                raise ValueError
            date_part, time_part = parts
            if ":" not in time_part:
                time_part = f"{time_part}:00"
            elif len(time_part.split(":")[1]) == 1:
                hour, minute = time_part.split(":")
                time_part = f"{hour}:{minute}0"
            parsed = datetime.fromisoformat(f"{date_part}T{time_part}")
    except ValueError as error:
        raise ValueError(
            "Fecha y hora UTC inválidas. Usa, por ejemplo, "
            "'2026-11-01T18:30:00'."
        ) from error
    if parsed.tzinfo is not None and parsed.utcoffset() is not None:
        raise ValueError("Escribe la hora en UTC, sin indicar otra zona horaria.")
    return parsed.replace(tzinfo=timezone.utc)


def _parse_start_time(value: str) -> datetime:
    raw = value.strip()
    try:
        if ":" in raw:
            if raw.count(":") != 1:
                raise ValueError
            hour_text, minute_text = raw.split(":")
        else:
            hour_text, minute_text = raw, "0"
        if not hour_text.isdigit() or not minute_text.isdigit():
            raise ValueError
        hour = int(hour_text)
        minute = int(minute_text)
        if not 0 <= hour <= 23 or not 0 <= minute <= 59:
            raise ValueError
    except ValueError as error:
        raise ValueError(
            "Hora inválida. Escribe solo la hora UTC como '18' o '16:52'."
        ) from error

    now = datetime.now(timezone.utc)
    starts_at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if starts_at <= now:
        starts_at += timedelta(days=1)
    return starts_at


def _format_utc(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _activity_status_label(status: str) -> str:
    return {
        "open": "Abierta",
        "closed": "Cerrada · inscripciones cerradas",
        "completed": "Finalizada",
        "cancelled": "Cancelada",
        "archived": "Archivada",
    }.get(status, status)


def _unix_timestamp(value: datetime) -> int:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return int(value.timestamp())


class ActivityRoleView(discord.ui.View):
    def __init__(
        self,
        cog: "ActivityCog",
        activity_id: int,
        roles: list[dict[str, object]],
        *,
        is_open: bool = True,
    ) -> None:
        super().__init__(timeout=None)
        self.cog = cog
        self.activity_id = activity_id
        for index, role in enumerate(roles):
            occupied = len(role["user_ids"])
            capacity = int(role["capacity"])
            button = discord.ui.Button(
                label=f"{role['name']} {occupied}/{capacity}"[:80],
                style=discord.ButtonStyle.primary,
                custom_id=f"activity_role:{activity_id}:{role['slot_id']}",
                disabled=(occupied >= capacity or not is_open),
                row=index // 5,
            )
            button.callback = self._callback(int(role["slot_id"]))
            self.add_item(button)

    def _callback(self, role_slot_id: int):
        async def callback(interaction: discord.Interaction) -> None:
            if interaction.guild is None:
                await interaction.response.send_message("Usa este botón dentro del servidor.", ephemeral=True)
                return
            await interaction.response.defer()
            try:
                await self.cog.service.enroll_for_game_role(
                    guild_id=interaction.guild.id,
                    guild_name=interaction.guild.name,
                    actor_user_id=interaction.user.id,
                    activity_id=self.activity_id,
                    role_slot_id=role_slot_id,
                )
            except ValueError as error:
                await interaction.followup.send(str(error), ephemeral=True)
                return
            activity = await self.cog.service.get_activity(interaction.guild.id, self.activity_id)
            if activity is None:
                await interaction.followup.send("No encontré esa actividad.", ephemeral=True)
                return
            roles = await self.cog.service.role_signup_overview(
                guild_id=interaction.guild.id, activity_id=self.activity_id
            )
            await interaction.edit_original_response(
                embed=await self.cog._activity_embed(interaction.guild.id, activity),
                view=self.cog._role_view(
                    self.activity_id, roles, is_open=activity.status == "open"
                ),
            )
            selected_role = next(
                (role["name"] for role in roles if role["slot_id"] == role_slot_id),
                "rol",
            )
            await interaction.followup.send(
                f"Tu inscripción ahora está en **{selected_role}**.",
                ephemeral=True,
            )
        return callback


class ActivityCog(commands.Cog):
    def __init__(self, bot: BotProtocol) -> None:
        self.bot = bot
        self.service: ActivityService = bot.activity_service
        self._views_restored = False

    async def _authorized(
        self,
        interaction: discord.Interaction,
        permission_code: str,
        activity_id: int | None = None,
    ) -> bool:
        guild = _guild(interaction)
        member = interaction.user
        if not isinstance(member, discord.Member):
            return False
        if member.guild_permissions.administrator:
            return True
        role_ids = {role.id for role in member.roles}
        async with self.bot.database.sessions() as session:
            if await has_permission(
                session,
                guild_id=guild.id,
                discord_role_ids=role_ids,
                permission_code=permission_code,
            ):
                return True
            if activity_id is None or permission_code not in {
                "activity.manage",
                "activity.attendance",
                "activity.results",
            }:
                return False
            member_id = await session.scalar(
                select(GuildMember.id).where(
                    GuildMember.guild_id == guild.id,
                    GuildMember.discord_user_id == member.id,
                )
            )
            if member_id is None:
                return False
            return (
                await session.scalar(
                    select(Activity.id).where(
                        Activity.id == activity_id,
                        Activity.guild_id == guild.id,
                        Activity.leader_member_id == member_id,
                    )
                )
            ) is not None

    async def _deny_unless_authorized(
        self,
        interaction: discord.Interaction,
        permission_code: str,
        activity_id: int | None = None,
    ) -> bool:
        if await self._authorized(interaction, permission_code, activity_id):
            return True
        await interaction.response.send_message(
            f"No tienes el permiso `{permission_code}`.", ephemeral=True
        )
        return False

    @app_commands.command(name="actividad_crear", description="Crea y publica una actividad.")
    @app_commands.guild_only()
    @app_commands.choices(
        categoria=[
            app_commands.Choice(name="PvE", value="pve"),
            app_commands.Choice(name="PvP", value="pvp"),
            app_commands.Choice(name="Mundo abierto", value="open_world"),
            app_commands.Choice(name="Recolección", value="gathering"),
        ],
        ubicacion=[
            app_commands.Choice(name="Bridgewatch", value="Bridgewatch"),
            app_commands.Choice(name="Thetford", value="Thetford"),
            app_commands.Choice(name="Martlock", value="Martlock"),
            app_commands.Choice(name="Caerleon", value="Caerleon"),
            app_commands.Choice(name="Lymhurst", value="Lymhurst"),
            app_commands.Choice(name="Fort Sterling", value="Fort Sterling"),
        ],
    )
    async def create_activity(
        self,
        interaction: discord.Interaction,
        categoria: app_commands.Choice[str],
        titulo: str,
        inicio: str,
        ubicacion: app_commands.Choice[str],
        descripcion: str = "",
    ) -> None:
        if not await self._deny_unless_authorized(interaction, "activity.manage"):
            return
        guild = _guild(interaction)
        await interaction.response.defer(ephemeral=True)
        try:
            activity = await self.service.create_activity(
                guild_id=guild.id, guild_name=guild.name,
                actor_user_id=interaction.user.id, category=categoria.value,
                title=titulo, starts_at=_parse_start_time(inicio),
                location=ubicacion.value, capacity=None,
                description=descripcion, requirements="",
            )
            if interaction.channel is None:
                raise ValueError("No hay un canal donde publicar la actividad.")
            message = await interaction.channel.send(
                embed=await self._activity_embed(guild.id, activity),
                view=ActivityRoleView(self, activity.id, []),
            )
            await self.service.set_discord_message(
                guild_id=guild.id, guild_name=guild.name,
                actor_user_id=interaction.user.id, activity_id=activity.id,
                channel_id=message.channel.id, message_id=message.id,
            )
        except (ValueError, discord.HTTPException) as error:
            logger.exception("No se pudo crear/publicar la actividad")
            await interaction.followup.send(str(error), ephemeral=True)
            return
        await interaction.followup.send(
            f"Actividad #{activity.id} publicada. Añade sus roles y cupos con "
            "/actividad_rol_agregar.",
            ephemeral=True,
        )

    async def _autocomplete_game_role(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        if interaction.guild is None:
            return []
        roles = await self.service.list_game_roles(interaction.guild.id)
        return [
            app_commands.Choice(name=role.name, value=role.name)
            for role in roles if current.casefold() in role.name.casefold()
        ][:25]

    async def _autocomplete_activity(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[int]]:
        if interaction.guild is None:
            return []
        activities = await self.service.list_activities(interaction.guild.id, limit=25)
        query = current.strip().casefold()
        return [
            app_commands.Choice(
                name=f"#{activity.id} · {activity.title}"[:100],
                value=activity.id,
            )
            for activity in activities
            if not query or query in str(activity.id) or query in activity.title.casefold()
        ][:25]

    async def _activity_embed(
        self, guild_id: int, activity: Activity
    ) -> discord.Embed:
        embed = discord.Embed(
            title=activity.title,
            description=activity.description or "Actividad del gremio",
            color=discord.Color.blurple(),
        )
        embed.add_field(name="Categoría", value=activity.category, inline=True)
        embed.add_field(name="Inicio (UTC)", value=_format_utc(activity.starts_at), inline=True)
        embed.add_field(name="Ubicación", value=activity.location, inline=True)
        embed.add_field(
            name="Estado", value=_activity_status_label(activity.status), inline=True
        )
        roles = await self.service.role_signup_overview(
            guild_id=guild_id, activity_id=activity.id
        )
        if roles:
            lines = []
            for role in roles:
                users = role["user_ids"]
                names = ", ".join(f"<@{uid}>" for uid in users[:5]) or "Sin miembros"
                if len(users) > 5:
                    names += f" y {len(users) - 5} más"
                lines.append(
                    f"**{role['name']} {len(users)}/{role['capacity']}** · {names}"
                )
            chunks = []
            current = ""
            for line in lines:
                if current and len(current) + len(line) + 1 > 900:
                    chunks.append(current)
                    current = ""
                current = f"{current}\n{line}".strip()
            if current:
                chunks.append(current)
            for index, chunk in enumerate(chunks, start=1):
                embed.add_field(
                    name="Roles requeridos" if len(chunks) == 1 else f"Roles requeridos · {index}",
                    value=chunk,
                    inline=False,
                )
            embed.add_field(
                name="Miembros",
                value=f"{sum(int(role['capacity']) for role in roles)} cupos por rol",
                inline=True,
            )
        else:
            embed.add_field(
                name="Roles requeridos",
                value="El organizador está configurando los roles y sus cupos.",
                inline=False,
            )
        embed.set_footer(text=f"Actividad #{activity.id} · Pulsa el botón de tu rol para unirte")
        return embed

    def _role_view(
        self, activity_id: int, roles: list[dict[str, object]], *, is_open: bool = True
    ) -> "ActivityRoleView":
        return ActivityRoleView(self, activity_id, roles, is_open=is_open)

    async def _refresh_activity_post(self, guild_id: int, activity_id: int) -> None:
        activity = await self.service.get_activity(guild_id, activity_id)
        if activity is None or not activity.discord_channel_id or not activity.discord_message_id:
            return
        channel = self.bot.get_channel(activity.discord_channel_id)
        if channel is None:
            channel = await self.bot.fetch_channel(activity.discord_channel_id)
        message = await channel.fetch_message(activity.discord_message_id)
        roles = await self.service.role_signup_overview(
            guild_id=guild_id, activity_id=activity.id
        )
        await message.edit(
            embed=await self._activity_embed(guild_id, activity),
            view=self._role_view(activity.id, roles, is_open=activity.status == "open"),
        )

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        if self._views_restored:
            return
        await self.restore_role_views()
        self._views_restored = True

    async def restore_role_views(self) -> None:
        for guild in self.bot.guilds:
            for activity_id, message_id in await self.service.published_role_activities(guild.id):
                roles = await self.service.role_signup_overview(
                    guild_id=guild.id, activity_id=activity_id
                )
                if roles:
                    self.bot.add_view(self._role_view(activity_id, roles), message_id=message_id)

    @app_commands.command(name="rol_juego_crear", description="Crea un rol de Albion para las actividades.")
    @app_commands.guild_only()
    async def create_game_role(
        self, interaction: discord.Interaction, nombre: str
    ) -> None:
        if not await self._deny_unless_authorized(interaction, "activity.manage"):
            return
        try:
            role = await self.service.create_game_role(
                guild_id=_guild(interaction).id, name=nombre
            )
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.send_message(f"Rol creado: **{role.name}**.", ephemeral=True)

    @app_commands.command(name="rol_juego_eliminar", description="Elimina un rol de las opciones.")
    @app_commands.guild_only()
    @app_commands.autocomplete(nombre=_autocomplete_game_role)
    async def delete_game_role(self, interaction: discord.Interaction, nombre: str) -> None:
        if not await self._deny_unless_authorized(interaction, "activity.manage"):
            return
        try:
            await self.service.delete_game_role(
                guild_id=_guild(interaction).id, role_name=nombre
            )
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.send_message(f"Rol **{nombre}** eliminado.", ephemeral=True)

    @app_commands.command(name="actividad_rol_agregar", description="Añade un rol y sus cupos.")
    @app_commands.autocomplete(actividad_id=_autocomplete_activity)
    @app_commands.guild_only()
    @app_commands.autocomplete(rol=_autocomplete_game_role)
    async def add_activity_role(
        self, interaction: discord.Interaction, actividad_id: int, rol: str,
        miembros: app_commands.Range[int, 1, 25],
    ) -> None:
        if not await self._deny_unless_authorized(interaction, "activity.manage", actividad_id):
            return
        guild = _guild(interaction)
        try:
            await self.service.add_activity_role(
                guild_id=guild.id, activity_id=actividad_id,
                role_name=rol, capacity=miembros,
            )
            await self._refresh_activity_post(guild.id, actividad_id)
        except (ValueError, discord.HTTPException) as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.send_message(
            f"Se añadió **{rol}** con **0/{miembros}** cupos a la actividad #{actividad_id}.",
            ephemeral=True,
        )

    @app_commands.command(name="actividad_rol_quitar", description="Quita un rol de una actividad.")
    @app_commands.autocomplete(actividad_id=_autocomplete_activity)
    @app_commands.guild_only()
    @app_commands.autocomplete(rol=_autocomplete_game_role)
    async def remove_activity_role(
        self, interaction: discord.Interaction, actividad_id: int, rol: str
    ) -> None:
        if not await self._deny_unless_authorized(interaction, "activity.manage", actividad_id):
            return
        guild = _guild(interaction)
        try:
            await self.service.remove_activity_role(
                guild_id=guild.id, activity_id=actividad_id, role_name=rol
            )
            await self._refresh_activity_post(guild.id, actividad_id)
        except (ValueError, discord.HTTPException) as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.send_message(
            f"Se quitó **{rol}** de la actividad #{actividad_id}.", ephemeral=True
        )

    @app_commands.command(name="actividades", description="Muestra actividades recientes.")
    @app_commands.guild_only()
    async def list_activities(self, interaction: discord.Interaction) -> None:
        guild = _guild(interaction)
        activities = await self.service.list_activities(guild.id)
        if not activities:
            await interaction.response.send_message(
                "Todavía no hay actividades registradas.", ephemeral=True
            )
            return
        lines = [
            f"**#{item.id} {item.title}** · {item.category} · "
            f"{_activity_status_label(item.status)} · {_format_utc(item.starts_at)}"
            for item in activities
        ]
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    @app_commands.command(name="actividad_buscar", description="Busca actividades por fecha, categoría o miembro.")
    @app_commands.guild_only()
    @app_commands.choices(
        category=[
            app_commands.Choice(name="PvE", value="pve"),
            app_commands.Choice(name="PvP", value="pvp"),
            app_commands.Choice(name="Open World", value="open_world"),
            app_commands.Choice(name="Recolección", value="gathering"),
        ]
    )
    async def search_activities(
        self,
        interaction: discord.Interaction,
        desde: str | None = None,
        hasta: str | None = None,
        category: app_commands.Choice[str] | None = None,
        lider: discord.Member | None = None,
        participante: discord.Member | None = None,
    ) -> None:
        guild = _guild(interaction)
        try:
            start_after = _parse_datetime(desde) if desde else None
            start_before = _parse_datetime(hasta) if hasta else None
            if start_after and start_before and start_after >= start_before:
                raise ValueError("La fecha inicial debe ser anterior a la fecha final.")
            activities = await self.service.search_activities(
                guild.id,
                start_after=start_after,
                start_before=start_before,
                category=category.value if category else None,
                leader_user_id=lider.id if lider else None,
                participant_user_id=participante.id if participante else None,
            )
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        if not activities:
            await interaction.response.send_message("No hay resultados.", ephemeral=True)
            return
        lines = [
            f"**#{item.id} {item.title}** · {item.category} · "
            f"{_activity_status_label(item.status)} · {_format_utc(item.starts_at)}"
            for item in activities
        ]
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    @app_commands.command(name="informe_semanal", description="Genera un resumen de los últimos siete días.")
    @app_commands.guild_only()
    async def weekly_report(self, interaction: discord.Interaction) -> None:
        if not await self._deny_unless_authorized(interaction, "activity.economy"):
            return
        guild = _guild(interaction)
        end_at = datetime.now(timezone.utc)
        start_at = end_at - timedelta(days=7)
        report = await self.service.weekly_report(guild.id, start_at, end_at)
        await interaction.response.send_message(
            f"**Informe semanal UTC · {start_at:%d/%m %H:%M} a "
            f"{end_at:%d/%m %H:%M}**\n"
            f"Actividades: {report['activities']} "
            f"(finalizadas: {report['completed']})\n"
            f"Asistencias: {report['present']} · Ausencias: {report['absent']} "
            f"· Justificadas: {report['excused']}\n"
            f"Botín estimado: {report['estimated_silver']:,} Silver · "
            f"Ingresos reales: {report['actual_income']:,} · "
            f"Gastos: {report['expenses']:,} · Neto: {report['net_silver']:,} Silver",
            ephemeral=True,
        )

    async def _apply_activity_state(
        self, interaction: discord.Interaction, activity_id: int, new_state: str,
        reason: str = "",
    ) -> None:
        if not await self._deny_unless_authorized(
            interaction, "activity.manage", activity_id
        ):
            return
        guild = _guild(interaction)
        await interaction.response.defer(ephemeral=True)
        try:
            activity = await self.service.change_activity_state(
                guild_id=guild.id,
                guild_name=guild.name,
                actor_user_id=interaction.user.id,
                activity_id=activity_id,
                new_state=new_state,
                reason=reason,
            )
            await self._refresh_activity_post(guild.id, activity_id)
        except (ValueError, discord.HTTPException) as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        await interaction.followup.send(
            f"Actividad #{activity.id}: **{_activity_status_label(activity.status)}**.",
            ephemeral=True,
        )

    @app_commands.command(
        name="actividad_cerrar",
        description="Cierra las inscripciones aunque aún queden cupos libres.",
    )
    @app_commands.autocomplete(activity_id=_autocomplete_activity)
    @app_commands.guild_only()
    async def close_activity(
        self, interaction: discord.Interaction, activity_id: int
    ) -> None:
        await self._apply_activity_state(interaction, activity_id, "closed")

    @app_commands.command(
        name="actividad_finalizar",
        description="Marca la actividad cerrada como finalizada.",
    )
    @app_commands.autocomplete(activity_id=_autocomplete_activity)
    @app_commands.guild_only()
    async def finish_activity(
        self, interaction: discord.Interaction, activity_id: int
    ) -> None:
        await self._apply_activity_state(interaction, activity_id, "completed")

    @app_commands.command(
        name="actividad_cancelar",
        description="Cancela una actividad abierta o cerrada.",
    )
    @app_commands.autocomplete(activity_id=_autocomplete_activity)
    @app_commands.guild_only()
    async def cancel_activity(
        self, interaction: discord.Interaction, activity_id: int, motivo: str
    ) -> None:
        await self._apply_activity_state(
            interaction, activity_id, "cancelled", motivo
        )

    @app_commands.command(
        name="actividad_archivar",
        description="Archiva una actividad finalizada.",
    )
    @app_commands.autocomplete(activity_id=_autocomplete_activity)
    @app_commands.guild_only()
    async def archive_activity(
        self, interaction: discord.Interaction, activity_id: int
    ) -> None:
        await self._apply_activity_state(interaction, activity_id, "archived")

    @app_commands.command(name="cancelar_inscripcion", description="Cancela tu inscripción.")
    @app_commands.autocomplete(activity_id=_autocomplete_activity)
    @app_commands.guild_only()
    async def cancel_enrollment(
        self, interaction: discord.Interaction, activity_id: int
    ) -> None:
        guild = _guild(interaction)
        try:
            _, promoted_user_id = await self.service.cancel_enrollment(
                guild_id=guild.id,
                guild_name=guild.name,
                actor_user_id=interaction.user.id,
                activity_id=activity_id,
            )
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await self._refresh_activity_post(guild.id, activity_id)
        message = f"Cancelaste tu inscripción en la actividad #{activity_id}."
        if promoted_user_id:
            message += f" <@{promoted_user_id}> recibió la plaza liberada."
        await interaction.response.send_message(message, ephemeral=True)

    @app_commands.command(name="actividad_inscritos", description="Muestra inscritos y lista de espera.")
    @app_commands.autocomplete(activity_id=_autocomplete_activity)
    @app_commands.guild_only()
    async def list_enrollments(
        self, interaction: discord.Interaction, activity_id: int
    ) -> None:
        guild = _guild(interaction)
        activity = await self.service.get_activity(guild.id, activity_id)
        if activity is None:
            await interaction.response.send_message(
                "No encontré esa actividad en este servidor.", ephemeral=True
            )
            return
        entries = await self.service.list_enrollments(guild.id, activity_id)
        if not entries:
            await interaction.response.send_message(
                "No hay inscripciones para esta actividad.", ephemeral=True
            )
            return
        lines = []
        for enrollment, user_id in entries:
            if enrollment.status == "confirmed":
                lines.append(f"<@{user_id}> · confirmado")
            elif enrollment.status == "waitlisted":
                lines.append(
                    f"<@{user_id}> · espera #{enrollment.queue_position}"
                )
        await interaction.response.send_message(
            "\n".join(lines) or "No hay inscripciones activas.", ephemeral=True
        )

    @app_commands.command(name="asistencia", description="Registra la asistencia de un participante.")
    @app_commands.autocomplete(activity_id=_autocomplete_activity)
    @app_commands.guild_only()
    @app_commands.choices(
        status=[
            app_commands.Choice(name="Asistió", value="present"),
            app_commands.Choice(name="Ausente", value="absent"),
            app_commands.Choice(name="Justificado", value="excused"),
        ]
    )
    async def mark_attendance(
        self,
        interaction: discord.Interaction,
        activity_id: int,
        participante: discord.Member,
        status: app_commands.Choice[str],
        llegada: str | None = None,
        salida: str | None = None,
        notas: str = "",
    ) -> None:
        if not await self._deny_unless_authorized(
            interaction, "activity.attendance", activity_id
        ):
            return
        guild = _guild(interaction)
        try:
            arrived_at = _parse_datetime(llegada) if llegada else None
            if status.value == "present" and arrived_at is None:
                arrived_at = datetime.now(timezone.utc)
            attendance = await self.service.mark_attendance(
                guild_id=guild.id,
                guild_name=guild.name,
                actor_user_id=interaction.user.id,
                activity_id=activity_id,
                target_user_id=participante.id,
                status=status.value,
                arrived_at=arrived_at,
                left_at=_parse_datetime(salida) if salida else None,
                notes=notas,
            )
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.send_message(
            f"Asistencia de {participante.mention} guardada: **{attendance.status}**.",
            ephemeral=True,
        )

    @app_commands.command(name="actividad_resultado", description="Registra el resultado de una actividad.")
    @app_commands.autocomplete(activity_id=_autocomplete_activity)
    @app_commands.guild_only()
    @app_commands.choices(
        outcome=[
            app_commands.Choice(name="Éxito", value="success"),
            app_commands.Choice(name="Fracaso", value="failure"),
            app_commands.Choice(name="Parcial", value="partial"),
            app_commands.Choice(name="Desconocido", value="unknown"),
        ]
    )
    async def record_result(
        self,
        interaction: discord.Interaction,
        activity_id: int,
        outcome: app_commands.Choice[str],
        resumen: str,
    ) -> None:
        if not await self._deny_unless_authorized(
            interaction, "activity.results", activity_id
        ):
            return
        guild = _guild(interaction)
        try:
            result = await self.service.record_result(
                guild_id=guild.id,
                guild_name=guild.name,
                actor_user_id=interaction.user.id,
                activity_id=activity_id,
                summary=resumen,
                outcome=outcome.value,
            )
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.send_message(
            f"Resultado de la actividad #{activity_id} registrado (#{result.id}).",
            ephemeral=True,
        )

    @app_commands.command(name="ubicacion_crear", description="Registra una ubicación de almacenamiento.")
    @app_commands.guild_only()
    async def create_location(
        self,
        interaction: discord.Interaction,
        nombre: str,
        descripcion: str = "",
        banco_id: int | None = None,
    ) -> None:
        if not await self._deny_unless_authorized(interaction, "activity.storage"):
            return
        guild = _guild(interaction)
        try:
            location = await self.service.create_storage_location(
                guild_id=guild.id,
                guild_name=guild.name,
                actor_user_id=interaction.user.id,
                name=nombre,
                description=descripcion,
                bank_id=banco_id,
            )
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.send_message(
            f"Ubicación **{location.name}** registrada con ID `{location.id}`.",
            ephemeral=True,
        )

    @app_commands.command(name="banco_crear", description="Registra un banco lógico del gremio.")
    @app_commands.guild_only()
    async def create_bank(
        self,
        interaction: discord.Interaction,
        nombre: str,
        encargado: discord.Member | None = None,
    ) -> None:
        if not await self._deny_unless_authorized(interaction, "activity.storage"):
            return
        guild = _guild(interaction)
        try:
            bank = await self.service.create_bank(
                guild_id=guild.id,
                guild_name=guild.name,
                actor_user_id=interaction.user.id,
                name=nombre,
                manager_user_id=encargado.id if encargado else None,
            )
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.send_message(
            f"Banco **{bank.name}** registrado con ID `{bank.id}`.",
            ephemeral=True,
        )

    @app_commands.command(name="actividad_botin", description="Registra un objeto obtenido en una actividad.")
    @app_commands.autocomplete(activity_id=_autocomplete_activity)
    @app_commands.guild_only()
    async def add_loot(
        self,
        interaction: discord.Interaction,
        activity_id: int,
        objeto: str,
        cantidad: app_commands.Range[int, 1, 1_000_000],
        valor_estimado_unitario: app_commands.Range[int, 0, 2_000_000_000] | None = None,
        silver_real_recibido: app_commands.Range[int, 0, 2_000_000_000] | None = None,
        ubicacion_id: int | None = None,
    ) -> None:
        if not await self._deny_unless_authorized(
            interaction, "activity.results", activity_id
        ):
            return
        guild = _guild(interaction)
        try:
            loot = await self.service.add_loot(
                guild_id=guild.id,
                guild_name=guild.name,
                actor_user_id=interaction.user.id,
                activity_id=activity_id,
                item_name=objeto,
                quantity=cantidad,
                estimated_unit_silver=valor_estimado_unitario,
                actual_silver=silver_real_recibido,
                location_id=ubicacion_id,
            )
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        silver_label = (
            f" Silver real recibido: {loot.actual_silver:,}."
            if loot.actual_silver is not None
            else ""
        )
        await interaction.response.send_message(
            f"Registrado: {loot.quantity} × **{loot.item_name}**."
            f"{silver_label} El valor estimado no se cuenta como ingreso.",
            ephemeral=True,
        )

    @app_commands.command(
        name="actividad_silver",
        description="Registra un ingreso o gasto real de la actividad finalizada.",
    )
    @app_commands.autocomplete(activity_id=_autocomplete_activity)
    @app_commands.guild_only()
    @app_commands.choices(
        tipo=[
            app_commands.Choice(name="Ingreso", value="income"),
            app_commands.Choice(name="Gasto", value="expense"),
        ]
    )
    async def record_cash_flow(
        self,
        interaction: discord.Interaction,
        activity_id: int,
        tipo: app_commands.Choice[str],
        importe: app_commands.Range[int, 1, 2_000_000_000],
        descripcion: str,
    ) -> None:
        if not await self._deny_unless_authorized(
            interaction, "activity.economy", activity_id
        ):
            return
        guild = _guild(interaction)
        try:
            cash_flow = await self.service.record_cash_flow(
                guild_id=guild.id,
                guild_name=guild.name,
                actor_user_id=interaction.user.id,
                activity_id=activity_id,
                kind=tipo.value,
                amount=importe,
                description=descripcion,
            )
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        label = "Ingreso" if cash_flow.kind == "income" else "Gasto"
        await interaction.response.send_message(
            f"{label} de {cash_flow.amount:,} Silver registrado para #{activity_id}.",
            ephemeral=True,
        )

    @app_commands.command(name="botin_mover", description="Registra depósito, traslado o retiro de botín.")
    @app_commands.guild_only()
    async def move_loot(
        self,
        interaction: discord.Interaction,
        botin_id: int,
        cantidad: app_commands.Range[int, 1, 1_000_000],
        origen_id: int | None = None,
        destino_id: int | None = None,
    ) -> None:
        if not await self._deny_unless_authorized(interaction, "activity.storage"):
            return
        guild = _guild(interaction)
        try:
            movement = await self.service.move_loot(
                guild_id=guild.id,
                guild_name=guild.name,
                actor_user_id=interaction.user.id,
                loot_id=botin_id,
                quantity=cantidad,
                from_location_id=origen_id,
                to_location_id=destino_id,
            )
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.send_message(
            f"Movimiento registrado: {movement.movement_type}, {movement.quantity} unidades.",
            ephemeral=True,
        )

    @app_commands.command(name="actividad_auditoria", description="Consulta cambios recientes de una actividad.")
    @app_commands.autocomplete(activity_id=_autocomplete_activity)
    @app_commands.guild_only()
    async def activity_audit(
        self, interaction: discord.Interaction, activity_id: int
    ) -> None:
        if not await self._deny_unless_authorized(interaction, "activity.audit"):
            return
        guild = _guild(interaction)
        activity = await self.service.get_activity(guild.id, activity_id)
        if activity is None:
            await interaction.response.send_message(
                "No encontré esa actividad en este servidor.", ephemeral=True
            )
            return
        entries = await self.service.get_audit_entries(guild.id, activity_id)
        if not entries:
            await interaction.response.send_message(
                "No hay eventos de auditoría para esta actividad.", ephemeral=True
            )
            return
        lines = [
            f"`{entry.action}` · <@{(await self._actor_user_id(guild.id, entry.actor_member_id))}> "
            f"· <t:{_unix_timestamp(entry.occurred_at)}:R>"
            for entry in entries[:10]
        ]
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    async def _actor_user_id(self, guild_id: int, member_id: int) -> int:
        async with self.bot.database.sessions() as session:
            user_id = await session.scalar(
                select(GuildMember.discord_user_id).where(
                    GuildMember.guild_id == guild_id, GuildMember.id == member_id
                )
            )
        return user_id or 0


async def setup(bot: BotProtocol) -> None:
    await bot.add_cog(ActivityCog(bot))
