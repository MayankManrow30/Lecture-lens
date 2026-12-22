"""FastAPI server for LectureLens 2.0 + Student Dashboard website.

Run locally:
    cd server
    uvicorn main:app --reload --port 8000

Then open:
    http://localhost:8000/dashboard  -> Student Dashboard website
    http://localhost:8000/docs       -> Interactive API documentation
"""

from __future__ import annotations

import hashlib
import os
from datetime import date, datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

import ai  # noqa: E402
import db  # noqa: E402

db.init_db()

app = FastAPI(title="LectureLens 2.0 API", version="2.0.0")

# Allow Chrome extension and local dashboard origins
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

DASHBOARD_DIR = BASE_DIR.parent / "dashboard"
if DASHBOARD_DIR.exists():
    app.mount("/dashboard/assets", StaticFiles(directory=str(DASHBOARD_DIR)), name="dashboard-assets")


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------
class TranscriptSegment(BaseModel):
    start: float
    duration: float = 0.0
    text: str


class LectureIn(BaseModel):
    video_id: str = Field(..., min_length=1, max_length=64)
    title: str = Field(..., min_length=1, max_length=300)
    transcript: list[TranscriptSegment]
    duration: int = 0
    channel: str = ""
    force_refresh: bool = False


class AskIn(BaseModel):
    video_id: str
    question: str = Field(..., min_length=1, max_length=1000)
    language: str = "English"
    device_id: str = "default-device"


class NoteIn(BaseModel):
    device_id: str = "default-device"
    video_id: str = ""
    filename: str = "Study Notes"
    content: str = Field(..., min_length=1, max_length=50000)


class QuizIn(BaseModel):
    topic_id: int
    similar_to: str | None = None
    force_refresh: bool = False


class PlanIn(BaseModel):
    device_id: str = "default-device"
    video_id: str | None = None
    date: str = ""
    level: str = "Intermediate"
    syllabus: str = ""
    papers: str = ""
    auto_skip: bool = True
    language: str = "English"


class MarkIn(BaseModel):
    device_id: str = "default-device"
    video_id: str
    second: int = Field(0, ge=0)
    kind: str = Field(..., pattern="^(lost|got|wrong|doubt)$")
    note: str = ""


class TeachbackIn(BaseModel):
    topic_id: int
    explanation: str = Field(..., min_length=3, max_length=4000)


class ExplainIn(BaseModel):
    video_id: str
    second: int = 0
    language: str = "English"
    topic_title: str = ""


class BoardIn(BaseModel):
    image: str = Field(..., min_length=10)
    video_id: str = ""
    second: int = 0
    context: str = ""
    language: str = "English"


class TranscriptFetchIn(BaseModel):
    video_id: str = Field(..., min_length=4, max_length=64)
    title: str = ""


class LectureQuizIn(BaseModel):
    video_id: str
    count: int = Field(4, ge=2, le=6)


class BasicsIn(BaseModel):
    topic_id: int


class MyWordsIn(BaseModel):
    video_id: str
    second_teacher_text: str = Field(..., min_length=2, max_length=4000)


class DeriveIn(BaseModel):
    formula: str = Field(..., min_length=1, max_length=300)
    context: str = ""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _hash_key(*parts: str) -> str:
    h = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:24]
    return h


def _days_until(date_str: str) -> int | None:
    if not date_str:
        return None
    try:
        target = date.fromisoformat(date_str[:10])
        return (target - datetime.now().date()).days
    except Exception:
        return None


def _build_sheet_data(video_id: str, device_id: str) -> dict[str, Any]:
    lecture = db.get_lecture(video_id)
    if not lecture:
        raise HTTPException(status_code=404, detail="Lecture not found")
    topics = db.get_topics(video_id)
    marks = db.get_marks(device_id=device_id, video_id=video_id)
    exam = db.get_exam_profile(device_id)

    key_topics = [t for t in topics if t["type"] in ("key", "definition") or t["priority"] == "high" or t["exam_question"]]
    lost_marks = [m for m in marks if m["kind"] == "lost"]
    wrong_marks = [m for m in marks if m["kind"] == "wrong"]
    doubts = [m for m in marks if m["kind"] == "doubt"]

    return {
        "video_id": video_id,
        "title": lecture["title"],
        "duration": lecture["duration"],
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "exam_date": exam["date"],
        "days_left": _days_until(exam["date"]),
        "level": exam["level"],
        "key_parts": key_topics[:10],
        "wrong_answers": wrong_marks[:10],
        "lost_marks": lost_marks[:12],
        "parked_doubts": doubts[:10],
        "formulas": list(dict.fromkeys(f for t in topics for f in t.get("formulas", [])))[:12],
        "definitions": list(dict.fromkeys(d for t in topics for d in t.get("definitions", [])))[:12],
    }


# ---------------------------------------------------------------------------
# Web routes (Student Dashboard)
# ---------------------------------------------------------------------------
@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse(url="/dashboard")


@app.get("/dashboard", include_in_schema=False)
def serve_dashboard():
    index = DASHBOARD_DIR / "index.html"
    if not index.exists():
        raise HTTPException(status_code=404, detail="Dashboard files not found")
    return FileResponse(str(index))


@app.get("/download/extension", include_in_schema=False)
def download_extension():
    """Dynamically build and stream lecturelens-extension.zip from extension/."""
    import io
    import zipfile
    from fastapi.responses import StreamingResponse

    ext_dir = BASE_DIR.parent / "extension"
    if not ext_dir.exists():
        raise HTTPException(status_code=404, detail="Extension folder not found")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(ext_dir.rglob("*")):
            if not file_path.is_file():
                continue
            rel = file_path.relative_to(ext_dir)
            rel_str = rel.as_posix()
            if rel.name.startswith(".") or ".env" in rel_str or "CHROMEWEBSTORE" in rel_str:
                continue
            zf.write(file_path, arcname=rel_str)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="lecturelens-extension.zip"'},
    )


@app.get("/install", response_class=HTMLResponse, include_in_schema=False)
def serve_install_page():
    """Editorial product & install landing page by team PIXEL TITANS (Mayank Manrow)."""
    page = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>LectureLens by PIXEL TITANS — Study YouTube lectures, not just watch them</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@500;600;700&family=Plus+Jakarta+Sans:wght@400;500;600;700&family=JetBrains+Mono:wght@500&display=swap" rel="stylesheet">
<style>
  :root {
    color-scheme: light dark;
    --paper: light-dark(#f8f5ee, #121110);
    --surface: light-dark(#ffffff, #1b1917);
    --surface-2: light-dark(#f1ece2, #25221f);
    --ink: light-dark(#1a1816, #f5f2ec);
    --muted: light-dark(#666057, #a8a29a);
    --border: light-dark(#e3dcd0, #34302c);
    --accent: #0f766e;
    --accent-bright: #14b8a6;
    --accent-soft: light-dark(#e6f5f2, #14322e);
    --gold: #d97706;
    --gold-soft: light-dark(#fef3c7, #3d2c11);
    --pink: #be185d;
    --pink-soft: light-dark(#fce7f3, #3a1929);
    --font-display: "Space Grotesk", system-ui, -apple-system, sans-serif;
    --font-body: "Plus Jakarta Sans", system-ui, -apple-system, sans-serif;
    --font-mono: "JetBrains Mono", ui-monospace, SFMono-Regular, monospace;
  }
  * { box-sizing: border-box; }
  html { scroll-behavior: smooth; }
  body {
    margin: 0;
    font-family: var(--font-body);
    background: var(--paper);
    color: var(--ink);
    line-height: 1.55;
    -webkit-font-smoothing: antialiased;
  }
  a { color: inherit; }

  /* Sticky Nav */
  nav.top {
    position: sticky;
    top: 0;
    z-index: 30;
    background: color-mix(in srgb, var(--paper) 88%, transparent);
    backdrop-filter: blur(10px);
    border-bottom: 1px solid var(--border);
  }
  .nav-inner {
    max-width: 1080px;
    margin: 0 auto;
    padding: 13px 20px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    flex-wrap: wrap;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 10px;
    text-decoration: none;
  }
  .brand-mark {
    width: 34px;
    height: 34px;
    border-radius: 9px;
    background: var(--ink);
    color: var(--paper);
    display: grid;
    place-items: center;
    font-family: var(--font-display);
    font-weight: 700;
    font-size: 14px;
    letter-spacing: -0.02em;
  }
  .brand-text strong {
    display: block;
    font-family: var(--font-display);
    font-size: 16px;
    line-height: 1.1;
  }
  .brand-text span {
    display: block;
    font-size: 10px;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--muted);
    font-weight: 700;
  }
  .nav-links {
    display: flex;
    align-items: center;
    gap: 18px;
    font-size: 13.5px;
    font-weight: 600;
    color: var(--muted);
    flex-wrap: wrap;
  }
  .nav-links a { text-decoration: none; }
  .nav-links a:hover { color: var(--ink); }
  .nav-cta {
    background: var(--ink);
    color: var(--paper) !important;
    padding: 7px 14px;
    border-radius: 8px;
    font-size: 13px;
  }

  /* Container */
  .wrap { max-width: 1080px; margin: 0 auto; padding: 0 20px; }

  /* Hero */
  .hero {
    padding: 58px 0 42px;
    display: grid;
    grid-template-columns: 1.15fr 0.85fr;
    gap: 36px;
    align-items: center;
  }
  @media (max-width: 860px) {
    .hero { grid-template-columns: 1fr; padding-top: 38px; }
  }
  .eyebrow {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    font-family: var(--font-mono);
    font-size: 11.5px;
    font-weight: 500;
    padding: 4px 11px;
    border-radius: 99px;
    background: var(--gold-soft);
    color: var(--gold);
    border: 1px solid color-mix(in srgb, var(--gold) 28%, transparent);
    margin-bottom: 16px;
  }
  h1 {
    font-family: var(--font-display);
    font-size: clamp(2.15rem, 4.4vw, 3.25rem);
    line-height: 1.08;
    letter-spacing: -0.03em;
    margin: 0 0 16px;
  }
  h1 mark {
    background: linear-gradient(transparent 58%, color-mix(in srgb, #fbbf24 55%, transparent) 58%);
    color: inherit;
    padding: 0 3px;
  }
  .hero-lead {
    font-size: 16.5px;
    color: var(--muted);
    margin: 0 0 26px;
    max-width: 520px;
  }
  .cta-row { display: flex; gap: 12px; flex-wrap: wrap; align-items: center; }
  .btn {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    font-family: var(--font-body);
    font-size: 14.5px;
    font-weight: 700;
    padding: 12px 22px;
    border-radius: 10px;
    text-decoration: none;
    border: 1.5px solid var(--border);
    cursor: pointer;
    transition: transform 0.12s ease, background 0.15s ease;
  }
  .btn:hover { transform: translateY(-1px); }
  .btn-primary {
    background: var(--accent);
    border-color: var(--accent);
    color: #fff;
  }
  .btn-primary:hover { background: #115e59; }
  .btn-outline {
    background: var(--surface);
    color: var(--ink);
  }
  .hero-note {
    margin: 14px 0 0;
    font-size: 12.5px;
    color: var(--muted);
  }

  /* Interactive-style player mockup */
  .mockup {
    background: var(--surface);
    border: 1.5px solid var(--border);
    border-radius: 16px;
    padding: 18px;
    box-shadow: 0 18px 40px light-dark(rgba(26,24,22,0.08), rgba(0,0,0,0.45));
  }
  .mock-screen {
    background: #1a1816;
    border-radius: 11px;
    padding: 20px 18px 14px;
    color: #f5f2ec;
    position: relative;
  }
  .mock-top {
    display: flex;
    justify-content: space-between;
    font-family: var(--font-mono);
    font-size: 11px;
    color: #d6d0c4;
    margin-bottom: 30px;
  }
  .mock-badge {
    background: rgba(251, 191, 36, 0.18);
    color: #fde047;
    padding: 2px 8px;
    border-radius: 6px;
    font-weight: 700;
  }
  .mock-title {
    font-family: var(--font-display);
    font-size: 18px;
    font-weight: 600;
    margin-bottom: 22px;
  }
  .mock-playline {
    position: relative;
    height: 7px;
    background: #3d3935;
    border-radius: 99px;
    margin-bottom: 8px;
  }
  .mock-played {
    width: 44%;
    height: 100%;
    background: #e11d48;
    border-radius: 99px;
  }
  .gold-pin {
    position: absolute;
    top: -4px;
    height: 15px;
    background: linear-gradient(180deg, #fde047, #f59e0b);
    border: 1px solid #fffbeb;
    border-radius: 3px;
    box-shadow: 0 0 8px rgba(251, 191, 36, 0.8);
  }
  .gold-pin::after {
    content: "★";
    position: absolute;
    top: -15px;
    left: 50%;
    transform: translateX(-50%);
    font-size: 11px;
    color: #fbbf24;
  }
  .mock-cbar {
    display: flex;
    height: 10px;
    border-radius: 99px;
    overflow: hidden;
    gap: 2px;
    margin-top: 12px;
  }
  .mock-cbar span:nth-child(1) { flex: 3; background: var(--accent-bright); }
  .mock-cbar span:nth-child(2) { flex: 2; background: #f59e0b; }
  .mock-cbar span:nth-child(3) { flex: 2.2; background: #ec4899; }
  .mock-cbar span:nth-child(4) { flex: 2.5; background: var(--accent-bright); }
  .mock-chips {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-top: 12px;
    font-size: 11.5px;
    color: var(--muted);
    gap: 8px;
    flex-wrap: wrap;
  }
  .mock-pill {
    padding: 3px 9px;
    border-radius: 7px;
    background: var(--surface-2);
    border: 1px solid var(--border);
    color: var(--ink);
    font-weight: 600;
  }

  /* Story strip (inspired by pixeltitans.onrender.com) */
  .story {
    margin: 26px 0 48px;
    background: var(--surface);
    border: 1.5px solid var(--border);
    border-radius: 16px;
    padding: 28px;
  }
  .story h2 {
    font-family: var(--font-display);
    font-size: clamp(1.35rem, 2.5vw, 1.85rem);
    margin: 0 0 8px;
    letter-spacing: -0.02em;
  }
  .story p { margin: 0 0 22px; color: var(--muted); max-width: 680px; }
  .metrics {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
    gap: 14px;
  }
  .metric {
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 16px;
  }
  .metric strong {
    display: block;
    font-family: var(--font-display);
    font-size: 26px;
    line-height: 1.1;
    color: var(--accent);
    margin-bottom: 4px;
  }
  .metric span { font-size: 12.5px; color: var(--muted); }

  /* Sections */
  section.block { padding: 36px 0; }
  .sec-head { margin-bottom: 22px; }
  .sec-head h2 {
    font-family: var(--font-display);
    font-size: clamp(1.5rem, 2.8vw, 2.1rem);
    letter-spacing: -0.025em;
    margin: 0 0 6px;
  }
  .sec-head p { margin: 0; color: var(--muted); max-width: 620px; }

  .feat-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(238px, 1fr));
    gap: 14px;
  }
  .feat {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 16px 18px;
  }
  .feat-tag {
    display: inline-block;
    font-family: var(--font-mono);
    font-size: 10px;
    font-weight: 600;
    padding: 2px 7px;
    border-radius: 5px;
    margin-bottom: 8px;
    text-transform: uppercase;
  }
  .t-core { background: var(--accent-soft); color: var(--accent); }
  .t-edge { background: var(--gold-soft); color: var(--gold); }
  .t-extra { background: var(--pink-soft); color: var(--pink); }
  .feat h3 {
    font-family: var(--font-display);
    font-size: 15.5px;
    margin: 0 0 5px;
  }
  .feat p { margin: 0; font-size: 13px; color: var(--muted); }

  /* Walkthrough steps */
  .steps {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
    gap: 16px;
  }
  .step-card {
    background: var(--surface);
    border: 1.5px solid var(--border);
    border-radius: 13px;
    padding: 20px;
  }
  .step-num {
    font-family: var(--font-mono);
    font-size: 12px;
    font-weight: 700;
    color: var(--accent);
    margin-bottom: 6px;
  }
  .step-card h3 { font-family: var(--font-display); font-size: 16px; margin: 0 0 6px; }
  .step-card p { margin: 0; font-size: 13px; color: var(--muted); }

  /* Install card */
  .install-box {
    background: var(--surface);
    border: 2px solid var(--ink);
    border-radius: 16px;
    padding: 28px;
    margin: 22px 0 40px;
  }
  .install-box h2 { font-family: var(--font-display); margin: 0 0 12px; font-size: 22px; }
  .install-box ol { margin: 0 0 20px; padding-left: 20px; display: flex; flex-direction: column; gap: 9px; font-size: 14px; }
  code {
    font-family: var(--font-mono);
    font-size: 12.5px;
    background: var(--surface-2);
    border: 1px solid var(--border);
    padding: 1px 6px;
    border-radius: 5px;
  }

  /* Footer */
  footer {
    border-top: 1px solid var(--border);
    padding: 28px 0 44px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
    flex-wrap: wrap;
    font-size: 13px;
    color: var(--muted);
  }
  footer strong { color: var(--ink); }
  footer .links { display: flex; gap: 16px; flex-wrap: wrap; }
  footer a { text-decoration: none; }
  footer a:hover { color: var(--ink); }
</style>
</head>
<body>
  <nav class="top" aria-label="Primary navigation">
    <div class="nav-inner">
      <a class="brand" href="/install">
        <span class="brand-mark" aria-hidden="true">LL</span>
        <span class="brand-text">
          <strong>LectureLens</strong>
          <span>by PIXEL TITANS · Mayank Manrow</span>
        </span>
      </a>
      <div class="nav-links">
        <a href="#features">Features</a>
        <a href="#how">How it works</a>
        <a href="#install">Install</a>
        <a href="/dashboard" class="nav-cta">Student Dashboard →</a>
      </div>
    </div>
  </nav>

  <main class="wrap">
    <section class="hero">
      <div>
        <div class="eyebrow">★ LectureLens 2.1 · Free Chrome Extension</div>
        <h1>Stop rewatching lectures. <mark>Start studying them.</mark></h1>
        <p class="hero-lead">LectureLens reads a YouTube lecture before you press play. It asks when your exam is, paints golden marks on the important parts, catches you when you rewind, quizzes you at the end, and builds a one-page Exam Night Sheet.</p>
        <div class="cta-row">
          <a class="btn btn-primary" href="/download/extension">⬇ Download Chrome Extension</a>
          <a class="btn btn-outline" href="/dashboard">Open Student Dashboard →</a>
        </div>
        <p class="hero-note">Free · Works in Chrome, Brave, Edge &amp; Arc · No API key or Python setup required.</p>
      </div>

      <div class="mockup" aria-label="LectureLens preview on YouTube">
        <div class="mock-screen">
          <div class="mock-top">
            <span>Exam in 2 days · 14 min plan</span>
            <span class="mock-badge">PIXEL TITANS</span>
          </div>
          <div class="mock-title">Newton's Laws — Crash Revision</div>
          <div class="mock-playline">
            <div class="mock-played"></div>
            <div class="gold-pin" style="left: 24%; width: 14%;" title="Important concept"></div>
            <div class="gold-pin" style="left: 62%; width: 16%;" title="Exam Match"></div>
          </div>
          <div style="display:flex;justify-content:space-between;font-family:var(--font-mono);font-size:10px;color:#a8a29a;">
            <span>0:00</span><span>★ Golden marks = exam focus</span><span>48:20</span>
          </div>
        </div>
        <div class="mock-cbar" aria-hidden="true"><span></span><span></span><span></span><span></span></div>
        <div class="mock-chips">
          <span><b style="color:var(--accent)">●</b> Key &nbsp; <b style="color:var(--gold)">●</b> Definition &nbsp; <b style="color:var(--pink)">●</b> Example</span>
          <span class="mock-pill">Got it · Lost · Park doubt</span>
        </div>
      </div>
    </section>

    <section class="story">
      <h2>Arjun's exam is tomorrow. The lecture is 50 minutes.</h2>
      <p>The moment he opens the video, LectureLens asks when his exam is. It highlights the key concepts with golden stars on YouTube's playline, lets him upload his own PDF notes under Ask, notices when he rewinds twice, and opens a quick MCQ quiz right when the lecture ends.</p>
      <div class="metrics">
        <div class="metric"><strong>1 tap</strong><span>Exam date check when a lecture opens</span></div>
        <div class="metric"><strong>4 layers</strong><span>Automatic YouTube caption reading</span></div>
        <div class="metric"><strong>2 rewinds</strong><span>Stuck Detector offers an easy explanation</span></div>
        <div class="metric"><strong>1 page</strong><span>Printable Exam Night Sheet with timestamps</span></div>
      </div>
    </section>

    <section class="block" id="features">
      <div class="sec-head">
        <h2>Everything a real study session needs</h2>
        <p>Built across all 3 phases of the LectureLens specification — every tool lives right next to your YouTube video and syncs to the Student Dashboard.</p>
      </div>
      <div class="feat-grid">
        <article class="feat"><span class="feat-tag t-core">Phase 1</span><h3>Topic Map &amp; Colour Bar</h3><p>Splits the lecture into teal (key), orange (definition), and pink (example) segments so you jump straight to what matters.</p></article>
        <article class="feat"><span class="feat-tag t-core">Phase 1</span><h3>Golden Playline Marks</h3><p>Glowing golden ★ markers sit directly on YouTube's scrub bar for high-priority and past-paper matched moments.</p></article>
        <article class="feat"><span class="feat-tag t-core">Phase 1</span><h3>First-Open Exam Date Check</h3><p>Asks when your exam is when you open a lecture and adapts topic priorities, minutes needed, and your revision sheet.</p></article>
        <article class="feat"><span class="feat-tag t-core">Phase 1</span><h3>Lecture Tutor (EN / Hinglish)</h3><p>Answers doubts strictly from the lecture transcript and your uploaded notes — linking timestamps or saying when it isn't covered.</p></article>
        <article class="feat"><span class="feat-tag t-core">Phase 1</span><h3>Upload Your Own Notes</h3><p>Upload PDF, TXT, or MD notes (or paste text) right under Ask so the tutor cites your own material alongside the video.</p></article>
        <article class="feat"><span class="feat-tag t-core">Phase 1</span><h3>Auto-skip &amp; Checkpoint Quiz</h3><p>Skips low-priority parts when toggled ON and checks understanding after each topic — plus an automatic End-of-Video MCQ quiz.</p></article>
        <article class="feat"><span class="feat-tag t-core">Phase 1</span><h3>Visible Stuck Detector</h3><p>After two rewinds of the same part, a floating prompt pops up offering a simpler explanation and a 1-minute basics check.</p></article>
        <article class="feat"><span class="feat-tag t-edge">Phase 2</span><h3>Exam Match</h3><p>Paste your syllabus and past-paper questions; topics get tagged with the exact matching question (unmatched stay untagged).</p></article>
        <article class="feat"><span class="feat-tag t-edge">Phase 2</span><h3>Mistake Replay</h3><p>Every wrong quiz answer offers to replay the exact second that explains it, then asks a fresh similar question.</p></article>
        <article class="feat"><span class="feat-tag t-edge">Phase 2</span><h3>Got it / Lost Buttons</h3><p>One tap while watching pins your confidence directly onto the colour bar and saves it in your Revise list.</p></article>
        <article class="feat"><span class="feat-tag t-edge">Phase 2</span><h3>Exam Night Sheet</h3><p>Fits one printable page combining key parts, Exam Match questions, wrong answers, Lost marks, definitions, and formulas.</p></article>
        <article class="feat"><span class="feat-tag t-edge">Phase 2</span><h3>Search My Lectures</h3><p>Search across every lecture you've opened and jump directly to that exact second on YouTube.</p></article>
        <article class="feat"><span class="feat-tag t-edge">Phase 2</span><h3>Teach It Back</h3><p>Explain a topic in your own words; LectureLens highlights what's right, missing, or wrong with timestamps.</p></article>
        <article class="feat"><span class="feat-tag t-extra">Phase 3</span><h3>Capture Board &amp; Explain</h3><p>Captures the paused formula or slide and explains it in very easy words (Simple English or Hinglish).</p></article>
        <article class="feat"><span class="feat-tag t-extra">Phase 3</span><h3>Missing Basics</h3><p>A 1-minute diagnostic check on earlier concepts with a short refresher whenever you miss one.</p></article>
        <article class="feat"><span class="feat-tag t-extra">Phase 3</span><h3>My Words · Formula Graph · Doubts</h3><p>Side-by-side teacher term mapping, interactive formula derivation graphs (marked AI-generated), and topic-break Doubt Parking.</p></article>
      </div>
    </section>

    <section class="block" id="how">
      <div class="sec-head">
        <h2>How a session flows</h2>
      </div>
      <div class="steps">
        <div class="step-card"><div class="step-num">01 · OPEN</div><h3>Set your exam date</h3><p>Pick Tomorrow, 3 days, 1 week, or any date. Your plan minutes and revision sheet update instantly.</p></div>
        <div class="step-card"><div class="step-num">02 · WATCH</div><h3>Follow golden stars</h3><p>Jump straight to ★ marked concepts on YouTube's playline and tap Got it / Lost as you go.</p></div>
        <div class="step-card"><div class="step-num">03 · ASK</div><h3>Chat with video + notes</h3><p>Upload your own PDF or text notes under Ask and get timestamped answers in Simple English or Hinglish.</p></div>
        <div class="step-card"><div class="step-num">04 · FINISH</div><h3>MCQ quiz &amp; 1-page sheet</h3><p>When the video ends, take the short MCQ quiz and print your personalized Exam Night Sheet.</p></div>
      </div>
    </section>

    <section class="install-box" id="install">
      <h2>Install LectureLens 2.1 in 30 seconds</h2>
      <ol>
        <li>Click <strong>Download Chrome Extension</strong> below and <strong>unzip/extract</strong> the downloaded folder.</li>
        <li>Open <code>chrome://extensions</code> (or <code>edge://extensions</code> / <code>brave://extensions</code>).</li>
        <li>Turn <strong>ON</strong> the <strong>Developer mode</strong> switch in the top-right corner.</li>
        <li>Click <strong>Load unpacked</strong> and pick the unzipped folder.</li>
        <li>Open any YouTube lecture with captions — the sidebar, golden marks, and Exam Date prompt appear automatically.</li>
      </ol>
      <div class="cta-row">
        <a class="btn btn-primary" href="/download/extension">⬇ Download Chrome Extension (.zip)</a>
        <a class="btn btn-outline" href="/dashboard">Open Student Dashboard</a>
      </div>
    </section>

    <footer>
      <div>© 2026 <strong>Built by team PIXEL TITANS (Mayank Manrow)</strong>. All rights reserved.</div>
      <div class="links">
        <a href="/dashboard">Dashboard</a>
        <a href="/privacy">Privacy Policy</a>
        <a href="/download/extension">Download ZIP</a>
      </div>
    </footer>
  </main>
</body>
</html>"""
    return HTMLResponse(content=page)


@app.get("/privacy", include_in_schema=False)
def serve_privacy():
    privacy = BASE_DIR.parent / "PRIVACY.md"
    if not privacy.exists():
        raise HTTPException(status_code=404, detail="Privacy policy not found")
    import html as html_lib
    content = html_lib.escape(privacy.read_text(encoding="utf-8"))
    return HTMLResponse(
        f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>LectureLens 2.0 Privacy Policy</title>
<style>body{{font-family:system-ui,sans-serif;max-width:760px;margin:40px auto;padding:0 20px;line-height:1.6;color:#0f172a}}pre{{white-space:pre-wrap;font-family:inherit}}</style>
</head><body><pre>{content}</pre></body></html>"""
    )


@app.get("/health")
def health():
    return {"status": "ok", "version": "2.0.0", "ai": ai.get_ai_status()}


# ---------------------------------------------------------------------------
# Core Spec Endpoints
# ---------------------------------------------------------------------------
@app.post("/lectures")
def create_lecture(payload: LectureIn):
    segs = [s.model_dump() for s in payload.transcript]
    lecture = db.save_lecture(
        video_id=payload.video_id,
        title=payload.title,
        transcript=segs,
        duration=payload.duration,
        channel=payload.channel,
    )

    existing_topics = db.get_topics(payload.video_id)
    if existing_topics and not payload.force_refresh:
        return {
            "video_id": lecture["video_id"],
            "title": lecture["title"],
            "duration": lecture["duration"],
            "topics": existing_topics,
            "cached": True,
            "source": "cache",
        }

    transcript_hash = _hash_key(payload.video_id, str(len(segs)), segs[0]["text"][:40] if segs else "")
    cache_key = f"topics:{payload.video_id}:{transcript_hash}"
    cached = None if payload.force_refresh else db.get_cache(cache_key)
    if cached:
        data, source = cached
    else:
        data, source = ai.generate_topics(lecture["title"], lecture["transcript"], lecture["duration"])
        db.set_cache(cache_key, data, source)

    topics = db.replace_topics(payload.video_id, data.get("topics", []))
    return {
        "video_id": lecture["video_id"],
        "title": lecture["title"],
        "duration": lecture["duration"],
        "topics": topics,
        "cached": False,
        "source": source,
    }


@app.get("/lectures")
def list_all_lectures(device_id: str | None = None):
    return {"lectures": db.list_lectures(device_id=device_id)}


@app.get("/lectures/{video_id}")
def get_lecture_detail(video_id: str, device_id: str | None = None):
    lecture = db.get_lecture(video_id)
    if not lecture:
        raise HTTPException(status_code=404, detail="Lecture not found")
    topics = db.get_topics(video_id)
    marks = db.get_marks(device_id=device_id, video_id=video_id)
    return {
        **lecture,
        "topics": topics,
        "marks": marks,
    }


@app.delete("/lectures/{video_id}")
def remove_lecture(video_id: str):
    deleted = db.delete_lecture(video_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Lecture not found")
    return {"deleted": True, "video_id": video_id}


@app.post("/ask")
def ask_tutor(payload: AskIn):
    lecture = db.get_lecture(payload.video_id)
    if not lecture:
        raise HTTPException(status_code=404, detail="Lecture not saved yet. Load the lecture first.")
    notes = db.get_notes(device_id=payload.device_id, video_id=payload.video_id)
    notes_text = "\n\n".join(f"[{n['filename']}]\n{n['content']}" for n in notes[:6])
    cache_key = f"ask:{payload.video_id}:{_hash_key(payload.language, payload.question.lower().strip(), str(len(notes_text)))}"
    cached = db.get_cache(cache_key)
    if cached:
        data, source = cached
        return {**data, "source": source, "cached": True}
    data, source = ai.answer_doubt(
        question=payload.question,
        transcript=lecture["transcript"],
        language=payload.language,
        title=lecture["title"],
        notes_text=notes_text,
    )
    db.set_cache(cache_key, data, source)
    return {**data, "source": source, "cached": False}


@app.post("/notes")
def add_note_text(payload: NoteIn):
    saved = db.save_note(
        device_id=payload.device_id,
        video_id=payload.video_id,
        filename=payload.filename,
        content=payload.content,
    )
    return {"note": saved}


@app.post("/notes/upload")
async def upload_note_file(
    file: UploadFile = File(...),
    device_id: str = Form("default-device"),
    video_id: str = Form(""),
):
    """Upload a .txt, .md, or .pdf note file and store extracted text."""
    import io

    raw = await file.read()
    if len(raw) > 8 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File too large (max 8 MB).")

    fname = (file.filename or "uploaded-notes.txt").strip()
    lower = fname.lower()
    extracted = ""
    if lower.endswith(".pdf"):
        try:
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(raw))
            pages = [p.extract_text() or "" for p in reader.pages[:40]]
            extracted = "\n\n".join(pages).strip()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Could not read PDF text: {exc}")
    else:
        try:
            extracted = raw.decode("utf-8", errors="ignore").strip()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Could not read text file: {exc}")

    if not extracted:
        raise HTTPException(status_code=400, detail="No readable text found in this file.")

    saved = db.save_note(
        device_id=device_id,
        video_id=video_id,
        filename=fname,
        content=extracted,
    )
    return {"note": saved}


@app.get("/notes")
def list_notes(device_id: str = "default-device", video_id: str | None = None):
    rows = db.get_notes(device_id=device_id, video_id=video_id)
    return {
        "notes": [
            {
                "id": r["id"],
                "video_id": r["video_id"],
                "filename": r["filename"],
                "preview": r["preview"],
                "char_count": r["char_count"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]
    }


@app.delete("/notes/{note_id}")
def remove_note(note_id: int):
    if not db.delete_note(note_id):
        raise HTTPException(status_code=404, detail="Note not found")
    return {"deleted": True, "id": note_id}


@app.post("/quiz")
def quiz_for_topic(payload: QuizIn):
    topic = db.get_topic(payload.topic_id)
    if not topic:
        raise HTTPException(status_code=404, detail="Topic not found")
    lecture = db.get_lecture(topic["video_id"])
    if not lecture:
        raise HTTPException(status_code=404, detail="Lecture not found")

    if not payload.similar_to and not payload.force_refresh:
        existing = db.get_quizzes(payload.topic_id)
        if existing:
            return {"topic_id": payload.topic_id, "questions": existing, "cached": True, "source": "cache"}

    data, source = ai.generate_quiz(topic, lecture["transcript"], similar_to=payload.similar_to)
    saved = db.save_quizzes(payload.topic_id, data.get("questions", []), replace=not bool(payload.similar_to))
    return {"topic_id": payload.topic_id, "questions": saved, "cached": False, "source": source}


@app.post("/plan")
def create_or_update_plan(payload: PlanIn):
    profile = db.save_exam_profile(
        device_id=payload.device_id,
        date=payload.date,
        level=payload.level,
        syllabus=payload.syllabus,
        papers=payload.papers,
        auto_skip=payload.auto_skip,
        language=payload.language,
    )

    video_ids = [payload.video_id] if payload.video_id else [l["video_id"] for l in db.list_lectures()]
    all_matches: list[dict[str, Any]] = []
    total_minutes = 0
    study_tip = "Save your exam date and past-paper questions to prioritize topics."
    source = "none"

    for vid in video_ids:
        topics = db.get_topics(vid)
        if not topics:
            continue
        db.clear_video_matches(vid)
        plan_data, source = ai.build_exam_plan(
            topics=topics,
            exam_date=payload.date,
            level=payload.level,
            syllabus=payload.syllabus,
            papers=payload.papers,
        )
        for m in plan_data.get("matches", []):
            db.update_topic_match(int(m["topic_id"]), m["exam_question"], m["priority"])
            all_matches.append({**m, "video_id": vid})
        total_minutes += int(plan_data.get("recommended_minutes", 0))
        if plan_data.get("study_tip"):
            study_tip = plan_data["study_tip"]

    updated_topics = db.get_topics(payload.video_id) if payload.video_id else []
    return {
        "profile": {**profile, "days_left": _days_until(profile["date"])},
        "matches": all_matches,
        "recommended_minutes": total_minutes,
        "study_tip": study_tip,
        "topics": updated_topics,
        "source": source,
    }


@app.get("/plan")
def get_plan(device_id: str = "default-device"):
    profile = db.get_exam_profile(device_id)
    return {"profile": {**profile, "days_left": _days_until(profile["date"])}}


@app.post("/marks")
def create_mark(payload: MarkIn):
    mark = db.add_mark(
        device_id=payload.device_id,
        video_id=payload.video_id,
        second=payload.second,
        kind=payload.kind,
        note=payload.note,
    )
    return {"mark": mark}


@app.get("/marks")
def list_marks(
    device_id: str | None = None,
    video_id: str | None = None,
    kind: str | None = None,
):
    return {"marks": db.get_marks(device_id=device_id, video_id=video_id, kind=kind)}


@app.delete("/marks/{mark_id}")
def remove_mark(mark_id: int):
    if not db.delete_mark(mark_id):
        raise HTTPException(status_code=404, detail="Mark not found")
    return {"deleted": True, "id": mark_id}


@app.get("/search")
def search(q: str = Query(..., min_length=1)):
    results = db.search_lectures(q)
    return {"query": q, "count": len(results), "results": results}


@app.post("/teachback")
def teachback(payload: TeachbackIn):
    topic = db.get_topic(payload.topic_id)
    if not topic:
        raise HTTPException(status_code=404, detail="Topic not found")
    lecture = db.get_lecture(topic["video_id"])
    if not lecture:
        raise HTTPException(status_code=404, detail="Lecture not found")
    data, source = ai.evaluate_teachback(topic, payload.explanation, lecture["transcript"])
    return {**data, "topic_id": payload.topic_id, "topic_title": topic["title"], "source": source}


@app.post("/board")
def board_reader(payload: BoardIn):
    ctx = payload.context
    if payload.video_id and not ctx:
        lecture = db.get_lecture(payload.video_id)
        if lecture:
            ctx = f"{lecture['title']} at {ai.format_timestamp(payload.second)}"
    data, source = ai.read_board_image(payload.image, context=ctx, language=payload.language)
    return {**data, "second": payload.second, "source": source}


@app.post("/transcript/fetch")
def fetch_youtube_transcript(payload: TranscriptFetchIn):
    """Server-side fallback to fetch YouTube captions when browser extraction fails."""
    vid = payload.video_id.strip()
    segments: list[dict[str, Any]] = []
    errors: list[str] = []

    # Layer A: youtube-transcript-api (supports both 1.x and 0.6.x APIs)
    try:
        from youtube_transcript_api import YouTubeTranscriptApi  # type: ignore

        raw_items = None
        if hasattr(YouTubeTranscriptApi, "list_transcripts"):
            try:
                raw_items = YouTubeTranscriptApi.get_transcript(vid, languages=["en", "en-US", "en-GB", "hi"])
            except Exception:
                tlist = YouTubeTranscriptApi.list_transcripts(vid)
                first = next(iter(tlist))
                raw_items = first.fetch()
        else:
            api_obj = YouTubeTranscriptApi()
            try:
                fetched = api_obj.fetch(vid, languages=["en", "en-US", "en-GB", "hi"])
            except Exception:
                tlist = api_obj.list(vid)
                first = next(iter(tlist))
                fetched = first.fetch()
            raw_items = list(fetched)

        for item in raw_items or []:
            if isinstance(item, dict):
                txt = str(item.get("text", "")).replace("\n", " ").strip()
                st = float(item.get("start", 0))
                dur = float(item.get("duration", 0))
            else:
                txt = str(getattr(item, "text", "")).replace("\n", " ").strip()
                st = float(getattr(item, "start", 0))
                dur = float(getattr(item, "duration", 0))
            if txt:
                segments.append({"start": round(max(0.0, st), 2), "duration": round(max(0.0, dur), 2), "text": txt})
        if segments:
            return {"ok": True, "video_id": vid, "segments": segments, "source": "youtube-transcript-api"}
    except Exception as exc:
        errors.append(f"transcript-api: {exc}")

    # Layer B: Direct YouTube Innertube Android player API
    try:
        import httpx
        import xml.etree.ElementTree as ET

        with httpx.Client(timeout=12.0) as client:
            r = client.post(
                "https://www.youtube.com/youtubei/v1/player?prettyPrint=false",
                headers={"Content-Type": "application/json", "User-Agent": "com.google.android.youtube/20.10.38 (Linux; U; Android 11) gzip"},
                json={
                    "context": {"client": {"clientName": "ANDROID", "clientVersion": "20.10.38", "hl": "en"}},
                    "videoId": vid,
                },
            )
            if r.status_code == 200:
                pj = r.json()
                tracks = pj.get("captions", {}).get("playerCaptionsTracklistRenderer", {}).get("captionTracks", [])
                chosen = None
                for t in tracks:
                    if str(t.get("languageCode", "")).startswith("en"):
                        chosen = t
                        break
                if not chosen and tracks:
                    chosen = tracks[0]
                if chosen and chosen.get("baseUrl"):
                    xml_resp = client.get(chosen["baseUrl"])
                    if xml_resp.status_code == 200 and "<text" in xml_resp.text:
                        root = ET.fromstring(xml_resp.text)
                        for node in root.findall(".//text"):
                            txt = "".join(node.itertext()).replace("\n", " ").strip()
                            if txt:
                                segments.append({
                                    "start": round(max(0.0, float(node.attrib.get("start", "0"))), 2),
                                    "duration": round(max(0.0, float(node.attrib.get("dur", "0"))), 2),
                                    "text": txt,
                                })
                    if segments:
                        return {"ok": True, "video_id": vid, "segments": segments, "source": "innertube-android"}
    except Exception as exc:
        errors.append(f"innertube: {exc}")

    return {
        "ok": False,
        "video_id": vid,
        "segments": [],
        "error": "No captions could be fetched from YouTube automatically. This video may have captions disabled by the uploader.",
        "debug": errors[:2],
    }


@app.post("/quiz/lecture")
def quiz_for_entire_lecture(payload: LectureQuizIn):
    """Build a short end-of-video MCQ quiz spanning the lecture's key topics."""
    lecture = db.get_lecture(payload.video_id)
    if not lecture:
        raise HTTPException(status_code=404, detail="Lecture not found")
    topics = db.get_topics(payload.video_id)
    if not topics:
        raise HTTPException(status_code=404, detail="No topics found for this lecture")

    # Prioritize exam-matched & high-priority topics
    ranked = sorted(
        topics,
        key=lambda t: (0 if t.get("exam_question") else 1, 0 if t.get("priority") == "high" else 1, t["start"]),
    )
    chosen = ranked[: min(len(ranked), payload.count)]
    combined_questions: list[dict[str, Any]] = []
    source = "cache"

    for tp in chosen:
        if len(combined_questions) >= payload.count:
            break
        existing = db.get_quizzes(tp["id"])
        if existing:
            q = existing[0]
            combined_questions.append({**q, "topic_title": tp["title"]})
        else:
            data, src = ai.generate_quiz(tp, lecture["transcript"])
            source = src
            saved = db.save_quizzes(tp["id"], data.get("questions", []), replace=True)
            if saved:
                combined_questions.append({**saved[0], "topic_title": tp["title"]})

    return {
        "video_id": payload.video_id,
        "title": lecture["title"],
        "questions": combined_questions[: payload.count],
        "source": source,
    }


@app.get("/sheet/{video_id}")
def exam_night_sheet(video_id: str, device_id: str = "default-device"):
    return _build_sheet_data(video_id, device_id)


@app.get("/sheet/{video_id}/print", response_class=HTMLResponse, include_in_schema=False)
def exam_night_sheet_print(video_id: str, device_id: str = "default-device"):
    import html as html_lib

    s = _build_sheet_data(video_id, device_id)
    def esc(val: Any) -> str:
        return html_lib.escape(str(val or ""))

    fmt = ai.format_timestamp
    key_html = "".join(
        f"<li><strong>[{fmt(t['start'])}] {esc(t['title'])}</strong> ({esc(t['type'])})"
        + (f" — <em>Exam Q: {esc(t['exam_question'])}</em>" if t["exam_question"] else "")
        + (f"<div class='muted'>{esc(t['summary'])}</div>" if t["summary"] else "")
        + "</li>"
        for t in s["key_parts"]
    ) or "<li>No key parts saved yet.</li>"

    wrong_html = "".join(
        f"<li><strong>[{fmt(m['second'])}]</strong> {esc(m['note'] or 'Missed quiz question')}</li>"
        for m in s["wrong_answers"]
    ) or "<li>No wrong answers recorded.</li>"

    lost_html = "".join(
        f"<li><strong>[{fmt(m['second'])}]</strong> {esc(m['note'] or 'Marked as Lost')}</li>"
        for m in s["lost_marks"]
    ) or "<li>No Lost marks recorded.</li>"

    formula_html = "".join(f"<li><code>{esc(f)}</code></li>" for f in s["formulas"]) or "<li>None extracted.</li>"
    def_html = "".join(f"<li>{esc(d)}</li>" for d in s["definitions"]) or "<li>None extracted.</li>"

    days_badge = f"Exam in {s['days_left']} day(s)" if s["days_left"] is not None else "Exam date not set"
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Exam Night Sheet — {esc(s['title'])}</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{ font-family: system-ui, -apple-system, sans-serif; margin: 0; padding: 18px; color: #0f172a; font-size: 11px; line-height: 1.38; }}
  .sheet {{ max-width: 780px; margin: 0 auto; border: 1.5px solid #0d9488; border-radius: 8px; padding: 16px; }}
  header {{ display: flex; justify-content: space-between; align-items: baseline; border-bottom: 2px solid #0d9488; padding-bottom: 8px; margin-bottom: 10px; }}
  h1 {{ font-size: 16px; margin: 0; color: #0f766e; }}
  .meta {{ font-size: 10px; color: #475569; }}
  .grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }}
  section {{ border: 1px solid #cbd5e1; border-radius: 6px; padding: 8px 10px; break-inside: avoid; }}
  section.full {{ grid-column: 1 / -1; }}
  h2 {{ font-size: 11.5px; margin: 0 0 5px; color: #0f766e; text-transform: uppercase; letter-spacing: 0.04em; }}
  ul {{ margin: 0; padding-left: 16px; }}
  li {{ margin-bottom: 3px; }}
  .muted {{ color: #475569; font-size: 10px; }}
  code {{ background: #f0fdfa; padding: 1px 4px; border-radius: 3px; color: #0f766e; }}
  .actions {{ text-align: right; max-width: 780px; margin: 0 auto 8px; }}
  button {{ background: #0d9488; color: #fff; border: 0; border-radius: 6px; padding: 6px 12px; font-weight: 600; cursor: pointer; }}
  @media print {{
    body {{ padding: 0; }}
    .actions {{ display: none; }}
    .sheet {{ border: 1px solid #0d9488; max-width: none; }}
  }}
</style>
</head>
<body>
  <div class="actions"><button onclick="window.print()">Print / Save One-Page PDF</button></div>
  <div class="sheet">
    <header>
      <div>
        <h1>Exam Night Sheet: {esc(s['title'])}</h1>
        <div class="meta">{esc(days_badge)} · Level: {esc(s['level'])} · Video: youtube.com/watch?v={esc(s['video_id'])}</div>
      </div>
      <div class="meta">{esc(s['generated_at'])}</div>
    </header>
    <div class="grid">
      <section class="full">
        <h2>Key Parts & Exam Matches</h2>
        <ul>{key_html}</ul>
      </section>
      <section>
        <h2>Wrong Quiz Answers</h2>
        <ul>{wrong_html}</ul>
      </section>
      <section>
        <h2>Lost Marks (Weak Spots)</h2>
        <ul>{lost_html}</ul>
      </section>
      <section>
        <h2>Definitions</h2>
        <ul>{def_html}</ul>
      </section>
      <section>
        <h2>Formulas</h2>
        <ul>{formula_html}</ul>
      </section>
    </div>
  </div>
</body>
</html>"""
    return HTMLResponse(content=page)


# ---------------------------------------------------------------------------
# Phase 1 Stuck / Phase 3 Extras Endpoints
# ---------------------------------------------------------------------------
@app.post("/explain")
def explain_part(payload: ExplainIn):
    lecture = db.get_lecture(payload.video_id)
    if not lecture:
        raise HTTPException(status_code=404, detail="Lecture not found")
    data, source = ai.explain_simpler(
        transcript=lecture["transcript"],
        second=payload.second,
        language=payload.language,
        topic_title=payload.topic_title or lecture["title"],
    )
    return {**data, "source": source}


@app.post("/basics")
def missing_basics(payload: BasicsIn):
    topic = db.get_topic(payload.topic_id)
    if not topic:
        raise HTTPException(status_code=404, detail="Topic not found")
    lecture = db.get_lecture(topic["video_id"])
    if not lecture:
        raise HTTPException(status_code=404, detail="Lecture not found")
    data, source = ai.generate_missing_basics(topic, lecture["transcript"])
    return {**data, "topic_id": payload.topic_id, "source": source}


@app.post("/mywords")
def my_words(payload: MyWordsIn):
    lecture = db.get_lecture(payload.video_id)
    if not lecture:
        raise HTTPException(status_code=404, detail="Lecture not found")
    data, source = ai.map_teacher_terms(payload.second_teacher_text, lecture["transcript"])
    return {**data, "source": source}


@app.post("/derive")
def why_this_formula(payload: DeriveIn):
    cache_key = f"derive:{_hash_key(payload.formula.lower().strip())}"
    cached = db.get_cache(cache_key)
    if cached:
        data, source = cached
        return {**data, "source": source, "cached": True}
    data, source = ai.derive_formula(payload.formula, context=payload.context)
    db.set_cache(cache_key, data, source)
    return {**data, "source": source, "cached": False}


# ---------------------------------------------------------------------------
# Student Dashboard Summary Endpoint
# ---------------------------------------------------------------------------
@app.get("/dashboard/summary")
def dashboard_summary(device_id: str = "default-device"):
    lectures = db.list_lectures(device_id=device_id)
    marks = db.get_marks(device_id=device_id)
    exam = db.get_exam_profile(device_id)

    totals = {"got": 0, "lost": 0, "wrong": 0, "doubt": 0}
    for m in marks:
        if m["kind"] in totals:
            totals[m["kind"]] += 1

    total_topics = sum(l["topic_count"] for l in lectures)
    matched_topics = sum(l["exam_matched_count"] for l in lectures)
    total_minutes = round(sum(l["duration"] for l in lectures) / 60)

    # Calculate focused minutes (high-priority / matched segments)
    focused_seconds = 0
    weak_topics = []
    for l in lectures:
        topics = db.get_topics(l["video_id"])
        for t in topics:
            if t["priority"] == "high" or t["exam_question"]:
                focused_seconds += max(0, t["end"] - t["start"])
        l_marks = [m for m in marks if m["video_id"] == l["video_id"] and m["kind"] in ("lost", "wrong")]
        if l_marks:
            weak_topics.append(
                {
                    "video_id": l["video_id"],
                    "title": l["title"],
                    "lost_or_wrong": len(l_marks),
                    "latest_second": l_marks[0]["second"],
                    "latest_note": l_marks[0]["note"] or l_marks[0]["kind"],
                }
            )

    weak_topics.sort(key=lambda w: -w["lost_or_wrong"])
    return {
        "device_id": device_id,
        "ai": ai.get_ai_status(),
        "exam": {**exam, "days_left": _days_until(exam["date"])},
        "stats": {
            "lectures_count": len(lectures),
            "topics_count": total_topics,
            "exam_matched_topics": matched_topics,
            "total_minutes": total_minutes,
            "focused_minutes": round(focused_seconds / 60),
            "got_count": totals["got"],
            "lost_count": totals["lost"],
            "wrong_count": totals["wrong"],
            "doubt_count": totals["doubt"],
        },
        "lectures": lectures,
        "weak_topics": weak_topics[:8],
        "recent_marks": marks[:25],
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "main:app",
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "8000")),
        reload=True,
    )
