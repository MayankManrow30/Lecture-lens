/**
 * LectureLens 2.0 — Background Service Worker (Manifest V3)
 *
 * Talks to the FastAPI server so API keys never touch the extension.
 * Stores NO state in global variables — everything lives in chrome.storage.local.
 */

const DEFAULT_SERVER_URL = "https://lecture-lens-production-090b8775.up.railway.app";

async function getConfig() {
  const data = await chrome.storage.local.get(["serverUrl", "deviceId"]);
  let deviceId = data.deviceId;
  if (!deviceId) {
    deviceId = `ll-${crypto.randomUUID().slice(0, 12)}`;
    await chrome.storage.local.set({ deviceId });
  }
  const serverUrl = (data.serverUrl || DEFAULT_SERVER_URL).replace(/\/+$/, "");
  return { serverUrl, deviceId };
}

async function apiRequest({ path, method = "GET", body = null }) {
  const { serverUrl, deviceId } = await getConfig();
  const url = `${serverUrl}${path}`;
  const options = {
    method,
    headers: {
      "Content-Type": "application/json",
      "X-LectureLens-Device": deviceId,
    },
  };
  if (body !== null && method !== "GET" && method !== "HEAD") {
    options.body = JSON.stringify(body);
  }

  let response;
  try {
    response = await fetch(url, options);
  } catch (err) {
    throw new Error(
      `Cannot reach LectureLens server at ${serverUrl}. Check your internet connection or server URL in the extension popup.`
    );
  }

  const text = await response.text();
  let json = null;
  try {
    json = text ? JSON.parse(text) : {};
  } catch {
    json = { detail: text };
  }

  if (!response.ok) {
    const msg = json?.detail || `Server error (${response.status})`;
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return json;
}

chrome.runtime.onInstalled.addListener(async () => {
  await getConfig();
});

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  (async () => {
    try {
      switch (message?.type) {
        case "LL_GET_CONFIG": {
          const cfg = await getConfig();
          sendResponse({ ok: true, ...cfg });
          break;
        }
        case "LL_SET_SERVER_URL": {
          const cleaned = String(message.serverUrl || DEFAULT_SERVER_URL).trim().replace(/\/+$/, "");
          await chrome.storage.local.set({ serverUrl: cleaned });
          const cfg = await getConfig();
          sendResponse({ ok: true, ...cfg });
          break;
        }
        case "LL_API": {
          const data = await apiRequest({
            path: message.path,
            method: message.method || "GET",
            body: message.body ?? null,
          });
          sendResponse({ ok: true, data });
          break;
        }
        case "LL_UPLOAD_NOTE": {
          const { serverUrl, deviceId } = await getConfig();
          const binary = atob(message.contentBase64 || "");
          const bytes = new Uint8Array(binary.length);
          for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
          const blob = new Blob([bytes], { type: message.mimeType || "application/octet-stream" });
          const fd = new FormData();
          fd.append("file", blob, message.filename || "notes.txt");
          fd.append("device_id", deviceId);
          fd.append("video_id", message.videoId || "");
          const resp = await fetch(`${serverUrl}/notes/upload`, { method: "POST", body: fd });
          const txt = await resp.text();
          let data = {};
          try { data = txt ? JSON.parse(txt) : {}; } catch { data = { detail: txt }; }
          if (!resp.ok) throw new Error(data?.detail || `Upload failed (${resp.status})`);
          sendResponse({ ok: true, data });
          break;
        }
        case "LL_HEALTH": {
          const data = await apiRequest({ path: "/health", method: "GET" });
          const cfg = await getConfig();
          sendResponse({ ok: true, data, ...cfg });
          break;
        }
        case "LL_OPEN_DASHBOARD": {
          const { serverUrl, deviceId } = await getConfig();
          const target = `${serverUrl}/dashboard?device=${encodeURIComponent(deviceId)}`;
          await chrome.tabs.create({ url: target });
          sendResponse({ ok: true, url: target });
          break;
        }
        case "LL_OPEN_SHEET": {
          const { serverUrl, deviceId } = await getConfig();
          const vid = encodeURIComponent(String(message.videoId || ""));
          const target = `${serverUrl}/sheet/${vid}/print?device_id=${encodeURIComponent(deviceId)}`;
          await chrome.tabs.create({ url: target });
          sendResponse({ ok: true, url: target });
          break;
        }
        case "LL_OPEN_VIDEO": {
          const url = String(message.url || "");
          if (url.startsWith("https://www.youtube.com/")) {
            await chrome.tabs.create({ url });
          }
          sendResponse({ ok: true });
          break;
        }
        default:
          sendResponse({ ok: false, error: `Unknown message type: ${message?.type}` });
      }
    } catch (err) {
      sendResponse({ ok: false, error: err?.message || String(err) });
    }
  })();
  return true;
});
