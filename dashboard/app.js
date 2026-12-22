/* LectureLens 2.0 — Student Dashboard Client Logic */

const API_BASE = window.location.origin.startsWith("http")
  ? window.location.origin
  : "http://127.0.0.1:8000";

const state = {
  deviceId: "default-device",
  kindFilter: "",
  summary: null,
  marks: [],
};

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------
function fmtTime(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const rem = s % 60;
  if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
  return `${m}:${String(rem).padStart(2, "0")}`;
}

function el(tag, attrs = {}, children = []) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = String(v);
    else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2).toLowerCase(), v);
    else if (k === "style" && typeof v === "object") Object.assign(node.style, v);
    else node.setAttribute(k, v === true ? "" : String(v));
  }
  const list = Array.isArray(children) ? children : [children];
  for (const child of list) {
    if (child === null || child === undefined || child === false) continue;
    node.appendChild(typeof child === "string" || typeof child === "number" ? document.createTextNode(String(child)) : child);
  }
  return node;
}

let toastTimer = null;
function toast(msg) {
  const t = document.getElementById("toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, 3000);
}

function showError(msg) {
  const b = document.getElementById("global-banner");
  if (!msg) {
    b.hidden = true;
    b.textContent = "";
  } else {
    b.hidden = false;
    b.textContent = msg;
  }
}

async function api(path, options = {}) {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const text = await res.text();
  let data = {};
  try { data = text ? JSON.parse(text) : {}; } catch { data = { detail: text }; }
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
  return data;
}

function extractVideoId(input) {
  const raw = input.trim();
  try {
    if (raw.includes("youtube.com") || raw.includes("youtu.be")) {
      const u = new URL(raw.startsWith("http") ? raw : `https://${raw}`);
      if (u.hostname.includes("youtu.be")) return u.pathname.replace("/", "");
      return u.searchParams.get("v") || raw;
    }
  } catch {}
  return raw;
}

// ---------------------------------------------------------------------------
// Theme handling (follows Modern Web Guidance)
// ---------------------------------------------------------------------------
function getMetaScheme() {
  return document.querySelector('meta[name="color-scheme"]');
}

function setColorScheme(value) {
  const meta = getMetaScheme();
  meta.content = value;
  try {
    if (value === "light dark") localStorage.removeItem("ll-color-scheme");
    else localStorage.setItem("ll-color-scheme", value);
  } catch {}
  syncThemePickerUI();
}

function toggleColorScheme() {
  const meta = getMetaScheme();
  const sysDark = window.matchMedia("(prefers-color-scheme: dark)").matches;
  const currentRendered =
    meta.content === "dark" ? "dark" : meta.content === "light" ? "light" : sysDark ? "dark" : "light";
  const target = currentRendered === "dark" ? "light" : "dark";
  const sysPref = sysDark ? "dark" : "light";
  setColorScheme(target === sysPref ? "light dark" : target);
}

function syncThemePickerUI() {
  const current = getMetaScheme().content || "light dark";
  document.querySelectorAll(".theme-picker [data-theme]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.theme === current);
  });
}

// ---------------------------------------------------------------------------
// Tabs
// ---------------------------------------------------------------------------
function selectTab(tabId) {
  const tabs = document.querySelectorAll('[role="tab"]');
  tabs.forEach((tab) => {
    const active = tab.id === tabId;
    tab.setAttribute("aria-selected", active ? "true" : "false");
    const panel = document.getElementById(tab.dataset.panel);
    if (panel) panel.hidden = !active;
  });
}

// ---------------------------------------------------------------------------
// Render Functions
// ---------------------------------------------------------------------------
function renderOverview(data) {
  const { stats, exam, weak_topics, recent_marks, ai } = data;

  const pill = document.getElementById("ai-status-pill");
  const mode = ai?.active_mode || "ready";
  pill.textContent = mode === "gemini" ? "Gemini Connected" : mode === "groq" ? "Groq Backup Active" : "Offline Fallback Mode";
  pill.className = `pill ${mode === "offline-fallback" ? "pill-neutral" : "pill-teal"}`;

  // KPIs
  const days = exam?.days_left;
  document.getElementById("kpi-days").textContent =
    days === null || days === undefined ? "Not set" : days >= 0 ? `${days}d` : "Done";
  document.getElementById("kpi-level").textContent = `Level: ${exam?.level || "Intermediate"}`;

  document.getElementById("kpi-lectures").textContent = String(stats.lectures_count);
  document.getElementById("kpi-topics").textContent = `${stats.topics_count} topics mapped`;

  document.getElementById("kpi-minutes").textContent = `${stats.focused_minutes} min`;
  document.getElementById("kpi-matched").textContent = `${stats.exam_matched_topics} exam match${stats.exam_matched_topics === 1 ? "" : "es"}`;

  document.getElementById("kpi-weak").textContent = String(stats.lost_count + stats.wrong_count);
  document.getElementById("kpi-got").textContent = `${stats.got_count} Got it · ${stats.doubt_count} Doubts`;

  // Confidence bar
  const totalMarks = stats.got_count + stats.lost_count + stats.wrong_count + stats.doubt_count;
  const pct = (n) => (totalMarks ? `${((n / totalMarks) * 100).toFixed(1)}%` : "0%");
  document.getElementById("bar-got").style.width = pct(stats.got_count);
  document.getElementById("bar-lost").style.width = pct(stats.lost_count);
  document.getElementById("bar-wrong").style.width = pct(stats.wrong_count);
  document.getElementById("bar-doubt").style.width = pct(stats.doubt_count);
  document.getElementById("leg-got").textContent = String(stats.got_count);
  document.getElementById("leg-lost").textContent = String(stats.lost_count);
  document.getElementById("leg-wrong").textContent = String(stats.wrong_count);
  document.getElementById("leg-doubt").textContent = String(stats.doubt_count);

  const gotLostDenom = stats.got_count + stats.lost_count + stats.wrong_count;
  document.getElementById("confidence-pct").textContent = gotLostDenom
    ? `${Math.round((stats.got_count / gotLostDenom) * 100)}% confident`
    : "No marks yet";

  // Weak topics
  const weakWrap = document.getElementById("weak-topics-list");
  weakWrap.textContent = "";
  if (!weak_topics.length) {
    weakWrap.appendChild(el("p", { class: "muted", text: "No weak spots recorded yet. Tap “Lost” in the Chrome extension while watching." }));
  } else {
    for (const w of weak_topics) {
      weakWrap.appendChild(
        el("div", { class: "list-item" }, [
          el("div", {}, [
            el("strong", { text: w.title }),
            el("div", { class: "muted", text: `${w.lost_or_wrong} weak mark(s) · Latest: ${w.latest_note}` }),
          ]),
          el("a", {
            class: "ts-link",
            href: `https://www.youtube.com/watch?v=${encodeURIComponent(w.video_id)}&t=${w.latest_second}s`,
            target: "_blank",
            rel: "noopener",
            text: `▶ ${fmtTime(w.latest_second)}`,
          }),
        ])
      );
    }
  }

  // Recent activity
  const actWrap = document.getElementById("recent-activity-list");
  actWrap.textContent = "";
  if (!recent_marks.length) {
    actWrap.appendChild(el("p", { class: "muted", text: "No study activity yet. Open a YouTube lecture or load the sample lecture above." }));
  } else {
    for (const m of recent_marks.slice(0, 8)) {
      actWrap.appendChild(
        el("div", { class: "list-item" }, [
          el("div", {}, [
            el("span", { class: `badge badge-${m.kind}`, text: m.kind }),
            " ",
            el("strong", { text: m.lecture_title || m.video_id }),
            m.note ? el("div", { class: "muted", text: m.note }) : null,
          ]),
          el("a", {
            class: "ts-link",
            href: `https://www.youtube.com/watch?v=${encodeURIComponent(m.video_id)}&t=${m.second}s`,
            target: "_blank",
            rel: "noopener",
            text: fmtTime(m.second),
          }),
        ])
      );
    }
  }

  // Settings AI info
  const aiInfo = document.getElementById("settings-ai-info");
  aiInfo.textContent = "";
  aiInfo.appendChild(el("div", { class: "list-item" }, [el("span", { text: "Active Mode" }), el("strong", { text: ai?.active_mode || "offline-fallback" })]));
  aiInfo.appendChild(el("div", { class: "list-item" }, [el("span", { text: "Gemini Key" }), el("strong", { text: ai?.gemini_configured ? `Configured (${ai.gemini_model})` : "Not set" })]));
  aiInfo.appendChild(el("div", { class: "list-item" }, [el("span", { text: "Groq Backup Key" }), el("strong", { text: ai?.groq_configured ? `Configured (${ai.groq_model})` : "Not set" })]));

  // Populate planner form with saved profile
  if (exam) {
    document.getElementById("plan-date").value = exam.date || "";
    document.getElementById("plan-level").value = exam.level || "Intermediate";
    document.getElementById("plan-lang").value = exam.language || "English";
    document.getElementById("plan-autoskip").checked = exam.auto_skip !== false;
    document.getElementById("plan-syllabus").value = exam.syllabus || "";
    document.getElementById("plan-papers").value = exam.papers || "";
  }
}

function renderLecturesTable(lectures) {
  const tbody = document.getElementById("lectures-tbody");
  tbody.textContent = "";
  if (!lectures.length) {
    tbody.appendChild(el("tr", {}, el("td", { colspan: "6", class: "muted", text: "No lectures opened yet. Install the Chrome extension or click “+ Import Transcript”." })));
    return;
  }

  for (const lec of lectures) {
    tbody.appendChild(
      el("tr", {}, [
        el("th", {}, [
          el("div", { text: lec.title }),
          el("div", { class: "muted", text: lec.channel || lec.video_id }),
        ]),
        el("td", { text: `${Math.max(1, Math.round((lec.duration || 0) / 60))} min` }),
        el("td", { text: String(lec.topic_count) }),
        el("td", {}, el("span", { class: `pill ${lec.exam_matched_count ? "pill-teal" : "pill-neutral"}`, text: String(lec.exam_matched_count) })),
        el("td", { text: `✓ ${lec.marks.got} · ? ${lec.marks.lost} · ✕ ${lec.marks.wrong}` }),
        el("td", {}, el("div", { class: "row" }, [
          el("button", { class: "btn btn-secondary btn-sm", type: "button", text: "Inspect", onclick: () => openLectureDetail(lec.video_id) }),
          el("a", {
            class: "btn btn-ghost btn-sm",
            href: `${API_BASE}/sheet/${encodeURIComponent(lec.video_id)}/print?device_id=${encodeURIComponent(state.deviceId)}`,
            target: "_blank",
            rel: "noopener",
            text: "Sheet",
          }),
          el("button", {
            class: "btn btn-ghost btn-sm btn-danger",
            type: "button",
            text: "Delete",
            onclick: async () => {
              try {
                await api(`/lectures/${encodeURIComponent(lec.video_id)}`, { method: "DELETE" });
                toast("Lecture deleted");
                await loadAll();
              } catch (err) {
                toast(err.message);
              }
            },
          }),
        ])),
      ])
    );
  }
}

async function openLectureDetail(videoId) {
  try {
    const detail = await api(`/lectures/${encodeURIComponent(videoId)}?device_id=${encodeURIComponent(state.deviceId)}`);
    const card = document.getElementById("lecture-detail-card");
    card.hidden = false;
    document.getElementById("detail-title").textContent = detail.title;
    document.getElementById("detail-meta").textContent = `${detail.topics.length} topics · ${Math.max(1, Math.round(detail.duration / 60))} min · Video ID: ${detail.video_id}`;
    document.getElementById("detail-sheet-link").href = `${API_BASE}/sheet/${encodeURIComponent(videoId)}/print?device_id=${encodeURIComponent(state.deviceId)}`;

    const bar = document.getElementById("detail-colour-bar");
    bar.textContent = "";
    const total = Math.max(detail.duration || 1, detail.topics.length ? detail.topics[detail.topics.length - 1].end : 1);
    for (const t of detail.topics) {
      const pct = Math.max(2, ((t.end - t.start) / total) * 100);
      bar.appendChild(
        el("div", {
          class: `seg-${t.type}`,
          style: { width: `${pct}%` },
          title: `${fmtTime(t.start)} ${t.title} (${t.type})`,
        })
      );
    }

    const list = document.getElementById("detail-topics-list");
    list.textContent = "";
    for (const t of detail.topics) {
      list.appendChild(
        el("div", { class: "list-item" }, [
          el("div", { style: { flex: "1" } }, [
            el("div", { class: "row" }, [
              el("span", { class: `badge badge-${t.type}`, text: t.type }),
              el("strong", { text: t.title }),
            ]),
            t.summary ? el("div", { class: "muted", text: t.summary }) : null,
            t.exam_question ? el("div", { class: "exam-quote", text: `Past Question: ${t.exam_question}` }) : null,
          ]),
          el("a", {
            class: "ts-link",
            href: `https://www.youtube.com/watch?v=${encodeURIComponent(videoId)}&t=${t.start}s`,
            target: "_blank",
            rel: "noopener",
            text: `▶ ${fmtTime(t.start)}`,
          }),
        ])
      );
    }
    card.scrollIntoView({ behavior: "smooth", block: "nearest" });
  } catch (err) {
    toast(err.message);
  }
}

async function loadMarks() {
  const qs = new URLSearchParams({ device_id: state.deviceId });
  if (state.kindFilter) qs.set("kind", state.kindFilter);
  const res = await api(`/marks?${qs.toString()}`);
  state.marks = res.marks || [];
  const tbody = document.getElementById("marks-tbody");
  tbody.textContent = "";
  if (!state.marks.length) {
    tbody.appendChild(el("tr", {}, el("td", { colspan: "5", class: "muted", text: "No marks match this filter yet." })));
    return;
  }
  for (const m of state.marks) {
    tbody.appendChild(
      el("tr", {}, [
        el("th", { text: m.lecture_title || m.video_id }),
        el("td", {}, el("span", { class: `badge badge-${m.kind}`, text: m.kind })),
        el("td", {}, el("a", {
          class: "ts-link",
          href: `https://www.youtube.com/watch?v=${encodeURIComponent(m.video_id)}&t=${m.second}s`,
          target: "_blank",
          rel: "noopener",
          text: fmtTime(m.second),
        })),
        el("td", { text: m.note || "—" }),
        el("td", {}, el("button", {
          class: "btn btn-ghost btn-sm",
          type: "button",
          text: "Resolve",
          onclick: async () => {
            await api(`/marks/${m.id}`, { method: "DELETE" });
            toast("Marked resolved");
            await loadAll();
          },
        })),
      ])
    );
  }
}

async function loadAll() {
  showError("");
  try {
    const summary = await api(`/dashboard/summary?device_id=${encodeURIComponent(state.deviceId)}`);
    state.summary = summary;
    renderOverview(summary);
    renderLecturesTable(summary.lectures || []);
    await loadMarks();
  } catch (err) {
    const pill = document.getElementById("ai-status-pill");
    pill.textContent = "Server Offline";
    pill.className = "pill pill-error";
    showError(`Could not reach FastAPI server at ${API_BASE}: ${err.message}`);
  }
}

async function seedDemoLecture() {
  try {
    const sample = {
      video_id: "demo-newtons-laws",
      title: "Newton's Laws of Motion — Crash Revision",
      channel: "LectureLens Sample",
      duration: 420,
      transcript: [
        { start: 0, duration: 25, text: "Inertia is defined as the tendency of an object to resist any change in its state of rest or uniform motion." },
        { start: 30, duration: 30, text: "Newton's first law states that an object stays at rest or moving unless acted on by an external unbalanced force." },
        { start: 70, duration: 40, text: "Newton's second law connects force, mass, and acceleration with the key formula F = m * a." },
        { start: 120, duration: 45, text: "For example, let's solve a problem: a 5 kg box accelerates at 2 m/s^2, so F = 10 N." },
        { start: 180, duration: 40, text: "Momentum is defined as mass times velocity, p = m * v, and measures quantity of motion." },
        { start: 230, duration: 45, text: "Newton's third law states that every action has an equal and opposite reaction acting on different bodies." },
        { start: 290, duration: 45, text: "For example, when a rocket pushes exhaust gases downward, the reaction pushes the rocket upward." },
        { start: 350, duration: 50, text: "Kinetic energy is given by KE = 1/2 * m * v^2 and depends on the square of velocity." },
      ],
    };
    const lec = await api("/lectures", { method: "POST", body: JSON.stringify(sample) });
    await api("/marks", {
      method: "POST",
      body: JSON.stringify({ device_id: state.deviceId, video_id: lec.video_id, second: 75, kind: "got", note: "Understood F = ma clearly" }),
    });
    await api("/marks", {
      method: "POST",
      body: JSON.stringify({ device_id: state.deviceId, video_id: lec.video_id, second: 235, kind: "lost", note: "Confused about action-reaction pairs on different bodies" }),
    });
    await api("/marks", {
      method: "POST",
      body: JSON.stringify({ device_id: state.deviceId, video_id: lec.video_id, second: 355, kind: "doubt", note: "Why is velocity squared in kinetic energy?" }),
    });
    toast("Sample lecture loaded!");
    await loadAll();
  } catch (err) {
    toast(`Error: ${err.message}`);
  }
}

// ---------------------------------------------------------------------------
// Wire Events
// ---------------------------------------------------------------------------
function init() {
  // Pick up device ID from URL (opened from Chrome Extension popup) or localStorage
  const params = new URLSearchParams(window.location.search);
  const urlDevice = params.get("device");
  if (urlDevice) {
    state.deviceId = urlDevice.trim();
    try { localStorage.setItem("ll-device-id", state.deviceId); } catch {}
  } else {
    try {
      state.deviceId = localStorage.getItem("ll-device-id") || "default-device";
    } catch {}
  }
  document.getElementById("set-device-id").value = state.deviceId;

  syncThemePickerUI();

  // Tabs
  document.querySelectorAll('[role="tab"]').forEach((tab) => {
    tab.addEventListener("click", () => selectTab(tab.id));
  });

  // Theme controls
  document.getElementById("theme-toggle").addEventListener("click", toggleColorScheme);
  document.querySelectorAll(".theme-picker [data-theme]").forEach((btn) => {
    btn.addEventListener("click", () => setColorScheme(btn.dataset.theme));
  });

  document.getElementById("btn-refresh").addEventListener("click", loadAll);
  document.getElementById("btn-seed-demo").addEventListener("click", seedDemoLecture);
  document.getElementById("btn-goto-revise").addEventListener("click", () => selectTab("tab-revise"));
  document.getElementById("detail-close").addEventListener("click", () => {
    document.getElementById("lecture-detail-card").hidden = true;
  });

  document.getElementById("btn-toggle-import").addEventListener("click", () => {
    const f = document.getElementById("import-form");
    f.hidden = !f.hidden;
  });

  document.getElementById("import-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const vid = extractVideoId(document.getElementById("imp-video-id").value);
    const title = document.getElementById("imp-title").value.trim();
    const raw = document.getElementById("imp-transcript").value;
    const segments = [];
    let running = 0;
    for (const ln of raw.split(/\r?\n/).map((x) => x.trim()).filter(Boolean)) {
      const m = ln.match(/^\[?(\d{1,2}:\d{2}(?::\d{2})?)\]?\s*[-–—]?\s*(.+)$/);
      if (m) {
        const parts = m[1].split(":").map((n) => parseInt(n, 10));
        const sec = parts.length === 3 ? parts[0] * 3600 + parts[1] * 60 + parts[2] : parts[0] * 60 + parts[1];
        segments.push({ start: sec, duration: 5, text: m[2].trim() });
        running = sec + 5;
      } else {
        segments.push({ start: running, duration: 6, text: ln });
        running += 6;
      }
    }
    try {
      await api("/lectures", { method: "POST", body: JSON.stringify({ video_id: vid, title, transcript: segments }) });
      toast("Lecture imported & mapped!");
      document.getElementById("import-form").reset();
      document.getElementById("import-form").hidden = true;
      await loadAll();
    } catch (err) {
      toast(err.message);
    }
  });

  // Exam Plan & Exam Match submit
  document.getElementById("plan-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await api("/plan", {
        method: "POST",
        body: JSON.stringify({
          device_id: state.deviceId,
          date: document.getElementById("plan-date").value,
          level: document.getElementById("plan-level").value,
          language: document.getElementById("plan-lang").value,
          auto_skip: document.getElementById("plan-autoskip").checked,
          syllabus: document.getElementById("plan-syllabus").value,
          papers: document.getElementById("plan-papers").value,
        }),
      });
      document.getElementById("plan-tip").textContent = `${res.study_tip} (${res.recommended_minutes} min total focus time)`;
      const wrap = document.getElementById("plan-matches-list");
      wrap.textContent = "";
      if (!res.matches?.length) {
        wrap.appendChild(el("p", { class: "muted", text: "No past-paper questions matched existing lecture topics. Unmatched topics stay untagged." }));
      } else {
        for (const m of res.matches) {
          wrap.appendChild(
            el("div", { class: "list-item" }, [
              el("div", {}, [
                el("span", { class: "badge badge-key", text: m.priority }),
                " ",
                el("strong", { text: `Topic #${m.topic_id}` }),
                el("div", { class: "exam-quote", text: m.exam_question }),
                m.reason ? el("div", { class: "muted", text: m.reason }) : null,
              ]),
            ])
          );
        }
      }
      toast(`Saved plan · ${res.matches?.length || 0} match(es)`);
      await loadAll();
    } catch (err) {
      toast(err.message);
    }
  });

  // Filter marks
  document.querySelectorAll(".filter-pills .pill-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      document.querySelectorAll(".filter-pills .pill-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.kindFilter = btn.dataset.kind || "";
      await loadMarks();
    });
  });

  // Search lectures
  document.getElementById("search-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const q = document.getElementById("search-input").value.trim();
    if (!q) return;
    try {
      const res = await api(`/search?q=${encodeURIComponent(q)}`);
      const wrap = document.getElementById("search-results");
      wrap.textContent = "";
      if (!res.results?.length) {
        wrap.appendChild(el("p", { class: "muted", text: `No matches found for "${q}".` }));
      } else {
        for (const r of res.results) {
          wrap.appendChild(
            el("div", { class: "list-item" }, [
              el("div", {}, [
                el("strong", { text: r.title }),
                el("div", { class: "muted", text: r.snippet }),
              ]),
              el("a", {
                class: "ts-link",
                href: r.url,
                target: "_blank",
                rel: "noopener",
                text: `▶ ${fmtTime(r.second)}`,
              }),
            ])
          );
        }
      }
    } catch (err) {
      toast(err.message);
    }
  });

  // Save Device ID
  document.getElementById("btn-save-device").addEventListener("click", async () => {
    const val = document.getElementById("set-device-id").value.trim() || "default-device";
    state.deviceId = val;
    try { localStorage.setItem("ll-device-id", val); } catch {}
    toast(`Synced to Device ID: ${val}`);
    await loadAll();
  });

  loadAll();
}

document.addEventListener("DOMContentLoaded", init);
