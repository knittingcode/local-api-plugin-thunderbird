"use strict";

const statusText = document.querySelector("#status");
const token = document.querySelector("#token");
const labels = {
  unpaired: "Enter the bridge credential from setup.",
  connecting: "Connecting…",
  connected: "Connected",
  degraded: "Connected. Account summaries are unavailable.",
  disconnected: "Disconnected",
};

async function update(message) {
  try {
    const { state, detail } = await messenger.runtime.sendMessage(message);
    statusText.textContent = detail ? `${labels[state]} (${detail})` : labels[state];
  } catch {
    statusText.textContent = "Extension background unavailable";
  }
}

document.querySelector("form").addEventListener("submit", (event) => {
  event.preventDefault();
  void update({ type: "pair", token: token.value });
  token.value = "";
});

document.querySelector("#options").addEventListener("click", () => void messenger.runtime.openOptionsPage());

void update({ type: "status" });
setInterval(() => void update({ type: "status" }), 1000);
