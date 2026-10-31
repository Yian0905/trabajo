import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import select

from bot.main_types import BotProtocol
from bot.models import Activity, GuildMember
from bot.permissions import has_permission
from bot.services.activities import ACTIVITY_STATES, ActivityService

logger = logging.getLogger(__name__)


def _guild(interaction: discord.Interaction) -> discord.Guild:
    if interaction.guild is None:
        raise app_commands.CheckFailure("Este comando solo funciona dentro de un servidor.")
    return interaction.guild


def _parse_datetime(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError(
            "Fecha inválida. Usa ISO 8601 con zona horaria, por ejemplo "
            "2026-11-01T19:30:00-05:00."
        ) from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("La fecha debe incluir zona horaria (por ejemplo -05:00 o Z).")
    return parsed.astimezone(timezone.utc)


def _unix_timestamp(value: datetime) -> int:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return int(value.timestamp())


class ActivityCog(commands.Cog):
    def __init__(self, bot: BotProtocol) -> None:
        self.bot = bot
        self.service: ActivityService = bot.activity_service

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
        category=[
            app_commands.Choice(name="PvE", value="pve"),
            app_commands.Choice(name="PvP", value="pvp"),
            app_commands.Choice(name="Open World", value="open_world"),
            app_commands.Choice(name="Recolección", value="gathering"),
        ]
    )
    async def create_activity(
        self,
        interaction: discord.Interaction,
        category: app_commands.Choice[str],
        title: str,
        starts_at: str,
        location: str,
        capacity: app_commands.Range[int, 1, 200] | None = None,
        description: str = "",
        requirements: str = "",
    ) -> None:
        if not await self._deny_unless_authorized(interaction, "activity.manage"):
            return
        guild = _guild(interaction)
        await interaction.response.defer(ephemeral=True)
        try:
            activity = await self.service.create_activity(
                guild_id=guild.id,
                guild_name=guild.name,
                actor_user_id=interaction.user.id,
                category=category.value,
                title=title,
                starts_at=_parse_datetime(starts_at),
                location=location,
                capacity=capacity,
                description=description,
                requirements=requirements,
            )
        except ValueError as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return

        embed = discord.Embed(
            title=activity.title,
            description=activity.description or "Actividad del gremio",
            color=discord.Color.blurple(),
        )
        embed.add_field(name="Categoría", value=activity.category, inline=True)
        embed.add_field(name="Inicio", value=discord.utils.format_dt(activity.starts_at, "F"), inline=True)
        embed.add_field(name="Ubicación", value=activity.location, inline=True)
        if activity.requirements:
            embed.add_field(name="Requisitos", value=activity.requirements, inline=False)
        embed.add_field(
            name="Cupos",
            value=str(activity.capacity) if activity.capacity is not None else "Ilimitados",
            inline=True,
        )
        embed.set_footer(text=f"Actividad #{activity.id} | Inscríbete con /inscribirme")
        try:
            if interaction.channel is None:
                await interaction.followup.send(
                    f"Actividad #{activity.id} creada, pero no hay un canal donde publicarla.",
                    ephemeral=True,
                )
                return
            message = await interaction.channel.send(embed=embed)
        except discord.HTTPException:
            logger.exception("No se pudo publicar la actividad %s", activity.id)
            await interaction.followup.send(
                f"Actividad #{activity.id} creada, pero no pude publicarla en este canal. "
                "Verifica los permisos del bot.",
                ephemeral=True,
            )
            return
        await self.service.set_discord_message(
            guild_id=guild.id,
            guild_name=guild.name,
            actor_user_id=interaction.user.id,
            activity_id=activity.id,
            channel_id=message.channel.id,
            message_id=message.id,
        )
        await interaction.followup.send(
            f"Actividad #{activity.id} creada y publicada.", ephemeral=True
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
            f"{item.status} · {discord.utils.format_dt(item.starts_at, 'R')}"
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
            f"**#{item.id} {item.title}** · {item.category} · {item.status} · "
            f"{discord.utils.format_dt(item.starts_at, 'F')}"
            for item in activities
        ]
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    @app_commands.command(name="informe_semanal", description="Genera un resumen de los últimos siete días.")
    @app_commands.guild_only()
    async def weekly_report(self, interaction: discord.Interaction) -> None:
        if not await self._deny_unless_authorized(interaction, "activity.economy"):
            return
        guild = _guild(interaction)
        tz = ZoneInfo(await self.service.get_guild_timezone(guild.id))
        local_end = datetime.now(tz)
        local_start = local_end - timedelta(days=7)
        start_at = local_start.astimezone(timezone.utc)
        end_at = local_end.astimezone(timezone.utc)
        report = await self.service.weekly_report(guild.id, start_at, end_at)
        await interaction.response.send_message(
            f"**Informe semanal · {local_start:%d/%m %H:%M} a "
            f"{local_end:%d/%m %H:%M} ({tz.key})**\n"
            f"Actividades: {report['activities']} "
            f"(finalizadas: {report['completed']})\n"
            f"Asistencias: {report['present']} · Ausencias: {report['absent']} "
            f"· Justificadas: {report['excused']}\n"
            f"Botín estimado: {report['estimated_silver']:,} Silver · "
            f"Ingresos reales: {report['actual_income']:,} · "
            f"Gastos: {report['expenses']:,} · Neto: {report['net_silver']:,} Silver",
            ephemeral=True,
        )

    @app_commands.command(name="actividad_estado", description="Cambia el estado de una actividad.")
    @app_commands.guild_only()
    @app_commands.choices(
        state=[app_commands.Choice(name=state, value=state) for state in ACTIVITY_STATES]
    )
    async def change_state(
        self,
        interaction: discord.Interaction,
        activity_id: int,
        state: app_commands.Choice[str],
        reason: str = "",
    ) -> None:
        if not await self._deny_unless_authorized(
            interaction, "activity.manage", activity_id
        ):
            return
        guild = _guild(interaction)
        try:
            activity = await self.service.change_activity_state(
                guild_id=guild.id,
                guild_name=guild.name,
                actor_user_id=interaction.user.id,
                activity_id=activity_id,
                new_state=state.value,
                reason=reason,
            )
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.send_message(
            f"La actividad #{activity.id} ahora está en estado **{activity.status}**."
            + (f" Motivo: {reason}" if reason else ""),
            ephemeral=True,
        )

    @app_commands.command(name="inscribirme", description="Solicita una plaza en una actividad.")
    @app_commands.guild_only()
    async def enroll(
        self,
        interaction: discord.Interaction,
        activity_id: int,
        personaje: str | None = None,
    ) -> None:
        guild = _guild(interaction)
        try:
            enrollment, queue_position = await self.service.enroll(
                guild_id=guild.id,
                guild_name=guild.name,
                actor_user_id=interaction.user.id,
                activity_id=activity_id,
                character_name=personaje,
            )
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        if enrollment.status == "confirmed":
            message = f"Inscripción confirmada para la actividad #{activity_id}."
        else:
            message = (
                f"Actividad llena. Estás en la lista de espera, posición {queue_position}."
            )
        await interaction.response.send_message(message, ephemeral=True)

    @app_commands.command(name="cancelar_inscripcion", description="Cancela tu inscripción.")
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
        message = f"Cancelaste tu inscripción en la actividad #{activity_id}."
        if promoted_user_id:
            message += f" <@{promoted_user_id}> recibió la plaza liberada."
        await interaction.response.send_message(message, ephemeral=True)

    @app_commands.command(
        name="inscripcion_gestionar",
        description="Confirma o rechaza una inscripción.",
    )
    @app_commands.guild_only()
    @app_commands.choices(
        estado=[
            app_commands.Choice(name="Confirmar", value="confirmed"),
            app_commands.Choice(name="Rechazar", value="rejected"),
        ]
    )
    async def moderate_enrollment(
        self,
        interaction: discord.Interaction,
        activity_id: int,
        miembro: discord.Member,
        estado: app_commands.Choice[str],
        motivo: str = "",
        personaje: str | None = None,
    ) -> None:
        if not await self._deny_unless_authorized(
            interaction, "activity.manage", activity_id
        ):
            return
        guild = _guild(interaction)
        try:
            enrollment, promoted_user_id = await self.service.moderate_enrollment(
                guild_id=guild.id,
                guild_name=guild.name,
                actor_user_id=interaction.user.id,
                activity_id=activity_id,
                target_user_id=miembro.id,
                new_status=estado.value,
                reason=motivo,
                character_name=personaje,
            )
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        message = f"Inscripción de {miembro.mention}: **{enrollment.status}**."
        if promoted_user_id:
            message += f" <@{promoted_user_id}> recibió la plaza liberada."
        await interaction.response.send_message(message, ephemeral=True)

    @app_commands.command(name="actividad_inscritos", description="Muestra inscritos y lista de espera.")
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
            attendance = await self.service.mark_attendance(
                guild_id=guild.id,
                guild_name=guild.name,
                actor_user_id=interaction.user.id,
                activity_id=activity_id,
                target_user_id=participante.id,
                status=status.value,
                arrived_at=_parse_datetime(llegada) if llegada else None,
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
