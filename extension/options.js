"use strict";

const form = document.querySelector("form");
const accountContainer = document.querySelector("#accounts");
const limitInput = document.querySelector("#limit");
const result = document.querySelector("#result");
const connection = document.querySelector("#connection");
const controls = new Map();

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
    for (const text of ["Folder", "Share", "Unread", "Recent"]) {
      const heading = document.createElement("th");
      heading.textContent = text;
      headings.append(heading);
    }
    const body = table.createTBody();
    for (const { folder } of flattenFolders(account.rootFolder?.subFolders ?? account.folders)) {
      const row = body.insertRow();
      row.insertCell().textContent = folder.path || folder.name;
      const selected = Object.hasOwn(saved.folders || {}, folder.id) ? saved.folders[folder.id] : undefined;
      folders.set(folder.id, {
        enabled: checkbox(row.insertCell(), "Share", Boolean(selected?.enabled)),
        unread: checkbox(row.insertCell(), "Count", Boolean(selected?.unread)),
        recent: checkbox(row.insertCell(), "List", Boolean(selected?.recent)),
      });
    }
    fieldset.append(table);
    accountContainer.append(fieldset);
    controls.set(account.id, { enabled, subject, sender, folders });
  }
}

form.addEventListener("submit", async event => {
  event.preventDefault();
  const accounts = Object.fromEntries(Array.from(controls, ([id, account]) => [id, {
    enabled: account.enabled.checked, subject: account.subject.checked, sender: account.sender.checked,
    folders: Object.fromEntries(Array.from(account.folders, ([folderId, folder]) => [folderId, {
      enabled: folder.enabled.checked, unread: folder.unread.checked, recent: folder.recent.checked,
    }])),
  }]));
  try {
    await messenger.storage.local.set({ [MAIL_KEY]: mailSettings({ accounts, limit: Number(limitInput.value) }) });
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
    connection.textContent = `Bridge: ${status.state}. Last successful synchronization: ${date}.`;
    if (status.state === "connected" && !status.mailEnabled) {
      connection.textContent += " Upgrade the native components to enable mail summaries.";
    }
  } catch {
    connection.textContent = "Bridge status unavailable.";
  }
}

form.querySelector("button").disabled = true;
showSettings().then(() => { form.querySelector("button").disabled = false; })
  .catch(() => { result.textContent = "Could not load Thunderbird accounts."; });
void showStatus();
setInterval(showStatus, 2000);
