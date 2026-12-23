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
  const { stats, exam, weak_topics, recent_marks } = data;

  // Exam Target Card
  const days = exam?.days_left;
  const daysLabel = days === null || days === undefined ? "—" : days >= 0 ? `${days}d` : "Done";
  document.getElementById("kpi-days").textContent = daysLabel;
  document.getElementById("kpi-level").textContent = `Level: ${exam?.level || "Intermediate"}`;
  document.getElementById("exam-badge-pill").textContent =
    days !== null && days !== undefined && days >= 0 ? `EXAM IN ${days} DAY${days === 1 ? "" : "S"}` : "EXAM PLAN READY";

  document.getElementById("kpi-lectures").textContent = String(stats.lectures_count);
  document.getElementById("kpi-topics").textContent = String(stats.topics_count);
  document.getElementById("kpi-minutes").textContent = `${stats.focused_minutes}m`;
  document.getElementById("kpi-matched").textContent = String(stats.exam_matched_topics);

  const weakCount = stats.lost_count + stats.wrong_count;
  document.getElementById("kpi-weak-delta").textContent = `${weakCount} weak spot${weakCount === 1 ? "" : "s"}`;
  const chip = document.getElementById("status-chip");
  chip.textContent = weakCount > 0 ? "REVISE NEEDED" : "ON TRACK";
  chip.className = `status-chip${weakCount > 0 ? " chip-warn" : ""}`;

  // Confidence Composition Bar
  const totalMarks = stats.got_count + stats.lost_count + stats.wrong_count + stats.doubt_count;
  const pctNum = (n) => (totalMarks ? Math.round((n / totalMarks) * 100) : 0);
  const pct = (n) => (totalMarks ? `${((n / totalMarks) * 100).toFixed(1)}%` : "0%");
  document.getElementById("bar-got").style.width = pct(stats.got_count);
  document.getElementById("bar-lost").style.width = pct(stats.lost_count);
  document.getElementById("bar-wrong").style.width = pct(stats.wrong_count);
  document.getElementById("bar-doubt").style.width = pct(stats.doubt_count);
  document.getElementById("pct-got").textContent = `${pctNum(stats.got_count)}%`;
  document.getElementById("pct-lost").textContent = `${pctNum(stats.lost_count + stats.wrong_count)}%`;
  document.getElementById("pct-doubt").textContent = `${pctNum(stats.doubt_count)}%`;
  document.getElementById("leg-got").textContent = String(stats.got_count);
  document.getElementById("leg-lost").textContent = String(stats.lost_count);
  document.getElementById("leg-wrong").textContent = String(stats.wrong_count);
  document.getElementById("leg-doubt").textContent = String(stats.doubt_count);
  const denom = stats.got_count + stats.lost_count + stats.wrong_count;
  document.getElementById("confidence-pct").textContent = denom ? `${Math.round((stats.got_count / denom) * 100)}% confident` : "No marks yet";

  // Radar stats + dynamic SVG polygon
  document.getElementById("rad-got").textContent = String(stats.got_count);
  document.getElementById("rad-lost").textContent = String(weakCount);
  document.getElementById("rad-doubt").textContent = String(stats.doubt_count);
  const norm = (val, max) => Math.max(0.28, Math.min(1, val / Math.max(1, max)));
  const vals = [
    norm(stats.topics_count, 10),
    norm(stats.exam_matched_topics, 6),
    norm(stats.wrong_count + 1, 5),
    norm(stats.got_count, 8),
    norm(stats.lectures_count, 5),
    norm(stats.doubt_count, 5),
  ];
  const angles = [-90, -30, 30, 90, 150, 210].map((d) => (d * Math.PI) / 180);
  const pts = vals.map((r, i) => `${(100 + Math.cos(angles[i]) * 72 * r).toFixed(1)},${(90 + Math.sin(angles[i]) * 66 * r).toFixed(1)}`).join(" ");
  const rShape = document.getElementById("radar-shape");
  if (rShape) rShape.setAttribute("points", pts);

  // Hatched Bar Chart
  const maxBar = Math.max(1, stats.lectures_count, stats.topics_count, stats.exam_matched_topics, stats.got_count);
  const barH = (v) => `${Math.max(14, Math.round((v / maxBar) * 86))}%`;
  document.getElementById("bv-lec").textContent = String(stats.lectures_count);
  document.getElementById("bv-top").textContent = String(stats.topics_count);
  document.getElementById("bv-mat").textContent = String(stats.exam_matched_topics);
  document.getElementById("bv-got").textContent = String(stats.got_count);
  document.getElementById("bf-lec").style.height = barH(stats.lectures_count);
  document.getElementById("bf-top").style.height = barH(stats.topics_count);
  document.getElementById("bf-mat").style.height = barH(stats.exam_matched_topics);
  document.getElementById("bf-got").style.height = barH(stats.got_count);

  // Weekly Digest Headline + Weak topics
  const digestHeadline = document.getElementById("digest-headline");
  if (digestHeadline) {
    digestHeadline.textContent = weakCount > 0
      ? `${weakCount} weak spot(s) across ${weak_topics.length} lecture(s) need quick replay before your exam.`
      : stats.lectures_count > 0
        ? `Great progress — ${stats.lectures_count} lecture(s) mapped with zero unresolved weak spots.`
        : "Open a YouTube lecture or load the sample physics chapter to start tracking weak spots.";
  }

  const weakWrap = document.getElementById("weak-topics-list");
  weakWrap.textContent = "";
  if (!weak_topics.length) {
    weakWrap.appendChild(el("li", { class: "muted", text: "No weak spots recorded yet." }));
  } else {
    for (const w of weak_topics.slice(0, 3)) {
      weakWrap.appendChild(
        el("li", {}, [
          el("span", { text: `• ${w.title.slice(0, 26)}` }),
          el("a", {
            class: "ts-link",
            href: `https://www.youtube.com/watch?v=${encodeURIComponent(w.video_id)}&t=${w.latest_second}s`,
            target: "_blank",
            rel: "noopener",
            text: fmtTime(w.latest_second),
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
    showError(`Could not reach the LectureLens server: ${err.message}`);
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

  loadAll();
  initProHub();
}

// ---------------------------------------------------------------------------
// Update 4: Pro Hub (Login/Billing, PEC Exam Packs, Night-Before Rescue, Confusion Map)
// ---------------------------------------------------------------------------
let mockQuestionsData = [];
let mockTimerHandle = null;

function getAuthToken() {
  try { return localStorage.getItem("ll-auth-token") || ""; } catch { return ""; }
}
function setAuthToken(tok) {
  try { tok ? localStorage.setItem("ll-auth-token", tok) : localStorage.removeItem("ll-auth-token"); } catch {}
}

async function authApi(path, method = "GET", body = null) {
  const headers = { "Content-Type": "application/json" };
  const tok = getAuthToken();
  if (tok) headers.Authorization = `Bearer ${tok}`;
  const res = await fetch(`${API_BASE}${path}`, {
    method,
    headers,
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
  return data;
}

function renderAuthState(user, billing) {
  const badge = document.getElementById("auth-plan-badge");
  const form = document.getElementById("auth-form");
  const logged = document.getElementById("auth-logged-in");
  const label = document.getElementById("auth-user-label");
  const checkoutBtn = document.getElementById("btn-billing-checkout");
  if (!badge || !form || !logged) return;
  if (user) {
    badge.textContent = user.plan === "pro" ? "PRO" : "FREE";
    form.hidden = true;
    logged.hidden = false;
    label.textContent = `${user.name || user.email} · ${user.email}`;
    checkoutBtn.hidden = user.plan === "pro";
    if (billing?.payments_configured) {
      checkoutBtn.textContent = `Upgrade Pro (₹${billing.price_inr})`;
    } else {
      checkoutBtn.textContent = "Unlock Pro Preview (Free)";
    }
  } else {
    badge.textContent = "GUEST";
    form.hidden = false;
    logged.hidden = true;
  }
}

async function loadAuthStatus() {
  try {
    const res = await authApi("/auth/me");
    renderAuthState(res.user, res.billing);
  } catch {}
}

async function loadPacks() {
  const grid = document.getElementById("packs-grid");
  if (!grid) return;
  const branch = document.getElementById("packs-branch-filter")?.value || "";
  try {
    const res = await api(`/packs${branch ? `?branch=${encodeURIComponent(branch)}` : ""}`);
    grid.textContent = "";
    for (const p of res.packs || []) {
      const links = el("div", { class: "stack-list" }, (p.items || []).map((it) =>
        el("div", { class: "list-item" }, [
          el("span", { text: `${it.topic} ` }),
          el("a", {
            class: "ts-link",
            href: it.url || "https://www.youtube.com",
            target: "_blank",
            rel: "noopener",
            text: `${it.tag || "Open"} ↗`,
          }),
        ])
      ));
      grid.appendChild(
        el("div", { class: "pack-card" }, [
          el("div", { class: "row-between" }, [
            el("strong", { text: `${p.course_code} · ${p.branch}` }),
            el("span", { class: `pack-badge ${p.verified ? "ok" : ""}`, text: p.verified ? "Verified" : "Template" }),
          ]),
          el("div", { style: { fontWeight: "600" }, text: p.title }),
          el("p", { class: "muted", style: { fontSize: "12px" }, text: p.description }),
          el("div", { class: "muted", style: { fontSize: "11px" }, text: p.verified_by || "" }),
          links,
        ])
      );
    }
  } catch (err) {
    toast(err.message);
  }
}

function populateConfusionLectures() {
  const sel = document.getElementById("confusion-lecture-select");
  if (!sel) return;
  sel.textContent = "";
  const lectures = state.summary?.lectures || [];
  if (!lectures.length) {
    sel.appendChild(el("option", { value: "", text: "No lectures opened yet" }));
    return;
  }
  for (const l of lectures) {
    sel.appendChild(el("option", { value: l.video_id, text: l.title }));
  }
}

async function loadConfusionMap() {
  populateConfusionLectures();
  try {
    const opt = await api(`/confusion/opt-in?device_id=${encodeURIComponent(state.deviceId)}`);
    const toggle = document.getElementById("confusion-optin-toggle");
    if (toggle) toggle.checked = Boolean(opt.opt_in);
  } catch {}
  const vid = document.getElementById("confusion-lecture-select")?.value;
  const chart = document.getElementById("confusion-chart");
  const meta = document.getElementById("confusion-meta");
  if (!chart || !meta) return;
  chart.textContent = "";
  if (!vid) {
    meta.textContent = "Open a YouTube lecture first to see anonymous confusion spikes.";
    return;
  }
  try {
    const res = await api(`/confusion/${encodeURIComponent(vid)}`);
    meta.textContent = `${res.total_signals} anonymous signal(s) from ${res.opt_in_contributors} opted-in student(s) · 30s buckets`;
    if (!res.buckets?.length) {
      chart.appendChild(el("span", { class: "muted", style: { fontSize: "12px" }, text: "No confusion spikes recorded yet. Opt in and mark Lost/Doubt while watching." }));
      return;
    }
    const maxCnt = Math.max(...res.buckets.map((b) => b.count), 1);
    for (const b of res.buckets) {
      const h = Math.max(12, Math.round((b.count / maxCnt) * 72));
      chart.appendChild(
        el("a", {
          class: "conf-bar-col",
          href: `https://www.youtube.com/watch?v=${encodeURIComponent(vid)}&t=${b.start}s`,
          target: "_blank",
          rel: "noopener",
          title: `${fmtTime(b.start)} — ${b.count} signal(s) (Lost: ${b.lost}, Wrong: ${b.wrong}, Doubt: ${b.doubt})`,
          style: { textDecoration: "none" },
        }, [
          el("div", { class: "conf-bar", style: { height: `${h}px` } }),
          el("span", { class: "conf-lbl", text: fmtTime(b.start) }),
        ])
      );
    }
  } catch (err) {
    toast(err.message);
  }
}

async function runRescuePlan() {
  const hours = Number(document.getElementById("rescue-hours")?.value || 4);
  const wrap = document.getElementById("rescue-plan-list");
  if (!wrap) return;
  try {
    const res = await api("/rescue/plan", {
      method: "POST",
      body: JSON.stringify({ device_id: state.deviceId, hours_available: hours }),
    });
    wrap.textContent = "";
    for (const b of res.blocks || []) {
      wrap.appendChild(
        el("div", { class: "list-item" }, [
          el("div", {}, [
            el("strong", { text: `${b.start_min}–${b.end_min} min · ${b.title}` }),
            el("div", { class: "muted", text: `${b.lecture_title} · ${b.reason} (${b.minutes}m)` }),
          ]),
          b.video_id
            ? el("a", {
                class: "ts-link",
                href: `https://www.youtube.com/watch?v=${encodeURIComponent(b.video_id)}&t=${b.timestamp}s`,
                target: "_blank",
                rel: "noopener",
                text: `▶ ${fmtTime(b.timestamp)}`,
              })
            : el("span", { class: "pack-badge ok", text: "Mock Test" }),
        ])
      );
    }
  } catch (err) {
    toast(err.message);
  }
}

async function startRescueMock() {
  const box = document.getElementById("rescue-mock-box");
  const qWrap = document.getElementById("mock-questions");
  const timerEl = document.getElementById("mock-timer");
  const scoreEl = document.getElementById("mock-score");
  if (!box || !qWrap) return;
  try {
    const res = await api("/rescue/mock", {
      method: "POST",
      body: JSON.stringify({ device_id: state.deviceId, question_count: 5 }),
    });
    mockQuestionsData = res.questions || [];
    qWrap.textContent = "";
    scoreEl.textContent = "";
    mockQuestionsData.forEach((q, idx) => {
      const card = el("div", { class: "mock-q", "data-qidx": String(idx) }, [
        el("strong", { text: `Q${idx + 1}. ${q.question}` }),
        el("div", { class: "muted", style: { fontSize: "11.5px" }, text: `${q.topic_title} · ${q.lecture_title}` }),
        ...(q.options || []).map((opt, oi) =>
          el("label", { class: "mock-opt" }, [
            el("input", { type: "radio", name: `mock-q-${idx}`, value: String(oi) }),
            el("span", { text: opt }),
          ])
        ),
      ]);
      qWrap.appendChild(card);
    });
    box.hidden = false;
    clearInterval(mockTimerHandle);
    let secsLeft = (res.duration_minutes || 10) * 60;
    const tick = () => {
      timerEl.textContent = fmtTime(secsLeft);
      if (secsLeft <= 0) { clearInterval(mockTimerHandle); toast("Mock time is up! Grade your test."); }
      secsLeft = Math.max(0, secsLeft - 1);
    };
    tick();
    mockTimerHandle = setInterval(tick, 1000);
  } catch (err) {
    toast(err.message);
  }
}

function gradeRescueMock() {
  if (!mockQuestionsData.length) return;
  clearInterval(mockTimerHandle);
  let correct = 0;
  mockQuestionsData.forEach((q, idx) => {
    const checked = document.querySelector(`input[name="mock-q-${idx}"]:checked`);
    const card = document.querySelector(`.mock-q[data-qidx="${idx}"]`);
    const picked = checked ? Number(checked.value) : -1;
    const isOk = picked === Number(q.answer);
    if (isOk) correct++;
    if (card && !card.querySelector(".mock-feedback")) {
      card.appendChild(
        el("div", { class: "row-between mock-feedback", style: { fontSize: "12px", marginTop: "4px" } }, [
          el("span", { style: { color: isOk ? "#34d399" : "#f87171" }, text: isOk ? "Correct!" : `Answer: ${q.options?.[q.answer] || ""}` }),
          el("a", {
            class: "ts-link",
            href: `https://www.youtube.com/watch?v=${encodeURIComponent(q.video_id)}&t=${q.start || 0}s`,
            target: "_blank",
            rel: "noopener",
            text: `Replay ${fmtTime(q.start || 0)}`,
          }),
        ])
      );
    }
  });
  document.getElementById("mock-score").textContent = `Score: ${correct} / ${mockQuestionsData.length}`;
}

function initProHub() {
  const proTab = document.getElementById("tab-pro");
  if (proTab) {
    proTab.addEventListener("click", () => {
      loadAuthStatus();
      loadPacks();
      loadConfusionMap();
    });
  }
  document.getElementById("btn-auth-signup")?.addEventListener("click", async () => {
    const email = document.getElementById("auth-email").value.trim();
    const password = document.getElementById("auth-password").value;
    const name = document.getElementById("auth-name").value.trim();
    try {
      const res = await authApi("/auth/signup", "POST", { email, password, name });
      setAuthToken(res.token);
      renderAuthState(res.user, res.billing);
      toast("Account created!");
    } catch (err) { toast(err.message); }
  });
  document.getElementById("btn-auth-login")?.addEventListener("click", async () => {
    const email = document.getElementById("auth-email").value.trim();
    const password = document.getElementById("auth-password").value;
    try {
      const res = await authApi("/auth/login", "POST", { email, password });
      setAuthToken(res.token);
      renderAuthState(res.user, res.billing);
      toast("Signed in!");
    } catch (err) { toast(err.message); }
  });
  document.getElementById("btn-auth-logout")?.addEventListener("click", () => {
    setAuthToken("");
    renderAuthState(null, null);
    toast("Signed out");
  });
  document.getElementById("btn-billing-checkout")?.addEventListener("click", async () => {
    try {
      const res = await authApi("/billing/checkout", "POST");
      if (res.action === "upi") {
        const box = document.getElementById("upi-box");
        document.getElementById("upi-price").textContent = `₹${res.price_inr}`;
        document.getElementById("upi-id-text").textContent = res.upi_id;
        document.getElementById("upi-pay-link").href = res.upi_uri;
        box.hidden = false;
        toast("Pay via UPI and submit your UTR ID below.");
      } else if (res.action === "redirect" && res.url) {
        window.open(res.url, "_blank", "noopener");
      } else if (res.action === "beta_unlocked") {
        renderAuthState(res.user, res.billing);
        toast(res.message || "Pro preview unlocked!");
      } else {
        toast("Payment gateway configured — ready for Razorpay checkout SDK.");
      }
    } catch (err) { toast(err.message); }
  });
  document.getElementById("btn-copy-upi")?.addEventListener("click", () => {
    const id = document.getElementById("upi-id-text")?.textContent || "";
    if (id) { navigator.clipboard?.writeText(id); toast("UPI ID copied"); }
  });
  document.getElementById("upi-utr-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const utr = document.getElementById("upi-utr-input").value.trim();
    if (!utr) return;
    try {
      const res = await authApi("/billing/upi-submit", "POST", { utr });
      document.getElementById("upi-status-msg").textContent = res.message;
      toast("UTR submitted for verification!");
    } catch (err) { toast(err.message); }
  });
  document.getElementById("confusion-optin-toggle")?.addEventListener("change", async (e) => {
    try {
      await api("/confusion/opt-in", {
        method: "POST",
        body: JSON.stringify({ device_id: state.deviceId, opt_in: e.target.checked }),
      });
      toast(e.target.checked ? "Opted in anonymously" : "Opted out");
      loadConfusionMap();
    } catch (err) { toast(err.message); }
  });
  document.getElementById("btn-confusion-load")?.addEventListener("click", loadConfusionMap);
  document.getElementById("btn-packs-reload")?.addEventListener("click", loadPacks);
  document.getElementById("btn-rescue-plan")?.addEventListener("click", runRescuePlan);
  document.getElementById("btn-rescue-mock")?.addEventListener("click", startRescueMock);
  document.getElementById("btn-mock-submit")?.addEventListener("click", gradeRescueMock);
}

document.addEventListener("DOMContentLoaded", init);
