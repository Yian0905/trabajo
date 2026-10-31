import asyncio
from datetime import datetime, timezone
import unittest

from bot.database import Database
from bot.models import StorageLocation
from bot.services.activities import ActivityService


class ActivityServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.database = Database("sqlite+aiosqlite:///:memory:")
        await self.database.create_schema_for_tests()
        await self.database.check_schema()
        self.service = ActivityService(self.database.sessions)
        self.activity = await self.service.create_activity(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            category="pve",
            title="Dungeon",
            starts_at=datetime(2026, 11, 1, 19, 30, tzinfo=timezone.utc),
            location="Bridgewatch",
            capacity=1,
        )

    async def asyncTearDown(self) -> None:
        await self.database.dispose()

    async def test_capacity_waitlist_and_promotion(self) -> None:
        first, _ = await self.service.enroll(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            activity_id=self.activity.id,
        )
        second, position = await self.service.enroll(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=102,
            activity_id=self.activity.id,
        )
        third, third_position = await self.service.enroll(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=103,
            activity_id=self.activity.id,
        )
        self.assertEqual(first.status, "confirmed")
        self.assertEqual(second.status, "waitlisted")
        self.assertEqual(position, 1)
        self.assertEqual(third.status, "waitlisted")
        self.assertEqual(third_position, 2)

        _, promoted_user_id = await self.service.cancel_enrollment(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            activity_id=self.activity.id,
        )
        self.assertEqual(promoted_user_id, 102)
        enrollments = await self.service.list_enrollments(9001, self.activity.id)
        self.assertEqual(
            [(entry.status, user_id) for entry, user_id in enrollments],
            [("confirmed", 102), ("waitlisted", 103), ("cancelled", 101)],
        )
        self.assertEqual(enrollments[1][0].queue_position, 1)
        fourth, fourth_position = await self.service.enroll(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=104,
            activity_id=self.activity.id,
        )
        self.assertEqual(fourth.status, "waitlisted")
        self.assertEqual(fourth_position, 2)
        stored_activity = await self.service.get_activity(9001, self.activity.id)
        self.assertEqual(stored_activity.confirmed_count, 1)

    async def test_duplicate_enrollment_is_rejected(self) -> None:
        await self.service.enroll(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            activity_id=self.activity.id,
        )
        with self.assertRaisesRegex(ValueError, "inscripción activa"):
            await self.service.enroll(
                guild_id=9001,
                guild_name="Test Guild",
                actor_user_id=101,
                activity_id=self.activity.id,
            )

    async def test_simultaneous_signups_cannot_overfill_activity(self) -> None:
        results = await asyncio.gather(
            *(
                self.service.enroll(
                    guild_id=9001,
                    guild_name="Test Guild",
                    actor_user_id=user_id,
                    activity_id=self.activity.id,
                )
                for user_id in (201, 202)
            )
        )
        self.assertEqual(
            sum(enrollment.status == "confirmed" for enrollment, _ in results), 1
        )
        self.assertEqual(
            sum(enrollment.status == "waitlisted" for enrollment, _ in results), 1
        )
        stored_activity = await self.service.get_activity(9001, self.activity.id)
        self.assertEqual(stored_activity.confirmed_count, 1)

    async def test_activity_result_loot_storage_and_audit(self) -> None:
        await self.service.enroll(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            activity_id=self.activity.id,
            character_name="One Character",
        )
        await self.service.mark_attendance(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            activity_id=self.activity.id,
            target_user_id=101,
            status="present",
        )
        for state in ("closed", "preparation", "in_progress", "completed"):
            await self.service.change_activity_state(
                guild_id=9001,
                guild_name="Test Guild",
                actor_user_id=101,
                activity_id=self.activity.id,
                new_state=state,
            )
        result = await self.service.record_result(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            activity_id=self.activity.id,
            summary="Victory",
            outcome="success",
        )
        location = await self.service.create_storage_location(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            name="Bank chest",
        )
        other_location = await self.service.create_storage_location(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            name="Guild island",
        )
        loot = await self.service.add_loot(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            activity_id=self.activity.id,
            item_name="Runes",
            quantity=5,
            estimated_unit_silver=100,
            actual_silver=50,
            location_id=location.id,
        )
        await self.service.record_cash_flow(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            activity_id=self.activity.id,
            kind="expense",
            amount=20,
            description="Repair cost",
        )
        movement = await self.service.move_loot(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            loot_id=loot.id,
            quantity=3,
            from_location_id=location.id,
            to_location_id=other_location.id,
        )
        self.assertEqual(result.outcome, "success")
        self.assertEqual(movement.movement_type, "transfer")
        with self.assertRaisesRegex(ValueError, "Solo hay 2"):
            await self.service.move_loot(
                guild_id=9001,
                guild_name="Test Guild",
                actor_user_id=101,
                loot_id=loot.id,
                quantity=3,
                from_location_id=location.id,
                to_location_id=other_location.id,
            )
        self.assertGreaterEqual(
            len(await self.service.get_audit_entries(9001, self.activity.id)), 5
        )
        results = await self.service.search_activities(
            9001,
            start_after=datetime(2026, 10, 30, tzinfo=timezone.utc),
            start_before=datetime(2026, 11, 8, tzinfo=timezone.utc),
            category="pve",
            participant_user_id=101,
        )
        self.assertEqual([activity.id for activity in results], [self.activity.id])
        report = await self.service.weekly_report(
            9001,
            datetime(2026, 10, 30, tzinfo=timezone.utc),
            datetime(2026, 11, 8, tzinfo=timezone.utc),
        )
        self.assertEqual(report["activities"], 1)
        self.assertEqual(report["completed"], 1)
        self.assertEqual(report["present"], 1)
        self.assertEqual(report["estimated_silver"], 500)
        self.assertEqual(report["actual_income"], 50)
        self.assertEqual(report["expenses"], 20)
        self.assertEqual(report["net_silver"], 30)

    async def test_moderation_updates_capacity_and_rejects_duplicate_character(self) -> None:
        await self.service.enroll(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            activity_id=self.activity.id,
            character_name="Main",
        )
        await self.service.enroll(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=102,
            activity_id=self.activity.id,
        )
        with self.assertRaisesRegex(ValueError, "ya está asociado"):
            await self.service.moderate_enrollment(
                guild_id=9001,
                guild_name="Test Guild",
                actor_user_id=101,
                activity_id=self.activity.id,
                target_user_id=102,
                new_status="confirmed",
                reason="Manual selection",
                character_name="Main",
            )
        enrollment, promoted = await self.service.moderate_enrollment(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            activity_id=self.activity.id,
            target_user_id=101,
            new_status="rejected",
            reason="Wrong event",
        )
        self.assertEqual(enrollment.status, "rejected")
        self.assertEqual(promoted, 102)

    async def test_cancellation_cancels_active_enrollments_and_requires_reason(self) -> None:
        await self.service.enroll(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            activity_id=self.activity.id,
        )
        with self.assertRaisesRegex(ValueError, "motivo"):
            await self.service.change_activity_state(
                guild_id=9001,
                guild_name="Test Guild",
                actor_user_id=101,
                activity_id=self.activity.id,
                new_state="cancelled",
            )
        await self.service.change_activity_state(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            activity_id=self.activity.id,
            new_state="cancelled",
            reason="Leader unavailable",
        )
        stored_activity = await self.service.get_activity(9001, self.activity.id)
        self.assertEqual(stored_activity.status, "cancelled")
        self.assertEqual(stored_activity.confirmed_count, 0)
        enrollments = await self.service.list_enrollments(9001, self.activity.id)
        self.assertEqual(enrollments[0][0].status, "cancelled")

    async def test_timezone_is_validated_and_audited(self) -> None:
        await self.service.set_guild_timezone(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            timezone_name="America/Bogota",
        )
        self.assertEqual(
            await self.service.get_guild_timezone(9001), "America/Bogota"
        )
        with self.assertRaisesRegex(ValueError, "Zona horaria inválida"):
            await self.service.set_guild_timezone(
                guild_id=9001,
                guild_name="Test Guild",
                actor_user_id=101,
                timezone_name="Not/A_Real_Zone",
            )

    async def test_bank_location_and_discord_announcement_are_persisted(self) -> None:
        bank = await self.service.create_bank(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            name="Main bank",
            manager_user_id=101,
        )
        location = await self.service.create_storage_location(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            name="Bridgewatch chest",
            bank_id=bank.id,
        )
        await self.service.set_discord_message(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            activity_id=self.activity.id,
            channel_id=9100,
            message_id=9200,
        )
        stored_activity = await self.service.get_activity(9001, self.activity.id)
        self.assertEqual(stored_activity.discord_channel_id, 9100)
        self.assertEqual(stored_activity.discord_message_id, 9200)
        async with self.database.sessions() as session:
            stored_location = await session.get(StorageLocation, location.id)
        self.assertEqual(stored_location.bank_id, bank.id)


if __name__ == "__main__":
    unittest.main()
