async function sendBg(message) {
  return await chrome.runtime.sendMessage(message);
}

async function init() {
  const statusEl = document.getElementById("server-status");
  const urlInput = document.getElementById("server-url");
  const deviceEl = document.getElementById("device-id");
  const aiModeEl = document.getElementById("ai-mode");
  const saveMsg = document.getElementById("save-msg");

  const cfg = await sendBg({ type: "LL_GET_CONFIG" });
  if (cfg?.ok) {
    urlInput.value = cfg.serverUrl;
    deviceEl.textContent = cfg.deviceId;
  }

  async function refreshHealth() {
    statusEl.textContent = "Checking server…";
    statusEl.className = "status-pill checking";
    const res = await sendBg({ type: "LL_HEALTH" });
    if (res?.ok && res.data?.status === "ok") {
      statusEl.textContent = "Server online";
      statusEl.className = "status-pill online";
      aiModeEl.textContent = `AI Mode: ${res.data.ai?.active_mode || "ready"}`;
    } else {
      statusEl.textContent = "Server offline";
      statusEl.className = "status-pill offline";
      aiModeEl.textContent = "Check Server URL or internet";
    }
  }

  await refreshHealth();

  document.getElementById("btn-open-dashboard").addEventListener("click", async () => {
    await sendBg({ type: "LL_OPEN_DASHBOARD" });
    window.close();
  });

  document.getElementById("btn-toggle-sidebar").addEventListener("click", async () => {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (tab?.id && tab.url?.includes("youtube.com")) {
      try {
        await chrome.tabs.sendMessage(tab.id, { type: "LL_TOGGLE_SIDEBAR" });
        window.close();
      } catch {
        saveMsg.hidden = false;
        saveMsg.textContent = "Refresh the YouTube tab once to activate.";
      }
    } else {
      saveMsg.hidden = false;
      saveMsg.textContent = "Open a YouTube lecture video first.";
    }
  });

  document.getElementById("btn-save-url").addEventListener("click", async () => {
    const res = await sendBg({ type: "LL_SET_SERVER_URL", serverUrl: urlInput.value });
    saveMsg.hidden = false;
    saveMsg.textContent = res?.ok ? "Saved!" : (res?.error || "Failed to save");
    await refreshHealth();
  });

  document.getElementById("btn-copy-id").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(deviceEl.textContent || "");
      saveMsg.hidden = false;
      saveMsg.textContent = "Device ID copied!";
    } catch {
      saveMsg.hidden = false;
      saveMsg.textContent = "Select and copy the ID manually.";
    }
  });
}

document.addEventListener("DOMContentLoaded", init);
