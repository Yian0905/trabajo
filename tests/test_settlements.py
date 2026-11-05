from datetime import datetime, timezone
import unittest

from sqlalchemy import select

from bot.database import Database
from bot.models import Attendance
from bot.services.activities import ActivityService


class SettlementFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.database = Database("sqlite+aiosqlite:///:memory:")
        await self.database.create_schema_for_tests()
        self.service = ActivityService(self.database.sessions)
        self.activity = await self.service.create_activity(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            category="pve",
            title="Dungeon",
            starts_at=datetime(2026, 11, 1, 19, 30, tzinfo=timezone.utc),
            location="Bridgewatch",
            capacity=None,
        )

    async def asyncTearDown(self) -> None:
        await self.database.dispose()

    async def test_bulk_attendance_marks_only_selected_registered_members(self) -> None:
        for user_id in (101, 102):
            await self.service.enroll(
                guild_id=9001,
                guild_name="Test Guild",
                actor_user_id=user_id,
                activity_id=self.activity.id,
            )

        count = await self.service.mark_attendance_bulk(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            activity_id=self.activity.id,
            target_user_ids=[101, 102],
            status="excused",
            notes="Avisó con anticipación",
        )
        self.assertEqual(count, 2)

        async with self.database.sessions() as session:
            attendance_rows = list(
                await session.scalars(
                    select(Attendance).order_by(Attendance.enrollment_id)
                )
            )
        self.assertEqual(len(attendance_rows), 2)
        self.assertEqual(
            [(item.status, item.arrived_at, item.notes) for item in attendance_rows],
            [
                ("excused", None, "Avisó con anticipación"),
                ("excused", None, "Avisó con anticipación"),
            ],
        )
        with self.assertRaisesRegex(ValueError, "inscritos con plaza confirmada"):
            await self.service.mark_attendance_bulk(
                guild_id=9001,
                guild_name="Test Guild",
                actor_user_id=101,
                activity_id=self.activity.id,
                target_user_ids=[101, 999],
                status="present",
            )

    async def test_settlement_history_keeps_activity_silver_and_payout_details(self) -> None:
        role = await self.service.create_game_role(guild_id=9001, name="DPS")
        slot = await self.service.add_activity_role(
            guild_id=9001,
            activity_id=self.activity.id,
            role_name=role.name,
            capacity=2,
        )
        for user_id in (101, 102):
            await self.service.enroll_for_game_role(
                guild_id=9001,
                guild_name="Test Guild",
                actor_user_id=user_id,
                activity_id=self.activity.id,
                role_slot_id=slot.id,
            )
            await self.service.mark_attendance(
                guild_id=9001,
                guild_name="Test Guild",
                actor_user_id=101,
                activity_id=self.activity.id,
                target_user_id=user_id,
                status="present",
            )

        for state in ("closed", "completed"):
            await self.service.change_activity_state(
                guild_id=9001,
                guild_name="Test Guild",
                actor_user_id=101,
                activity_id=self.activity.id,
                new_state=state,
            )
        await self.service.record_activity_silver(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            activity_id=self.activity.id,
            amount=1001,
        )

        start_at = datetime(2026, 10, 26, tzinfo=timezone.utc)
        end_at = datetime(2026, 11, 2, tzinfo=timezone.utc)
        report = await self.service.silver_distribution_report(
            9001, start_at, end_at, 10
        )
        self.assertEqual(report["gross_silver"], 1001)
        self.assertEqual(report["guild_silver"], 100)
        self.assertEqual(report["distributed_silver"], 901)
        self.assertEqual(
            report["activities"][0]["creator_user_id"], 101
        )
        self.assertEqual(len(report["missing_results"]), 1)

        with self.assertRaisesRegex(ValueError, "Registra el resultado"):
            await self.service.create_silver_settlement(
                guild_id=9001,
                guild_name="Test Guild",
                actor_user_id=101,
                start_at=start_at,
                end_at=end_at,
                guild_percent=10,
            )

        await self.service.record_result(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            activity_id=self.activity.id,
            summary="Victory",
            outcome="success",
        )

        settlement = await self.service.create_silver_settlement(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            start_at=start_at,
            end_at=end_at,
            guild_percent=10,
        )
        details = await self.service.get_settlement_details(9001, settlement.id)

        self.assertIsNotNone(details)
        self.assertEqual(
            details["activities"],
            [
                {
                    "id": self.activity.id,
                    "title": "Dungeon",
                    "starts_at": self.activity.starts_at.replace(tzinfo=None),
                    "creator_user_id": 101,
                    "gross_silver": 1001,
                    "guild_silver": 100,
                    "distributed_silver": 901,
                    "attendee_count": 2,
                    "attendee_ids": [101, 102],
                    "has_silver": True,
                }
            ],
        )
        purge_preview = await self.service.preview_activity_purge(
            9001, start_at, end_at
        )
        self.assertEqual(purge_preview["protected_count"], 1)
        self.assertEqual(
            purge_preview["protected_activities"],
            [
                {
                    "id": self.activity.id,
                    "title": "Dungeon",
                    "settlement_id": settlement.id,
                    "settlement_status": "open",
                    "unpaid_count": 2,
                    "payout_count": 2,
                }
            ],
        )
        self.assertEqual(
            [payout["amount"] for payout in details["payouts"]], [451, 450]
        )

        with self.assertRaisesRegex(ValueError, "pertenece a una cuenta"):
            await self.service.mark_attendance(
                guild_id=9001,
                guild_name="Test Guild",
                actor_user_id=101,
                activity_id=self.activity.id,
                target_user_id=101,
                status="absent",
            )

        await self.service.set_settlement_payouts_paid_bulk(
            guild_id=9001,
            guild_name="Test Guild",
            actor_user_id=101,
            settlement_id=settlement.id,
            target_user_ids=[101, 102],
        )
        closed_details = await self.service.get_settlement_details(
            9001, settlement.id
        )
        archived_activity = await self.service.get_activity(
            9001, self.activity.id
        )
        self.assertEqual(closed_details["settlement"].status, "closed")
        self.assertEqual(closed_details["activities"][0]["gross_silver"], 1001)
        self.assertEqual(archived_activity.status, "archived")
