/**
 * LectureLens 2.1 — YouTube Content Script
 *
 * Includes ALL 16 features from the LectureLens 2.0 Build Specification:
 *   Phase 1: Topic Map & Colour Bar (+ Golden marks on YouTube's native scrub bar),
 *            Lecture Tutor (EN/Hinglish), Exam Plan & Auto-skip (+ first-open Exam Date popup),
 *            Checkpoint Quizzes (+ End-of-Video MCQ Quiz), Stuck Detector (visible banner + pill)
 *   Phase 2: Exam Match, Mistake Replay, Got it / Lost buttons, Exam Night Sheet,
 *            Search My Lectures, Teach It Back
 *   Phase 3: Board Reader (easy words, EN/Hinglish), Missing Basics, My Words,
 *            Why This Formula (slider graph), Doubt Parking
 */

(() => {
  if (window.__lectureLensLoaded) return;
  window.__lectureLensLoaded = true;

  const state = {
    videoId: "",
    title: "",
    duration: 0,
    topics: [],
    marks: [],
    profile: { date: "", level: "Intermediate", syllabus: "", papers: "", auto_skip: true, language: "English", days_left: null },
    deviceId: "default-device",
    activeTab: "now",
    sidebarOpen: true,
    sidebarWidth: 360,
    theme: "auto",
    loading: false,
    error: "",
    currentTopicId: null,
    lastTopicId: null,
    quizByTopic: {},
    finalQuiz: null, // { open, loading, error, questions, answers }
    chat: [],
    notes: [],
    uploadingNote: false,
    showNotePaste: false,
    stuckDetectorEnabled: true,
    stuckBucketShown: new Set(),
    rewindBuckets: {},
    lastTime: 0,
    stuckCard: null,
    stuckBanner: null,
    parkedAlert: null,
    basicsCard: null,
    teachbackResult: null,
    boardResult: null,
    myWordsResult: null,
    deriveResult: null,
    searchResults: null,
    recommendedMinutes: 0,
    showManualTranscript: false,
    showDoubtInput: false,
    showTeachbackInput: false,
    showExamEditor: false,
    showExamPromptModal: false,
    examPromptSkippedForVideo: new Set(),
    autoSkipNoticeShown: new Set(),
    sourceBadge: "",
  };

  let sidebarEl = null;
  let barEl = null;
  let reopenEl = null;
  let toastEl = null;
  let toastTimer = null;
  let modalBackdropEl = null;
  let stuckBannerEl = null;

  // -----------------------------------------------------------------------
  // Utilities
  // -----------------------------------------------------------------------
  function fmtTime(sec) {
    const s = Math.max(0, Math.floor(Number(sec) || 0));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const rem = s % 60;
    if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
    return `${m}:${String(rem).padStart(2, "0")}`;
  }

  function addDaysIso(days) {
    const d = new Date();
    d.setDate(d.getDate() + days);
    return d.toISOString().slice(0, 10);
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

  function getVideo() {
    return document.querySelector("video");
  }

  function seekTo(sec) {
    const video = getVideo();
    if (!video) return;
    const target = Math.max(0, Number(sec) || 0);
    state.lastTime = target;
    video.currentTime = target;
    video.play?.().catch(() => {});
  }

  function showToast(text, actionLabel = "", actionFn = null) {
    if (toastEl) toastEl.remove();
    clearTimeout(toastTimer);
    const kids = [el("span", { text })];
    if (actionLabel && actionFn) {
      kids.push(
        el("button", {
          class: "ll-btn ll-btn-sm",
          style: { background: "#0d9488", color: "#fff", border: "none" },
          text: actionLabel,
          onclick: () => {
            actionFn();
            toastEl?.remove();
          },
        })
      );
    }
    toastEl = el("div", { class: "ll-toast" }, kids);
    document.body.appendChild(toastEl);
    toastTimer = setTimeout(() => toastEl?.remove(), 4000);
  }

  async function sendBg(msg) {
    return await chrome.runtime.sendMessage(msg);
  }

  async function api(path, method = "GET", body = null) {
    const res = await sendBg({ type: "LL_API", path, method, body });
    if (!res?.ok) throw new Error(res?.error || "Request failed");
    return res.data;
  }

  function getThemeClass() {
    if (state.theme === "light") return "ll-theme-light";
    if (state.theme === "dark") return "ll-theme-dark";
    return "";
  }

  function currentTopic() {
    const v = getVideo();
    const cur = v ? Math.floor(v.currentTime || 0) : 0;
    return state.topics.find((t) => cur >= t.start && cur < t.end) || state.topics[0] || null;
  }

  function getPlannedMinutes() {
    if (state.recommendedMinutes > 0) return state.recommendedMinutes;
    const focused = state.topics.filter((t) => t.priority === "high" || t.exam_question || t.type !== "example");
    const list = focused.length ? focused : state.topics;
    const secs = list.reduce((sum, t) => sum + Math.max(0, t.end - t.start), 0);
    return Math.max(state.topics.length ? 1 : 0, Math.round(secs / 60));
  }

  function getImportantTopics() {
    const important = state.topics.filter((t) => t.priority === "high" || t.exam_question || t.type === "key");
    return important.length ? important : state.topics.slice(0, 3);
  }

  // -----------------------------------------------------------------------
  // Preferences & Init
  // -----------------------------------------------------------------------
  async function loadPrefs() {
    const stored = await chrome.storage.local.get(["llWidth", "llTheme", "llOpen", "llStuckOn"]);
    if (stored.llWidth) state.sidebarWidth = Math.min(560, Math.max(290, Number(stored.llWidth)));
    if (stored.llTheme) state.theme = stored.llTheme;
    if (typeof stored.llOpen === "boolean") state.sidebarOpen = stored.llOpen;
    if (typeof stored.llStuckOn === "boolean") state.stuckDetectorEnabled = stored.llStuckOn;

    const cfg = await sendBg({ type: "LL_GET_CONFIG" });
    if (cfg?.ok) state.deviceId = cfg.deviceId;
  }

  async function savePrefs() {
    await chrome.storage.local.set({
      llWidth: state.sidebarWidth,
      llTheme: state.theme,
      llOpen: state.sidebarOpen,
      llStuckOn: state.stuckDetectorEnabled,
    });
  }

  // -----------------------------------------------------------------------
  // Golden Marks directly on YouTube's Native Progress Bar
  // -----------------------------------------------------------------------
  function renderYouTubeGoldMarks() {
    const progressBar = document.querySelector(".ytp-progress-bar");
    if (!progressBar) return;

    let layer = progressBar.querySelector(".ll-yt-gold-layer");
    if (!layer) {
      layer = el("div", { class: "ll-yt-gold-layer" });
      progressBar.appendChild(layer);
    }
    layer.textContent = "";

    const video = getVideo();
    const totalDur = Math.max(
      video && Number.isFinite(video.duration) ? video.duration : 0,
      state.duration || 0,
      state.topics.length ? state.topics[state.topics.length - 1].end : 0,
      1
    );

    const important = getImportantTopics();
    for (const t of important) {
      const leftPct = Math.min(99, Math.max(0, (t.start / totalDur) * 100));
      const widthPct = Math.max(1.2, Math.min(100 - leftPct, ((t.end - t.start) / totalDur) * 100));
      const label = t.exam_question
        ? `★ EXAM MATCH (${fmtTime(t.start)}): ${t.title} — ${t.exam_question}`
        : `★ Important (${fmtTime(t.start)}–${fmtTime(t.end)}): ${t.title}`;
      const mark = el("div", {
        class: "ll-yt-gold-mark",
        style: { left: `${leftPct}%`, width: `${widthPct}%` },
        title: label,
        onclick: (ev) => {
          ev.stopPropagation();
          ev.preventDefault();
          seekTo(t.start);
          showToast(`Jumped to important part: ${t.title}`);
        },
      });
      layer.appendChild(mark);
    }
  }

  // -----------------------------------------------------------------------
  // Floating Stuck Detector Banner over the Video
  // -----------------------------------------------------------------------
  function renderStuckBanner() {
    if (!state.stuckBanner) {
      stuckBannerEl?.remove();
      stuckBannerEl = null;
      return;
    }
    if (!stuckBannerEl) {
      stuckBannerEl = el("div", { class: `ll-stuck-banner ${getThemeClass()}` });
      document.body.appendChild(stuckBannerEl);
    }
    stuckBannerEl.className = `ll-stuck-banner ${getThemeClass()}`;
    stuckBannerEl.textContent = "";
    const b = state.stuckBanner;
    stuckBannerEl.appendChild(
      el("div", { class: "ll-row-between" }, [
        el("strong", { text: `Stuck Detector · ${fmtTime(b.second)}` }),
        el("button", {
          class: "ll-icon-btn",
          type: "button",
          text: "×",
          onclick: () => {
            state.stuckBanner = null;
            renderStuckBanner();
          },
        }),
      ])
    );
    stuckBannerEl.appendChild(
      el("span", {
        class: "ll-muted",
        text: "You rewatched this part twice. Want an easy explanation or a 1-min basics check?",
      })
    );
    stuckBannerEl.appendChild(
      el("div", { class: "ll-row" }, [
        el("button", {
          class: "ll-btn ll-btn-primary ll-btn-sm",
          type: "button",
          text: "Explain simpler",
          onclick: () => {
            const sec = b.second;
            state.stuckBanner = null;
            renderStuckBanner();
            triggerExplainSimpler(sec);
          },
        }),
        el("button", {
          class: "ll-btn ll-btn-sm",
          type: "button",
          text: "Missing Basics",
          onclick: () => {
            state.stuckBanner = null;
            renderStuckBanner();
            triggerMissingBasics();
          },
        }),
      ])
    );
  }

  // -----------------------------------------------------------------------
  // Modals: First-Open Exam Date Prompt + End-of-Video MCQ Quiz
  // -----------------------------------------------------------------------
  function closeModal() {
    modalBackdropEl?.remove();
    modalBackdropEl = null;
  }

  function renderModals() {
    closeModal();
    if (state.finalQuiz?.open) {
      renderFinalQuizModal();
      return;
    }
    if (state.showExamPromptModal) {
      renderExamPromptModal();
    }
  }

  function renderExamPromptModal() {
    const dateInp = el("input", { class: "ll-input", type: "date", value: state.profile.date || addDaysIso(3) });
    const levelSel = el("select", { class: "ll-select" }, [
      ...["Beginner", "Intermediate", "Revision / Night Before"].map((lv) =>
        el("option", { value: lv, text: lv, selected: state.profile.level === lv })
      ),
    ]);
    const langSel = el("select", { class: "ll-select" }, [
      el("option", { value: "English", text: "Simple English", selected: state.profile.language !== "Hinglish" }),
      el("option", { value: "Hinglish", text: "Hinglish", selected: state.profile.language === "Hinglish" }),
    ]);

    const quickRow = el("div", { class: "ll-quick-dates" }, [
      ...[{ label: "Tomorrow (1d)", d: 1 }, { label: "In 3 days", d: 3 }, { label: "In 1 week", d: 7 }, { label: "In 2 weeks", d: 14 }].map(
        (q) =>
          el("button", {
            class: "ll-btn ll-btn-sm",
            type: "button",
            text: q.label,
            onclick: () => { dateInp.value = addDaysIso(q.d); },
          })
      ),
    ]);

    const modal = el("div", { class: `ll-modal ${getThemeClass()}` }, [
      el("h2", { text: "When is your exam?" }),
      el("p", { text: "Tell LectureLens your exam date so it prioritizes important topics, marks golden moments on the playline, and builds your Exam Night Sheet accordingly." }),
      quickRow,
      dateInp,
      el("div", { class: "ll-row" }, [levelSel, langSel]),
      el("div", { class: "ll-row-between", style: { marginTop: "6px" } }, [
        el("button", {
          class: "ll-btn",
          type: "button",
          text: "Skip for now",
          onclick: () => {
            state.examPromptSkippedForVideo.add(state.videoId);
            state.showExamPromptModal = false;
            renderModals();
          },
        }),
        el("button", {
          class: "ll-btn ll-btn-primary",
          type: "button",
          text: "Save & Build My Plan",
          onclick: async () => {
            try {
              const res = await api("/plan", "POST", {
                device_id: state.deviceId,
                video_id: state.videoId || null,
                date: dateInp.value,
                level: levelSel.value,
                syllabus: state.profile.syllabus || "",
                papers: state.profile.papers || "",
                auto_skip: Boolean(state.profile.auto_skip),
                language: langSel.value,
              });
              state.profile = res.profile;
              state.recommendedMinutes = res.recommended_minutes || 0;
              if (res.topics?.length) state.topics = res.topics;
              state.showExamPromptModal = false;
              showToast(`Exam plan ready! Exam in ${res.profile.days_left ?? "?"} day(s)`);
              renderAll();
              renderModals();
            } catch (err) {
              showToast(`Could not save plan: ${err.message}`);
            }
          },
        }),
      ]),
    ]);

    modalBackdropEl = el("div", { class: "ll-modal-backdrop" }, modal);
    document.body.appendChild(modalBackdropEl);
  }

  async function openFinalQuiz() {
    if (!state.videoId || !state.topics.length) {
      showToast("Load the lecture topics first to start the final quiz.");
      return;
    }
    state.finalQuiz = { open: true, loading: true, error: "", questions: [], answers: {} };
    renderModals();
    try {
      const res = await api("/quiz/lecture", "POST", { video_id: state.videoId, count: 4 });
      state.finalQuiz = { open: true, loading: false, error: "", questions: res.questions || [], answers: {} };
    } catch (err) {
      state.finalQuiz = { open: true, loading: false, error: err.message, questions: [], answers: {} };
    }
    renderModals();
  }

  function renderFinalQuizModal() {
    const fq = state.finalQuiz;
    const modal = el("div", { class: `ll-modal ${getThemeClass()}` });
    modal.appendChild(
      el("div", { class: "ll-row-between" }, [
        el("h2", { text: "End-of-Lecture Quick Quiz" }),
        el("button", {
          class: "ll-icon-btn",
          type: "button",
          text: "×",
          onclick: () => {
            state.finalQuiz = null;
            renderModals();
          },
        }),
      ])
    );

    if (fq.loading) {
      modal.appendChild(el("div", {}, [el("span", { class: "ll-spinner" }), "Preparing short MCQ quiz on this lecture's key topics…"]));
    } else if (fq.error) {
      modal.appendChild(el("div", { class: "ll-alert ll-alert-error", text: fq.error }));
    } else if (!fq.questions.length) {
      modal.appendChild(el("p", { text: "No quiz questions could be generated yet." }));
    } else {
      const answeredCount = Object.keys(fq.answers).length;
      const correctCount = fq.questions.reduce((acc, q, i) => acc + (fq.answers[i] === q.answer ? 1 : 0), 0);
      modal.appendChild(
        el("p", {
          text:
            answeredCount === fq.questions.length
              ? `Done! Score: ${correctCount} / ${fq.questions.length}. Wrong answers are saved to your Exam Night Sheet.`
              : `Test what you just watched (${answeredCount}/${fq.questions.length} answered).`,
        })
      );

      fq.questions.forEach((q, qi) => {
        const picked = fq.answers[qi];
        const card = el("div", { class: "ll-card ll-stack" }, [
          q.topic_title ? el("span", { class: "ll-gold-badge", text: q.topic_title }) : null,
          el("strong", { text: `${qi + 1}. ${q.question}` }),
          ...q.options.map((opt, oi) =>
            el("button", {
              class: `ll-quiz-opt${picked === oi ? (oi === q.answer ? " correct" : " wrong") : ""}`,
              type: "button",
              text: opt,
              onclick: () => {
                if (picked !== undefined) return;
                fq.answers[qi] = oi;
                if (oi !== q.answer) {
                  saveMark("wrong", `Final quiz miss: ${q.question.slice(0, 120)}`, q.start);
                }
                renderModals();
              },
            })
          ),
        ]);
        if (picked !== undefined) {
          card.appendChild(
            el("div", { class: "ll-row-between" }, [
              el("span", { class: "ll-muted", text: picked === q.answer ? "Correct!" : q.explanation || "Review this timestamp." }),
              el("button", {
                class: "ll-ts-btn",
                type: "button",
                text: `Replay ${fmtTime(q.start)}`,
                onclick: () => {
                  state.finalQuiz = null;
                  renderModals();
                  seekTo(q.start);
                },
              }),
            ])
          );
        }
        modal.appendChild(card);
      });

      modal.appendChild(
        el("div", { class: "ll-row-between" }, [
          el("button", {
            class: "ll-btn",
            type: "button",
            text: "Open Exam Night Sheet",
            onclick: () => sendBg({ type: "LL_OPEN_SHEET", videoId: state.videoId }),
          }),
          el("button", {
            class: "ll-btn ll-btn-primary",
            type: "button",
            text: "Close Quiz",
            onclick: () => {
              state.finalQuiz = null;
              renderModals();
            },
          }),
        ])
      );
    }

    modalBackdropEl = el("div", { class: "ll-modal-backdrop" }, modal);
    document.body.appendChild(modalBackdropEl);
  }

  // -----------------------------------------------------------------------
  // Player Events (Current Topic, Stuck Detector, Auto-skip, Video End Quiz)
  // -----------------------------------------------------------------------
  let wiredVideo = null;

  function wireVideoEvents() {
    const video = getVideo();
    if (!video || video === wiredVideo) return;
    wiredVideo = video;

    video.addEventListener("loadedmetadata", () => {
      if (Number.isFinite(video.duration) && video.duration > 0) {
        state.duration = Math.floor(video.duration);
        renderYouTubeGoldMarks();
        renderPlayerBar();
      }
    });

    video.addEventListener("timeupdate", () => {
      if (!state.videoId || !state.topics.length) return;
      const t = Math.floor(video.currentTime || 0);
      if (Number.isFinite(video.duration) && video.duration > 0) {
        state.duration = Math.floor(video.duration);
      }

      const active = state.topics.find((tp) => t >= tp.start && t < tp.end);
      const newTopicId = active ? active.id : null;

      if (newTopicId && newTopicId !== state.currentTopicId) {
        const prevId = state.currentTopicId;
        state.lastTopicId = prevId;
        state.currentTopicId = newTopicId;

        if (prevId !== null) {
          const doubts = state.marks.filter((m) => m.kind === "doubt");
          if (doubts.length > 0) state.parkedAlert = doubts.slice(0, 5);
        }
        renderSidebar();
      }

      // Auto-skip low-priority topics when enabled
      if (state.profile.auto_skip && active && active.priority === "low" && !active.exam_question) {
        const skipKey = `${state.videoId}:${active.id}`;
        if (!state.autoSkipNoticeShown.has(skipKey) && t < active.end - 3) {
          state.autoSkipNoticeShown.add(skipKey);
          const next = state.topics.find((tp) => tp.start >= active.end && (tp.priority !== "low" || tp.exam_question));
          if (next) {
            seekTo(next.start);
            showToast(`Auto-skipped low-priority "${active.title}"`, "Undo", () => {
              state.profile.auto_skip = false;
              seekTo(active.start);
              renderSidebar();
            });
          }
        }
      }

      state.lastTime = t;
    });

    // Stuck Detector: triggers after 2 rewinds (>= 3s back) into the same 30s window
    video.addEventListener("seeking", () => {
      if (!state.videoId || !state.stuckDetectorEnabled) return;
      const target = Math.floor(video.currentTime || 0);
      const jumpedBack = state.lastTime - target;
      if (jumpedBack >= 3) {
        const bucket = Math.floor(target / 30);
        const key = `${state.videoId}:${bucket}`;
        state.rewindBuckets[key] = (state.rewindBuckets[key] || 0) + 1;
        if (state.rewindBuckets[key] >= 2 && !state.stuckBucketShown.has(key)) {
          state.stuckBucketShown.add(key);
          state.stuckBanner = { second: target };
          renderStuckBanner();
          triggerExplainSimpler(target);
        }
      }
    });

    // End-of-Video short MCQ Quiz
    video.addEventListener("ended", () => {
      if (!state.videoId || !state.topics.length) return;
      showToast("Lecture finished! Opening your short MCQ quiz…");
      openFinalQuiz();
    });
  }

  async function triggerExplainSimpler(second) {
    const tp = currentTopic();
    state.stuckCard = { loading: true, second, explanation: "", analogy: "", topicTitle: tp?.title || "" };
    state.activeTab = "now";
    state.sidebarOpen = true;
    renderSidebar();
    try {
      const data = await api("/explain", "POST", {
        video_id: state.videoId,
        second,
        language: state.profile.language || "English",
        topic_title: tp?.title || "",
      });
      state.stuckCard = {
        loading: false,
        second: data.key_second ?? second,
        explanation: data.explanation,
        analogy: data.analogy,
        topicTitle: tp?.title || "",
      };
    } catch (err) {
      state.stuckCard = { loading: false, second, error: err.message };
    }
    renderSidebar();
  }

  async function triggerMissingBasics() {
    const tp = currentTopic();
    if (!tp) return;
    state.activeTab = "now";
    state.sidebarOpen = true;
    state.basicsCard = { loading: true };
    renderSidebar();
    try {
      const res = await api("/basics", "POST", { topic_id: tp.id });
      state.basicsCard = { loading: false, checks: res.checks || [], picks: {} };
    } catch (err) {
      state.basicsCard = { loading: false, error: err.message };
    }
    renderSidebar();
  }

  // -----------------------------------------------------------------------
  // Load Video & Transcript
  // -----------------------------------------------------------------------
  async function loadLectureForCurrentPage(forceTranscript = null) {
    const vid = window.LectureLensCaptions.getVideoIdFromUrl();
    if (!vid) {
      teardownUi();
      state.videoId = "";
      return;
    }

    if (vid !== state.videoId || forceTranscript) {
      state.videoId = vid;
      state.topics = [];
      state.marks = [];
      state.quizByTopic = {};
      state.finalQuiz = null;
      state.chat = [];
      state.stuckCard = null;
      state.stuckBanner = null;
      state.parkedAlert = null;
      state.basicsCard = null;
      state.teachbackResult = null;
      state.boardResult = null;
      state.myWordsResult = null;
      state.deriveResult = null;
      state.rewindBuckets = {};
      state.stuckBucketShown = new Set();
      state.autoSkipNoticeShown = new Set();
      state.error = "";
      state.loading = true;
      ensureUiMounted();
      renderAll();
    }

    try {
      const [planRes, marksRes, notesRes] = await Promise.all([
        api(`/plan?device_id=${encodeURIComponent(state.deviceId)}`).catch(() => null),
        api(`/marks?device_id=${encodeURIComponent(state.deviceId)}&video_id=${encodeURIComponent(vid)}`).catch(() => null),
        api(`/notes?device_id=${encodeURIComponent(state.deviceId)}&video_id=${encodeURIComponent(vid)}`).catch(() => null),
      ]);
      if (planRes?.profile) state.profile = planRes.profile;
      if (marksRes?.marks) state.marks = marksRes.marks;
      if (notesRes?.notes) state.notes = notesRes.notes;

      // Prompt user on screen for exam date if not set yet for this device!
      if (!state.profile.date && !state.examPromptSkippedForVideo.has(vid)) {
        state.showExamPromptModal = true;
        renderModals();
      }

      let saved = null;
      if (!forceTranscript) {
        // Check backend SQLite cache first so we don't re-extract captions or re-spend AI tokens
        try {
          const existing = await api(`/lectures/${encodeURIComponent(vid)}?device_id=${encodeURIComponent(state.deviceId)}`);
          if (existing?.topics?.length) {
            state.title = existing.title || state.title;
            state.duration = existing.duration || state.duration;
            saved = { topics: existing.topics, source: "backend-cache" };
          }
        } catch {
          // Not cached yet — extract captions below
        }
      }

      if (!saved) {
        let extracted;
        if (forceTranscript) {
          const meta = window.LectureLensCaptions.getPageMetadata();
          extracted = { ok: true, video_id: vid, title: meta.title, channel: meta.channel, duration: meta.duration, segments: forceTranscript, source: "manual" };
        } else {
          extracted = await window.LectureLensCaptions.extract(vid);
        }

        if (!extracted.ok) {
          state.title = extracted.title || "YouTube Lecture";
          state.duration = extracted.duration || 0;
          state.loading = false;
          state.error = extracted.error || "Could not read captions from this video.";
          state.showManualTranscript = true;
          renderAll();
          return;
        }

        state.title = extracted.title;
        state.duration = extracted.duration || 0;
        saved = await api("/lectures", "POST", {
          video_id: vid,
          title: extracted.title,
          transcript: extracted.segments,
          duration: extracted.duration || 0,
          channel: extracted.channel || "",
          force_refresh: Boolean(forceTranscript),
        });
        state.sourceBadge = `${saved.source || ""}${extracted.source ? " · " + extracted.source : ""}`;
      } else {
        state.sourceBadge = "cached";
      }

      state.topics = saved.topics || [];
      state.currentTopicId = state.topics[0]?.id || null;
      state.showManualTranscript = false;
      state.error = "";
    } catch (err) {
      state.error = err.message;
    } finally {
      state.loading = false;
      wireVideoEvents();
      renderAll();
    }
  }

  // -----------------------------------------------------------------------
  // Actions
  // -----------------------------------------------------------------------
  async function saveMark(kind, note = "", explicitSecond = null) {
    if (!state.videoId) return;
    const video = getVideo();
    const sec = explicitSecond !== null ? Math.floor(explicitSecond) : Math.floor(video?.currentTime || 0);
    try {
      const res = await api("/marks", "POST", {
        device_id: state.deviceId,
        video_id: state.videoId,
        second: sec,
        kind,
        note,
      });
      state.marks.unshift(res.mark);
      const labelMap = { got: "Marked Got it", lost: "Marked Lost", wrong: "Saved wrong answer", doubt: "Doubt parked" };
      showToast(`${labelMap[kind] || "Saved"} at ${fmtTime(sec)}`);
      renderAll();
    } catch (err) {
      showToast(`Error: ${err.message}`);
    }
  }

  async function ensureQuiz(topicId, similarTo = null) {
    state.quizByTopic[topicId] = state.quizByTopic[topicId] || { questions: [], answers: {}, loading: false, replayQ: null };
    state.quizByTopic[topicId].loading = true;
    renderSidebar();
    try {
      const res = await api("/quiz", "POST", { topic_id: topicId, similar_to: similarTo });
      if (similarTo) {
        state.quizByTopic[topicId].replayQ = res.questions?.[0] || null;
        state.quizByTopic[topicId].replayAnswer = undefined;
      } else {
        state.quizByTopic[topicId].questions = res.questions || [];
        state.quizByTopic[topicId].answers = {};
        state.quizByTopic[topicId].replayQ = null;
      }
    } catch (err) {
      state.quizByTopic[topicId].error = err.message;
    } finally {
      state.quizByTopic[topicId].loading = false;
      renderSidebar();
    }
  }

  async function captureBoard() {
    const video = getVideo();
    const sec = Math.floor(video?.currentTime || 0);
    state.activeTab = "now";
    state.sidebarOpen = true;
    state.boardResult = { loading: true };
    renderSidebar();
    if (!video || video.readyState < 2 || !video.videoWidth) {
      state.boardResult = {
        loading: false,
        readable: false,
        title: "Video Frame Not Ready",
        explanation: "Pause the lecture on a visible board or slide, then tap Capture board again.",
      };
      renderSidebar();
      return;
    }
    try {
      const canvas = document.createElement("canvas");
      const scale = Math.min(1, 960 / video.videoWidth);
      canvas.width = Math.round(video.videoWidth * scale);
      canvas.height = Math.round(video.videoHeight * scale);
      const ctx = canvas.getContext("2d");
      ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
      const dataUrl = canvas.toDataURL("image/jpeg", 0.78);
      const res = await api("/board", "POST", {
        image: dataUrl,
        video_id: state.videoId,
        second: sec,
        language: state.profile.language || "English",
      });
      state.boardResult = { loading: false, ...res };
    } catch (err) {
      state.boardResult = {
        loading: false,
        readable: false,
        title: "Frame Capture Blocked",
        explanation: `Could not read this video frame (${err.message}). This can happen on DRM-protected or cross-origin videos.`,
      };
    }
    renderSidebar();
  }

  // -----------------------------------------------------------------------
  // UI Mounting & Drag Resize
  // -----------------------------------------------------------------------
  function ensureUiMounted() {
    if (!sidebarEl) {
      sidebarEl = el("aside", { id: "ll-sidebar", "aria-label": "LectureLens study sidebar" });
      document.body.appendChild(sidebarEl);
    }
    if (!reopenEl) {
      reopenEl = el("button", {
        id: "ll-reopen-btn",
        type: "button",
        text: "Open LectureLens",
        onclick: () => {
          state.sidebarOpen = true;
          savePrefs();
          renderSidebar();
        },
      });
      document.body.appendChild(reopenEl);
    }
    mountPlayerBar();
  }

  function mountPlayerBar() {
    const anchor =
      document.querySelector("#below") ||
      document.querySelector("#primary-inner") ||
      document.querySelector("ytd-watch-metadata");
    if (!anchor) return;
    if (!barEl) barEl = el("div", { id: "ll-player-bar" });
    if (barEl.parentElement !== anchor) anchor.insertBefore(barEl, anchor.firstChild);
  }

  function teardownUi() {
    sidebarEl?.remove();
    barEl?.remove();
    reopenEl?.remove();
    stuckBannerEl?.remove();
    closeModal();
    document.querySelector(".ll-yt-gold-layer")?.remove();
    sidebarEl = null;
    barEl = null;
    reopenEl = null;
    stuckBannerEl = null;
  }

  function startResize(e) {
    e.preventDefault();
    const startX = e.clientX;
    const startW = state.sidebarWidth;
    const onMove = (ev) => {
      const next = Math.min(560, Math.max(290, startW + (startX - ev.clientX)));
      state.sidebarWidth = next;
      if (sidebarEl) sidebarEl.style.width = `${next}px`;
    };
    const onUp = () => {
      document.removeEventListener("mousemove", onMove);
      document.removeEventListener("mouseup", onUp);
      savePrefs();
    };
    document.addEventListener("mousemove", onMove);
    document.addEventListener("mouseup", onUp);
  }

  // -----------------------------------------------------------------------
  // Rendering: Under-video Colour Bar
  // -----------------------------------------------------------------------
  function renderPlayerBar() {
    mountPlayerBar();
    if (!barEl) return;
    barEl.className = getThemeClass();
    barEl.textContent = "";

    const totalDur = Math.max(
      state.duration || 0,
      state.topics.length ? state.topics[state.topics.length - 1].end : 0,
      1
    );

    const track = el("div", { class: "ll-colour-track", role: "group", "aria-label": "Lecture topic colour bar" });
    if (state.topics.length === 0) {
      track.appendChild(
        el("div", {
          class: "ll-colour-seg ll-seg-key",
          style: { width: "100%", opacity: "0.22" },
          title: state.loading ? "Analyzing lecture..." : "Load transcript to see topic colours",
        })
      );
    } else {
      for (const t of state.topics) {
        const widthPct = Math.max(1.5, ((t.end - t.start) / totalDur) * 100);
        const isGold = t.priority === "high" || Boolean(t.exam_question);
        const cls = `ll-colour-seg ll-seg-${t.type}${t.priority === "low" && !t.exam_question ? " ll-seg-low" : ""}`;
        track.appendChild(
          el(
            "div",
            {
              class: cls,
              style: { width: `${widthPct}%` },
              title: `${isGold ? "★ IMPORTANT · " : ""}${fmtTime(t.start)}–${fmtTime(t.end)} · ${t.title} (${t.type})${t.exam_question ? " · Exam Match" : ""}`,
              onclick: () => seekTo(t.start),
            },
            isGold ? el("span", { class: "ll-seg-gold-dot", text: "★" }) : null
          )
        );
      }
    }

    for (const m of state.marks) {
      const pct = Math.min(99.5, Math.max(0.5, (m.second / totalDur) * 100));
      track.appendChild(
        el("span", {
          class: `ll-bar-pin ll-pin-${m.kind}`,
          style: { left: `${pct}%` },
          title: `${m.kind.toUpperCase()} @ ${fmtTime(m.second)}${m.note ? ": " + m.note : ""}`,
          onclick: (ev) => {
            ev.stopPropagation();
            seekTo(m.second);
          },
        })
      );
    }

    const legend = el("div", { class: "ll-legend" }, [
      el("span", {}, [el("span", { class: "ll-dot", style: { background: "#0d9488" } }), "Key"]),
      el("span", {}, [el("span", { class: "ll-dot", style: { background: "#f59e0b" } }), "Definition"]),
      el("span", {}, [el("span", { class: "ll-dot", style: { background: "#ec4899" } }), "Example"]),
      el("span", { style: { color: "#d97706", fontWeight: "700" }, text: "★ Important (on playline)" }),
    ]);

    const actions = el("div", { class: "ll-quick-actions" }, [
      el("button", { class: "ll-quick-btn ll-quick-got", type: "button", text: "Got it", onclick: () => saveMark("got") }),
      el("button", { class: "ll-quick-btn ll-quick-lost", type: "button", text: "Lost", onclick: () => saveMark("lost") }),
      el("button", {
        class: "ll-quick-btn ll-quick-doubt",
        type: "button",
        text: "Park a doubt",
        onclick: () => {
          state.showDoubtInput = !state.showDoubtInput;
          renderPlayerBar();
        },
      }),
    ]);

    barEl.appendChild(track);
    barEl.appendChild(el("div", { class: "ll-bar-meta" }, [legend, actions]));

    if (state.showDoubtInput) {
      const inp = el("input", {
        class: "ll-input",
        type: "text",
        placeholder: "Save a side question for the end of this topic…",
      });
      const saveBtn = el("button", {
        class: "ll-btn ll-btn-primary ll-btn-sm",
        type: "button",
        text: "Save",
        onclick: async () => {
          const text = inp.value.trim();
          if (!text) return;
          state.showDoubtInput = false;
          await saveMark("doubt", text);
        },
      });
      barEl.appendChild(el("div", { class: "ll-row", style: { marginTop: "8px" } }, [inp, saveBtn]));
    }
  }

  // -----------------------------------------------------------------------
  // Rendering: Tabs Content
  // -----------------------------------------------------------------------
  function renderNowTab() {
    const wrap = el("div", { class: "ll-stack" });

    if (state.loading) {
      return el("div", { class: "ll-card" }, [
        el("span", { class: "ll-spinner" }),
        el("span", { text: "Reading captions (4-layer) and building your topic map…" }),
      ]);
    }

    if (state.error) {
      wrap.appendChild(
        el("div", { class: "ll-alert ll-alert-error" }, [
          el("strong", { text: "Could not load lecture: " }),
          el("span", { text: state.error }),
          el("div", { class: "ll-row", style: { marginTop: "6px" } }, [
            el("button", {
              class: "ll-btn ll-btn-sm",
              type: "button",
              text: "Retry captions",
              onclick: () => loadLectureForCurrentPage(),
            }),
            el("button", {
              class: "ll-btn ll-btn-sm",
              type: "button",
              text: state.showManualTranscript ? "Hide paste box" : "Paste transcript",
              onclick: () => {
                state.showManualTranscript = !state.showManualTranscript;
                renderSidebar();
              },
            }),
          ]),
        ])
      );
    }

    if (state.showManualTranscript) {
      const ta = el("textarea", {
        class: "ll-textarea",
        rows: "5",
        placeholder: "Paste lines like:\n0:00 Welcome to Newton's Laws\n1:15 Force equals mass times acceleration...",
      });
      wrap.appendChild(
        el("div", { class: "ll-card ll-stack" }, [
          el("h3", { text: "Paste Transcript (Fallback)" }),
          el("p", { class: "ll-muted", text: "Works even if YouTube captions are disabled on this video." }),
          ta,
          el("button", {
            class: "ll-btn ll-btn-primary",
            type: "button",
            text: "Build Topic Map",
            onclick: () => {
              const segs = window.LectureLensCaptions.parseManualTranscript(ta.value);
              if (segs.length === 0) {
                showToast("Paste at least one line first.");
                return;
              }
              loadLectureForCurrentPage(segs);
            },
          }),
        ])
      );
    }

    // Parked doubts alert at topic break
    if (state.parkedAlert && state.parkedAlert.length > 0) {
      wrap.appendChild(
        el("div", { class: "ll-alert ll-alert-doubt ll-stack" }, [
          el("div", { class: "ll-row-between" }, [
            el("strong", { text: "Parked doubts — topic break!" }),
            el("button", {
              class: "ll-icon-btn",
              type: "button",
              text: "×",
              onclick: () => {
                state.parkedAlert = null;
                renderSidebar();
              },
            }),
          ]),
          ...state.parkedAlert.map((d) =>
            el("div", { class: "ll-row-between" }, [
              el("span", { text: `• ${d.note}` }),
              el("button", { class: "ll-ts-btn", type: "button", text: fmtTime(d.second), onclick: () => seekTo(d.second) }),
            ])
          ),
        ])
      );
    }

    // Stuck Helper card
    if (state.stuckCard) {
      const sc = state.stuckCard;
      const box = el("div", { class: "ll-alert ll-alert-stuck ll-stack" }, [
        el("div", { class: "ll-row-between" }, [
          el("strong", { text: `Easy Explanation @ ${fmtTime(sc.second)}` }),
          el("button", {
            class: "ll-icon-btn",
            type: "button",
            text: "Dismiss",
            onclick: () => {
              state.stuckCard = null;
              renderSidebar();
            },
          }),
        ]),
      ]);
      if (sc.loading) {
        box.appendChild(el("div", {}, [el("span", { class: "ll-spinner" }), "Preparing a simpler explanation…"]));
      } else if (sc.error) {
        box.appendChild(el("div", { text: sc.error }));
      } else {
        box.appendChild(el("p", { text: sc.explanation }));
        if (sc.analogy) box.appendChild(el("p", { class: "ll-muted", text: `Analogy: ${sc.analogy}` }));
        box.appendChild(
          el("button", {
            class: "ll-btn ll-btn-sm",
            type: "button",
            text: "Check Missing Basics (1 min)",
            onclick: triggerMissingBasics,
          })
        );
      }
      wrap.appendChild(box);
    }

    // Missing Basics 1-min check
    if (state.basicsCard) {
      const bc = state.basicsCard;
      const card = el("div", { class: "ll-card ll-stack" }, [
        el("div", { class: "ll-row-between" }, [
          el("h3", { text: "Missing Basics Check" }),
          el("button", { class: "ll-icon-btn", type: "button", text: "×", onclick: () => { state.basicsCard = null; renderSidebar(); } }),
        ]),
      ]);
      if (bc.loading) {
        card.appendChild(el("div", {}, [el("span", { class: "ll-spinner" }), "Checking prerequisite concepts…"]));
      } else if (bc.error) {
        card.appendChild(el("div", { class: "ll-alert ll-alert-error", text: bc.error }));
      } else {
        (bc.checks || []).forEach((chk, idx) => {
          const picked = bc.picks[idx];
          card.appendChild(
            el("div", { class: "ll-stack" }, [
              el("div", { class: "ll-muted", text: chk.concept }),
              el("strong", { text: chk.question }),
              ...chk.options.map((opt, oi) =>
                el("button", {
                  class: `ll-quiz-opt${picked === oi ? (oi === chk.answer ? " correct" : " wrong") : ""}`,
                  type: "button",
                  text: opt,
                  onclick: () => {
                    bc.picks[idx] = oi;
                    renderSidebar();
                  },
                })
              ),
              picked !== undefined && picked !== chk.answer
                ? el("div", { class: "ll-exam-tag", text: `Refresher: ${chk.refresher}` })
                : null,
            ])
          );
        });
      }
      wrap.appendChild(card);
    }

    // Board Reader result
    if (state.boardResult) {
      const br = state.boardResult;
      const card = el("div", { class: "ll-card ll-stack" }, [
        el("div", { class: "ll-row-between" }, [
          el("h3", { text: br.loading ? "Reading screen…" : br.title || "Board Reader" }),
          el("button", { class: "ll-icon-btn", type: "button", text: "×", onclick: () => { state.boardResult = null; renderSidebar(); } }),
        ]),
      ]);
      if (br.loading) {
        card.appendChild(el("div", {}, [el("span", { class: "ll-spinner" }), "Explaining captured frame in easy words…"]));
      } else if (!br.readable) {
        card.appendChild(el("div", { class: "ll-alert ll-alert-error", text: br.explanation || "Frame unreadable." }));
      } else {
        if (br.extracted_text) card.appendChild(el("code", { style: { fontSize: "11.5px" }, text: br.extracted_text }));
        card.appendChild(el("p", { text: br.explanation }));
      }
      wrap.appendChild(card);
    }

    // Teach It Back result
    if (state.teachbackResult) {
      const tb = state.teachbackResult;
      const card = el("div", { class: "ll-card ll-stack" }, [
        el("div", { class: "ll-row-between" }, [
          el("h3", { text: tb.loading ? "Reviewing explanation…" : `Teach It Back · ${tb.score ?? "—"}/100` }),
          el("button", { class: "ll-icon-btn", type: "button", text: "×", onclick: () => { state.teachbackResult = null; renderSidebar(); } }),
        ]),
      ]);
      if (tb.loading) {
        card.appendChild(el("div", {}, [el("span", { class: "ll-spinner" }), "Comparing your explanation to the lecture…"]));
      } else if (tb.error) {
        card.appendChild(el("div", { class: "ll-alert ll-alert-error", text: tb.error }));
      } else {
        card.appendChild(el("p", { text: tb.summary }));
        if (tb.missing?.length) {
          card.appendChild(el("strong", { text: "Missing:" }));
          for (const m of tb.missing) {
            card.appendChild(
              el("div", { class: "ll-row-between" }, [
                el("span", { class: "ll-muted", text: m.point }),
                el("button", { class: "ll-ts-btn", type: "button", text: fmtTime(m.second), onclick: () => seekTo(m.second) }),
              ])
            );
          }
        }
        if (tb.wrong?.length) {
          card.appendChild(el("strong", { text: "Needs fix:" }));
          for (const w of tb.wrong) {
            card.appendChild(
              el("div", { class: "ll-row-between" }, [
                el("span", { class: "ll-muted", text: w.point }),
                el("button", { class: "ll-ts-btn", type: "button", text: fmtTime(w.second), onclick: () => seekTo(w.second) }),
              ])
            );
          }
        }
      }
      wrap.appendChild(card);
    }

    // Current topic card
    const tp = currentTopic();
    if (tp) {
      const isGold = tp.priority === "high" || Boolean(tp.exam_question);
      const card = el("div", { class: "ll-card ll-stack" }, [
        el("div", { class: "ll-row-between" }, [
          el("div", { class: "ll-row" }, [
            el("span", { class: `ll-badge ll-badge-${tp.type}`, text: tp.type }),
            isGold ? el("span", { class: "ll-gold-badge", text: "★ Important" }) : null,
          ]),
          el("button", { class: "ll-ts-btn", type: "button", text: `${fmtTime(tp.start)}–${fmtTime(tp.end)}`, onclick: () => seekTo(tp.start) }),
        ]),
        el("h3", { text: tp.title }),
        tp.summary ? el("p", { text: tp.summary }) : null,
        tp.exam_question ? el("div", { class: "ll-exam-tag", text: `Exam Match: ${tp.exam_question}` }) : null,
      ]);

      if (tp.definitions?.length) {
        card.appendChild(el("strong", { text: "Definitions" }));
        for (const d of tp.definitions) card.appendChild(el("p", { class: "ll-muted", text: `• ${d}` }));
      }
      if (tp.formulas?.length) {
        card.appendChild(el("strong", { text: "Formulas" }));
        for (const f of tp.formulas) {
          card.appendChild(
            el("div", { class: "ll-row-between" }, [
              el("code", { text: f }),
              el("button", { class: "ll-btn ll-btn-sm", type: "button", text: "Why?", onclick: () => openFormulaDerivation(f) }),
            ])
          );
        }
      }
      card.appendChild(
        el("div", { class: "ll-row", style: { marginTop: "4px" } }, [
          el("button", { class: "ll-btn ll-btn-sm", type: "button", text: "Missing Basics", onclick: triggerMissingBasics }),
          el("button", { class: "ll-btn ll-btn-sm", type: "button", text: "Final MCQ Quiz", onclick: openFinalQuiz }),
        ])
      );
      wrap.appendChild(card);

      // Checkpoint Quiz Card + Mistake Replay
      const qState = state.quizByTopic[tp.id];
      const quizCard = el("div", { class: "ll-card ll-stack" }, [
        el("div", { class: "ll-row-between" }, [
          el("h3", { text: "Checkpoint Quiz" }),
          el("button", {
            class: "ll-btn ll-btn-primary ll-btn-sm",
            type: "button",
            text: qState?.questions?.length ? "Reload" : "Start Quiz",
            onclick: () => ensureQuiz(tp.id),
          }),
        ]),
      ]);

      if (qState?.loading) {
        quizCard.appendChild(el("div", {}, [el("span", { class: "ll-spinner" }), "Generating questions…"]));
      } else if (qState?.error) {
        quizCard.appendChild(el("div", { class: "ll-alert ll-alert-error", text: qState.error }));
      } else if (qState?.questions?.length) {
        qState.questions.forEach((q, qi) => {
          const picked = qState.answers[qi];
          const qBox = el("div", { class: "ll-stack", style: { marginTop: "6px" } }, [
            el("strong", { text: `${qi + 1}. ${q.question}` }),
            ...q.options.map((opt, oi) =>
              el("button", {
                class: `ll-quiz-opt${picked === oi ? (oi === q.answer ? " correct" : " wrong") : ""}`,
                type: "button",
                text: opt,
                onclick: () => {
                  if (picked !== undefined) return;
                  qState.answers[qi] = oi;
                  if (oi !== q.answer) saveMark("wrong", `Quiz miss: ${q.question.slice(0, 120)}`, q.start);
                  renderSidebar();
                },
              })
            ),
          ]);
          if (picked !== undefined) {
            const isRight = picked === q.answer;
            qBox.appendChild(
              el("div", { class: "ll-row-between" }, [
                el("span", { class: "ll-muted", text: isRight ? "Correct!" : q.explanation || "Check this timestamp." }),
                el("button", { class: "ll-ts-btn", type: "button", text: fmtTime(q.start), onclick: () => seekTo(q.start) }),
              ])
            );
            if (!isRight) {
              qBox.appendChild(
                el("div", { class: "ll-row" }, [
                  el("button", { class: "ll-btn ll-btn-sm", type: "button", text: "Replay exact part", onclick: () => seekTo(q.start) }),
                  el("button", { class: "ll-btn ll-btn-primary ll-btn-sm", type: "button", text: "Ask similar question", onclick: () => ensureQuiz(tp.id, q.question) }),
                ])
              );
            }
          }
          quizCard.appendChild(qBox);
        });

        if (qState.replayQ) {
          const rq = qState.replayQ;
          const rPicked = qState.replayAnswer;
          quizCard.appendChild(
            el("div", { class: "ll-exam-tag ll-stack", style: { marginTop: "8px" } }, [
              el("strong", { text: `Mistake Replay: ${rq.question}` }),
              ...rq.options.map((opt, oi) =>
                el("button", {
                  class: `ll-quiz-opt${rPicked === oi ? (oi === rq.answer ? " correct" : " wrong") : ""}`,
                  type: "button",
                  text: opt,
                  onclick: () => {
                    qState.replayAnswer = oi;
                    renderSidebar();
                  },
                })
              ),
              rPicked !== undefined
                ? el("span", { class: "ll-muted", text: rPicked === rq.answer ? "Nailed it this time!" : rq.explanation })
                : null,
            ])
          );
        }
      } else {
        quizCard.appendChild(el("p", { class: "ll-muted", text: "Test yourself after each topic. A short MCQ quiz also pops up automatically when the video ends." }));
      }
      wrap.appendChild(quizCard);
    }

    return wrap;
  }

  function renderMapTab() {
    const wrap = el("div", { class: "ll-stack" });

    wrap.appendChild(
      el("div", { class: "ll-row-between" }, [
        el("strong", { text: `Topics (${state.topics.length})` }),
        el("button", {
          class: "ll-btn ll-btn-sm",
          type: "button",
          text: state.showExamEditor ? "Hide Exam Match" : "Exam Plan / Match",
          onclick: () => {
            state.showExamEditor = !state.showExamEditor;
            renderSidebar();
          },
        }),
      ])
    );

    if (state.showExamEditor) {
      const dateInp = el("input", { class: "ll-input", type: "date", value: state.profile.date || "" });
      const levelSel = el("select", { class: "ll-select" }, [
        ...["Beginner", "Intermediate", "Revision / Night Before"].map((lv) =>
          el("option", { value: lv, text: lv, selected: state.profile.level === lv })
        ),
      ]);
      const sylTa = el("textarea", { class: "ll-textarea", placeholder: "Paste syllabus points (optional)…" });
      sylTa.value = state.profile.syllabus || "";
      const papersTa = el("textarea", {
        class: "ll-textarea",
        placeholder: "Paste past-paper questions (one per line) to tag matching topics…",
      });
      papersTa.value = state.profile.papers || "";

      wrap.appendChild(
        el("div", { class: "ll-card ll-stack" }, [
          el("h3", { text: "Exam Plan & Exam Match" }),
          el("div", { class: "ll-row" }, [dateInp, levelSel]),
          sylTa,
          papersTa,
          el("button", {
            class: "ll-btn ll-btn-primary",
            type: "button",
            text: "Match Past Papers & Build Plan",
            onclick: async () => {
              try {
                const res = await api("/plan", "POST", {
                  device_id: state.deviceId,
                  video_id: state.videoId,
                  date: dateInp.value,
                  level: levelSel.value,
                  syllabus: sylTa.value,
                  papers: papersTa.value,
                  auto_skip: Boolean(state.profile.auto_skip),
                  language: state.profile.language || "English",
                });
                state.profile = res.profile;
                state.recommendedMinutes = res.recommended_minutes || 0;
                if (res.topics?.length) state.topics = res.topics;
                state.showExamEditor = false;
                showToast(`Matched ${res.matches?.length || 0} topic(s)`);
                renderAll();
              } catch (err) {
                showToast(`Error: ${err.message}`);
              }
            },
          }),
        ])
      );
    }

    if (!state.topics.length) {
      wrap.appendChild(el("div", { class: "ll-card ll-muted", text: "No topics loaded yet." }));
      return wrap;
    }

    for (const t of state.topics) {
      const active = t.id === state.currentTopicId;
      const isGold = t.priority === "high" || Boolean(t.exam_question);
      wrap.appendChild(
        el("div", { class: `ll-topic-item${active ? " active" : ""}`, onclick: () => seekTo(t.start) }, [
          el("div", { class: "ll-row-between" }, [
            el("div", { class: "ll-row" }, [
              el("span", { class: `ll-badge ll-badge-${t.type}`, text: t.type }),
              isGold ? el("span", { class: "ll-gold-badge", text: "★" }) : null,
            ]),
            el("span", { class: "ll-ts-btn", text: fmtTime(t.start) }),
          ]),
          el("div", { style: { fontWeight: "700", marginTop: "4px" }, text: t.title }),
          t.summary ? el("div", { class: "ll-muted", style: { marginTop: "2px" }, text: t.summary }) : null,
          t.exam_question ? el("div", { class: "ll-exam-tag", text: `Past Question: ${t.exam_question}` }) : null,
        ])
      );
    }
    return wrap;
  }

  async function openFormulaDerivation(formula) {
    state.activeTab = "ask";
    state.sidebarOpen = true;
    state.deriveResult = { loading: true, formula };
    renderSidebar();
    try {
      const res = await api("/derive", "POST", { formula, context: state.title });
      state.deriveResult = { loading: false, ...res, paramValue: res.graph?.param_default ?? 1 };
    } catch (err) {
      state.deriveResult = { loading: false, error: err.message, formula };
    }
    renderSidebar();
  }

  function drawFormulaGraph(canvas, graph, k) {
    if (!canvas || !graph?.enabled) return;
    const ctx = canvas.getContext("2d");
    const w = (canvas.width = canvas.clientWidth || 300);
    const h = (canvas.height = 140);
    ctx.clearRect(0, 0, w, h);

    const xmin = Number(graph.x_min ?? -5);
    const xmax = Number(graph.x_max ?? 5);
    const fn = (x) => {
      switch (graph.type) {
        case "linear": return k * x;
        case "power": return k * x * x;
        case "inverse": return Math.abs(x) < 0.1 ? NaN : k / x;
        case "exp": return Math.exp(0.3 * k * x);
        case "sine": return Math.sin(k * x);
        default: return k * x;
      }
    };

    const pts = [];
    let ymin = Infinity;
    let ymax = -Infinity;
    for (let i = 0; i <= 140; i++) {
      const x = xmin + (i / 140) * (xmax - xmin);
      const y = fn(x);
      if (!Number.isFinite(y)) { pts.push(null); continue; }
      const clamped = Math.max(-50, Math.min(50, y));
      ymin = Math.min(ymin, clamped);
      ymax = Math.max(ymax, clamped);
      pts.push({ x, y: clamped });
    }
    if (!Number.isFinite(ymin) || ymin === ymax) { ymin = -5; ymax = 5; }
    const pad = (ymax - ymin) * 0.12;
    ymin -= pad;
    ymax += pad;

    const mapX = (x) => ((x - xmin) / (xmax - xmin)) * (w - 24) + 12;
    const mapY = (y) => h - 14 - ((y - ymin) / (ymax - ymin)) * (h - 28);

    ctx.strokeStyle = "#94a3b8";
    ctx.lineWidth = 1;
    if (ymin <= 0 && ymax >= 0) {
      const y0 = mapY(0);
      ctx.beginPath(); ctx.moveTo(0, y0); ctx.lineTo(w, y0); ctx.stroke();
    }
    if (xmin <= 0 && xmax >= 0) {
      const x0 = mapX(0);
      ctx.beginPath(); ctx.moveTo(x0, 0); ctx.lineTo(x0, h); ctx.stroke();
    }

    ctx.strokeStyle = "#0d9488";
    ctx.lineWidth = 2.5;
    ctx.beginPath();
    let started = false;
    for (const p of pts) {
      if (!p) { started = false; continue; }
      const px = mapX(p.x);
      const py = mapY(p.y);
      if (!started) { ctx.moveTo(px, py); started = true; }
      else ctx.lineTo(px, py);
    }
    ctx.stroke();

    ctx.fillStyle = "#0f766e";
    ctx.font = "600 11px system-ui, sans-serif";
    ctx.fillText(`${graph.label || ""}  (${graph.param_name || "k"}=${Number(k).toFixed(1)})`, 8, 14);
  }

  function renderAskTab() {
    const wrap = el("div", { class: "ll-stack" });

    const chatCard = el("div", { class: "ll-card ll-stack" }, [
      el("div", { class: "ll-row-between" }, [
        el("h3", { text: "Lecture Tutor" }),
        el("span", { class: "ll-badge ll-badge-neutral", text: state.profile.language || "English" }),
      ]),
    ]);
    if (!state.chat.length) {
      chatCard.appendChild(el("p", { class: "ll-muted", text: "Ask a doubt from this lecture. Every answer links to a timestamp or says it isn't covered." }));
    }
    for (const m of state.chat) {
      const bubble = el("div", { class: `ll-msg ${m.role === "user" ? "ll-msg-user" : "ll-msg-bot"}` }, [el("div", { text: m.text })]);
      if (m.timestamps?.length) {
        const tsRow = el("div", { class: "ll-row", style: { marginTop: "5px", flexWrap: "wrap" } });
        for (const t of m.timestamps) {
          tsRow.appendChild(el("button", { class: "ll-ts-btn", type: "button", text: `${fmtTime(t.second)} · ${t.label.slice(0, 26)}`, onclick: () => seekTo(t.second) }));
        }
        bubble.appendChild(tsRow);
      }
      chatCard.appendChild(bubble);
    }

    const qInp = el("input", { class: "ll-input", type: "text", placeholder: "Ask a doubt about this lecture…" });
    const askBtn = el("button", {
      class: "ll-btn ll-btn-primary ll-btn-sm",
      type: "button",
      text: "Ask",
      onclick: async () => {
        const q = qInp.value.trim();
        if (!q) return;
        qInp.value = "";
        state.chat.push({ role: "user", text: q });
        renderSidebar();
        try {
          const res = await api("/ask", "POST", { video_id: state.videoId, question: q, language: state.profile.language || "English", device_id: state.deviceId });
          state.chat.push({ role: "bot", text: res.answer, timestamps: res.timestamps || [] });
        } catch (err) {
          state.chat.push({ role: "bot", text: `Error: ${err.message}`, timestamps: [] });
        }
        renderSidebar();
      },
    });
    qInp.addEventListener("keydown", (ev) => { if (ev.key === "Enter") askBtn.click(); });
    chatCard.appendChild(el("div", { class: "ll-row" }, [qInp, askBtn]));
    wrap.appendChild(chatCard);

    // Upload Your Own Notes / Study Material (under Ask)
    const fileInp = el("input", { type: "file", accept: ".pdf,.txt,.md,text/plain,application/pdf" });
    fileInp.addEventListener("change", async () => {
      const file = fileInp.files?.[0];
      if (!file) return;
      state.uploadingNote = true;
      renderSidebar();
      try {
        const buf = await file.arrayBuffer();
        const bytes = new Uint8Array(buf);
        let binary = "";
        for (let i = 0; i < bytes.length; i++) binary += String.fromCharCode(bytes[i]);
        const contentBase64 = btoa(binary);
        const res = await sendBg({
          type: "LL_UPLOAD_NOTE",
          filename: file.name,
          mimeType: file.type || "application/octet-stream",
          contentBase64,
          videoId: state.videoId,
        });
        if (!res?.ok) throw new Error(res?.error || "Upload failed");
        state.notes.unshift(res.data.note);
        showToast(`Uploaded ${file.name}`);
      } catch (err) {
        showToast(`Upload error: ${err.message}`);
      } finally {
        state.uploadingNote = false;
        renderSidebar();
      }
    });

    const notesCard = el("div", { class: "ll-card ll-stack" }, [
      el("div", { class: "ll-row-between" }, [
        el("h3", { text: `My Notes / Material (${state.notes.length})` }),
        el("button", {
          class: "ll-btn ll-btn-sm",
          type: "button",
          text: state.showNotePaste ? "Close" : "Paste notes",
          onclick: () => { state.showNotePaste = !state.showNotePaste; renderSidebar(); },
        }),
      ]),
      el("p", { class: "ll-muted", text: "Upload your own PDF, TXT, or MD notes so the tutor can answer from them too." }),
      el("label", { class: "ll-file-label" }, [
        fileInp,
        el("span", { text: state.uploadingNote ? "Uploading…" : "＋ Upload PDF / TXT / MD" }),
      ]),
    ]);

    if (state.showNotePaste) {
      const nameInp = el("input", { class: "ll-input", type: "text", placeholder: "Note title (e.g. Class Summary)" });
      const textTa = el("textarea", { class: "ll-textarea", placeholder: "Paste your own notes, formulas, or syllabus points…" });
      notesCard.appendChild(nameInp);
      notesCard.appendChild(textTa);
      notesCard.appendChild(
        el("button", {
          class: "ll-btn ll-btn-primary ll-btn-sm",
          type: "button",
          text: "Save Notes",
          onclick: async () => {
            if (!textTa.value.trim()) return;
            try {
              const res = await api("/notes", "POST", {
                device_id: state.deviceId,
                video_id: state.videoId,
                filename: nameInp.value.trim() || "Pasted Notes",
                content: textTa.value.trim(),
              });
              state.notes.unshift(res.note);
              state.showNotePaste = false;
              showToast("Notes saved for Lecture Tutor!");
              renderSidebar();
            } catch (err) {
              showToast(err.message);
            }
          },
        })
      );
    }

    if (state.notes.length) {
      for (const n of state.notes.slice(0, 6)) {
        notesCard.appendChild(
          el("div", { class: "ll-note-item" }, [
            el("span", { text: `📄 ${n.filename}` }),
            el("button", {
              class: "ll-icon-btn",
              type: "button",
              title: "Remove note",
              text: "×",
              onclick: async () => {
                try {
                  await api(`/notes/${n.id}`, "DELETE");
                  state.notes = state.notes.filter((x) => x.id !== n.id);
                  renderSidebar();
                } catch (err) {
                  showToast(err.message);
                }
              },
            }),
          ])
        );
      }
    }
    wrap.appendChild(notesCard);

    // My Words
    const wordsInp = el("input", { class: "ll-input", type: "text", placeholder: "Second teacher's terms (comma-separated)…" });
    const mwCard = el("div", { class: "ll-card ll-stack" }, [
      el("h3", { text: "My Words (Term Mapper)" }),
      el("p", { class: "ll-muted", text: "Map a second teacher's terms side by side with this lecture." }),
      el("div", { class: "ll-row" }, [
        wordsInp,
        el("button", {
          class: "ll-btn ll-btn-sm",
          type: "button",
          text: "Map",
          onclick: async () => {
            const txt = wordsInp.value.trim();
            if (!txt) return;
            state.myWordsResult = { loading: true };
            renderSidebar();
            try {
              const res = await api("/mywords", "POST", { video_id: state.videoId, second_teacher_text: txt });
              state.myWordsResult = { loading: false, ...res };
            } catch (err) {
              state.myWordsResult = { loading: false, error: err.message };
            }
            renderSidebar();
          },
        }),
      ]),
    ]);
    if (state.myWordsResult?.loading) {
      mwCard.appendChild(el("div", {}, [el("span", { class: "ll-spinner" }), "Mapping terms…"]));
    } else if (state.myWordsResult?.mappings?.length) {
      mwCard.appendChild(
        el("table", { class: "ll-table" }, [
          el("thead", {}, el("tr", {}, [el("th", { text: "Teacher 1" }), el("th", { text: "Teacher 2" }), el("th", { text: "Time" })])),
          el(
            "tbody",
            {},
            state.myWordsResult.mappings.map((m) =>
              el("tr", {}, [
                el("td", { text: m.teacher_one_term }),
                el("td", { text: m.teacher_two_term }),
                el("td", {}, el("button", { class: "ll-ts-btn", type: "button", text: fmtTime(m.second), onclick: () => seekTo(m.second) })),
              ])
            )
          ),
        ])
      );
    }
    wrap.appendChild(mwCard);

    // Why This Formula
    const fInp = el("input", {
      class: "ll-input",
      type: "text",
      placeholder: "e.g. KE = 1/2 m v^2",
      value: state.deriveResult?.formula || "",
    });
    const wfCard = el("div", { class: "ll-card ll-stack" }, [
      el("h3", { text: "Why This Formula" }),
      el("div", { class: "ll-row" }, [
        fInp,
        el("button", { class: "ll-btn ll-btn-sm", type: "button", text: "Derive", onclick: () => { if (fInp.value.trim()) openFormulaDerivation(fInp.value.trim()); } }),
      ]),
    ]);
    if (state.deriveResult?.loading) {
      wfCard.appendChild(el("div", {}, [el("span", { class: "ll-spinner" }), "Building derivation…"]));
    } else if (state.deriveResult?.steps?.length) {
      const dr = state.deriveResult;
      wfCard.appendChild(el("div", { class: "ll-alert ll-alert-stuck", text: dr.ai_notice || "AI-generated — verify against your book." }));
      wfCard.appendChild(el("p", { text: dr.intuition }));
      for (const s of dr.steps) wfCard.appendChild(el("div", { class: "ll-muted", text: `${s.step}. ${s.title}: ${s.detail}` }));
      if (dr.graph?.enabled) {
        const canvas = el("canvas", { class: "ll-canvas" });
        const slider = el("input", {
          type: "range",
          min: dr.graph.param_min,
          max: dr.graph.param_max,
          step: dr.graph.param_step,
          value: dr.paramValue ?? dr.graph.param_default,
        });
        slider.addEventListener("input", () => {
          dr.paramValue = Number(slider.value);
          drawFormulaGraph(canvas, dr.graph, dr.paramValue);
        });
        wfCard.appendChild(canvas);
        wfCard.appendChild(el("div", { class: "ll-row-between" }, [el("span", { class: "ll-muted", text: `Adjust ${dr.graph.param_name}` }), slider]));
        requestAnimationFrame(() => drawFormulaGraph(canvas, dr.graph, dr.paramValue ?? dr.graph.param_default));
      }
    }
    wrap.appendChild(wfCard);

    return wrap;
  }

  function renderReviseTab() {
    const wrap = el("div", { class: "ll-stack" });

    wrap.appendChild(
      el("div", { class: "ll-card ll-row-between" }, [
        el("div", {}, [
          el("strong", { text: "Exam Night Sheet" }),
          el("div", { class: "ll-muted", text: state.profile.date ? `Tailored for exam date ${state.profile.date}` : "One printable page of key parts & weak spots" }),
        ]),
        el("button", { class: "ll-btn ll-btn-primary ll-btn-sm", type: "button", text: "Open Sheet", onclick: () => sendBg({ type: "LL_OPEN_SHEET", videoId: state.videoId }) }),
      ])
    );

    const sInp = el("input", { class: "ll-input", type: "search", placeholder: "Search all opened lectures…" });
    const searchCard = el("div", { class: "ll-card ll-stack" }, [
      el("h3", { text: "Search My Lectures" }),
      el("div", { class: "ll-row" }, [
        sInp,
        el("button", {
          class: "ll-btn ll-btn-sm",
          type: "button",
          text: "Search",
          onclick: async () => {
            const q = sInp.value.trim();
            if (!q) return;
            try {
              const res = await api(`/search?q=${encodeURIComponent(q)}`);
              state.searchResults = res.results || [];
            } catch (err) {
              showToast(err.message);
            }
            renderSidebar();
          },
        }),
      ]),
    ]);
    if (Array.isArray(state.searchResults)) {
      if (!state.searchResults.length) {
        searchCard.appendChild(el("p", { class: "ll-muted", text: "No matches found." }));
      } else {
        for (const r of state.searchResults.slice(0, 6)) {
          searchCard.appendChild(
            el("div", { class: "ll-exam-tag ll-stack" }, [
              el("div", { class: "ll-row-between" }, [
                el("strong", { text: r.title.slice(0, 32) }),
                el("button", {
                  class: "ll-ts-btn",
                  type: "button",
                  text: fmtTime(r.second),
                  onclick: () => {
                    if (r.video_id === state.videoId) seekTo(r.second);
                    else sendBg({ type: "LL_OPEN_VIDEO", url: r.url });
                  },
                }),
              ]),
              el("span", { class: "ll-muted", text: r.snippet }),
            ])
          );
        }
      }
    }
    wrap.appendChild(searchCard);

    for (const sec of [
      { kind: "wrong", title: "Wrong Answers" },
      { kind: "lost", title: "Lost Marks" },
      { kind: "doubt", title: "Parked Doubts" },
    ]) {
      const items = state.marks.filter((m) => m.kind === sec.kind);
      const card = el("div", { class: "ll-card ll-stack" }, [el("h3", { text: `${sec.title} (${items.length})` })]);
      if (!items.length) card.appendChild(el("span", { class: "ll-muted", text: "Nothing recorded here yet." }));
      else {
        for (const m of items.slice(0, 10)) {
          card.appendChild(
            el("div", { class: "ll-row-between" }, [
              el("span", { class: "ll-muted", text: m.note || `Marked at ${fmtTime(m.second)}` }),
              el("button", { class: "ll-ts-btn", type: "button", text: fmtTime(m.second), onclick: () => seekTo(m.second) }),
            ])
          );
        }
      }
      wrap.appendChild(card);
    }

    return wrap;
  }

  // -----------------------------------------------------------------------
  // Rendering: Full Sidebar
  // -----------------------------------------------------------------------
  function renderSidebar() {
    if (!sidebarEl || !reopenEl) return;

    sidebarEl.className = `${getThemeClass()}${state.sidebarOpen ? "" : " ll-hidden"}`;
    sidebarEl.style.width = `${state.sidebarWidth}px`;
    reopenEl.className = `${getThemeClass()}${state.sidebarOpen ? " ll-hidden" : ""}`;

    if (!state.sidebarOpen) return;
    sidebarEl.textContent = "";

    const handle = el("div", { id: "ll-resize-handle", title: "Drag to resize sidebar" });
    handle.addEventListener("mousedown", startResize);
    sidebarEl.appendChild(handle);

    const daysText =
      state.profile.days_left !== null && state.profile.days_left !== undefined
        ? state.profile.days_left >= 0
          ? `Exam in ${state.profile.days_left} day${state.profile.days_left === 1 ? "" : "s"}`
          : "Exam passed"
        : "Set exam date";
    const planText = `${daysText} | ${getPlannedMinutes()} min plan`;

    const header = el("div", { class: "ll-header" }, [
      el("div", { class: "ll-header-top" }, [
        el("div", { class: "ll-brand" }, [
          el("span", { class: "ll-logo-badge", text: "▶" }),
          el("span", { text: "LectureLens" }),
        ]),
        el("div", { class: "ll-row" }, [
          el("button", { class: "ll-icon-btn", type: "button", title: "Open Student Dashboard", text: "Dashboard ↗", onclick: () => sendBg({ type: "LL_OPEN_DASHBOARD" }) }),
          el("button", {
            class: "ll-icon-btn",
            type: "button",
            title: "Toggle theme",
            text: state.theme === "dark" ? "☀" : "☾",
            onclick: () => {
              state.theme = state.theme === "dark" ? "light" : "dark";
              savePrefs();
              renderAll();
            },
          }),
          el("button", {
            class: "ll-icon-btn",
            type: "button",
            title: "Collapse sidebar",
            text: "—",
            onclick: () => {
              state.sidebarOpen = false;
              savePrefs();
              renderSidebar();
            },
          }),
        ]),
      ]),
      el("div", { class: "ll-plan-row" }, [
        el("div", { class: "ll-plan-banner", style: { cursor: "pointer", flex: "1" }, title: "Click to change exam date", onclick: () => { state.showExamPromptModal = true; renderModals(); } }, [
          el("span", { text: planText }),
          el("span", { style: { fontSize: "11px" }, text: "Edit" }),
        ]),
        el("div", { class: "ll-pt-credit" }, [
          el("strong", { text: "PIXEL TITANS" }),
          el("span", { text: "study companion · v2.3" }),
        ]),
      ]),
      el("div", { class: "ll-header-controls" }, [
        el("button", {
          class: `ll-chip-btn${state.profile.auto_skip ? " active" : ""}`,
          type: "button",
          text: `Auto-skip: ${state.profile.auto_skip ? "ON" : "OFF"}`,
          onclick: () => {
            state.profile.auto_skip = !state.profile.auto_skip;
            renderSidebar();
          },
        }),
        el("button", {
          class: `ll-chip-btn${state.stuckDetectorEnabled ? " active" : ""}`,
          type: "button",
          title: "Offers an easy explanation after 2 rewinds of the same part",
          text: `Stuck Detect: ${state.stuckDetectorEnabled ? "ON" : "OFF"}`,
          onclick: () => {
            state.stuckDetectorEnabled = !state.stuckDetectorEnabled;
            savePrefs();
            renderSidebar();
          },
        }),
        el("button", {
          class: `ll-chip-btn${state.profile.language === "Hinglish" ? " active" : ""}`,
          type: "button",
          text: state.profile.language === "Hinglish" ? "Hinglish" : "Simple EN",
          onclick: () => {
            state.profile.language = state.profile.language === "Hinglish" ? "English" : "Hinglish";
            renderSidebar();
          },
        }),
      ]),
    ]);

    const tabs = el("div", { class: "ll-tabs", role: "tablist" }, [
      ...["now", "map", "ask", "revise"].map((tabId) =>
        el("button", {
          class: "ll-tab",
          type: "button",
          role: "tab",
          "aria-selected": state.activeTab === tabId ? "true" : "false",
          text: tabId.charAt(0).toUpperCase() + tabId.slice(1),
          onclick: () => {
            state.activeTab = tabId;
            renderSidebar();
          },
        })
      ),
    ]);

    const body = el("div", { class: "ll-body" });
    if (state.activeTab === "now") body.appendChild(renderNowTab());
    else if (state.activeTab === "map") body.appendChild(renderMapTab());
    else if (state.activeTab === "ask") body.appendChild(renderAskTab());
    else body.appendChild(renderReviseTab());

    const footer = el("div", { class: "ll-footer" });
    if (state.showTeachbackInput) {
      const tbTa = el("textarea", { class: "ll-textarea", placeholder: "Explain the current topic in your own words…" });
      footer.appendChild(tbTa);
      footer.appendChild(
        el("div", { class: "ll-row-between" }, [
          el("button", { class: "ll-btn ll-btn-sm", type: "button", text: "Cancel", onclick: () => { state.showTeachbackInput = false; renderSidebar(); } }),
          el("button", {
            class: "ll-btn ll-btn-primary ll-btn-sm",
            type: "button",
            text: "Check my explanation",
            onclick: async () => {
              const tp = currentTopic();
              if (!tp || !tbTa.value.trim()) return;
              state.showTeachbackInput = false;
              state.activeTab = "now";
              state.teachbackResult = { loading: true };
              renderSidebar();
              try {
                const res = await api("/teachback", "POST", { topic_id: tp.id, explanation: tbTa.value.trim() });
                state.teachbackResult = { loading: false, ...res };
              } catch (err) {
                state.teachbackResult = { loading: false, error: err.message };
              }
              renderSidebar();
            },
          }),
        ])
      );
    }

    footer.appendChild(
      el("div", { class: "ll-footer-row" }, [
        el("button", {
          class: "ll-btn",
          type: "button",
          text: "Explain simpler",
          onclick: () => {
            const v = getVideo();
            triggerExplainSimpler(Math.floor(v?.currentTime || 0));
          },
        }),
        el("button", {
          class: "ll-btn",
          type: "button",
          text: "Teach it back",
          onclick: () => {
            state.showTeachbackInput = !state.showTeachbackInput;
            renderSidebar();
          },
        }),
      ])
    );
    footer.appendChild(
      el("button", { class: "ll-btn ll-btn-primary ll-btn-graphic", type: "button", onclick: captureBoard }, [
        el("span", { text: "◈" }),
        el("span", { text: "Capture board & explain" }),
      ])
    );
    footer.appendChild(
      el("div", { class: "ll-ext-credit", text: "PIXEL TITANS · Mayank · Krish · Harjot · Japsimran" })
    );

    sidebarEl.appendChild(header);
    sidebarEl.appendChild(tabs);
    sidebarEl.appendChild(body);
    sidebarEl.appendChild(footer);
  }

  function renderAll() {
    renderPlayerBar();
    renderYouTubeGoldMarks();
    renderSidebar();
    renderStuckBanner();
  }

  // -----------------------------------------------------------------------
  // Message listener from popup
  // -----------------------------------------------------------------------
  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (message?.type === "LL_TOGGLE_SIDEBAR") {
      state.sidebarOpen = !state.sidebarOpen;
      savePrefs();
      renderSidebar();
      sendResponse({ ok: true, open: state.sidebarOpen });
    }
    return false;
  });

  // -----------------------------------------------------------------------
  // YouTube SPA Navigation Watcher
  // -----------------------------------------------------------------------
  let lastHref = window.location.href;
  async function boot() {
    await loadPrefs();
    loadLectureForCurrentPage();

    window.addEventListener("yt-navigate-finish", () => {
      setTimeout(() => {
        if (window.location.href !== lastHref || window.LectureLensCaptions.getVideoIdFromUrl() !== state.videoId) {
          lastHref = window.location.href;
          loadLectureForCurrentPage();
        }
      }, 600);
    });

    setInterval(() => {
      if (window.location.href !== lastHref) {
        lastHref = window.location.href;
        loadLectureForCurrentPage();
      } else if (state.videoId) {
        if (barEl && !barEl.isConnected) mountPlayerBar();
        if (state.topics.length && !document.querySelector(".ll-yt-gold-layer")) renderYouTubeGoldMarks();
      }
      wireVideoEvents();
    }, 1500);
  }

  boot();
})();
