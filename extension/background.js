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
  let compatibilityVersion;
  let adapterVersion;
  let availableVersion;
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
    compatibilityVersion = undefined;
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

  async function snapshot() {
    let accounts = null;
    try {
      const listing = api.accounts.list(false);
      const listed = await (mail ? within(listing, Date.now() + 1000) : listing);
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
    return message;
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
      let awaitingResultAck = false;
      let pendingResult;
      let commands = false;
      let collecting = false;
      let prepared;
      let collectAfter = 0;
      current.onDisconnect.addListener(() => {
        if (port === current) {
          failed("native_host_disconnected");
        }
      });
      function schedule(delay) {
        clearTimeout(nextSync);
        nextSync = setTimeout(() => {
          if (port !== current) return;
          if (!pendingResult) {
            void sync();
            return;
          }
          awaitingResultAck = true;
          timeout = setTimeout(() => failed("command_acknowledgement_timeout"), 2500);
          const result = pendingResult;
          pendingResult = undefined;
          send(current, result);
        }, delay);
      }

      async function sync() {
        awaitingSync = true;
        timeout = setTimeout(() => failed("synchronization_timeout"), 6500);
        if (!commands) {
          const message = await snapshot();
          if (port === current) send(current, message);
          return;
        }
        if (!collecting && Date.now() >= collectAfter) {
          collecting = true;
          void snapshot().then(message => {
            prepared = message;
            collectAfter = Date.now() + 2500;
            collecting = false;
          });
        }
        send(current, prepared ?? { type: "poll" });
        prepared = undefined;
      }

      current.onMessage.addListener((message) => {
        if (port !== current) {
          return;
        }
        clearTimeout(timeout);
        if (message?.type === "error" && knownErrors.has(message.code)) {
          if (message.code === "incompatible" && !compatibilityVersion && mail) {
            compatibilityVersion = "0.2.0";
            reset();
            connect();
          } else {
            failed(message.code);
          }
        } else if (!welcomed && message?.type === "welcome" && message.protocol === PROTOCOL) {
          welcomed = true;
          mailEnabled = Boolean(mail && message.mail === 1);
          commands = mailEnabled && message.commands === 1;
          adapterVersion = commands ? api.runtime.getManifest().version : undefined;
          if (mailEnabled) mail.connected();
          sync();
        } else if (awaitingSync && message?.type === "synced" && typeof message.available === "boolean") {
          awaitingSync = false;
          state = message.available ? "connected" : "degraded";
          if (!message.poll) {
            detail = !message.available ? "account_snapshot_unavailable"
              : message.mailAvailable === false ? "mail_snapshot_unavailable_or_offline" : "";
          }
          if (!message.poll && (message.mailAvailable ?? message.available)) lastSync = new Date().toISOString();
          backoff = 1000;
          if (!message.poll) availableVersion = message.availableVersion;
          if (commands && message.command) {
            const { id } = message.command;
            void mail.execute(message.command).then(result => {
              if (port !== current) return;
              pendingResult = { type: "commandResult", id, result };
              if (!awaitingSync && !awaitingResultAck) schedule(0);
            });
          }
          schedule(pendingResult ? 0 : commands ? 400 : 3000);
        } else if (awaitingResultAck && message?.type === "commandAcknowledged") {
          awaitingResultAck = false;
          schedule(0);
        } else {
          failed("invalid_message");
        }
      });
      timeout = setTimeout(() => failed("handshake_timeout"), 5000);
      send(current, {
        type: "hello",
        protocol: PROTOCOL,
        extensionVersion: compatibilityVersion || api.runtime.getManifest().version,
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
      compatibilityVersion = undefined;
      backoff = 1000;
      connect();
    }
    if (mail && message?.type === "mailSettingsChanged") {
      const stored = await api.storage.local.get(MAIL_KEY);
      reset();
      mail.configure(stored[MAIL_KEY]);
      connect();
    }
    return { state, detail, lastSync, mailEnabled, adapterVersion, availableVersion };
  });
}

startBridge(messenger);
