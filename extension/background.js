"use strict";

const HOST = "com.knittingcode.local_api_thunderbird";
const PROTOCOL = 1;
const knownErrors = new Set([
  "incompatible", "unauthorized", "invalid_message", "worker_unavailable",
]);

function startBridge(api) {
  let state = "unpaired";
  let detail = "";
  let token;
  let port;
  let retry;
  let timeout;
  let nextSync;
  let backoff = 1000;
  let lastSync = null;
  let mailEnabled = false;
  const mail = typeof createMailSync === "function" ? createMailSync(api) : null;

  function reset() {
    mail?.disconnect();
    mailEnabled = false;
    clearTimeout(retry);
    clearTimeout(timeout);
    clearTimeout(nextSync);
    const previous = port;
    port = undefined;
    previous?.disconnect();
  }

  function failed(reason) {
    reset();
    state = "disconnected";
    detail = reason;
    if (reason === "unauthorized" || reason === "incompatible") {
      return;
    }
    retry = setTimeout(connect, backoff * (1 + Math.random() / 4));
    backoff = Math.min(30000, backoff * 2);
  }

  function send(current, message) {
    try {
      current.postMessage(message);
    } catch {
      failed("native_host_disconnected");
    }
  }

  async function synchronize(current) {
    timeout = setTimeout(() => failed("synchronization_timeout"), 6500);
    let accounts = null;
    try {
      const listed = await api.accounts.list(false);
      if (listed.length <= 128) {
        accounts = listed.map(({ id, type }) => ({ id, type }));
      }
    } catch {
      // Keep the connection alive and mark the snapshot unavailable.
    }
    const message = { type: "sync", accounts };
    if (mailEnabled) {
      try {
        message.mail = accounts === null ? null : await mail.snapshot();
      } catch {
        message.mail = null;
      }
    }
    if (port === current) send(current, message);
  }

  function connect() {
    if (!token || port) {
      return;
    }
    state = "connecting";
    detail = "";
    try {
      const current = api.runtime.connectNative(HOST);
      port = current;
      let welcomed = false;
      let awaitingSync = false;
      current.onDisconnect.addListener(() => {
        if (port === current) {
          failed("native_host_disconnected");
        }
      });
      function sync() {
        awaitingSync = true;
        void synchronize(current);
      }

      current.onMessage.addListener((message) => {
        if (port !== current) {
          return;
        }
        clearTimeout(timeout);
        if (message?.type === "error" && knownErrors.has(message.code)) {
          failed(message.code);
        } else if (!welcomed && message?.type === "welcome" && message.protocol === PROTOCOL) {
          welcomed = true;
          mailEnabled = Boolean(mail && message.mail === 1);
          if (mailEnabled) mail.connected();
          sync();
        } else if (awaitingSync && message?.type === "synced" && typeof message.available === "boolean") {
          awaitingSync = false;
          state = message.available ? "connected" : "degraded";
          detail = message.available ? "" : "account_snapshot_unavailable";
          if (message.mailAvailable ?? message.available) lastSync = new Date().toISOString();
          backoff = 1000;
          nextSync = setTimeout(sync, 3000);
        } else {
          failed("invalid_message");
        }
      });
      timeout = setTimeout(() => failed("handshake_timeout"), 5000);
      send(current, {
        type: "hello",
        protocol: PROTOCOL,
        extensionVersion: api.runtime.getManifest().version,
        token,
      });
    } catch {
      failed("native_host_disconnected");
    }
  }

  const ready = api.storage.local.get(mail ? ["bridgeToken", MAIL_KEY] : "bridgeToken").then(stored => {
    const { bridgeToken } = stored;
    if (mail) mail.configure(stored[MAIL_KEY]);
    token = bridgeToken;
    connect();
  }).catch(() => {
    state = "disconnected";
    detail = "storage_unavailable";
  });

  api.runtime.onMessage.addListener(async (message) => {
    await ready;
    if (message?.type === "pair" && /^[a-f0-9]{64}$/.test(message.token)) {
      await api.storage.local.set({ bridgeToken: message.token });
      reset();
      token = message.token;
      backoff = 1000;
      connect();
    }
    if (mail && message?.type === "mailSettingsChanged") {
      const stored = await api.storage.local.get(MAIL_KEY);
      reset();
      mail.configure(stored[MAIL_KEY]);
      connect();
    }
    return { state, detail, lastSync, mailEnabled };
  });
}

startBridge(messenger);
