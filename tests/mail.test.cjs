const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");
const { webcrypto } = require("node:crypto");

function event() {
  return {
    addListener(listener) { this.emit = listener; },
  };
}

function fixture() {
  const inbox = { id: "inbox", accountId: "account1", name: "Inbox", specialUse: ["inbox"] };
  const sent = { id: "sent", accountId: "account1", name: "Sent", specialUse: ["sent"] };
  const other = { id: "other", accountId: "account2", name: "Inbox" };
  const msg = (id, folder = inbox) => ({
    id, folder, subject: "Synthetic subject", author: "Fixture <fixture@example.test>",
    date: new Date(Date.now() - 86400000 * (5 - id)), read: false, flagged: false,
  });
  const api = {
    accounts: { get: async (id, includeSubFolders) => {
      assert.equal(includeSubFolders, true);
      return {
        account1: { id: "account1", rootFolder: { subFolders: [inbox, sent] } },
        account2: { id: "account2", rootFolder: { subFolders: [other] } },
      }[id] ?? null;
    } },
    folders: Object.fromEntries(["Created", "Deleted", "Moved", "Renamed", "Updated", "FolderInfoChanged"]
      .map(name => ["on" + name, event()])),
    messages: Object.fromEntries(["NewMailReceived", "Updated", "Moved", "Copied", "Deleted"]
      .map(name => ["on" + name, event()])),
  };
  let count = 3;
  api.folders.getFolderInfo = async id => { assert.equal(id, "inbox"); return { unreadMessageCount: count }; };
  api.messages.query = async query => {
    assert.equal(query.folderId.join(","), "inbox");
    assert.equal(query.returnMessageListId, true);
    return "one";
  };
  api.messages.continueList = async id => id === "one"
    ? { id: "two", messages: [msg(1)] } : { id: null, messages: [msg(2), msg(3)] };
  api.messages.abortList = async () => {};
  const navigator = { onLine: true };
  const context = vm.createContext({ api, crypto: webcrypto, TextEncoder, setTimeout, clearTimeout, navigator });
  const mail = vm.runInContext(fs.readFileSync("extension/mail.js", "utf8") + "\ncreateMailSync(api);", context);
  return { mail, api, inbox, sent, msg, navigator, context, count: value => { count = value; } };
}

const config = {
  limit: 2,
  accounts: { account1: {
    enabled: true, folders: { inbox: { enabled: true, unread: true, recent: true } },
  } },
};

test("settings migrate closed and selected folders paginate and sort metadata", async () => {
  const { mail } = fixture();
  assert.equal((await mail.snapshot()).accounts.length, 0);
  mail.configure(config);
  const snapshot = await mail.snapshot();
  assert.equal(snapshot.accounts.join(","), "account1");
  assert.equal(snapshot.folders[0].unread, 3);
  assert.equal(snapshot.folders[1].enabled, false);
  assert.equal(snapshot.folders[1].unread, null);
  assert.equal(snapshot.messages.length, 2);
  assert.ok(snapshot.messages[0].sentAt > snapshot.messages[1].sentAt);
  assert.equal(snapshot.messages[0].sender, null);
  assert.equal(snapshot.messages[0].subject, null);
  const persisted = JSON.parse(JSON.stringify(config));
  persisted.accounts.account1.subject = true;
  mail.configure(persisted);
  assert.equal((await mail.snapshot()).messages[0].subject, "Synthetic subject");
});

test("received and updated events are filtered, deduplicated and never replayed", async () => {
  const { mail, api, inbox, sent, msg, count, navigator } = fixture();
  mail.configure(config);
  mail.connected();
  await api.messages.onNewMailReceived.emit(sent, { id: null, messages: [msg(4, sent)] });
  await api.messages.onNewMailReceived.emit(inbox, { id: null, messages: [msg(2), msg(2)] });
  count(2);
  api.messages.onUpdated.emit({ ...msg(2), read: true }, { read: true });
  const snapshot = await mail.snapshot();
  assert.equal(snapshot.events.map(event => event.kind).join(","), "received,updated");
  assert.equal(snapshot.events[1].message.read, true);
  assert.ok(!Object.hasOwn(snapshot.events[0].message, "subject"));
  assert.equal(snapshot.folders[0].unread, 2);
  mail.disconnect();
  mail.connected();
  navigator.onLine = false;
  const offline = await mail.snapshot();
  assert.equal(offline.offline, true);
  assert.equal(offline.events.length, 0);
});

test("scoped commands revalidate the message, folder and live permissions", async () => {
  const { mail, api, msg, inbox, sent } = fixture();
  const calls = [];
  let header = msg(3);
  let granted = false;
  api.messages.get = async id => { assert.equal(id, 3); return header; };
  api.messageDisplay = { open: async args => calls.push(["open", args.messageId, args.location]) };
  api.messages.update = async (id, properties) => calls.push(["update", id, properties.read]);
  api.permissions = { contains: async args => {
    assert.equal(args.permissions.join(","), "messagesUpdate");
    return granted;
  } };
  mail.configure(config);
  mail.connected();
  const messageId = (await mail.snapshot()).messages[0].id;
  assert.equal(await mail.execute({ operation: "open", messageId }), "ok");
  assert.equal(await mail.execute({ operation: "mark_read", messageId }), "permission_required");
  granted = true;
  assert.equal(await mail.execute({ operation: "mark_read", messageId }), "ok");
  header = { ...msg(3), read: true };
  assert.equal(await mail.execute({ operation: "mark_unread", messageId }), "ok");
  header = msg(3, sent);
  assert.equal(await mail.execute({ operation: "open", messageId }), "not_found");
  header = msg(3, inbox);
  api.messages.onDeleted.emit();
  assert.equal(await mail.execute({ operation: "open", messageId }), "not_found");
  mail.disconnect();
  assert.equal(await mail.execute({ operation: "open", messageId }), "not_found");
  assert.deepEqual(calls, [["open", 3, "tab"], ["update", 3, true], ["update", 3, false]]);
});

test("migration remaps exact folder paths and excludes credential fields", () => {
  const { context } = fixture();
  const backup = {
    version: 1, limit: 20, bridgeToken: "private",
    accounts: [{ name: "Synthetic", enabled: true, sender: false, subject: true, folders: [
      { path: "/Inbox", enabled: true, unread: true, recent: true, token: "private" },
      { path: "/Old", enabled: true, unread: true, recent: false },
      { path: "/Ambiguous", enabled: true, unread: false, recent: false },
    ] }],
  };
  context.backup = JSON.stringify(backup);
  const parsed = vm.runInContext("parseMailBackup(backup)", context);
  assert.equal(parsed.limit, 20);
  assert.equal(parsed.bridgeToken, undefined);
  assert.equal(parsed.accounts[0].folders.get("/Inbox").token, undefined);
  const mapped = vm.runInContext(
    'remapMailFolders(parseMailBackup(backup).accounts[0].folders, ["/Inbox", "/Ambiguous", "/Ambiguous"])',
    context,
  );
  assert.equal(mapped.folders[0].unread, true);
  assert.equal(mapped.folders[1], undefined);
  assert.equal(mapped.unmatched, 2);
  backup.accounts[0].folders.push(backup.accounts[0].folders[0]);
  context.backup = JSON.stringify(backup);
  assert.throws(() => vm.runInContext("parseMailBackup(backup)", context), /invalid_folder/);
});

test("expired commands and expired preflight never invoke Thunderbird actions", async () => {
  const { mail, api, msg } = fixture();
  mail.configure(config);
  mail.connected();
  const messageId = (await mail.snapshot()).messages[0].id;
  let lookups = 0;
  let actions = 0;
  api.messages.get = async () => { lookups++; return msg(3); };
  api.messageDisplay = { open: async () => { actions++; } };
  api.messages.update = async () => { actions++; };
  assert.equal(await mail.execute({ operation: "open", messageId, expiresAt: Date.now() - 10 }),
    "mail_unavailable");
  assert.equal(lookups, 0);
  api.permissions = { contains: () => new Promise(resolve => setTimeout(() => resolve(true), 75)) };
  assert.equal(await mail.execute({ operation: "mark_read", messageId, expiresAt: Date.now() + 20 }),
    "mail_unavailable");
  assert.equal(actions, 0);
});
