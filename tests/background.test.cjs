const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");

function event() {
  let callback;
  return {
    addListener(listener) { callback = listener; },
    emit(value) { return callback(value); },
  };
}

function fixture() {
  const timers = new Map();
  const ports = [];
  let nextId = 0;
  let storedToken = "a".repeat(64);
  const api = {
    storage: { local: {
      get: async () => ({ bridgeToken: storedToken }),
      set: async ({ bridgeToken }) => { storedToken = bridgeToken; },
    } },
    accounts: { list: async (includeFolders) => {
      assert.equal(includeFolders, false);
      return [{ id: "account1", type: "imap", name: "Synthetic account", identities: [{}] }];
    } },
    runtime: {
      onMessage: event(),
      getManifest: () => ({ version: "0.1.0" }),
      connectNative(name) {
        assert.equal(name, "com.knittingcode.local_api_thunderbird");
        const port = {
          onMessage: event(),
          onDisconnect: event(),
          sent: [],
          disconnect() { this.onDisconnect.emit(); },
          postMessage(message) { this.sent.push(JSON.parse(JSON.stringify(message))); },
        };
        ports.push(port);
        return port;
      },
    },
  };
  vm.runInNewContext(fs.readFileSync("extension/background.js", "utf8"), {
    messenger: api,
    setTimeout(callback, ms) {
      timers.set(++nextId, { callback, ms });
      return nextId;
    },
    clearTimeout(id) { timers.delete(id); },
  });
  return {
    ports, timers,
    status: () => api.runtime.onMessage.emit({ type: "status" }),
    reconnect() {
      const [id, timer] = [...timers.entries()].find(([, { ms }]) => ms >= 1000 && ms < 1250);
      timers.delete(id);
      timer.callback();
    },
  };
}

test("negotiates, projects account summaries and reconnects after port loss", async () => {
  const bridge = fixture();
  assert.equal((await bridge.status()).state, "connecting");
  const [first] = bridge.ports;
  assert.equal(first.sent[0].protocol, 1);
  first.onMessage.emit({ type: "welcome", protocol: 1 });
  await bridge.status();
  assert.deepEqual(first.sent[1], { type: "sync", accounts: [{ id: "account1", type: "imap" }] });
  first.onMessage.emit({ type: "synced", available: true });
  assert.equal((await bridge.status()).state, "connected");
  first.onDisconnect.emit();
  assert.equal((await bridge.status()).state, "disconnected");
  assert.equal(bridge.timers.size, 1);
  bridge.reconnect();
  assert.equal(bridge.ports.length, 2);
  first.onMessage.emit({ type: "synced", available: true });
  assert.equal((await bridge.status()).state, "connecting");
});

test("retries after worker failure and halts on incompatible negotiation", async () => {
  const bridge = fixture();
  await bridge.status();
  bridge.ports[0].onMessage.emit({ type: "error", code: "worker_unavailable" });
  assert.equal((await bridge.status()).detail, "worker_unavailable");
  bridge.reconnect();
  bridge.ports[1].onMessage.emit({ type: "error", code: "incompatible" });
  assert.equal((await bridge.status()).detail, "incompatible");
  assert.equal(bridge.timers.size, 0);
});
