/**
 * LectureLens 2.0 — YouTube Caption Reader
 *
 * Uses a 3-layer extraction strategy so switching videos without reloading works reliably:
 *   1. Parse captionTracks from the watch page HTML / ytInitialPlayerResponse -> timedtext JSON3 (or XML)
 *   2. Scrape YouTube's built-in transcript panel DOM if available
 *   3. Return a clear error so the user can paste a transcript manually as fallback
 */

window.LectureLensCaptions = (function () {
  function getVideoIdFromUrl(href = window.location.href) {
    try {
      const url = new URL(href);
      if (url.pathname === "/watch") {
        return url.searchParams.get("v") || "";
      }
      const shorts = url.pathname.match(/^\/shorts\/([a-zA-Z0-9_-]{6,})/);
      if (shorts) return shorts[1];
      return "";
    } catch {
      return "";
    }
  }

  function decodeHtmlEntities(str) {
    const txt = document.createElement("textarea");
    txt.innerHTML = str;
    return txt.value;
  }

  function getPageMetadata() {
    const titleEl =
      document.querySelector("h1.ytd-watch-metadata yt-formatted-string") ||
      document.querySelector("h1.title yt-formatted-string") ||
      document.querySelector("meta[name='title']");
    const rawTitle = titleEl
      ? titleEl.tagName === "META"
        ? titleEl.getAttribute("content")
        : titleEl.textContent
      : document.title.replace(/\s*-\s*YouTube$/i, "");
    const channelEl =
      document.querySelector("ytd-channel-name#channel-name a") ||
      document.querySelector("#owner #channel-name a");
    const video = document.querySelector("video");
    const duration = video && Number.isFinite(video.duration) ? Math.floor(video.duration) : 0;
    return {
      title: (rawTitle || "YouTube Lecture").trim(),
      channel: (channelEl?.textContent || "").trim(),
      duration,
    };
  }

  function extractJsonAfterMarker(html, marker) {
    const idx = html.indexOf(marker);
    if (idx === -1) return null;
    const start = html.indexOf("{", idx + marker.length);
    if (start === -1) return null;
    let depth = 0;
    let inStr = false;
    let escape = false;
    for (let i = start; i < html.length; i++) {
      const ch = html[i];
      if (escape) {
        escape = false;
        continue;
      }
      if (ch === "\\") {
        escape = true;
        continue;
      }
      if (ch === '"') {
        inStr = !inStr;
        continue;
      }
      if (inStr) continue;
      if (ch === "{") depth++;
      else if (ch === "}") {
        depth--;
        if (depth === 0) {
          try {
            return JSON.parse(html.slice(start, i + 1));
          } catch {
            return null;
          }
        }
      }
    }
    return null;
  }

  function pickBestTrack(tracks) {
    if (!Array.isArray(tracks) || tracks.length === 0) return null;
    const enManual = tracks.find((t) => t.languageCode?.startsWith("en") && t.kind !== "asr");
    if (enManual) return enManual;
    const enAuto = tracks.find((t) => t.languageCode?.startsWith("en"));
    if (enAuto) return enAuto;
    const hiTrack = tracks.find((t) => t.languageCode?.startsWith("hi"));
    if (hiTrack) return hiTrack;
    return tracks[0];
  }

  function parseJson3(json) {
    const events = json?.events;
    if (!Array.isArray(events)) return [];
    const segments = [];
    for (const ev of events) {
      if (!Array.isArray(ev.segs)) continue;
      const text = ev.segs
        .map((s) => s.utf8 || "")
        .join("")
        .replace(/\s+/g, " ")
        .trim();
      if (!text || text === "\n") continue;
      const start = Math.max(0, (ev.tStartMs || 0) / 1000);
      const duration = Math.max(0, (ev.dDurationMs || 0) / 1000);
      segments.push({ start, duration, text });
    }
    return segments;
  }

  function parseTimedTextXml(xmlText) {
    const doc = new DOMParser().parseFromString(xmlText, "text/xml");
    const nodes = Array.from(doc.querySelectorAll("text"));
    return nodes
      .map((n) => ({
        start: Math.max(0, parseFloat(n.getAttribute("start") || "0")),
        duration: Math.max(0, parseFloat(n.getAttribute("dur") || "0")),
        text: decodeHtmlEntities(n.textContent || "").replace(/\s+/g, " ").trim(),
      }))
      .filter((s) => s.text.length > 0);
  }

  async function fetchTrackSegments(track) {
    if (!track?.baseUrl) return [];
    const base = track.baseUrl;
    const json3Url = base.includes("fmt=") ? base.replace(/fmt=[^&]+/, "fmt=json3") : `${base}&fmt=json3`;
    try {
      const res = await fetch(json3Url, { credentials: "include" });
      if (res.ok) {
        const raw = await res.text();
        if (raw.trim().startsWith("{")) {
          const segs = parseJson3(JSON.parse(raw));
          if (segs.length) return segs;
        }
        if (raw.includes("<text")) {
          const segs = parseTimedTextXml(raw);
          if (segs.length) return segs;
        }
      }
    } catch {
      // fall through to raw URL
    }

    const res2 = await fetch(base, { credentials: "include" });
    if (res2.ok) {
      const xml = await res2.text();
      return parseTimedTextXml(xml);
    }
    return [];
  }

  async function fetchViaWatchHtml(videoId) {
    const res = await fetch(`https://www.youtube.com/watch?v=${encodeURIComponent(videoId)}`, {
      credentials: "include",
    });
    if (!res.ok) return { segments: [], title: "" };
    const html = await res.text();
    const player =
      extractJsonAfterMarker(html, "var ytInitialPlayerResponse = ") ||
      extractJsonAfterMarker(html, "ytInitialPlayerResponse = ");
    const tracks = player?.captions?.playerCaptionsTracklistRenderer?.captionTracks;
    const track = pickBestTrack(tracks);
    if (!track) return { segments: [], title: player?.videoDetails?.title || "" };
    const segments = await fetchTrackSegments(track);
    return {
      segments,
      title: player?.videoDetails?.title || "",
      duration: Number(player?.videoDetails?.lengthSeconds || 0),
      channel: player?.videoDetails?.author || "",
    };
  }

  function parseTimestampLabel(label) {
    const parts = String(label || "")
      .trim()
      .split(":")
      .map((p) => parseInt(p, 10));
    if (parts.some((n) => Number.isNaN(n))) return 0;
    if (parts.length === 3) return parts[0] * 3600 + parts[1] * 60 + parts[2];
    if (parts.length === 2) return parts[0] * 60 + parts[1];
    return parts[0] || 0;
  }

  async function readFromTranscriptPanel() {
    let nodes = document.querySelectorAll("ytd-transcript-segment-renderer");
    if (nodes.length === 0) return [];
    const segments = [];
    for (const node of nodes) {
      const tsEl = node.querySelector(".segment-timestamp");
      const txtEl = node.querySelector(".segment-text");
      const text = (txtEl?.textContent || "").replace(/\s+/g, " ").trim();
      if (!text) continue;
      segments.push({
        start: parseTimestampLabel(tsEl?.textContent || "0:00"),
        duration: 4,
        text,
      });
    }
    return segments;
  }

  function parseManualTranscript(rawText) {
    const lines = String(rawText || "")
      .split(/\r?\n/)
      .map((l) => l.trim())
      .filter(Boolean);
    const segments = [];
    let runningSec = 0;
    for (const line of lines) {
      const m = line.match(/^\[?(\d{1,2}:\d{2}(?::\d{2})?)\]?\s*[-–—]?\s*(.+)$/);
      if (m) {
        const sec = parseTimestampLabel(m[1]);
        segments.push({ start: sec, duration: 5, text: m[2].trim() });
        runningSec = sec + 5;
      } else {
        segments.push({ start: runningSec, duration: 6, text: line });
        runningSec += 6;
      }
    }
    return segments;
  }

  async function extract(videoId) {
    const meta = getPageMetadata();
    if (!videoId) {
      return { ok: false, error: "Not a YouTube lecture watch page.", segments: [], ...meta };
    }

    // Layer 1: Watch page player response -> timedtext
    try {
      const fromHtml = await fetchViaWatchHtml(videoId);
      if (fromHtml.segments.length > 0) {
        return {
          ok: true,
          video_id: videoId,
          title: fromHtml.title || meta.title,
          channel: fromHtml.channel || meta.channel,
          duration: fromHtml.duration || meta.duration,
          segments: fromHtml.segments,
          source: "timedtext",
        };
      }
    } catch {
      // fall through
    }

    // Layer 2: DOM transcript panel (if open)
    try {
      const fromDom = await readFromTranscriptPanel();
      if (fromDom.length > 0) {
        return {
          ok: true,
          video_id: videoId,
          title: meta.title,
          channel: meta.channel,
          duration: meta.duration,
          segments: fromDom,
          source: "dom-panel",
        };
      }
    } catch {
      // fall through
    }

    return {
      ok: false,
      video_id: videoId,
      title: meta.title,
      channel: meta.channel,
      duration: meta.duration,
      segments: [],
      error: "No captions found automatically. Open YouTube's transcript panel and retry, or paste transcript lines below.",
    };
  }

  return {
    getVideoIdFromUrl,
    getPageMetadata,
    parseManualTranscript,
    extract,
  };
})();
