import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import database
from schedule import DailySchedule, DeliveryRejected
from vk_bot import Conversation, HELP, OFF, TIME, send_scheduled, VkError


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "test.sqlite3"
        self.db = self.enterContext(closing(database.open_database(self.path)))
        self.coordinator = Mock()
        self.coordinator.prepare.return_value = SimpleNamespace(text="Выпуск", items=[])
        self.send = Mock()
        self.chat = Conversation(self.db, self.coordinator)
        self.chat.reply(123, "Начать")
        self.chat.reply(123, "космос")
        self.user = database.get_user(self.db, "ВК 123")
        self.now = datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc)

    def enable(self):
        self.chat.reply(123, TIME)
        self.assertIn("включена", self.chat.reply(123, "09:00"))

    def test_opt_in_and_moscow_time(self):
        schedule = DailySchedule(self.db, self.coordinator, self.send)
        schedule.check(self.now)
        self.send.assert_not_called()
        self.chat.reply(123, TIME)
        self.assertIn("ЧЧ:ММ", self.chat.reply(123, "25:00"))
        self.enable()
        schedule.check(self.now - timedelta(minutes=1))
        self.send.assert_not_called()
        schedule.check(self.now)
        self.send.assert_called_once_with(123, f"daily:{self.user['id']}:2026-12-10", "Выпуск")

    def test_restart_and_next_day(self):
        self.enable()
        DailySchedule(self.db, self.coordinator, self.send).check(self.now)
        with closing(database.open_database(self.path)) as second:
            schedule = DailySchedule(second, self.coordinator, self.send)
            schedule.check(self.now + timedelta(hours=2))
            self.assertEqual(self.send.call_count, 1)
            schedule.check(self.now + timedelta(days=1))
            self.assertEqual(self.send.call_count, 2)
            self.assertEqual(len(database.get_history(second, self.user["id"])), 2)

    def test_schedule_accepts_hour_without_leading_zero(self):
        self.chat.reply(123, TIME)
        self.assertIn("ежедневно в 09:00", self.chat.reply(123, "9:00"))
        self.assertEqual(database.get_user(self.db, "ВК 123")["delivery_time"], "09:00")
        schedule = DailySchedule(self.db, self.coordinator, self.send)
        schedule.check(self.now - timedelta(minutes=1))
        self.send.assert_not_called()
        schedule.check(self.now)
        self.send.assert_called_once()

    def test_retry_reuses_text_and_key(self):
        self.enable()
        self.send.side_effect = [OSError(), None]
        DailySchedule(self.db, self.coordinator, self.send).check(self.now)
        with closing(database.open_database(self.path)) as second:
            schedule = DailySchedule(second, self.coordinator, self.send)
            schedule.check(self.now + timedelta(minutes=1))
            self.assertEqual(self.send.call_count, 1)
            schedule.check(self.now + timedelta(minutes=5))
            self.assertEqual(self.send.call_args_list[0], self.send.call_args_list[1])
            self.coordinator.prepare.assert_called_once()
            self.assertEqual(len(database.get_history(second, self.user["id"])), 1)

    def test_off_and_help(self):
        self.enable()
        self.assertIsNone(self.chat.reply(123, " "))
        self.assertIn("Рассылка", self.chat.reply(123, HELP))
        self.chat.reply(123, OFF)
        DailySchedule(self.db, self.coordinator, self.send).check(self.now)
        self.send.assert_not_called()

    def test_sources_unavailable_and_empty_digest(self):
        self.enable()
        self.coordinator.prepare.side_effect = [ValueError(), SimpleNamespace(text="По теме новостей нет", items=[])]
        schedule = DailySchedule(self.db, self.coordinator, self.send)
        schedule.check(self.now)
        self.send.assert_not_called()
        self.assertFalse(database.get_history(self.db, self.user["id"]))
        schedule.check(self.now + timedelta(minutes=5))
        self.assertEqual(self.send.call_args.args[-1], "По теме новостей нет")

    def test_api_error_classes(self):
        with patch("vk_bot.send", side_effect=[VkError(6), VkError(15)]):
            with self.assertRaises(OSError):
                send_scheduled("test", 123, "key", "text")
            with self.assertRaises(DeliveryRejected):
                send_scheduled("test", 123, "key", "text")

    def test_permanent_error_is_recorded(self):
        self.enable()
        self.send.side_effect = DeliveryRejected
        schedule = DailySchedule(self.db, self.coordinator, self.send)
        schedule.check(self.now)
        schedule.check(self.now + timedelta(minutes=5))
        self.send.assert_called_once()
        status = self.db.execute("SELECT status FROM scheduled_deliveries").fetchone()[0]
        self.assertEqual(status, "failed")
