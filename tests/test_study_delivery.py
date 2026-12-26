from datetime import datetime
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from budugu import study
from budugu.store import Store


class StudyDeliveryTest(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.db.close)
        self.store.set("owner", 42)
        self.zone = ZoneInfo("Asia/Kolkata")
        self.plan = {
            "configured": True, "day": "2026-12-26", "done": False, "active": None,
            "items": [{"title": "Example", "low": 5, "high": 10, "mode": "explain"}],
            "due": 12, "unseen": 1, "stopped": False, "completed": 0,
            "focus": False, "paused": 0, "budget": 15, "spent": 0,
            "exhausted": False, "url": "https://example.org/today",
            "all_url": "https://example.org/?all=1", "new_waiting": False,
        }

    def at(self, hour, minute=0, day=26):
        return datetime(2026, 12, day, hour, minute, tzinfo=self.zone)

    def schedule(self, now):
        with patch.object(study, "configuration", return_value=("https://example.org", "token")):
            study.tick(self.store, now)
            study.tick(self.store, now)
        return [row[0] for row in self.store.db.execute(
            "SELECT study_delivery FROM outbox ORDER BY id")]

    def test_morning_is_silent_once_and_expires(self):
        now = self.at(5)
        first, = self.schedule(now)
        with patch.object(study, "request", return_value=self.plan):
            delivery = study.delivery(self.store, first, now)
            self.assertTrue(delivery["disable_notification"])
            self.assertIn("12 reviews due · 1 unseen", delivery["text"])
            self.assertIsNone(study.delivery(self.store, first, self.at(5, day=27)))

    def test_check_in_uses_fresh_progress_and_snooze(self):
        now = self.at(16, 30)
        first, = self.schedule(now)
        with patch.object(study, "request", return_value=self.plan):
            self.assertIn("Example", study.delivery(self.store, first, now)["text"])
            for extra in ({"done": True}, {"active": {"id": 1}}, {"spent": 10}):
                self.plan.update(extra)
                self.assertIsNone(study.delivery(self.store, first, now))
                self.plan.update(done=False, active=None, spent=0)
            study.set_snooze(self.store, now, "19:00")
            self.assertIsNone(study.delivery(self.store, first, now))
            _, followup = self.schedule(self.at(19))
            self.assertIsNotNone(study.delivery(self.store, followup, self.at(19)))
