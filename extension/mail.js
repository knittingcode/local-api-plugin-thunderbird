"use strict";

const MAIL_KEY = "mailSettingsV1";
const FOLDER_CAP = 200;
const MESSAGE_CAP = 50;
const PAGE_CAP = 20;
const WINDOW_MS = 30 * 86400000;

function mailSettings(value) {
  return {
    limit: Number.isInteger(value?.limit) ? Math.min(MESSAGE_CAP, Math.max(1, value.limit)) : 10,
    accounts: Object.fromEntries(Object.entries(value?.accounts || {})
      .filter(([, account]) => typeof account?.enabled === "boolean")
      .map(([id, account]) => [id, {
        enabled: account.enabled,
        sender: account.sender === true,
        subject: account.subject === true,
        folders: Object.fromEntries(Object.entries(account.folders || {})
          .filter(([, folder]) => typeof folder?.enabled === "boolean")
          .map(([folderId, folder]) => [folderId, {
            enabled: folder.enabled, unread: folder.unread === true, recent: folder.recent === true,
          }])),
      }])),
  };
}

function parseMailBackup(text) {
  const backup = JSON.parse(text);
  if (backup?.version !== 1 || !Number.isInteger(backup.limit) || backup.limit < 1 || backup.limit > 50
      || !Array.isArray(backup.accounts) || backup.accounts.length > 128) {
    throw new Error("invalid_backup");
  }
  const accounts = backup.accounts.map(source => {
    if (typeof source?.name !== "string" || !Array.isArray(source.folders)
        || !["enabled", "sender", "subject"].every(key => typeof source[key] === "boolean")) {
      throw new Error("invalid_account");
    }
    const folders = new Map();
    for (const folder of source.folders) {
      if (typeof folder?.path !== "string" || folders.has(folder.path)
          || !["enabled", "unread", "recent"].every(key => typeof folder[key] === "boolean")) {
        throw new Error("invalid_folder");
      }
      folders.set(folder.path, { enabled: folder.enabled, unread: folder.unread, recent: folder.recent });
    }
    return { name: source.name, enabled: source.enabled, sender: source.sender, subject: source.subject, folders };
  });
  return { limit: backup.limit, accounts };
}

function remapMailFolders(source, targets) {
  const counts = new Map();
  for (const path of targets) counts.set(path, (counts.get(path) ?? 0) + 1);
  const folders = targets.map(path => counts.get(path) === 1 ? source.get(path) : undefined);
  const unmatched = [...source].filter(([path, value]) => value.enabled && counts.get(path) !== 1).length;
  return { folders, unmatched };
}

function selection(settings, folder) {
  const account = Object.hasOwn(settings.accounts, folder.accountId)
    ? settings.accounts[folder.accountId] : undefined;
  const selected = account?.enabled && Object.hasOwn(account.folders, folder.id)
    ? account.folders[folder.id] : undefined;
  return selected?.enabled ? selected : undefined;
}

function flattenFolders(folders, parent = null) {
  return (folders || []).flatMap(folder => folder.isVirtual ? [] :
    [{ folder, parent }, ...flattenFolders(folder.subFolders, folder.id)]);
}

async function folderKey(id) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(id));
  return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("");
}

function boundedText(value, length) {
  // Iterating code points avoids splitting surrogate pairs.
  return Array.from(typeof value === "string" ? value : "").slice(0, length).join("");
}

async function within(promise, deadline, late = () => {}) {
  let timer;
  let expired = false;
  try {
    return await Promise.race([
      promise.then(value => {
        if (expired) late(value);
        return value;
      }),
      new Promise((_, reject) => {
        timer = setTimeout(() => {
          expired = true;
          reject(new Error("mail_deadline"));
        }, Math.max(0, deadline - Date.now()));
      }),
    ]);
  } finally {
    clearTimeout(timer);
  }
}

async function recentHeaders(api, folderIds, deadline) {
  if (!folderIds.length) return { headers: [], partial: false };
  let cursor;
  const abort = id => { if (id) void api.messages.abortList(id).catch(() => {}); };
  const headers = [];
  try {
    cursor = await within(api.messages.query({
      folderId: folderIds, fromDate: new Date(Date.now() - WINDOW_MS),
      returnMessageListId: true, autoPaginationTimeout: 250,
    }), deadline, abort);
    for (let pageNumber = 0; cursor && pageNumber < PAGE_CAP; pageNumber++) {
      const page = await within(api.messages.continueList(cursor), deadline, value => abort(value.id));
      cursor = page.id;
      headers.push(...page.messages);
      headers.sort((a, b) => b.date - a.date || a.id - b.id);
      headers.length = Math.min(headers.length, MESSAGE_CAP);
    }
    return { headers, partial: Boolean(cursor) };
  } catch {
    return { headers, partial: true };
  } finally {
    abort(cursor);
  }
}

function createMailSync(api) {
  let settings = mailSettings();
  let generation = 0;
  let cache;
  let dirty = true;
  let pending = new Map();
  let received = new Set();
  let accepting = false;
  let eventGeneration = 0;
  let lifecycle = 0;
  const counts = new Map();
  const ids = new Map();
  const targets = new Map();

  function record(topic, message, folder = message.folder) {
    if (!accepting || !folder || typeof message.read !== "boolean" || !selection(settings, folder)) return;
    if (topic === "received") {
      if (received.has(message.id)) return;
      received.add(message.id);
      if (received.size > 2048) received.delete(received.values().next().value);
    }
    const key = topic + ":" + message.id;
    if (pending.size < 40 || pending.has(key)) {
      pending.set(key, { topic, message, folder, generation });
    }
  }

  api.messages.onNewMailReceived.addListener(async (folder, firstPage) => {
    let page = firstPage;
    const lease = eventGeneration;
    try {
      for (let count = 0; count < PAGE_CAP; count++) {
        if (lease !== eventGeneration || !accepting || !selection(settings, folder)) break;
        dirty = true;
        counts.delete(folder.id);
        for (const message of page.messages) record("received", message, folder);
        if (!page.id || pending.size >= 40) break;
        page = await api.messages.continueList(page.id);
      }
    } catch {
      dirty = true;
    } finally {
      if (page.id) void api.messages.abortList(page.id).catch(() => {});
    }
  }, true);
  api.messages.onUpdated.addListener((message, changes) => {
    if (["read", "flagged"].some(key => Object.hasOwn(changes, key))) {
      dirty = true;
      counts.delete(message.folder?.id);
      record("updated", message);
    }
  });
  for (const event of [api.messages.onMoved, api.messages.onDeleted, api.messages.onCopied,
    api.folders.onCreated, api.folders.onDeleted, api.folders.onMoved, api.folders.onRenamed,
    api.folders.onUpdated]) {
    event.addListener(() => {
      lifecycle++;
      dirty = true;
      cache = undefined;
      counts.clear();
      targets.clear();
    });
  }

  api.folders.onFolderInfoChanged.addListener((folder, changes) => {
    counts.delete(folder.id);
    if ("totalMessageCount" in changes) dirty = true;
  });

  async function unreadCount(folder, deadline) {
    const cached = counts.get(folder.id);
    if (cached && Date.now() - cached.at < 10000) return cached.unread;
    try {
      const info = await within(api.folders.getFolderInfo(folder.id), deadline);
      const unread = info.unreadMessageCount;
      if (Number.isSafeInteger(unread) && unread >= 0 && unread < 2 ** 45) {
        counts.set(folder.id, { unread, at: Date.now() });
        return unread;
      }
    } catch {
      // This count is unknown.
    }
    return null;
  }

  function messageId(message) {
    const key = JSON.stringify([message.id, message.folder?.id]);
    if (!ids.has(key)) {
      ids.set(key, crypto.randomUUID());
      if (ids.size > 4096) ids.delete(ids.keys().next().value);
    }
    return ids.get(key);
  }

  function summarize(message, folder, folderId) {
    const account = settings.accounts[folder.accountId];
    return {
      id: messageId(message), accountId: folder.accountId, folderId,
      sender: account.sender ? boundedText(message.author, 160) : null,
      subject: account.subject ? boundedText(message.subject, 160) : null,
      sentAt: message.date.toISOString(), receivedAt: null, read: message.read, starred: message.flagged ?? null,
    };
  }

  return {
    configure(value) {
      settings = mailSettings(value);
      generation++;
      this.disconnect();
      cache = undefined;
      counts.clear();
    },
    disconnect() {
      accepting = false;
      eventGeneration++;
      pending.clear();
      targets.clear();
      counts.clear();
      dirty = true;
    },
    connected() { accepting = true; },
    async execute(command) {
      const target = targets.get(command.messageId);
      if (!target || !accepting) return "not_found";
      const lease = eventGeneration;
      const deadline = Math.min(Date.now() + 1800, command.expiresAt ?? Infinity);
      if (Date.now() >= deadline) return "mail_unavailable";
      let message;
      try {
        message = await within(api.messages.get(target.id), deadline);
      } catch {
        return Date.now() >= deadline ? "mail_unavailable" : "not_found";
      }
      const current = () => accepting && lease === eventGeneration && targets.get(command.messageId) === target
        && message?.folder?.id === target.folder.id && message.folder.accountId === target.folder.accountId
        && selection(settings, message.folder)?.recent;
      if (Date.now() >= deadline) return "mail_unavailable";
      if (!current()) return "not_found";
      try {
        if (command.operation === "open") {
          await within(api.messageDisplay.open({ messageId: message.id, location: "tab", active: true }), deadline);
        } else if (["mark_read", "mark_unread"].includes(command.operation)) {
          const granted = await within(api.permissions.contains({ permissions: ["messagesUpdate"] }), deadline);
          if (Date.now() >= deadline) return "mail_unavailable";
          if (!granted) return "permission_required";
          if (!current()) return "not_found";
          const read = command.operation === "mark_read";
          if (message.read !== read) await within(api.messages.update(message.id, { read }), deadline);
          dirty = true;
          counts.delete(message.folder.id);
        } else {
          return "mail_unavailable";
        }
        return Date.now() < deadline ? "ok" : "mail_unavailable";
      } catch {
        return "mail_unavailable";
      }
    },
    async snapshot() {
      const revision = generation;
      const lease = eventGeneration;
      const revisionOfFolders = lifecycle;
      const deadline = Date.now() + 4500;
      const online = () => typeof navigator === "undefined" || navigator.onLine;
      const enabledIds = Object.keys(settings.accounts).filter(id => settings.accounts[id].enabled);
      const accounts = (await within(Promise.all(enabledIds.map(id => api.accounts.get(id, true))), deadline))
        .filter(Boolean);
      const all = accounts.flatMap(account => flattenFolders(account.rootFolder?.subFolders ?? account.folders));
      const entries = all.slice(0, FOLDER_CAP);
      const keys = new Map(await within(Promise.all(entries.map(async ({ folder }) =>
        [folder.id, await folderKey(folder.id)])), deadline));
      const folders = [];
      for (let i = 0; i < entries.length; i += 12) {
        const batch = await Promise.all(entries.slice(i, i + 12).map(async ({ folder, parent }) => {
          const selected = selection(settings, folder);
          const unread = selected ? await unreadCount(folder, deadline) : null;
          return { id: keys.get(folder.id), accountId: folder.accountId,
            parentId: keys.get(parent) ?? null, name: boundedText(folder.name, 80),
            specialUse: (folder.specialUse || []).slice(0, 12).map(value => boundedText(value, 32)),
            enabled: Boolean(selected), countUnread: selected?.unread ?? false, unread };
        }));
        folders.push(...batch);
        if (Date.now() >= deadline && i + 12 < entries.length) return null;
      }

      const selectedRecent = entries.filter(({ folder }) => selection(settings, folder)?.recent)
        .map(({ folder }) => folder.id);
      const signature = JSON.stringify(selectedRecent);
      if (dirty || cache?.signature !== signature || Date.now() - cache.at > 30000) {
        dirty = false;
        const result = await recentHeaders(api, selectedRecent, Math.min(deadline, Date.now() + 2300));
        if (revision !== generation || lease !== eventGeneration || revisionOfFolders !== lifecycle) return null;
        cache = { ...result, signature, at: Date.now() };
      }
      if (!cache || revision !== generation || lease !== eventGeneration || revisionOfFolders !== lifecycle) return null;
      targets.clear();
      const messages = cache.headers.filter(message => message.folder && keys.has(message.folder.id)
          && selection(settings, message.folder)?.recent)
        .filter(message => typeof message.read === "boolean" && Number.isFinite(+message.date))
        .slice(0, settings.limit).map(message => {
          const summary = summarize(message, message.folder, keys.get(message.folder.id));
          targets.set(summary.id, message);
          return summary;
        });
      const events = [];
      for (const [key, event] of pending) {
        pending.delete(key);
        if (event.generation === revision && keys.has(event.folder.id) && selection(settings, event.folder)) {
          events.push({ kind: event.topic, message: {
            id: messageId(event.message), accountId: event.folder.accountId, folderId: keys.get(event.folder.id),
            read: event.message.read, starred: event.message.flagged ?? null,
          } });
        }
        if (events.length === 20) break;
      }
      return { accounts: accounts.map(account => account.id), folders, messages, events, limit: settings.limit,
        offline: !online(), foldersPartial: all.length > entries.length, recentPartial: cache.partial };
    },
  };
}
