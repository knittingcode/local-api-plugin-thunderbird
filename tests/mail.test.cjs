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
  return { mail, api, inbox, sent, msg, navigator, count: value => { count = value; } };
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
