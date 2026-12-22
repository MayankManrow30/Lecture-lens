/**
 * LectureLens 2.1 — Bulletproof 4-Layer YouTube Caption Reader
 *
 *   Layer 1: Innertube Player API (ANDROID/WEB client) from user's Chrome session
 *   Layer 2: Inline document <script> ytInitialPlayerResponse + watch HTML timedtext
 *   Layer 3: Auto-open YouTube Transcript Panel & scrape old/new DOM segment elements
 *   Layer 4: Server-side fallback (POST /transcript/fetch using youtube-transcript-api)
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
      const embed = url.pathname.match(/^\/embed\/([a-zA-Z0-9_-]{6,})/);
      if (embed) return embed[1];
      return "";
    } catch {
      return "";
    }
  }

  function decodeHtmlEntities(str) {
    const txt = document.createElement("textarea");
    txt.innerHTML = String(str || "");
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

  function extractJsonAfterMarker(text, marker) {
    const idx = text.indexOf(marker);
    if (idx === -1) return null;
    const start = text.indexOf("{", idx + marker.length);
    if (start === -1) return null;
    let depth = 0;
    let inStr = false;
    let escape = false;
    for (let i = start; i < text.length; i++) {
      const ch = text[i];
      if (escape) { escape = false; continue; }
      if (ch === "\\") { escape = true; continue; }
      if (ch === '"') { inStr = !inStr; continue; }
      if (inStr) continue;
      if (ch === "{") depth++;
      else if (ch === "}") {
        depth--;
        if (depth === 0) {
          try {
            return JSON.parse(text.slice(start, i + 1));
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
    const nodes = Array.from(doc.querySelectorAll("text, p"));
    return nodes
      .map((n) => {
        const startAttr = n.getAttribute("start");
        const tAttr = n.getAttribute("t");
        const durAttr = n.getAttribute("dur") || n.getAttribute("d") || "0";
        const start = startAttr !== null ? parseFloat(startAttr) : parseFloat(tAttr || "0") / 1000;
        const duration = startAttr !== null ? parseFloat(durAttr) : parseFloat(durAttr) / 1000;
        return {
          start: Math.max(0, Number.isFinite(start) ? start : 0),
          duration: Math.max(0, Number.isFinite(duration) ? duration : 0),
          text: decodeHtmlEntities(n.textContent || "").replace(/\s+/g, " ").trim(),
        };
      })
      .filter((s) => s.text.length > 0);
  }

  async function fetchTrackSegments(track) {
    if (!track?.baseUrl) return [];
    const rawUrl = String(track.baseUrl);
    const urls = [
      rawUrl.includes("fmt=") ? rawUrl.replace(/fmt=[^&]+/, "fmt=json3") : `${rawUrl}&fmt=json3`,
      rawUrl,
    ];
    for (const u of urls) {
      try {
        const res = await fetch(u, { credentials: "include" });
        if (!res.ok) continue;
        const body = await res.text();
        if (!body || !body.trim()) continue;
        if (body.trim().startsWith("{")) {
          const segs = parseJson3(JSON.parse(body));
          if (segs.length) return segs;
        }
        if (body.includes("<text") || body.includes("<p ")) {
          const segs = parseTimedTextXml(body);
          if (segs.length) return segs;
        }
      } catch {
        // try next URL
      }
    }
    return [];
  }

  // Layer 1: YouTube Innertube player API (works directly in user's Chrome session)
  async function fetchViaInnertube(videoId) {
    const clients = [
      {
        clientName: "ANDROID",
        clientVersion: "20.10.38",
        hl: "en",
        gl: "US",
      },
      {
        clientName: "WEB",
        clientVersion: "2.20251201.00.00",
        hl: "en",
      },
    ];

    for (const client of clients) {
      try {
        const res = await fetch("https://www.youtube.com/youtubei/v1/player?prettyPrint=false", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            context: { client },
            videoId,
          }),
        });
        if (!res.ok) continue;
        const data = await res.json();
        const tracks = data?.captions?.playerCaptionsTracklistRenderer?.captionTracks;
        const track = pickBestTrack(tracks);
        if (!track) continue;
        const segments = await fetchTrackSegments(track);
        if (segments.length > 0) {
          return {
            segments,
            title: data?.videoDetails?.title || "",
            duration: Number(data?.videoDetails?.lengthSeconds || 0),
            channel: data?.videoDetails?.author || "",
            source: `innertube-${client.clientName.toLowerCase()}`,
          };
        }
      } catch {
        // continue to next client
      }
    }
    return { segments: [] };
  }

  // Layer 2: Inline scripts in current page or fetched watch HTML
  async function fetchViaPlayerResponse(videoId) {
    // 2a. Check current DOM scripts first (no network roundtrip!)
    const scripts = Array.from(document.querySelectorAll("script"));
    for (const sc of scripts) {
      const txt = sc.textContent || "";
      if (!txt.includes("captionTracks")) continue;
      const player =
        extractJsonAfterMarker(txt, "var ytInitialPlayerResponse = ") ||
        extractJsonAfterMarker(txt, "ytInitialPlayerResponse = ");
      const tracks = player?.captions?.playerCaptionsTracklistRenderer?.captionTracks;
      const matchId = player?.videoDetails?.videoId;
      if (matchId && matchId !== videoId) continue;
      const track = pickBestTrack(tracks);
      if (track) {
        const segs = await fetchTrackSegments(track);
        if (segs.length) {
          return {
            segments: segs,
            title: player?.videoDetails?.title || "",
            duration: Number(player?.videoDetails?.lengthSeconds || 0),
            channel: player?.videoDetails?.author || "",
            source: "dom-script",
          };
        }
      }
    }

    // 2b. Re-fetch watch page HTML
    const res = await fetch(`https://www.youtube.com/watch?v=${encodeURIComponent(videoId)}`, {
      credentials: "include",
    });
    if (!res.ok) return { segments: [] };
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
      source: "watch-html",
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

  function scrapeTranscriptNodes() {
    const segments = [];
    // Old YouTube DOM
    const oldNodes = document.querySelectorAll("ytd-transcript-segment-renderer");
    for (const node of oldNodes) {
      const tsEl = node.querySelector(".segment-timestamp");
      const txtEl = node.querySelector(".segment-text");
      const text = (txtEl?.textContent || "").replace(/\s+/g, " ").trim();
      if (!text) continue;
      segments.push({ start: parseTimestampLabel(tsEl?.textContent || "0:00"), duration: 4, text });
    }
    if (segments.length) return segments;

    // Newer YouTube transcript-segment-view-model DOM
    const newNodes = document.querySelectorAll("transcript-segment-view-model");
    for (const node of newNodes) {
      const tsEl = node.querySelector(".ytwTranscriptSegmentViewModelTimestamp, [class*='Timestamp']");
      const txtEl = node.querySelector("span[role='text'], .yt-core-attributed-string");
      const text = (txtEl?.textContent || "").replace(/\s+/g, " ").trim();
      if (!text) continue;
      segments.push({ start: parseTimestampLabel(tsEl?.textContent || "0:00"), duration: 4, text });
    }
    return segments;
  }

  // Layer 3: Try reading (and briefly auto-opening) YouTube's built-in Transcript Panel
  async function readFromTranscriptPanel() {
    let segs = scrapeTranscriptNodes();
    if (segs.length) return segs;

    // Try expanding description "...more" and clicking "Show transcript"
    const moreBtn = document.querySelector("tp-yt-paper-button#expand, #expand");
    const showBtn = Array.from(document.querySelectorAll("button")).find((b) =>
      /show transcript/i.test(b.getAttribute("aria-label") || b.textContent || "")
    );
    if (!showBtn && moreBtn) {
      try { moreBtn.click(); } catch {}
      await new Promise((r) => setTimeout(r, 250));
    }
    const transcriptBtn = Array.from(document.querySelectorAll("button")).find((b) =>
      /show transcript/i.test(b.getAttribute("aria-label") || b.textContent || "")
    );
    if (transcriptBtn) {
      try { transcriptBtn.click(); } catch {}
      for (let i = 0; i < 8; i++) {
        await new Promise((r) => setTimeout(r, 350));
        segs = scrapeTranscriptNodes();
        if (segs.length) return segs;
      }
    }
    return [];
  }

  // Layer 4: Server-side fallback via background worker -> POST /transcript/fetch
  async function fetchViaServer(videoId) {
    try {
      const res = await chrome.runtime.sendMessage({
        type: "LL_API",
        path: "/transcript/fetch",
        method: "POST",
        body: { video_id: videoId },
      });
      if (res?.ok && res.data?.ok && Array.isArray(res.data.segments) && res.data.segments.length > 0) {
        return { segments: res.data.segments, source: res.data.source || "server" };
      }
    } catch {
      // ignore
    }
    return { segments: [] };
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

    // Layer 1: Innertube (most reliable on modern YouTube in browser)
    try {
      const l1 = await fetchViaInnertube(videoId);
      if (l1.segments?.length > 0) {
        return {
          ok: true,
          video_id: videoId,
          title: l1.title || meta.title,
          channel: l1.channel || meta.channel,
          duration: l1.duration || meta.duration,
          segments: l1.segments,
          source: l1.source,
        };
      }
    } catch {}

    // Layer 2: Inline scripts / watch HTML timedtext
    try {
      const l2 = await fetchViaPlayerResponse(videoId);
      if (l2.segments?.length > 0) {
        return {
          ok: true,
          video_id: videoId,
          title: l2.title || meta.title,
          channel: l2.channel || meta.channel,
          duration: l2.duration || meta.duration,
          segments: l2.segments,
          source: l2.source,
        };
      }
    } catch {}

    // Layer 3: DOM transcript panel (with brief auto-open)
    try {
      const l3 = await readFromTranscriptPanel();
      if (l3.length > 0) {
        return {
          ok: true,
          video_id: videoId,
          title: meta.title,
          channel: meta.channel,
          duration: meta.duration,
          segments: l3,
          source: "dom-panel",
        };
      }
    } catch {}

    // Layer 4: Server-side fallback (youtube-transcript-api / Innertube)
    try {
      const l4 = await fetchViaServer(videoId);
      if (l4.segments?.length > 0) {
        return {
          ok: true,
          video_id: videoId,
          title: meta.title,
          channel: meta.channel,
          duration: meta.duration,
          segments: l4.segments,
          source: l4.source,
        };
      }
    } catch {}

    return {
      ok: false,
      video_id: videoId,
      title: meta.title,
      channel: meta.channel,
      duration: meta.duration,
      segments: [],
      error: "Captions aren't available automatically for this video (it may have captions disabled). Try another lecture or paste transcript lines below.",
    };
  }

  return {
    getVideoIdFromUrl,
    getPageMetadata,
    parseManualTranscript,
    extract,
  };
})();
