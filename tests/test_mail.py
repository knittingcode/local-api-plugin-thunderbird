from copy import deepcopy
from types import SimpleNamespace
import unittest

from mail_data import MailData, valid_mail

ACCOUNT = {"id": "account1", "type": "imap"}
FOLDER = "a" * 64
MESSAGE = "12345678-1234-1234-1234-123456789abc"
DATE = "2026-01-02T03:04:05.000Z"


def snapshot(unread=2):
    return {
        "accounts": ["account1", "account2"],
        "folders": [{"id": FOLDER, "accountId": "account1", "parentId": None,
                     "name": "Inbox", "specialUse": ["inbox"], "enabled": True,
                     "countUnread": True, "unread": unread}],
        "messages": [{"id": MESSAGE, "folderId": FOLDER, "accountId": "account1",
                      "sender": None, "subject": None, "sentAt": DATE, "receivedAt": None,
                      "read": False, "starred": False}],
        "events": [], "limit": 1, "offline": False, "foldersPartial": False, "recentPartial": False,
    }


class MailTests(unittest.TestCase):
    def setUp(self):
        self.mail = MailData()
        self.events = []

    def synchronize(self, data):
        self.mail.update(data, DATE, lambda topic, payload: self.events.append((topic, payload)))

    def read(self, operation, *, path=None, query=None):
        return self.mail.read(operation, SimpleNamespace(path=path or {}, query=query or {}))

    def test_metadata_validation_and_visibility(self):
        data = snapshot()
        self.assertTrue(valid_mail(data, [ACCOUNT, {"id": "account2"}]))
        for key in ("body", "headers", "attachments", "credentials"):
            bad = deepcopy(data)
            bad["messages"][0][key] = "synthetic"
            self.assertFalse(valid_mail(bad, [ACCOUNT, {"id": "account2"}]))
        data["folders"][0].update(enabled=False, countUnread=False, unread=None)
        self.assertFalse(valid_mail(data, [ACCOUNT, {"id": "account2"}]))

    def test_unread_folder_breakdown_and_unknown_counts(self):
        self.synchronize(snapshot())
        totals = self.read("unread", query={"folders": "true"}).body
        self.assertEqual(totals["total"], 2)
        self.assertEqual(totals["accounts"], [
            {"accountId": "account1", "unread": 2, "folders": [{"folderId": FOLDER, "unread": 2}]},
            {"accountId": "account2", "unread": 0, "folders": []},
        ])
        self.assertEqual(self.read("folders", path={"accountId": "other"}).status, 404)
        self.synchronize(snapshot(None))
        self.assertIsNone(self.read("unread").body["total"])
        self.assertEqual(self.read("unread").body["freshness"], "partial")

    def test_offline_disconnected_and_stale(self):
        self.synchronize(snapshot() | {"offline": True})
        self.assertEqual(self.read("recent").body["freshness"], "offline")
        self.synchronize(snapshot())
        self.mail.monotonic_at -= 13
        self.assertEqual(self.read("recent").body["freshness"], "stale")
        self.mail.clear()
        self.assertEqual(self.read("recent").status, 503)

    def test_event_on_unread_change_and_no_replay_after_reconnect(self):
        self.synchronize(snapshot())
        self.synchronize(snapshot(1))
        self.assertEqual(self.events, [("unread.changed.v1",
                                       {"accountId": "account1", "folderId": FOLDER, "unread": 1})])
        self.mail.clear()
        self.synchronize(snapshot(3))
        self.synchronize(snapshot(2) | {"offline": True})
        self.synchronize(snapshot(1))
        self.assertEqual(len(self.events), 1)

    def test_recent_limits_and_message_lookup(self):
        data = snapshot()
        self.synchronize(data)
        self.assertEqual(self.read("recent", query={"limit": "50"}).body["messages"], data["messages"])
        self.assertEqual(self.read("message", path={"messageId": MESSAGE}).body["message"],
                         data["messages"][0])
        self.synchronize(snapshot() | {"messages": []})
        self.assertEqual(self.read("message", path={"messageId": MESSAGE}).status, 404)
