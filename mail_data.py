"""Validation and projection of bounded, authenticated mail snapshots."""

from datetime import datetime
import re
from time import monotonic

from local_api_sdk import Response

TOPICS = ("message.received.v1", "message.updated.v1", "unread.changed.v1",
          "connection.changed.v1")
ACCOUNT = re.compile(r"[a-zA-Z0-9_.-]{1,128}")
FOLDER = re.compile(r"[a-f0-9]{64}")
MESSAGE = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
MAX_COUNT = 2**45 - 1


def identifier(value, pattern):
    return isinstance(value, str) and bool(pattern.fullmatch(value))


def text(value, limit):
    return isinstance(value, str) and len(value) <= limit


def count(value):
    return type(value) is int and 0 <= value <= MAX_COUNT


def fields(value, names):
    return isinstance(value, dict) and value.keys() == set(names.split())


def timestamp(value):
    if not text(value, 24) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", value):
        return False
    try:
        datetime.fromisoformat(value.removesuffix("Z") + "+00:00")
        return True
    except ValueError:
        return False


def valid_mail(value, summaries):
    if not fields(value, "accounts folders messages events limit offline foldersPartial recentPartial"):
        return False
    accounts, folders, messages, events, limit = (
        value[key] for key in ("accounts", "folders", "messages", "events", "limit")
    )
    if not (
        type(limit) is int and 1 <= limit <= 50
        and all(type(value[key]) is bool for key in ("offline", "foldersPartial", "recentPartial"))
        and isinstance(accounts, list) and len(accounts) <= 128
        and all(identifier(account, ACCOUNT) for account in accounts)
        and len(set(accounts)) == len(accounts)
        and set(accounts) <= {account["id"] for account in summaries or []}
        and isinstance(folders, list) and len(folders) <= 200
        and isinstance(messages, list) and len(messages) <= limit
        and isinstance(events, list) and len(events) <= 20
    ):
        return False

    indexed = {}
    for folder in folders:
        if not fields(folder, "id accountId parentId name specialUse enabled countUnread unread"):
            return False
        key, parent, account = folder["id"], folder["parentId"], folder["accountId"]
        if not (
            identifier(key, FOLDER) and key not in indexed
            and identifier(account, ACCOUNT) and account in accounts
            and (parent is None or (identifier(parent, FOLDER) and parent in indexed
                                    and indexed[parent]["accountId"] == account))
            and text(folder["name"], 80)
            and isinstance(folder["specialUse"], list) and len(folder["specialUse"]) <= 12
            and all(text(item, 32) for item in folder["specialUse"])
            and type(folder["enabled"]) is bool and type(folder["countUnread"]) is bool
            and (folder["unread"] is None or count(folder["unread"]))
            and (folder["enabled"] or (not folder["countUnread"] and folder["unread"] is None))
        ):
            return False
        indexed[key] = folder

    def valid_message(message, metadata=True):
        names = "id accountId folderId read starred"
        if metadata:
            names += " sender subject sentAt receivedAt"
        if not fields(message, names):
            return False
        folder_id = message["folderId"]
        if not identifier(folder_id, FOLDER):
            return False
        folder = indexed.get(folder_id)
        return (
            bool(folder and folder["enabled"] and folder["accountId"] == message["accountId"])
            and identifier(message["id"], MESSAGE)
            and (not metadata or (
                all(message[key] is None or text(message[key], 160) for key in ("sender", "subject"))
                and timestamp(message["sentAt"]) and message["receivedAt"] is None
            ))
            and type(message["read"]) is bool
            and (message["starred"] is None or type(message["starred"]) is bool)
        )

    return (
        all(valid_message(message) for message in messages)
        and len({message["id"] for message in messages}) == len(messages)
        and all(fields(event, "kind message") and event["kind"] in ("received", "updated")
                and valid_message(event["message"], metadata=False) for event in events)
    )


class MailData:
    """Replace snapshots together and serve them under the owning bridge lock."""

    def __init__(self):
        self.clear()

    def clear(self):
        self.snapshot = None
        self.at = None
        self.monotonic_at = 0

    def freshness(self, partial=False):
        if self.snapshot["offline"]:
            return "offline"
        if monotonic() - self.monotonic_at > 12:
            return "stale"
        return "partial" if partial else "local"

    @staticmethod
    def unread_key(snapshot):
        return {(folder["accountId"], folder["id"]): folder["unread"]
                for folder in snapshot["folders"] if folder["countUnread"]}

    def update(self, snapshot, at, publish):
        previous = self.snapshot
        self.snapshot = snapshot
        self.monotonic_at = monotonic()
        self.at = at
        if not snapshot or snapshot["offline"]:
            return
        if previous and not previous["offline"] and not snapshot["foldersPartial"] and not previous["foldersPartial"]:
            before, after = self.unread_key(previous), self.unread_key(snapshot)
            if before.keys() == after.keys():
                for (account, folder), unread in after.items():
                    old = before[account, folder]
                    if unread is not None and old is not None and unread != old:
                        publish("unread.changed.v1", {
                            "accountId": account, "folderId": folder, "unread": unread,
                        })

        for event in snapshot["events"]:
            message = event["message"]
            publish(f"message.{event['kind']}.v1",
                    {key: message[key] for key in ("id", "accountId", "folderId", "read", "starred")})

    def read(self, operation, request):
        snapshot = self.snapshot
        if snapshot is None:
            return Response(503, {"code": "mail_unavailable"})
        folders = snapshot["folders"]
        if operation == "unread":
            selected = [folder for folder in folders if folder["countUnread"]]
            include = request.query.get("folders") == "true"
            accounts = []
            for account in snapshot["accounts"]:
                entries = [folder for folder in selected if folder["accountId"] == account]
                known = all(folder["unread"] is not None for folder in entries)
                entry = {"accountId": account,
                         "unread": sum(folder["unread"] for folder in entries) if known else None}
                if include:
                    entry["folders"] = [{"folderId": folder["id"], "unread": folder["unread"]}
                                        for folder in entries]
                accounts.append(entry)
            complete = not snapshot["foldersPartial"] and all(item["unread"] is not None for item in accounts)
            result = {"total": sum(item["unread"] for item in accounts) if complete else None,
                      "accounts": accounts}
            partial = not complete
        elif operation == "folders":
            account = request.path["accountId"]
            if account not in snapshot["accounts"]:
                return Response(404, {"code": "not_found"})
            result = {"folders": [{key: value for key, value in folder.items()
                                   if key not in ("accountId", "countUnread")}
                                  for folder in folders if folder["accountId"] == account]}
            partial = snapshot["foldersPartial"]
        elif operation == "recent":
            limit = min(int(request.query.get("limit", 10)), snapshot["limit"])
            result = {"messages": snapshot["messages"][:limit]}
            partial = snapshot["recentPartial"] or snapshot["foldersPartial"]
        else:
            message = next((item for item in snapshot["messages"]
                            if item["id"] == request.path["messageId"]), None)
            if not message:
                return Response(404, {"code": "not_found"})
            result = {"message": message}
            partial = snapshot["recentPartial"] or snapshot["foldersPartial"]
        return Response(200, result | {"updatedAt": self.at, "freshness": self.freshness(partial)})
