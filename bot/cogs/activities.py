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


def _exclusive_end_datetime(value: str) -> datetime:
    parsed = _parse_datetime(value)
    raw = value.strip()
    time_part = raw.split("T", 1)[1] if "T" in raw else raw.split(maxsplit=1)[-1]
    if time_part.count(":") >= 2:
        return parsed + timedelta(microseconds=1)
    return parsed + timedelta(minutes=1)


def _format_utc(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _activity_status_label(status: str) -> str:
    return {
        "open": "Abierta",
        "closed": "Cerrada · inscripciones cerradas",
        "completed": "Finalizada",
        "cancelled": "Archivada · no realizada",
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
        status: str = "open",
    ) -> None:
        super().__init__(timeout=None)
        self.cog = cog
        self.activity_id = activity_id
        self.status = status
        for index, role in enumerate(roles):
            occupied = len(role["user_ids"])
            capacity = int(role["capacity"])
            role_name = str(role["name"])
            normalized_name = role_name.casefold()
            emoji = next(
                (
                    icon
                    for keyword, icon in (
                        ("flam", "🔥"),
                        ("tank", "🛡️"),
                        ("tanque", "🛡️"),
                        ("dps", "⚔️"),
                        ("heler", "✨"),
                        ("healer", "✨"),
                        ("sanador", "✨"),
                        ("curandero", "✨"),
                        ("support", "✨"),
                        ("buffer", "✨"),
                    )
                    if keyword in normalized_name
                ),
                None,
            )
            button = discord.ui.Button(
                label=f"{role_name} · {occupied}/{capacity}"[:80],
                emoji=emoji,
                style=(
                    discord.ButtonStyle.secondary
                    if occupied >= capacity
                    else discord.ButtonStyle.primary
                ),
                custom_id=f"activity_role:{activity_id}:{role['slot_id']}",
                disabled=status != "open",
                row=index // 5,
            )
            button.callback = self._callback(int(role["slot_id"]))
            self.add_item(button)

        if len(roles) <= 20 and self.status in {"open", "closed", "completed"}:
            self._add_activity_action(activity_id, "Cerrar", "open")
            self._add_activity_action(activity_id, "Finalizar", "closed")
            self._add_activity_action(activity_id, "Registrar Silver", "completed")

    def _add_activity_action(
        self, activity_id: int, label: str, available_status: str
    ) -> None:
        if available_status == "open":
            custom_id = f"activity_close:{activity_id}"
            callback = self._close_activity
            style = discord.ButtonStyle.primary
        elif available_status == "closed":
            custom_id = f"activity_finalize:{activity_id}"
            callback = self._finalize_activity
            style = discord.ButtonStyle.success
        else:
            custom_id = f"activity_silver:{activity_id}"
            callback = self._record_silver
            style = discord.ButtonStyle.secondary
        button = discord.ui.Button(
            label=label,
            style=style,
            custom_id=custom_id,
            disabled=self.status != available_status,
            row=4,
        )
        button.callback = callback
        self.add_item(button)

    async def _close_activity(self, interaction: discord.Interaction) -> None:
        await self.cog._apply_activity_state(
            interaction, self.activity_id, "closed"
        )

    async def _finalize_activity(self, interaction: discord.Interaction) -> None:
        await self.cog._apply_activity_state(
            interaction, self.activity_id, "completed"
        )

    async def _record_silver(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "Usa este botón dentro del servidor.", ephemeral=True
            )
            return
        if not await self.cog._authorized(
            interaction, "activity.economy", self.activity_id
        ):
            await interaction.response.send_message(
                "No tienes permiso para registrar Silver en esta actividad.",
                ephemeral=True,
            )
            return
        activity = await self.cog.service.get_activity(
            interaction.guild.id, self.activity_id
        )
        if activity is None:
            await interaction.response.send_message(
                "La actividad ya no existe.", ephemeral=True
            )
            return
        if activity.status != "completed":
            await interaction.response.send_message(
                "Finaliza la actividad antes de registrar el Silver.",
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(
            ActivitySilverModal(self.cog, self.activity_id)
        )

    def _callback(self, role_slot_id: int):
        async def callback(interaction: discord.Interaction) -> None:
            if interaction.guild is None:
                await interaction.response.send_message("Usa este botón dentro del servidor.", ephemeral=True)
                return
            await interaction.response.defer()
            try:
                _, action, promoted_user_id = await self.cog.service.enroll_for_game_role(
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
                    self.activity_id, roles, status=activity.status
                ),
            )
            selected_role = next(
                (role["name"] for role in roles if role["slot_id"] == role_slot_id),
                "rol",
            )
            if action == "cancelled":
                response_message = "Cancelaste tu inscripción con el mismo botón."
                if promoted_user_id:
                    response_message += f" <@{promoted_user_id}> recibió tu cupo."
            else:
                response_message = f"Tu inscripción ahora está en **{selected_role}**."
            await interaction.followup.send(response_message, ephemeral=True)
        return callback


class ActivitySilverModal(discord.ui.Modal, title="Registrar Silver"):
    amount = discord.ui.TextInput(
        label="Silver generado en la actividad",
        placeholder="Ejemplo: 1250000",
        min_length=1,
        max_length=10,
        required=True,
    )

    def __init__(self, cog: "ActivityCog", activity_id: int) -> None:
        super().__init__(timeout=180)
        self.cog = cog
        self.activity_id = activity_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "Usa este formulario dentro del servidor.", ephemeral=True
            )
            return
        if not await self.cog._authorized(
            interaction, "activity.economy", self.activity_id
        ):
            await interaction.response.send_message(
                "No tienes permiso para registrar Silver en esta actividad.",
                ephemeral=True,
            )
            return
        raw_amount = str(self.amount.value).strip()
        if not raw_amount.isdigit():
            await interaction.response.send_message(
                "Escribe el Silver como un número entero, sin separadores.",
                ephemeral=True,
            )
            return
        amount = int(raw_amount)
        if not 1 <= amount <= 2_000_000_000:
            await interaction.response.send_message(
                "El monto debe estar entre 1 y 2.000.000.000 Silver.",
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True)
        try:
            await self.cog.service.record_activity_silver(
                guild_id=interaction.guild.id,
                guild_name=interaction.guild.name,
                actor_user_id=interaction.user.id,
                activity_id=self.activity_id,
                amount=amount,
            )
        except ValueError as error:
            await interaction.edit_original_response(content=str(error))
            return
        try:
            await self.cog._refresh_activity_post(
                interaction.guild.id, self.activity_id
            )
        except discord.HTTPException:
            logger.exception(
                "Se guardó el Silver, pero no se actualizó la tarjeta de actividad #%s",
                self.activity_id,
            )
        await interaction.edit_original_response(
            content=f"Silver de la actividad #{self.activity_id} guardado: **{amount:,}**."
        )


class ActivityArchiveReasonModal(
    discord.ui.Modal, title="Archivar actividad sin realizarse"
):
    reason = discord.ui.TextInput(
        label="Motivo para archivar",
        placeholder="Indica por qué no se realizó la actividad",
        min_length=3,
        max_length=500,
        required=True,
    )

    def __init__(self, cog: "ActivityCog", activity_id: int) -> None:
        super().__init__(timeout=180)
        self.cog = cog
        self.activity_id = activity_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.cog._apply_activity_state(
            interaction,
            self.activity_id,
            "archived",
            str(self.reason.value),
        )


class ActivityManagementView(discord.ui.View):
    def __init__(self, cog: "ActivityCog", activity: Activity) -> None:
        super().__init__(timeout=180)
        self.cog = cog
        self.activity_id = activity.id
        if activity.status == "open":
            self._add_state_button(
                "Cerrar inscripciones", "closed", discord.ButtonStyle.primary
            )
            self._add_archive_without_completion_button()
        elif activity.status == "closed":
            self._add_state_button(
                "Finalizar actividad", "completed", discord.ButtonStyle.success
            )
            self._add_archive_without_completion_button()
        elif activity.status == "completed":
            self._add_state_button(
                "Archivar actividad", "archived", discord.ButtonStyle.secondary
            )

    def _add_state_button(
        self, label: str, new_state: str, style: discord.ButtonStyle
    ) -> None:
        button = discord.ui.Button(label=label, style=style)

        async def callback(interaction: discord.Interaction) -> None:
            await self.cog._apply_activity_state(
                interaction, self.activity_id, new_state
            )

        button.callback = callback
        self.add_item(button)

    def _add_archive_without_completion_button(self) -> None:
        button = discord.ui.Button(
            label="Archivar sin realizar", style=discord.ButtonStyle.danger
        )

        async def callback(interaction: discord.Interaction) -> None:
            await interaction.response.send_modal(
                ActivityArchiveReasonModal(self.cog, self.activity_id)
            )

        button.callback = callback
        self.add_item(button)


class ActivityHistoryPurgeConfirmationView(discord.ui.View):
    def __init__(
        self, cog: "ActivityCog", activity_ids: list[int], owner_user_id: int
    ) -> None:
        super().__init__(timeout=180)
        self.cog = cog
        self.activity_ids = activity_ids
        self.owner_user_id = owner_user_id

    @discord.ui.button(
        label="Eliminar historial permanentemente",
        style=discord.ButtonStyle.danger,
    )
    async def confirm(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if interaction.user.id != self.owner_user_id:
            await interaction.response.send_message(
                "Solo quien preparó esta limpieza puede confirmarla.", ephemeral=True
            )
            return
        if interaction.guild is None or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "Esta acción requiere permisos de administrador del servidor.",
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True)
        try:
            deleted_posts = await self.cog.service.purge_inactive_activities(
                guild_id=interaction.guild.id,
                guild_name=interaction.guild.name,
                actor_user_id=interaction.user.id,
                activity_ids=self.activity_ids,
            )
        except ValueError as error:
            await interaction.edit_original_response(
                content=str(error), view=None
            )
            return
        failed_posts = 0
        for item in deleted_posts:
            channel_id = item["discord_channel_id"]
            message_id = item["discord_message_id"]
            if not channel_id or not message_id:
                continue
            try:
                channel = interaction.guild.get_channel(channel_id)
                if channel is None:
                    channel = await interaction.guild.fetch_channel(channel_id)
                if not hasattr(channel, "fetch_message"):
                    failed_posts += 1
                    continue
                message = await channel.fetch_message(message_id)
                await message.delete()
            except discord.NotFound:
                continue
            except discord.HTTPException:
                failed_posts += 1
                logger.exception(
                    "No se pudo quitar el anuncio de la actividad eliminada #%s",
                    item["id"],
                )
        result_message = (
            f"Eliminé permanentemente {len(deleted_posts)} actividades y sus registros "
            "relacionados. Los informes calculados ya no las incluirán."
        )
        if failed_posts:
            result_message += (
                f" No pude quitar {failed_posts} anuncio(s) de Discord; revísalos "
                "porque sus botones ya no encontrarán la actividad."
            )
        await interaction.edit_original_response(
            content=result_message, view=None
        )

    @discord.ui.button(label="Cancelar limpieza", style=discord.ButtonStyle.secondary)
    async def cancel(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if interaction.user.id != self.owner_user_id:
            await interaction.response.send_message(
                "Solo quien preparó esta limpieza puede cancelarla.", ephemeral=True
            )
            return
        await interaction.response.edit_message(
            content="Limpieza cancelada. No se eliminó ningún dato.", view=None
        )


class AttendanceDetailsModal(discord.ui.Modal, title="Detalles de asistencia"):
    arrival = discord.ui.TextInput(
        label="Llegada UTC (opcional)",
        placeholder="YYYY-MM-DD HH:MM; si está vacío, usa la hora actual",
        max_length=32,
        required=False,
    )
    departure = discord.ui.TextInput(
        label="Salida UTC (opcional)",
        placeholder="YYYY-MM-DD HH:MM",
        max_length=32,
        required=False,
    )
    notes = discord.ui.TextInput(
        label="Notas (opcional)",
        max_length=500,
        required=False,
    )

    def __init__(
        self,
        cog: "ActivityCog",
        activity_id: int,
        target_user_ids: list[int],
        status: str,
    ) -> None:
        super().__init__(timeout=180)
        self.cog = cog
        self.activity_id = activity_id
        self.target_user_ids = target_user_ids
        self.status = status

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "Usa este formulario dentro del servidor.",
                ephemeral=True,
            )
            return
        if not await self.cog._authorized(
            interaction, "activity.attendance", self.activity_id
        ):
            await interaction.response.send_message(
                "Ya no tienes permiso para registrar asistencia.", ephemeral=True
            )
            return
        try:
            arrived_at = (
                _parse_datetime(str(self.arrival.value))
                if str(self.arrival.value).strip()
                else (
                    datetime.now(timezone.utc)
                    if self.status == "present"
                    else None
                )
            )
            left_at = (
                _parse_datetime(str(self.departure.value))
                if str(self.departure.value).strip()
                else None
            )
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        try:
            count = await self.cog.service.mark_attendance_bulk(
                guild_id=interaction.guild.id,
                guild_name=interaction.guild.name,
                actor_user_id=interaction.user.id,
                activity_id=self.activity_id,
                target_user_ids=self.target_user_ids,
                status=self.status,
                arrived_at=arrived_at,
                left_at=left_at,
                notes=str(self.notes.value),
            )
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.send_message(
            f"Registré la asistencia de **{count}** participante(s): "
            f"**{self.status}**.",
            ephemeral=True,
        )


class AttendanceView(discord.ui.View):
    def __init__(
        self,
        cog: "ActivityCog",
        activity_id: int,
        owner_user_id: int,
        participants: list[tuple[int, str]],
        *,
        page: int = 0,
        status: str = "present",
    ) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.activity_id = activity_id
        self.owner_user_id = owner_user_id
        self.participants = participants
        self.page = page
        self.selected_user_ids: list[int] = []
        self.status = status
        page_participants = participants[page * 25 : (page + 1) * 25]
        self.members = discord.ui.Select(
            placeholder="Elige hasta 25 inscritos confirmados",
            min_values=1,
            max_values=min(25, len(page_participants)),
            options=[
                discord.SelectOption(
                    label=name[:100],
                    value=str(user_id),
                )
                for user_id, name in page_participants
            ],
            row=0,
        )
        self.members.callback = self._remember_selection
        self.add_item(self.members)
        self.attendance_status = discord.ui.Select(
            placeholder="Estado de asistencia",
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(
                    label=label,
                    value=value,
                    default=value == status,
                )
                for label, value in (
                    ("Asistió", "present"),
                    ("Ausente", "absent"),
                    ("Justificado", "excused"),
                )
            ],
            row=1,
        )
        self.attendance_status.callback = self._remember_status
        self.add_item(self.attendance_status)
        self.previous_page.disabled = page == 0
        self.next_page.disabled = (page + 1) * 25 >= len(participants)

    async def _remember_selection(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.owner_user_id:
            await interaction.response.send_message(
                "Solo quien abrió esta lista puede seleccionar participantes.",
                ephemeral=True,
            )
            return
        self.selected_user_ids = [int(value) for value in self.members.values]
        await interaction.response.defer()

    async def _remember_status(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.owner_user_id:
            await interaction.response.send_message(
                "Solo quien abrió esta lista puede cambiar el estado.",
                ephemeral=True,
            )
            return
        self.status = self.attendance_status.values[0]
        await interaction.response.defer()

    async def _change_page(
        self, interaction: discord.Interaction, page: int
    ) -> None:
        if interaction.user.id != self.owner_user_id:
            await interaction.response.send_message(
                "Solo quien abrió esta lista puede navegarla.", ephemeral=True
            )
            return
        await interaction.response.edit_message(
            view=AttendanceView(
                self.cog,
                self.activity_id,
                self.owner_user_id,
                self.participants,
                page=page,
                status=self.status,
            )
        )

    @discord.ui.button(
        label="Anterior", style=discord.ButtonStyle.secondary, row=2
    )
    async def previous_page(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self._change_page(interaction, self.page - 1)

    @discord.ui.button(
        label="Siguiente", style=discord.ButtonStyle.secondary, row=2
    )
    async def next_page(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self._change_page(interaction, self.page + 1)

    @discord.ui.button(label="Continuar", style=discord.ButtonStyle.success, row=2)
    async def continue_to_details(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if interaction.user.id != self.owner_user_id:
            await interaction.response.send_message(
                "Solo quien abrió esta lista puede guardar asistencia.",
                ephemeral=True,
            )
            return
        if not self.selected_user_ids:
            await interaction.response.send_message(
                "Primero selecciona a quienes quieres marcar.", ephemeral=True
            )
            return
        await interaction.response.send_modal(
            AttendanceDetailsModal(
                self.cog,
                self.activity_id,
                self.selected_user_ids,
                self.status,
            )
        )


class PayoutBatchView(discord.ui.View):
    def __init__(
        self, cog: "ActivityCog", settlement_id: int, owner_user_id: int
    ) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.settlement_id = settlement_id
        self.owner_user_id = owner_user_id
        self.selected_user_ids: list[int] = []
        self.members = discord.ui.UserSelect(
            placeholder="Selecciona hasta 25 miembros con pago pendiente",
            min_values=1,
            max_values=25,
        )
        self.members.callback = self._remember_selection
        self.add_item(self.members)

    async def _remember_selection(
        self, interaction: discord.Interaction
    ) -> None:
        if interaction.user.id != self.owner_user_id:
            await interaction.response.send_message(
                "Solo quien abrió esta cuenta puede seleccionar miembros.",
                ephemeral=True,
            )
            return
        self.selected_user_ids = [member.id for member in self.members.values]
        await interaction.response.defer()

    @discord.ui.button(label="Revisar pagos seleccionados", style=discord.ButtonStyle.primary)
    async def review_selection(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if interaction.user.id != self.owner_user_id:
            await interaction.response.send_message(
                "Solo quien abrió esta cuenta puede actualizar los pagos.",
                ephemeral=True,
            )
            return
        user_ids = self.selected_user_ids
        if not user_ids:
            await interaction.response.send_message(
                "Primero selecciona los miembros a los que ya pagaste.",
                ephemeral=True,
            )
            return
        await self.cog._request_payout_batch(
            interaction, self.settlement_id, user_ids
        )


class FinalPayoutConfirmationView(discord.ui.View):
    def __init__(
        self,
        cog: "ActivityCog",
        settlement_id: int,
        target_user_ids: list[int],
        owner_user_id: int,
    ) -> None:
        super().__init__(timeout=180)
        self.cog = cog
        self.settlement_id = settlement_id
        self.target_user_ids = target_user_ids
        self.owner_user_id = owner_user_id

    @discord.ui.button(
        label="Confirmar y cerrar cuenta",
        style=discord.ButtonStyle.danger,
    )
    async def confirm(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if interaction.user.id != self.owner_user_id:
            await interaction.response.send_message(
                "Solo quien abrió la confirmación puede continuar.",
                ephemeral=True,
            )
            return
        if not await self.cog._authorized(interaction, "activity.economy"):
            await interaction.response.send_message(
                "Ya no tienes permiso para actualizar pagos.", ephemeral=True
            )
            return
        await self.cog._apply_payout_batch(
            interaction, self.settlement_id, self.target_user_ids
        )

    @discord.ui.button(label="Volver", style=discord.ButtonStyle.secondary)
    async def cancel(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if interaction.user.id != self.owner_user_id:
            await interaction.response.send_message(
                "Solo quien abrió la confirmación puede cancelarla.",
                ephemeral=True,
            )
            return
        await interaction.response.edit_message(
            content="No se actualizaron los pagos.",
            view=None,
        )


class WeeklyReportSettlementView(discord.ui.View):
    def __init__(
        self,
        cog: "ActivityCog",
        owner_user_id: int,
        start_at: datetime,
        end_at: datetime,
        guild_percent: int,
    ) -> None:
        super().__init__(timeout=300)
        self.cog = cog
        self.owner_user_id = owner_user_id
        self.start_at = start_at
        self.end_at = end_at
        self.guild_percent = guild_percent

    @discord.ui.button(
        label="Crear cuenta de pago con este periodo",
        style=discord.ButtonStyle.success,
    )
    async def create_settlement(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if interaction.user.id != self.owner_user_id:
            await interaction.response.send_message(
                "Solo quien generó el informe puede crear la cuenta desde aquí.",
                ephemeral=True,
            )
            return
        if interaction.guild is None:
            await interaction.response.send_message(
                "Usa esta opción dentro del servidor.", ephemeral=True
            )
            return
        if not await self.cog._authorized(interaction, "activity.economy"):
            await interaction.response.send_message(
                "Ya no tienes permiso para crear cuentas de pago.",
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True)
        try:
            settlement = await self.cog.service.create_silver_settlement(
                guild_id=interaction.guild.id,
                guild_name=interaction.guild.name,
                actor_user_id=interaction.user.id,
                start_at=self.start_at,
                end_at=self.end_at,
                guild_percent=self.guild_percent,
            )
        except ValueError as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        details = await self.cog.service.get_settlement_details(
            interaction.guild.id, settlement.id
        )
        if details is None:
            await interaction.edit_original_response(view=None)
            await interaction.followup.send(
                f"Se creó la cuenta **#{settlement.id}**, pero no pude cargar su "
                "detalle. Consulta `/pagos` para revisarla.",
                ephemeral=True,
            )
            return
        activity_reports = details["activities"]
        user_ids = {
            user_id
            for item in activity_reports
            for user_id in item["attendee_ids"]
        }
        user_ids.update(
            item["creator_user_id"]
            for item in activity_reports
            if item["creator_user_id"] is not None
        )
        names = await self.cog._display_member_names(interaction.guild, user_ids)
        await interaction.edit_original_response(view=None)
        await interaction.followup.send(
            f"Cuenta de pago **#{settlement.id}** creada con el mismo periodo y "
            f"porcentaje del informe. Total: **{settlement.gross_silver:,} Silver**; "
            f"gremio: **{settlement.guild_silver:,}**; miembros: "
            f"**{settlement.distributed_silver:,}**. Usa `/pagos` para revisar "
            "y marcar los pagos.",
            ephemeral=True,
        )
        lines: list[str] = []
        for item in activity_reports:
            creator_user_id = item["creator_user_id"]
            creator_name = (
                names.get(creator_user_id, f"<@{creator_user_id}>")
                if creator_user_id is not None
                else "No disponible"
            )
            attendee_names = ", ".join(
                names[user_id] for user_id in item["attendee_ids"]
            ) or "Sin asistentes"
            lines.append(
                f"**#{item['id']} {item['title']}** · "
                f"Creador: {creator_name} · "
                f"Silver: {item['gross_silver']:,} · "
                f"Participantes: {attendee_names}"
            )
        chunks: list[str] = []
        current = ""
        for line in lines:
            remaining = line
            while len(remaining) > 1600:
                split_at = remaining.rfind(", ", 0, 1600)
                if split_at < 1:
                    split_at = 1600
                piece = remaining[:split_at]
                candidate = f"{current}\n{piece}" if current else piece
                if len(candidate) > 1800 and current:
                    chunks.append(current)
                    current = piece
                else:
                    current = candidate
                remaining = remaining[split_at:].lstrip(", ")
            candidate = f"{current}\n{remaining}" if current else remaining
            if len(candidate) > 1800 and current:
                chunks.append(current)
                current = remaining
            else:
                current = candidate
        if current:
            chunks.append(current)
        for chunk in chunks:
            await interaction.followup.send(
                embed=discord.Embed(
                    title=f"Actividades incluidas · cuenta #{settlement.id}",
                    description=chunk,
                    color=discord.Color.gold(),
                ),
                ephemeral=True,
            )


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

    async def _autocomplete_composition(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        if interaction.guild is None:
            return []
        compositions = await self.service.list_compositions(interaction.guild.id)
        query = current.casefold()
        return [
            app_commands.Choice(name=str(item["name"])[:100], value=str(item["name"]))
            for item in compositions
            if not query or query in str(item["name"]).casefold()
        ][:25]

    @app_commands.command(name="actividad_crear", description="Crea y publica una actividad.")
    @app_commands.guild_only()
    @app_commands.autocomplete(composicion=_autocomplete_composition)
    @app_commands.describe(
        composicion="Plantilla de roles y cupos opcional para publicar la actividad completa."
    )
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
        composicion: str | None = None,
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
                composition_name=composicion,
            )
            if interaction.channel is None:
                raise ValueError("No hay un canal donde publicar la actividad.")
            roles = await self.service.role_signup_overview(
                guild_id=guild.id, activity_id=activity.id
            )
            message = await interaction.channel.send(
                embed=await self._activity_embed(guild.id, activity),
                view=self._role_view(activity.id, roles),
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

    async def _autocomplete_settlement(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[int]]:
        if interaction.guild is None:
            return []
        settlements = await self.service.list_open_settlements(interaction.guild.id)
        return [
            app_commands.Choice(
                name=f"Cuenta #{item.id} · {item.start_at:%Y-%m-%d}"[:100],
                value=item.id,
            )
            for item in settlements
            if not current or current in str(item.id)
        ][:25]

    async def _display_member_names(
        self, guild: discord.Guild, user_ids: set[int]
    ) -> dict[int, str]:
        names: dict[int, str] = {}
        for user_id in user_ids:
            member = guild.get_member(user_id)
            if member is None:
                try:
                    member = await guild.fetch_member(user_id)
                except discord.HTTPException:
                    member = None
            names[user_id] = (
                member.display_name if member is not None else f"<@{user_id}>"
            )
        return names

    async def _autocomplete_activity(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[int]]:
        if interaction.guild is None:
            return []
        activities = await self.service.autocomplete_activities(
            interaction.guild.id, str(current)
        )
        return [
            app_commands.Choice(
                name=f"#{activity.id} · {activity.title}"[:100],
                value=activity.id,
            )
            for activity in activities
        ][:25]

    async def _autocomplete_manageable_activity(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[int]]:
        if interaction.guild is None:
            return []
        activities = await self.service.autocomplete_activities(
            interaction.guild.id, str(current), include_archived=False
        )
        return [
            app_commands.Choice(
                name=f"#{activity.id} · {activity.title}"[:100],
                value=activity.id,
            )
            for activity in activities
        ][:25]

    async def _activity_embed(
        self, guild_id: int, activity: Activity
    ) -> discord.Embed:
        status_colors = {
            "open": discord.Color.green(),
            "closed": discord.Color.gold(),
            "completed": discord.Color.blurple(),
            "cancelled": discord.Color.red(),
            "archived": discord.Color.dark_grey(),
        }
        embed = discord.Embed(
            title=f"⚔️ {activity.title}",
            description=activity.description or "Actividad del gremio",
            color=status_colors.get(activity.status, discord.Color.blurple()),
        )
        organizer_user_id = await self._actor_user_id(
            guild_id, activity.creator_member_id
        )
        embed.add_field(
            name="Organizado por",
            value=f"<@{organizer_user_id}>" if organizer_user_id else "No disponible",
            inline=True,
        )
        starts_at_utc = (
            activity.starts_at.replace(tzinfo=timezone.utc)
            if activity.starts_at.tzinfo is None
            else activity.starts_at.astimezone(timezone.utc)
        )
        embed.add_field(
            name="Inicio · UTC",
            value=starts_at_utc.strftime("%d/%m · %H:%M UTC"),
            inline=True,
        )
        embed.add_field(name="Ubicación", value=activity.location, inline=True)
        embed.add_field(name="Categoría", value=activity.category.replace("_", " ").title(), inline=True)
        embed.add_field(
            name="Estado",
            value=f"{'🟢' if activity.status == 'open' else '🔒' if activity.status == 'closed' else '✅' if activity.status in {'completed', 'archived'} else '🔴'} {_activity_status_label(activity.status)}",
            inline=True,
        )

        roles = await self.service.role_signup_overview(
            guild_id=guild_id, activity_id=activity.id
        )
        if roles:
            lines = []
            for role in roles:
                users = role["user_ids"]
                occupied = len(users)
                capacity = int(role["capacity"])
                filled = min(occupied, capacity)
                filled_blocks = round(filled / capacity * 10) if capacity else 0
                bar = "🟩" * filled_blocks + "⬜" * (10 - filled_blocks)
                visible_users = users[:5]
                member_names = ", ".join(f"<@{uid}>" for uid in visible_users) or "Aún sin inscritos"
                if len(users) > len(visible_users):
                    member_names += f" y {len(users) - len(visible_users)} más"
                lines.append(
                    f"**{role['name']} · {occupied}/{capacity}**  {bar}\n"
                    f"{member_names}"
                )
            chunks = []
            current = ""
            for line in lines:
                if current and len(current) + len(line) + 1 > 950:
                    chunks.append(current)
                    current = ""
                current = f"{current}\n\n{line}".strip()
            if current:
                chunks.append(current)
            for index, chunk in enumerate(chunks, start=1):
                embed.add_field(
                    name="Requerimientos · roles" if len(chunks) == 1 else f"Requerimientos · {index}",
                    value=chunk,
                    inline=False,
                )
            embed.add_field(
                name="Personas",
                value=f"{sum(len(role['user_ids']) for role in roles)}/{sum(int(role['capacity']) for role in roles)} inscritos",
                inline=True,
            )
        else:
            embed.add_field(
                name="Requerimientos · roles",
                value="El organizador está configurando los roles y sus cupos.",
                inline=False,
            )
        embed.set_footer(
            text=f"Actividad #{activity.id} · Pulsa el botón del rol para unirte o cambiarte"
        )
        return embed

    def _role_view(
        self, activity_id: int, roles: list[dict[str, object]], *, status: str = "open"
    ) -> "ActivityRoleView":
        return ActivityRoleView(self, activity_id, roles, status=status)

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
            view=self._role_view(activity.id, roles, status=activity.status),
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
                activity = await self.service.get_activity(guild.id, activity_id)
                if roles and activity is not None:
                    self.bot.add_view(
                        self._role_view(activity_id, roles, status=activity.status),
                        message_id=message_id,
                    )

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

    @app_commands.command(
        name="crear_composicion",
        description="Guarda una plantilla reutilizable de roles y cupos.",
    )
    @app_commands.describe(
        nombre="Nombre de la plantilla, por ejemplo Buffoavaloniano.",
        roles="Roles existentes y cupos, por ejemplo DPS:3, Tank:1, Heler:1.",
    )
    @app_commands.guild_only()
    async def create_composition(
        self, interaction: discord.Interaction, nombre: str, roles: str
    ) -> None:
        if not await self._deny_unless_authorized(interaction, "activity.manage"):
            return
        allocations: list[tuple[str, int]] = []
        for entry in roles.split(","):
            role_spec = entry.strip()
            if not role_spec or ":" not in role_spec:
                await interaction.response.send_message(
                    "Usa el formato DPS:3, Tank:1, Heler:1 con roles ya creados.",
                    ephemeral=True,
                )
                return
            role_name, amount_text = role_spec.rsplit(":", 1)
            try:
                amount = int(amount_text.strip())
            except ValueError:
                await interaction.response.send_message(
                    f"La cantidad de **{role_name.strip()}** debe ser un número.",
                    ephemeral=True,
                )
                return
            allocations.append((role_name.strip(), amount))

        guild = _guild(interaction)
        try:
            composition = await self.service.create_composition(
                guild_id=guild.id,
                guild_name=guild.name,
                actor_user_id=interaction.user.id,
                name=nombre,
                role_allocations=allocations,
            )
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.send_message(
            f"Composición **{composition.name}** creada con {len(allocations)} roles.",
            ephemeral=True,
        )

    @app_commands.command(
        name="eliminar_composicion",
        description="Elimina una plantilla de roles.",
    )
    @app_commands.autocomplete(nombre=_autocomplete_composition)
    @app_commands.guild_only()
    async def delete_composition(
        self, interaction: discord.Interaction, nombre: str
    ) -> None:
        if not await self._deny_unless_authorized(interaction, "activity.manage"):
            return
        guild = _guild(interaction)
        try:
            await self.service.delete_composition(
                guild_id=guild.id,
                guild_name=guild.name,
                actor_user_id=interaction.user.id,
                name=nombre,
            )
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.send_message(
            f"Composición **{nombre}** eliminada.", ephemeral=True
        )

    @app_commands.command(
        name="composiciones",
        description="Muestra las plantillas de roles disponibles.",
    )
    @app_commands.guild_only()
    async def list_compositions(self, interaction: discord.Interaction) -> None:
        guild = _guild(interaction)
        compositions = await self.service.list_compositions(guild.id)
        if not compositions:
            await interaction.response.send_message(
                "No hay composiciones guardadas todavía.", ephemeral=True
            )
            return
        lines = [
            f"**{item['name']}** · "
            + ", ".join(
                f"{role['name']} ×{role['capacity']}"
                for role in item["roles"]
            )
            for item in compositions
        ]
        await interaction.response.send_message(
            "\n".join(lines)[:1900], ephemeral=True
        )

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

    @app_commands.command(
        name="actividades",
        description="Lista actividades recientes o busca con filtros opcionales.",
    )
    @app_commands.guild_only()
    @app_commands.choices(
        categoria=[
            app_commands.Choice(name="PvE", value="pve"),
            app_commands.Choice(name="PvP", value="pvp"),
            app_commands.Choice(name="Mundo abierto", value="open_world"),
            app_commands.Choice(name="Recolección", value="gathering"),
        ],
        estado=[
            app_commands.Choice(name="Abiertas", value="open"),
            app_commands.Choice(name="Cerradas", value="closed"),
            app_commands.Choice(name="Finalizadas", value="completed"),
            app_commands.Choice(name="Archivadas sin realizarse", value="cancelled"),
            app_commands.Choice(name="Archivadas", value="archived"),
        ],
    )
    @app_commands.describe(
        desde="Inicio UTC opcional, por ejemplo 2026-10-26 00:00.",
        hasta="Fin UTC inclusivo opcional, por ejemplo 2026-11-01 23:59.",
        categoria="Filtra por tipo de actividad.",
        organizador="Filtra por quien creó la actividad.",
        participante="Filtra por un miembro inscrito.",
        estado="Por defecto solo muestra abiertas y cerradas; elige un estado para consultar el historial.",
    )
    async def list_activities(
        self,
        interaction: discord.Interaction,
        desde: str | None = None,
        hasta: str | None = None,
        categoria: app_commands.Choice[str] | None = None,
        organizador: discord.Member | None = None,
        participante: discord.Member | None = None,
        estado: app_commands.Choice[str] | None = None,
    ) -> None:
        guild = _guild(interaction)
        try:
            start_after = _parse_datetime(desde) if desde else None
            start_before = (
                _exclusive_end_datetime(hasta) if hasta else None
            )
            if start_after and start_before and start_after >= start_before:
                raise ValueError("La fecha inicial debe ser anterior a la fecha final.")
            activities = await self.service.search_activities(
                guild.id,
                start_after=start_after,
                start_before=start_before,
                category=categoria.value if categoria else None,
                leader_user_id=organizador.id if organizador else None,
                participant_user_id=participante.id if participante else None,
                status=estado.value if estado else None,
            )
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        if not activities:
            await interaction.response.send_message(
                "No hay actividades que coincidan con esos filtros.",
                ephemeral=True,
            )
            return
        lines = [
            f"**#{item.id} {item.title}** · {item.category.replace('_', ' ').title()} · "
            f"{_activity_status_label(item.status)} · {_format_utc(item.starts_at)}"
            for item in activities
        ]
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    @app_commands.command(
        name="informe_semanal",
        description="Calcula el Silver y reparto de actividades finalizadas en un periodo UTC.",
    )
    @app_commands.describe(
        desde="Inicio UTC. Si se omite, usa la semana UTC anterior completa.",
        hasta="Fin UTC inclusivo. Si se omite, usa la semana UTC anterior completa.",
        porcentaje_gremio="Porcentaje opcional que se retiene para el gremio (0 a 100).",
    )
    @app_commands.guild_only()
    async def weekly_report(
        self,
        interaction: discord.Interaction,
        desde: str | None = None,
        hasta: str | None = None,
        porcentaje_gremio: app_commands.Range[int, 0, 100] = 0,
    ) -> None:
        if not await self._deny_unless_authorized(interaction, "activity.economy"):
            return
        guild = _guild(interaction)
        if (desde is None) != (hasta is None):
            await interaction.response.send_message(
                "Indica tanto 'desde' como 'hasta', o deja ambos vacíos para usar la semana UTC anterior completa.",
                ephemeral=True,
            )
            return
        try:
            if desde is not None and hasta is not None:
                start_at = _parse_datetime(desde)
                end_inclusive = _parse_datetime(hasta)
                if start_at > end_inclusive:
                    raise ValueError("La fecha inicial debe ser anterior o igual a la final.")
                end_at = _exclusive_end_datetime(hasta)
            else:
                now = datetime.now(timezone.utc)
                end_at = now.replace(
                    hour=0, minute=0, second=0, microsecond=0
                ) - timedelta(days=now.weekday())
                start_at = end_at - timedelta(days=7)
                end_inclusive = end_at - timedelta(minutes=1)
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        report = await self.service.silver_distribution_report(
            guild.id, start_at, end_at, porcentaje_gremio
        )
        activity_statuses = await self.service.activity_status_summary(
            guild.id, start_at, end_at
        )
        activity_reports = report["activities"]
        participants = report["participants"]
        user_ids = set(participants)
        for activity_report in activity_reports:
            user_ids.update(activity_report["attendee_ids"])
            creator_user_id = activity_report["creator_user_id"]
            if creator_user_id is not None:
                user_ids.add(creator_user_id)

        names: dict[int, str] = {}
        for user_id in user_ids:
            member = guild.get_member(user_id)
            if member is None:
                try:
                    member = await guild.fetch_member(user_id)
                except discord.HTTPException:
                    member = None
            names[user_id] = member.display_name if member is not None else f"<@{user_id}>"

        gross = report["gross_silver"]
        guild_silver = report["guild_silver"]
        distributed = report["distributed_silver"]
        unassigned = report["unassigned_silver"]
        summary_embed = discord.Embed(
            title="💰 Informe semanal de Silver",
            description=(
                f"**Periodo UTC** · {start_at:%Y-%m-%d %H:%M} — "
                f"{end_inclusive:%Y-%m-%d %H:%M}"
            ),
            color=discord.Color.gold(),
        )
        summary_embed.add_field(name="Silver total", value=f"**{gross:,}**", inline=True)
        summary_embed.add_field(
            name=f"Fondo del gremio · {porcentaje_gremio}%",
            value=f"**{guild_silver:,}**",
            inline=True,
        )
        summary_embed.add_field(name="Para repartir", value=f"**{distributed:,}**", inline=True)
        summary_embed.add_field(name="Actividades", value=str(len(activity_reports)), inline=True)
        summary_embed.add_field(
            name="Estados en el periodo",
            value=(
                f"Abiertas {activity_statuses['open']} · "
                f"Cerradas {activity_statuses['closed']} · "
                f"Finalizadas {activity_statuses['completed']} · "
                f"Archivadas sin realizar {activity_statuses['cancelled']} · "
                f"Archivadas {activity_statuses['archived']}"
            ),
            inline=False,
        )
        summary_embed.add_field(name="Sin repartir", value=f"{unassigned:,}", inline=True)
        summary_embed.add_field(
            name="Ya liquidadas", value=str(report["already_settled"]), inline=True
        )
        if report["missing_silver"]:
            summary_embed.add_field(
                name="Pendiente de registrar",
                value=f"{len(report['missing_silver'])} actividades sin Silver",
                inline=False,
            )
        if report["missing_results"]:
            summary_embed.add_field(
                name="Resultado pendiente",
                value=f"{len(report['missing_results'])} actividades sin resultado",
                inline=False,
            )
        summary_embed.set_footer(
            text="El reparto se calcula por actividad y luego se suma por miembro."
        )
        ready_for_settlement = bool(activity_reports) and bool(participants) and (
            not report["missing_silver"]
            and not report["missing_results"]
            and not report["unassigned_silver"]
        )
        report_view = (
            WeeklyReportSettlementView(
                self,
                interaction.user.id,
                start_at,
                end_at,
                porcentaje_gremio,
            )
            if ready_for_settlement
            else None
        )
        await interaction.followup.send(
            embed=summary_embed, view=report_view, ephemeral=True
        )

        lines: list[str] = []
        for item in activity_reports:
            creator_user_id = item["creator_user_id"]
            creator_name = (
                names.get(creator_user_id, f"<@{creator_user_id}>")
                if creator_user_id is not None
                else "No disponible"
            )
            attendee_details = ", ".join(
                f"{names[user_id]} ({amount:,} Silver)"
                for user_id, amount in item["payouts"].items()
            ) or "Sin asistentes marcados"
            line = (
                f"**#{item['id']} {item['title']}** · "
                f"{item['starts_at']:%Y-%m-%d} UTC · "
                f"Organizó: {creator_name} · "
                f"Silver total: {item['gross_silver']:,} · "
                f"Gremio: {item['guild_silver']:,} · "
                f"Participantes: {attendee_details}"
            )
            if not item["has_silver"]:
                line += " · ⚠️ Falta registrar Silver"
            if not item["has_result"]:
                line += " · ⚠️ Falta registrar resultado"
            if item["gross_silver"] and not item["attendee_ids"]:
                line += " · Silver sin repartir"
            lines.append(line)
        lines.append("\n**Acumulado por miembro (asistencias · Silver):**")
        if participants:
            lines.extend(
                f"{names[user_id]} ({data['activities']}) — {data['silver']:,} Silver"
                for user_id, data in sorted(
                    participants.items(),
                    key=lambda entry: (-entry[1]["silver"], names[entry[0]].casefold()),
                )
            )
        else:
            lines.append("No hay asistencias marcadas como asistió en el periodo.")

        wrapped_lines: list[str] = []
        for line in lines:
            remaining = line
            while len(remaining) > 1700:
                split_at = remaining.rfind(", ", 0, 1700)
                if split_at < 1:
                    split_at = 1700
                wrapped_lines.append(remaining[:split_at])
                remaining = remaining[split_at:].lstrip(", ")
            wrapped_lines.append(remaining)

        chunks: list[str] = []
        current = ""
        for line in wrapped_lines:
            candidate = f"{current}\n{line}" if current else line
            if len(candidate) > 1800 and current:
                chunks.append(current)
                current = line
            else:
                current = candidate
        if current:
            chunks.append(current)
        for index, chunk in enumerate(chunks, start=1):
            detail_embed = discord.Embed(
                title=f"📊 Detalle del reparto · {index}/{len(chunks)}",
                description=chunk,
                color=discord.Color.blurple(),
            )
            await interaction.followup.send(embed=detail_embed, ephemeral=True)

    @app_commands.command(
        name="pago_lote",
        description="Marca varios miembros como pagados en una sola acción.",
    )
    @app_commands.autocomplete(liquidacion=_autocomplete_settlement)
    @app_commands.guild_only()
    async def mark_payouts_bulk(
        self, interaction: discord.Interaction, liquidacion: int
    ) -> None:
        if not await self._deny_unless_authorized(interaction, "activity.economy"):
            return
        guild = _guild(interaction)
        details = await self.service.get_settlement_details(guild.id, liquidacion)
        if details is None or details["settlement"].status != "open":
            await interaction.response.send_message(
                "No encontré una cuenta de pagos abierta con ese ID.",
                ephemeral=True,
            )
            return
        if not any(item["status"] == "unpaid" for item in details["payouts"]):
            await interaction.response.send_message(
                "Esta cuenta no tiene pagos pendientes.", ephemeral=True
            )
            return
        await interaction.response.send_message(
            f"Cuenta **#{liquidacion}** · selecciona hasta 25 miembros que ya "
            "recibieron su pago. La selección se valida contra esta cuenta.",
            view=PayoutBatchView(self, liquidacion, interaction.user.id),
            ephemeral=True,
        )

    @app_commands.command(
        name="pago_cancelar",
        description="Cancela una cuenta de pagos abierta para volver a calcularla.",
    )
    @app_commands.autocomplete(liquidacion=_autocomplete_settlement)
    @app_commands.guild_only()
    async def cancel_silver_payment(
        self, interaction: discord.Interaction, liquidacion: int
    ) -> None:
        if not await self._deny_unless_authorized(interaction, "activity.economy"):
            return
        guild = _guild(interaction)
        try:
            await self.service.cancel_silver_settlement(
                guild_id=guild.id,
                guild_name=guild.name,
                actor_user_id=interaction.user.id,
                settlement_id=liquidacion,
            )
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.send_message(
            f"Cuenta #{liquidacion} cancelada. Puedes corregir el Silver o la asistencia "
            "y volver a crearla desde /informe_semanal.",
            ephemeral=True,
        )

    @app_commands.command(
        name="pago_estado",
        description="Marca el pago de un miembro como Pagado o No pagado.",
    )
    @app_commands.autocomplete(liquidacion=_autocomplete_settlement)
    @app_commands.choices(
        estado=[
            app_commands.Choice(name="Pagado", value="paid"),
            app_commands.Choice(name="No pagado", value="unpaid"),
        ]
    )
    @app_commands.guild_only()
    async def set_payout_status(
        self,
        interaction: discord.Interaction,
        liquidacion: int,
        miembro: discord.Member,
        estado: app_commands.Choice[str],
    ) -> None:
        if not await self._deny_unless_authorized(interaction, "activity.economy"):
            return
        guild = _guild(interaction)
        if estado.value == "paid":
            details = await self.service.get_settlement_details(
                guild.id, liquidacion
            )
            if details is not None:
                unpaid = [
                    item
                    for item in details["payouts"]
                    if item["status"] == "unpaid"
                ]
                if (
                    len(unpaid) == 1
                    and unpaid[0]["discord_user_id"] == miembro.id
                ):
                    await interaction.response.send_message(
                        f"**{miembro.display_name}** es el último pago pendiente. "
                        f"Al confirmarlo, la cuenta #{liquidacion} se cerrará y sus "
                        "actividades se archivarán.",
                        view=FinalPayoutConfirmationView(
                            self,
                            liquidacion,
                            [miembro.id],
                            interaction.user.id,
                        ),
                        ephemeral=True,
                    )
                    return
        await interaction.response.defer(ephemeral=True)
        try:
            result = await self.service.set_settlement_payout_status(
                guild_id=guild.id,
                guild_name=guild.name,
                actor_user_id=interaction.user.id,
                settlement_id=liquidacion,
                target_user_id=miembro.id,
                status=estado.value,
            )
        except ValueError as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return

        if result["closed"]:
            for activity_id in result["archived_activity_ids"]:
                try:
                    await self._refresh_activity_post(guild.id, activity_id)
                except discord.HTTPException:
                    logger.exception(
                        "No se pudo actualizar el anuncio de la actividad #%s",
                        activity_id,
                    )
            message = (
                f"{miembro.mention} marcado como **Pagado**. "
                f"Todos los pagos de la cuenta #{liquidacion} están completos; "
                "las actividades se archivaron y la cuenta nueva queda libre."
            )
        else:
            label = "Pagado" if estado.value == "paid" else "No pagado"
            message = (
                f"{miembro.mention}: **{label}** · "
                f"{result['paid_count']}/{result['total_count']} pagos completados "
                f"en la cuenta #{liquidacion}."
            )
        await interaction.followup.send(message, ephemeral=True)

    @app_commands.command(
        name="pagos",
        description="Consulta las cuentas de pago recientes y sus estados.",
    )
    @app_commands.guild_only()
    async def list_silver_payments(self, interaction: discord.Interaction) -> None:
        if not await self._deny_unless_authorized(interaction, "activity.economy"):
            return
        guild = _guild(interaction)
        settlements = await self.service.list_recent_settlements(guild.id)
        if not settlements:
            await interaction.response.send_message(
                "Todavía no hay cuentas de pago.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        for settlement in settlements:
            details = await self.service.get_settlement_details(
                guild.id, settlement.id
            )
            if details is None:
                continue
            payouts = details["payouts"]
            user_ids = {item["discord_user_id"] for item in payouts}
            for activity in details["activities"]:
                user_ids.update(activity["attendee_ids"])
                if activity["creator_user_id"] is not None:
                    user_ids.add(activity["creator_user_id"])
            names = await self._display_member_names(
                guild, user_ids
            )
            paid_count = details["paid_count"]
            total_count = details["total_count"]
            status_label = {
                "open": "Abierta",
                "closed": "Pagada y archivada",
                "cancelled": "Cancelada",
            }.get(settlement.status, settlement.status)
            status_color = {
                "open": discord.Color.gold(),
                "closed": discord.Color.green(),
                "cancelled": discord.Color.dark_grey(),
            }.get(settlement.status, discord.Color.blurple())
            payout_lines = [
                f"{'✅' if item['status'] == 'paid' else '🕓'} "
                f"**{names[item['discord_user_id']]}** — {item['amount']:,} Silver · "
                f"{'Pagado' if item['status'] == 'paid' else 'No pagado'}"
                for item in payouts
            ] or ["No hay pagos asignados."]
            description = (
                f"**Periodo UTC** · {settlement.start_at:%Y-%m-%d} — "
                f"{(settlement.end_at - timedelta(minutes=1)):%Y-%m-%d}\n"
                f"**Actividades incluidas** · {len(details['activities'])}\n"
                f"**{paid_count}/{total_count} pagos completados**"
            )
            embed = discord.Embed(
                title=f"💰 Cuenta #{settlement.id} · {status_label}",
                description=description,
                color=status_color,
            )
            embed.add_field(
                name="Silver total", value=f"{settlement.gross_silver:,}", inline=True
            )
            embed.add_field(
                name=f"Gremio · {settlement.guild_percent}%",
                value=f"{settlement.guild_silver:,}",
                inline=True,
            )
            embed.add_field(
                name="Miembros", value=f"{settlement.distributed_silver:,}", inline=True
            )
            await interaction.followup.send(embed=embed, ephemeral=True)
            activity_lines: list[str] = []
            for item in details["activities"]:
                creator_user_id = item["creator_user_id"]
                creator_name = (
                    names.get(creator_user_id, f"<@{creator_user_id}>")
                    if creator_user_id is not None
                    else "No disponible"
                )
                activity_lines.append(
                    f"**#{item['id']} {item['title']}** · "
                    f"{item['starts_at']:%Y-%m-%d} UTC · "
                    f"Creador: {creator_name} · "
                    f"Silver: {item['gross_silver']:,} · "
                    f"Gremio: {item['guild_silver']:,} · "
                    f"Para repartir: {item['distributed_silver']:,}"
                )
                attendee_names = [
                    names[user_id] for user_id in item["attendee_ids"]
                ]
                if not attendee_names:
                    activity_lines.append("Participantes: ninguno marcado como asistente.")
                    continue
                current = "Participantes: "
                for attendee_name in attendee_names:
                    candidate = (
                        f"{current}, {attendee_name}"
                        if current != "Participantes: "
                        else f"{current}{attendee_name}"
                    )
                    if len(candidate) > 1600:
                        activity_lines.append(current)
                        current = f"Participantes (continuación): {attendee_name}"
                    else:
                        current = candidate
                activity_lines.append(current)
            if not activity_lines:
                activity_lines.append("Esta cuenta no tiene actividades asociadas.")
            activity_chunks: list[str] = []
            activity_chunk = ""
            for line in activity_lines:
                candidate = (
                    f"{activity_chunk}\n{line}" if activity_chunk else line
                )
                if len(candidate) > 3500 and activity_chunk:
                    activity_chunks.append(activity_chunk)
                    activity_chunk = line
                else:
                    activity_chunk = candidate
            if activity_chunk:
                activity_chunks.append(activity_chunk)
            for index, chunk in enumerate(activity_chunks, start=1):
                activity_embed = discord.Embed(
                    title=f"📋 Actividades incluidas · cuenta #{settlement.id}",
                    description=chunk,
                    color=status_color,
                )
                activity_embed.set_footer(
                    text=f"Listado {index}/{len(activity_chunks)}"
                )
                await interaction.followup.send(
                    embed=activity_embed, ephemeral=True
                )
            chunks: list[str] = []
            current = ""
            for line in payout_lines:
                candidate = f"{current}\n{line}" if current else line
                if len(candidate) > 3500 and current:
                    chunks.append(current)
                    current = line
                else:
                    current = candidate
            if current:
                chunks.append(current)
            for index, chunk in enumerate(chunks, start=1):
                details_embed = discord.Embed(
                    title=f"👥 Pagos por miembro · cuenta #{settlement.id}",
                    description=chunk,
                    color=status_color,
                )
                details_embed.set_footer(text=f"Listado {index}/{len(chunks)}")
                await interaction.followup.send(embed=details_embed, ephemeral=True)

    async def _request_payout_batch(
        self,
        interaction: discord.Interaction,
        settlement_id: int,
        target_user_ids: list[int],
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "Usa esta opción dentro del servidor.", ephemeral=True
            )
            return
        if not await self._authorized(interaction, "activity.economy"):
            await interaction.response.send_message(
                "Ya no tienes permiso para actualizar pagos.", ephemeral=True
            )
            return
        selected_ids = set(target_user_ids)
        if not selected_ids:
            await interaction.response.send_message(
                "Selecciona al menos un miembro.", ephemeral=True
            )
            return
        details = await self.service.get_settlement_details(
            interaction.guild.id, settlement_id
        )
        if details is None or details["settlement"].status != "open":
            await interaction.response.send_message(
                "La cuenta ya no está abierta o no existe.", ephemeral=True
            )
            return
        unpaid_ids = {
            item["discord_user_id"]
            for item in details["payouts"]
            if item["status"] == "unpaid"
        }
        if not selected_ids.issubset(unpaid_ids):
            await interaction.response.send_message(
                "La selección incluye miembros sin pago pendiente. No se guardó ningún cambio.",
                ephemeral=True,
            )
            return
        if selected_ids == unpaid_ids:
            await interaction.response.defer(ephemeral=True)
            await interaction.edit_original_response(view=None)
            await interaction.followup.send(
                f"Esta selección completa todos los pagos pendientes de la cuenta "
                f"#{settlement_id}. Al confirmar, la cuenta se cerrará y sus actividades "
                "se archivarán. ¿Continuar?",
                view=FinalPayoutConfirmationView(
                    self,
                    settlement_id,
                    sorted(selected_ids),
                    interaction.user.id,
                ),
                ephemeral=True,
            )
            return
        await self._apply_payout_batch(
            interaction, settlement_id, sorted(selected_ids)
        )

    async def _apply_payout_batch(
        self,
        interaction: discord.Interaction,
        settlement_id: int,
        target_user_ids: list[int],
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "Usa esta opción dentro del servidor.", ephemeral=True
            )
            return
        if not await self._authorized(interaction, "activity.economy"):
            await interaction.response.send_message(
                "Ya no tienes permiso para actualizar pagos.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        try:
            final_result = await self.service.set_settlement_payouts_paid_bulk(
                guild_id=interaction.guild.id,
                guild_name=interaction.guild.name,
                actor_user_id=interaction.user.id,
                settlement_id=settlement_id,
                target_user_ids=target_user_ids,
            )
        except ValueError as error:
            await interaction.edit_original_response(
                content=str(error),
                view=None,
            )
            return
        paid_count = int(final_result["batch_paid_count"])

        if final_result is not None and final_result["closed"]:
            for activity_id in final_result["archived_activity_ids"]:
                try:
                    await self._refresh_activity_post(
                        interaction.guild.id, activity_id
                    )
                except discord.HTTPException:
                    logger.exception(
                        "No se pudo actualizar el anuncio de la actividad #%s",
                        activity_id,
                    )
            message = (
                f"Se marcaron {paid_count} pago(s) como pagados. La cuenta "
                f"#{settlement_id} quedó completa y las actividades se archivaron."
            )
        else:
            progress = (
                f"{final_result['paid_count']}/{final_result['total_count']}"
                if final_result is not None
                else "0"
            )
            message = (
                f"Se marcaron {paid_count} pago(s) como pagados en la cuenta "
                f"#{settlement_id}. Progreso: **{progress}**."
            )
        await interaction.edit_original_response(content=message, view=None)

    async def _apply_activity_state(
        self,
        interaction: discord.Interaction,
        activity_id: int,
        new_state: str,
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
        confirmation = (
            f"Actividad #{activity.id}: **{_activity_status_label(activity.status)}**."
        )
        if interaction.message is None:
            await interaction.edit_original_response(
                content=confirmation, view=None
            )
            return
        await interaction.followup.send(confirmation, ephemeral=True)

    @app_commands.command(
        name="historial_purgar",
        description="Prepara la eliminación permanente de actividades por periodo o completa.",
    )
    @app_commands.describe(
        desde="Inicio UTC inclusivo, por ejemplo 2026-10-01 00:00. Déjalo vacío para todo el historial.",
        hasta="Fin UTC inclusivo, por ejemplo 2026-10-31 23:59. Déjalo vacío para todo el historial.",
    )
    @app_commands.default_permissions(administrator=True)
    @app_commands.guild_only()
    async def purge_activity_history(
        self,
        interaction: discord.Interaction,
        desde: str | None = None,
        hasta: str | None = None,
    ) -> None:
        if not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "Esta acción requiere permisos de administrador del servidor.",
                ephemeral=True,
            )
            return
        if (desde is None) != (hasta is None):
            await interaction.response.send_message(
                "Indica ambas fechas o deja ambas vacías para revisar todo el historial.",
                ephemeral=True,
            )
            return
        guild = _guild(interaction)
        try:
            start_at = _parse_datetime(desde) if desde else None
            end_at = _exclusive_end_datetime(hasta) if hasta else None
            if start_at is not None and end_at is not None and start_at >= end_at:
                raise ValueError("La fecha inicial debe ser anterior o igual a la final.")
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        preview = await self.service.preview_activity_purge(
            guild.id, start_at, end_at
        )
        activities = preview["activities"]
        protected_activities = preview["protected_activities"]
        if not activities and not protected_activities:
            await interaction.followup.send(
                "No hay actividades en el periodo para eliminar ni protegidas por "
                "cuentas de pago.",
                ephemeral=True,
            )
            return
        activity_ids = [item["id"] for item in activities]
        titles = "\n".join(
            f"• #{item['id']} {item['title']}" for item in activities[:8]
        )
        more = len(activities) - 8
        if more > 0:
            titles += f"\n• y {more} actividad(es) más"
        period = (
            f"{_format_utc(start_at)} — {_format_utc(end_at - timedelta(microseconds=1))}"
            if start_at is not None and end_at is not None
            else "todo el historial"
        )
        status_counts = preview["status_counts"]
        state_summary = (
            f"Abiertas {status_counts.get('open', 0)} · "
            f"Cerradas {status_counts.get('closed', 0)} · "
            f"Finalizadas {status_counts.get('completed', 0)} · "
            f"Archivadas sin realizar {status_counts.get('cancelled', 0)} · "
            f"Archivadas {status_counts.get('archived', 0)}"
        )
        deletion_preview = (
            f"Se eliminarán **{len(activities)}** actividades de todos los estados "
            "y sus inscripciones, asistencia, resultados, Silver, botín y movimientos.\n"
            f"Estados incluidos: {state_summary}.\n\n{titles}\n\n"
            "La auditoría permanecerá como registro de la eliminación. "
            "Confirma para borrar permanentemente."
            if activities
            else "No hay actividades que se puedan eliminar; las que coinciden "
            "están protegidas por cuentas de pago."
        )
        await interaction.followup.send(
            f"**Vista previa de limpieza** · {period}\n{deletion_preview}\n\n"
            f"Se conservarán {preview['protected_count']} actividades vinculadas "
            "a cuentas de pago abiertas o liquidadas. El detalle aparece a continuación.",
            view=(
                ActivityHistoryPurgeConfirmationView(
                    self, activity_ids, interaction.user.id
                )
                if activity_ids
                else None
            ),
            ephemeral=True,
        )
        protected_lines = [
            (
                f"• Actividad **#{item['id']} {item['title']}** · "
                f"cuenta **#{item['settlement_id']}** "
                f"({'abierta' if item['settlement_status'] == 'open' else 'liquidada'}) · "
                f"{item['unpaid_count']}/{item['payout_count']} pagos pendientes"
            )
            for item in protected_activities
        ]
        if protected_lines:
            chunks: list[str] = []
            current = "**Actividades protegidas por pagos:**"
            for line in protected_lines:
                candidate = f"{current}\n{line}"
                if len(candidate) > 1800 and current:
                    chunks.append(current)
                    current = line
                else:
                    current = candidate
            if current:
                chunks.append(current)
            for chunk in chunks:
                await interaction.followup.send(chunk, ephemeral=True)

    @app_commands.command(
        name="actividad_estado",
        description="Cierra, finaliza o archiva una actividad.",
    )
    @app_commands.autocomplete(actividad=_autocomplete_manageable_activity)
    @app_commands.choices(
        estado=[
            app_commands.Choice(name="Cerrar inscripciones", value="closed"),
            app_commands.Choice(name="Finalizar actividad", value="completed"),
            app_commands.Choice(name="Archivar actividad", value="archived"),
        ]
    )
    @app_commands.describe(
        motivo="Obligatorio si archivas una actividad abierta o cerrada que no se realizó."
    )
    @app_commands.guild_only()
    async def set_activity_state(
        self,
        interaction: discord.Interaction,
        actividad: int,
        estado: app_commands.Choice[str],
        motivo: str = "",
    ) -> None:
        await self._apply_activity_state(
            interaction,
            actividad,
            estado.value,
            motivo,
        )

    @app_commands.command(name="actividad_inscritos", description="Muestra los participantes de una actividad.")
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

    @app_commands.command(
        name="asistencia",
        description="Marca la asistencia de una persona inscrita en una actividad.",
    )
    @app_commands.autocomplete(activity_id=_autocomplete_activity)
    @app_commands.guild_only()
    async def mark_attendance(self, interaction: discord.Interaction, activity_id: int) -> None:
        if not await self._deny_unless_authorized(
            interaction, "activity.attendance", activity_id
        ):
            return
        guild = _guild(interaction)
        activity = await self.service.get_activity(guild.id, activity_id)
        if activity is None:
            await interaction.response.send_message(
                "No encontré esa actividad en este servidor.", ephemeral=True
            )
            return
        entries = await self.service.list_enrollments(guild.id, activity_id)
        participant_ids = [
            user_id
            for enrollment, user_id in entries
            if enrollment.status == "confirmed"
        ]
        if not participant_ids:
            await interaction.response.send_message(
                "La actividad no tiene inscritos confirmados.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        names = await self._display_member_names(guild, set(participant_ids))
        participants = [
            (user_id, names[user_id]) for user_id in participant_ids
        ]
        await interaction.followup.send(
            f"Actividad **#{activity_id}** · selecciona hasta 25 inscritos "
            "confirmados con el mismo estado. Se mostrarán solo las personas "
            "registradas en esta actividad.",
            view=AttendanceView(
                self, activity_id, interaction.user.id, participants
            ),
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
