"use strict";

const form = document.querySelector("form");
const accountContainer = document.querySelector("#accounts");
const limitInput = document.querySelector("#limit");
const result = document.querySelector("#result");
const connection = document.querySelector("#connection");
const controls = new Map();
const remapped = new Set();

function checkbox(container, text, checked) {
  const label = document.createElement("label");
  const input = document.createElement("input");
  input.type = "checkbox";
  input.checked = checked;
  label.append(input, text);
  container.append(label, " ");
  return input;
}

async function showSettings() {
  const stored = await messenger.storage.local.get(MAIL_KEY);
  const settings = mailSettings(stored[MAIL_KEY]);
  limitInput.value = settings.limit;
  for (const account of await messenger.accounts.list(true)) {
    const saved = Object.hasOwn(settings.accounts, account.id) ? settings.accounts[account.id] : {};
    const fieldset = document.createElement("fieldset");
    const legend = document.createElement("legend");
    legend.textContent = account.name;
    fieldset.append(legend);
    const enabled = checkbox(fieldset, "Share account", Boolean(saved.enabled));
    const subject = checkbox(fieldset, "Share subjects", Boolean(saved.subject));
    const sender = checkbox(fieldset, "Share sender names and addresses", Boolean(saved.sender));
    const folders = new Map();
    const table = document.createElement("table");
    const headings = table.createTHead().insertRow();
    const search = document.createElement("input");
    search.type = "search";
    search.placeholder = "Search folders";
    search.setAttribute("aria-label", "Search folders");
    fieldset.append(search);
    for (const [index, text] of ["Folder", "Share", "Unread", "Recent"].entries()) {
      const heading = document.createElement("th");
      heading.textContent = text;
      if (index) {
        const all = checkbox(heading, "All", false);
        all.setAttribute("aria-label", `Set ${text.toLowerCase()} for every folder in this account`);
        const column = () => [...folders.values()].map(item => item[["enabled", "unread", "recent"][index - 1]]);
        const refresh = () => {
          const states = column().map(input => input.checked);
          all.checked = states.length > 0 && states.every(Boolean);
          all.indeterminate = !all.checked && states.some(Boolean);
        };
        all.addEventListener("change", () => {
          for (const input of column()) input.checked = all.checked;
        });
        table.addEventListener("change", refresh);
        queueMicrotask(refresh);
      }
      headings.append(heading);
    }
    const body = table.createTBody();
    for (const { folder } of flattenFolders(account.rootFolder?.subFolders ?? account.folders)) {
      const row = body.insertRow();
      row.insertCell().textContent = folder.path || folder.name;
      const selected = Object.hasOwn(saved.folders || {}, folder.id) ? saved.folders[folder.id] : undefined;
      folders.set(folder.id, {
        path: folder.path || folder.name,
        enabled: checkbox(row.insertCell(), "Share", Boolean(selected?.enabled)),
        unread: checkbox(row.insertCell(), "Count", Boolean(selected?.unread)),
        recent: checkbox(row.insertCell(), "List", Boolean(selected?.recent)),
      });
    }
    search.addEventListener("input", () => {
      for (const row of body.rows) {
        row.hidden = !row.cells[0].textContent.toLowerCase().includes(search.value.toLowerCase());
      }
    });
    const selectAll = document.createElement("button");
    selectAll.type = "button";
    selectAll.textContent = "Share all folders and enable unread and recent";
    selectAll.addEventListener("click", () => {
      enabled.checked = true;
      for (const folder of folders.values()) {
        for (const key of ["enabled", "unread", "recent"]) folder[key].checked = true;
      }
      table.dispatchEvent(new Event("change"));
    });
    fieldset.append(selectAll, table);
    accountContainer.append(fieldset);
    controls.set(account.id, { name: account.name, enabled, subject, sender, folders });
  }
}

form.addEventListener("submit", async event => {
  event.preventDefault();
  const saved = mailSettings((await messenger.storage.local.get(MAIL_KEY))[MAIL_KEY]);
  const accounts = Object.fromEntries(Array.from(controls, ([id, account]) => [id, {
    enabled: account.enabled.checked, subject: account.subject.checked, sender: account.sender.checked,
    folders: { ...(remapped.has(id) ? {} : saved.accounts[id]?.folders), ...Object.fromEntries(Array.from(account.folders, ([folderId, folder]) => [folderId, {
      enabled: folder.enabled.checked, unread: folder.unread.checked, recent: folder.recent.checked,
    }])) },
  }]));
  try {
    await messenger.storage.local.set({ [MAIL_KEY]: mailSettings({ accounts: { ...saved.accounts, ...accounts }, limit: Number(limitInput.value) }) });
    await messenger.runtime.sendMessage({ type: "mailSettingsChanged" });
    result.textContent = "Settings saved.";
  } catch {
    result.textContent = "Could not apply settings.";
  }
});

async function showStatus() {
  try {
    const status = await messenger.runtime.sendMessage({ type: "status" });
    const date = status.lastSync ? new Date(status.lastSync).toLocaleString() : "Never";
    connection.textContent = `Extension ${messenger.runtime.getManifest().version}. Bridge: ${status.state}. Last successful synchronization: ${date}.`;
    if (status.detail) connection.textContent += ` ${status.detail}.`;
    if (status.adapterVersion) connection.textContent += ` Native ${status.adapterVersion}.`;
    if (status.availableVersion) connection.textContent += ` Release ${status.availableVersion} available.`;
    if (status.state === "connected" && !status.mailEnabled) {
      connection.textContent += " Upgrade the native components to enable mail summaries.";
    }
  } catch {
    connection.textContent = "Bridge status unavailable.";
  }
}

form.querySelector("#save").disabled = true;
showSettings().then(() => { form.querySelector("#save").disabled = false; })
  .catch(() => { result.textContent = "Could not load Thunderbird accounts."; });
void showStatus();
setInterval(showStatus, 2000);

const write = document.querySelector("#write");
const writePermission = { permissions: ["messagesUpdate"] };
async function refreshWrite() {
  write.textContent = await messenger.permissions.contains(writePermission)
    ? "Revoke Thunderbird read-status permission" : "Allow Thunderbird read-status changes";
}
write.addEventListener("click", async () => {
  try {
    if (write.textContent.startsWith("Revoke")) await messenger.permissions.remove(writePermission);
    else await messenger.permissions.request(writePermission);
    await refreshWrite();
  } catch {
    result.textContent = "Could not change Thunderbird permissions.";
  }
});
void refreshWrite();

const settingsFile = document.querySelector("#settings-file");
const importRows = document.querySelector("#import-mapping");

document.querySelector("#export-settings").addEventListener("click", () => {
  const accounts = Array.from(controls.values(), account => ({
    name: account.name,
    enabled: account.enabled.checked, sender: account.sender.checked, subject: account.subject.checked,
    folders: Array.from(account.folders.values(), folder => ({
      path: folder.path, enabled: folder.enabled.checked, unread: folder.unread.checked, recent: folder.recent.checked,
    })),
  }));
  const file = new Blob([JSON.stringify({ version: 1, limit: Number(limitInput.value), accounts }, null, 2)],
    { type: "application/json" });
  const url = URL.createObjectURL(file);
  const link = document.createElement("a");
  link.href = url;
  link.download = "thunderbird-local-api-settings.json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});

settingsFile.addEventListener("change", async () => {
  importRows.replaceChildren();
  const file = settingsFile.files[0];
  if (!file) return;
  try {
    if (file.size > 2 * 1024 * 1024) throw new Error();
    const backup = parseMailBackup(await file.text());
    const choices = [];
    for (const source of backup.accounts) {
      const label = document.createElement("label");
      label.textContent = source.name + " → ";
      const select = document.createElement("select");
      select.add(new Option("Skip this account", ""));
      for (const [id, account] of controls) select.add(new Option(account.name, id));
      label.append(select);
      choices.push({ source, select, label });
    }
    const apply = document.createElement("button");
    apply.type = "button";
    apply.textContent = "Apply account mapping";
    apply.addEventListener("click", () => {
      const selected = choices.filter(choice => choice.select.value);
      if (!selected.length || new Set(selected.map(choice => choice.select.value)).size !== selected.length) {
        result.textContent = "Map each imported account to a different Thunderbird account.";
        return;
      }
      let unmatched = 0;
      for (const { source, select } of selected) {
        const account = controls.get(select.value);
        remapped.add(select.value);
        for (const key of ["enabled", "sender", "subject"]) account[key].checked = source[key];
        const targets = [...account.folders.values()];
        const mapped = remapMailFolders(source.folders, targets.map(folder => folder.path));
        for (const [index, folder] of targets.entries()) {
          for (const key of ["enabled", "unread", "recent"]) folder[key].checked = mapped.folders[index]?.[key] === true;
        }
        unmatched += mapped.unmatched;
      }
      for (const table of accountContainer.querySelectorAll("table")) table.dispatchEvent(new Event("change"));
      limitInput.value = backup.limit;
      result.textContent = unmatched
        ? `${unmatched} shared folder paths did not match. Review selections and save settings.`
        : "Review the imported selections and save settings.";
    });
    for (const { label } of choices) importRows.append(label, document.createElement("br"));
    importRows.append(apply);
  } catch {
    result.textContent = "Could not read the settings backup.";
  }
});
