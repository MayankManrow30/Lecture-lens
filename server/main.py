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
    """Motion-graphics editorial landing & download page by team PIXEL TITANS (Mayank Manrow)."""
    page = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>LectureLens by PIXEL TITANS — Motion Graphics Preview</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Newsreader:ital,opsz,wght@0,6..72,500;0,6..72,600;0,6..72,700;1,6..72,500&family=Plus+Jakarta+Sans:wght@400;500;600;700;800&family=JetBrains+Mono:wght@500;700&display=swap" rel="stylesheet">
<style>
  :root {
    --bg: #f8f5ee;
    --surface: #ffffff;
    --surface-2: #f1ece2;
    --ink: #171614;
    --muted: #645e55;
    --border: #e1d9cb;
    --accent: #0f766e;
    --accent-glow: rgba(20, 184, 166, 0.25);
    --gold: #d97706;
    --gold-bright: #fbbf24;
    --pink: #be185d;
    --display: "Newsreader", Georgia, serif;
    --body: "Plus Jakarta Sans", system-ui, -apple-system, sans-serif;
    --mono: "JetBrains Mono", ui-monospace, monospace;
    --ease-out-expo: cubic-bezier(0.16, 1, 0.3, 1);
  }
  [data-theme="dark"] {
    --bg: #11100f;
    --surface: #1a1816;
    --surface-2: #24211e;
    --ink: #f5f2eb;
    --muted: #a69f95;
    --border: #332f2a;
    --accent: #14b8a6;
    --accent-glow: rgba(20, 184, 166, 0.28);
    --gold: #f59e0b;
    --gold-bright: #fde047;
    --pink: #f472b6;
  }

  * { box-sizing: border-box; }
  html { scroll-behavior: smooth; }
  body {
    margin: 0;
    font-family: var(--body);
    background: var(--bg);
    color: var(--ink);
    overflow-x: hidden;
    -webkit-font-smoothing: antialiased;
    transition: background 0.35s ease, color 0.35s ease;
  }

  /* Ambient subtle drafting-grid background (hardware-accelerated drift) */
  .bg-grid {
    position: fixed;
    inset: -60px;
    z-index: -1;
    pointer-events: none;
    opacity: 0.42;
    background-image:
      linear-gradient(to right, color-mix(in srgb, var(--border) 65%, transparent) 1px, transparent 1px),
      linear-gradient(to bottom, color-mix(in srgb, var(--border) 65%, transparent) 1px, transparent 1px);
    background-size: 56px 56px;
    mask-image: radial-gradient(ellipse 75% 60% at 50% 25%, #000 35%, transparent 100%);
    animation: gridDrift 26s linear infinite;
  }
  @keyframes gridDrift {
    from { transform: translate3d(0, 0, 0); }
    to { transform: translate3d(56px, 56px, 0); }
  }

  /* Floating ambient glow orb (very restrained, study-lamp warmth) */
  .lamp-orb {
    position: fixed;
    top: -180px;
    right: -120px;
    width: 560px;
    height: 560px;
    border-radius: 50%;
    background: radial-gradient(circle, rgba(251, 191, 36, 0.16) 0%, rgba(20, 184, 166, 0.08) 45%, transparent 72%);
    z-index: -1;
    pointer-events: none;
    animation: orbFloat 12s ease-in-out infinite alternate;
  }
  @keyframes orbFloat {
    from { transform: translate3d(0, 0, 0) scale(1); }
    to { transform: translate3d(-40px, 34px, 0) scale(1.08); }
  }

  /* Top nav */
  nav.top {
    position: sticky;
    top: 0;
    z-index: 40;
    background: color-mix(in srgb, var(--bg) 84%, transparent);
    backdrop-filter: blur(12px);
    border-bottom: 1px solid var(--border);
  }
  .nav-inner {
    max-width: 1120px;
    margin: 0 auto;
    padding: 13px 22px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
  }
  .brand { display: flex; align-items: center; gap: 11px; text-decoration: none; color: inherit; }
  .brand-mark {
    width: 34px; height: 34px; border-radius: 9px;
    background: var(--ink); color: var(--bg);
    display: grid; place-items: center;
    font-family: var(--mono); font-weight: 700; font-size: 13px;
  }
  .brand strong { display: block; font-size: 15.5px; line-height: 1.1; }
  .brand span { display: block; font-size: 10px; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; color: var(--muted); }
  .nav-actions { display: flex; align-items: center; gap: 10px; }
  .chip-btn {
    font: inherit; font-size: 12.5px; font-weight: 700;
    padding: 7px 12px; border-radius: 8px;
    border: 1px solid var(--border);
    background: var(--surface); color: var(--ink);
    cursor: pointer; transition: transform 0.15s ease, border-color 0.15s ease;
  }
  .chip-btn:hover { border-color: var(--accent); transform: translateY(-1px); }
  .preview-badge {
    font-family: var(--mono); font-size: 11px; font-weight: 700;
    padding: 4px 9px; border-radius: 99px;
    background: color-mix(in srgb, var(--gold) 18%, transparent);
    color: var(--gold);
  }

  .wrap { max-width: 1120px; margin: 0 auto; padding: 0 22px; }

  /* Hero */
  .hero {
    padding: 64px 0 46px;
    display: grid;
    grid-template-columns: 1.05fr 0.95fr;
    gap: 44px;
    align-items: center;
  }
  @media (max-width: 900px) { .hero { grid-template-columns: 1fr; padding-top: 38px; } }

  /* Kinetic entrance animations */
  .reveal {
    opacity: 0;
    transform: translate3d(0, 26px, 0);
    transition: opacity 0.75s var(--ease-out-expo), transform 0.75s var(--ease-out-expo);
  }
  .reveal.in { opacity: 1; transform: translate3d(0, 0, 0); }
  .d1 { transition-delay: 0.06s; }
  .d2 { transition-delay: 0.16s; }
  .d3 { transition-delay: 0.26s; }
  .d4 { transition-delay: 0.36s; }

  .eyebrow {
    display: inline-flex; align-items: center; gap: 8px;
    font-family: var(--mono); font-size: 11.5px; font-weight: 700;
    color: var(--gold);
    background: color-mix(in srgb, var(--gold) 14%, transparent);
    border: 1px solid color-mix(in srgb, var(--gold) 30%, transparent);
    padding: 5px 12px; border-radius: 99px;
    margin-bottom: 18px;
  }
  .pulse-dot {
    width: 7px; height: 7px; border-radius: 50%; background: var(--gold-bright);
    box-shadow: 0 0 0 0 rgba(251, 191, 36, 0.7);
    animation: dotPulse 1.8s ease-out infinite;
  }
  @keyframes dotPulse {
    0% { box-shadow: 0 0 0 0 rgba(251, 191, 36, 0.75); }
    100% { box-shadow: 0 0 0 9px rgba(251, 191, 36, 0); }
  }

  h1 {
    font-family: var(--display);
    font-size: clamp(2.5rem, 5vw, 3.8rem);
    font-weight: 600;
    line-height: 1.04;
    letter-spacing: -0.025em;
    margin: 0 0 18px;
  }
  h1 em {
    font-style: italic;
    position: relative;
    display: inline-block;
    padding: 0 4px;
    z-index: 1;
  }
  /* Animated highlighter stroke drawing left-to-right */
  h1 em::before {
    content: "";
    position: absolute;
    left: 0; right: 0; bottom: 0.08em; height: 0.34em;
    background: linear-gradient(90deg, rgba(251, 191, 36, 0.65), rgba(20, 184, 166, 0.42));
    z-index: -1;
    border-radius: 4px;
    transform-origin: left center;
    transform: scaleX(0);
    animation: highlightDraw 1s var(--ease-out-expo) 0.55s forwards;
  }
  @keyframes highlightDraw { to { transform: scaleX(1); } }

  .lead { font-size: 16.5px; color: var(--muted); line-height: 1.6; max-width: 500px; margin: 0 0 28px; }
  .cta-row { display: flex; gap: 12px; flex-wrap: wrap; }
  .btn {
    display: inline-flex; align-items: center; gap: 8px;
    font-family: var(--body); font-size: 14.5px; font-weight: 700;
    padding: 13px 22px; border-radius: 10px; text-decoration: none;
    border: 1.5px solid var(--border); cursor: pointer;
    transition: transform 0.2s var(--ease-out-expo), box-shadow 0.2s ease, background 0.2s ease;
  }
  .btn-primary {
    background: var(--accent); border-color: var(--accent); color: #fff;
    box-shadow: 0 10px 24px -8px var(--accent-glow);
  }
  .btn-primary:hover { transform: translateY(-2px); box-shadow: 0 14px 30px -8px var(--accent-glow); }
  .btn-outline { background: var(--surface); color: var(--ink); }
  .btn-outline:hover { transform: translateY(-2px); border-color: var(--ink); }

  /* Live Motion-Graphics YouTube Stage */
  .stage-wrap { position: relative; }
  .stage {
    background: var(--surface);
    border: 1.5px solid var(--border);
    border-radius: 18px;
    padding: 18px;
    box-shadow: 0 24px 60px -18px rgba(0, 0, 0, 0.22);
    transform: perspective(1000px) rotateY(-2deg) rotateX(1deg);
    transition: transform 0.6s var(--ease-out-expo);
  }
  .stage:hover { transform: perspective(1000px) rotateY(0deg) rotateX(0deg) translateY(-4px); }

  .screen {
    background: #171513;
    border-radius: 12px;
    padding: 18px 18px 16px;
    color: #f6f2ea;
    position: relative;
    overflow: hidden;
    min-height: 224px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
  }
  .screen-glow {
    position: absolute;
    inset: 0;
    background: radial-gradient(circle at 22% 20%, rgba(20, 184, 166, 0.22), transparent 55%),
                radial-gradient(circle at 82% 80%, rgba(251, 191, 36, 0.16), transparent 52%);
    pointer-events: none;
  }
  .scr-top {
    position: relative; z-index: 2;
    display: flex; justify-content: space-between; align-items: center;
    font-family: var(--mono); font-size: 10.5px; color: #cfc9be;
  }
  .pt-pill {
    text-align: right; line-height: 1.1;
    background: rgba(255,255,255,0.08);
    border: 1px solid rgba(255,255,255,0.12);
    padding: 4px 8px; border-radius: 7px;
  }
  .pt-pill strong { display: block; color: #fde047; font-size: 9.5px; letter-spacing: 0.08em; }
  .pt-pill small { display: block; font-size: 8px; color: #cfc9be; }

  .scr-center { position: relative; z-index: 2; padding: 14px 0 18px; }
  .scr-kicker {
    font-family: var(--mono); font-size: 10px; text-transform: uppercase;
    letter-spacing: 0.08em; color: #5eead4; margin-bottom: 5px;
  }
  .scr-title { font-family: var(--display); font-size: 22px; font-weight: 600; margin: 0 0 6px; }
  .scr-eq {
    display: inline-block; font-family: var(--mono); font-size: 13px;
    padding: 3px 9px; border-radius: 6px;
    background: rgba(251, 191, 36, 0.14); color: #fde047;
    border: 1px solid rgba(251, 191, 36, 0.35);
    animation: eqFloat 3.6s ease-in-out infinite alternate;
  }
  @keyframes eqFloat { from { transform: translateY(0); } to { transform: translateY(-4px); } }

  /* Animated playline + sweeping playhead + golden star marks */
  .playline-box { position: relative; z-index: 2; }
  .playline {
    position: relative; height: 7px; border-radius: 99px;
    background: rgba(255,255,255,0.18);
  }
  .played {
    height: 100%; width: 0%;
    border-radius: 99px;
    background: linear-gradient(90deg, #14b8a6, #fbbf24);
    animation: playSweep 9s linear infinite;
  }
  .playhead {
    position: absolute; top: 50%; left: 0%;
    width: 14px; height: 14px; border-radius: 50%;
    background: #ffffff;
    box-shadow: 0 0 0 4px rgba(251, 191, 36, 0.35);
    transform: translate(-50%, -50%);
    animation: headSweep 9s linear infinite;
    z-index: 4;
  }
  @keyframes playSweep { 0% { width: 4%; } 92% { width: 98%; } 100% { width: 98%; } }
  @keyframes headSweep { 0% { left: 4%; } 92% { left: 98%; } 100% { left: 98%; } }

  .g-mark {
    position: absolute; top: -4px; height: 15px; border-radius: 3px;
    background: linear-gradient(180deg, #fde047, #f59e0b);
    border: 1px solid #fffbeb;
    box-shadow: 0 0 12px rgba(251, 191, 36, 0.85);
    z-index: 3;
    animation: starGlow 2.4s ease-in-out infinite alternate;
  }
  .g-mark::after {
    content: "★"; position: absolute; top: -15px; left: 50%; transform: translateX(-50%);
    font-size: 11px; color: #fde047;
  }
  @keyframes starGlow { from { filter: brightness(0.95); } to { filter: brightness(1.22); } }

  /* Colour bar */
  .cbar {
    display: flex; gap: 3px; height: 12px; margin-top: 12px;
    border-radius: 99px; overflow: hidden;
  }
  .cbar span {
    border-radius: 3px;
    transform-origin: left center;
    transform: scaleX(0);
    animation: segIn 0.7s var(--ease-out-expo) forwards;
  }
  .cbar .s1 { flex: 3; background: #0f766e; animation-delay: 0.75s; }
  .cbar .s2 { flex: 2; background: #f59e0b; animation-delay: 0.9s; }
  .cbar .s3 { flex: 2.2; background: #ec4899; animation-delay: 1.05s; }
  .cbar .s4 { flex: 2.6; background: #0f766e; animation-delay: 1.2s; }
  @keyframes segIn { to { transform: scaleX(1); } }

  .stage-bar {
    display: flex; justify-content: space-between; align-items: center;
    margin-top: 12px; gap: 8px; flex-wrap: wrap;
    font-size: 11.5px; color: var(--muted);
  }
  .stage-btns { display: flex; gap: 6px; }
  .mini-btn {
    padding: 4px 10px; border-radius: 7px; font-size: 11px; font-weight: 700;
    border: 1px solid var(--border); background: var(--surface-2); color: var(--ink);
  }

  /* Floating Stuck Detector Motion Card */
  .float-stuck {
    position: absolute;
    left: -26px; bottom: -22px;
    background: var(--surface);
    border: 2px solid var(--gold);
    border-radius: 12px;
    padding: 10px 13px;
    box-shadow: 0 18px 40px -12px rgba(0, 0, 0, 0.28);
    max-width: 240px;
    font-size: 11.5px;
    animation: stuckCycle 9s var(--ease-out-expo) infinite;
    z-index: 6;
  }
  .float-stuck strong { display: block; color: var(--gold); margin-bottom: 2px; }
  @keyframes stuckCycle {
    0%, 28% { opacity: 0; transform: translate3d(-14px, 16px, 0) scale(0.95); }
    34%, 72% { opacity: 1; transform: translate3d(0, 0, 0) scale(1); }
    80%, 100% { opacity: 0; transform: translate3d(-8px, -8px, 0) scale(0.97); }
  }
  @media (max-width: 680px) { .float-stuck { position: static; margin-top: 14px; max-width: none; animation: none; opacity: 1; } }

  /* Floating Quiz Chip */
  .float-quiz {
    position: absolute;
    right: -18px; top: -20px;
    background: var(--ink); color: var(--bg);
    border-radius: 10px; padding: 8px 12px;
    font-family: var(--mono); font-size: 10.5px; font-weight: 700;
    box-shadow: 0 14px 32px -10px rgba(0,0,0,0.32);
    animation: quizBounce 9s var(--ease-out-expo) infinite;
    z-index: 6;
  }
  @keyframes quizBounce {
    0%, 74% { opacity: 0; transform: translate3d(0, -10px, 0) scale(0.94); }
    80%, 96% { opacity: 1; transform: translate3d(0, 0, 0) scale(1); }
    100% { opacity: 0; }
  }

  /* Metrics Marquee / Strip */
  .metrics {
    margin: 34px 0 60px;
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
    gap: 14px;
  }
  .metric {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 20px;
    transition: transform 0.25s var(--ease-out-expo), border-color 0.2s ease;
  }
  .metric:hover { transform: translateY(-4px); border-color: var(--accent); }
  .metric strong {
    display: block; font-family: var(--display); font-size: 32px;
    line-height: 1.05; color: var(--accent); margin-bottom: 5px;
  }
  .metric span { font-size: 13px; color: var(--muted); }

  /* Features */
  .sec-head { margin-bottom: 24px; }
  .sec-head h2 {
    font-family: var(--display);
    font-size: clamp(1.85rem, 3.2vw, 2.55rem);
    letter-spacing: -0.025em; margin: 0 0 8px;
  }
  .sec-head p { margin: 0; color: var(--muted); max-width: 580px; }

  .feat-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(250px, 1fr));
    gap: 14px;
    margin-bottom: 64px;
  }
  .feat {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 18px 20px;
    position: relative;
    transition: transform 0.25s var(--ease-out-expo), border-color 0.25s ease, box-shadow 0.25s ease;
  }
  .feat:hover {
    transform: translateY(-4px);
    border-color: var(--accent);
    box-shadow: 0 16px 36px -20px var(--accent-glow);
  }
  .tag {
    display: inline-block; font-family: var(--mono); font-size: 10px; font-weight: 700;
    padding: 2px 7px; border-radius: 5px; text-transform: uppercase; margin-bottom: 9px;
  }
  .t1 { background: color-mix(in srgb, var(--accent) 16%, transparent); color: var(--accent); }
  .t2 { background: color-mix(in srgb, var(--gold) 18%, transparent); color: var(--gold); }
  .t3 { background: color-mix(in srgb, var(--pink) 16%, transparent); color: var(--pink); }
  .feat h3 { font-family: var(--display); font-size: 19px; font-weight: 600; margin: 0 0 5px; }
  .feat p { margin: 0; font-size: 13px; color: var(--muted); }

  footer {
    border-top: 1px solid var(--border);
    padding: 28px 0 46px;
    display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px;
    font-size: 13px; color: var(--muted);
  }
  footer strong { color: var(--ink); }

  /* Accessibility: respect reduced motion */
  @media (prefers-reduced-motion: reduce) {
    *, *::before, *::after {
      animation-duration: 0.01ms !important;
      animation-iteration-count: 1 !important;
      transition-duration: 0.01ms !important;
    }
    .reveal { opacity: 1; transform: none; }
    h1 em::before, .cbar span { transform: scaleX(1); }
  }
</style>
</head>
<body>
  <div class="bg-grid" aria-hidden="true"></div>
  <div class="lamp-orb" aria-hidden="true"></div>

  <nav class="top">
    <div class="nav-inner">
      <a class="brand" href="#">
        <span class="brand-mark">LL</span>
        <span><strong>LectureLens</strong><span>by PIXEL TITANS · Mayank Manrow</span></span>
      </a>
      <div class="nav-actions">
        <span class="preview-badge">v2.2 LIVE</span>
        <button class="chip-btn" id="replay-btn" type="button">↻ Replay</button>
        <button class="chip-btn" id="theme-btn" type="button">☾ Dark</button>
      </div>
    </div>
  </nav>

  <main class="wrap">
    <section class="hero">
      <div>
        <div class="eyebrow reveal in d1"><span class="pulse-dot"></span> LectureLens 2.2 · Motion Concept</div>
        <h1 class="reveal in d2">Stop rewatching lectures. <em>Start studying them.</em></h1>
        <p class="lead reveal in d3">The moment you press play, LectureLens asks your exam date, lights up golden stars on YouTube's playline, notices when you rewind twice, lets you upload PDF notes under Ask, and runs a quick MCQ quiz at the end.</p>
        <div class="cta-row reveal in d4">
          <a class="btn btn-primary" href="/download/extension">⬇ Download Extension (.zip)</a>
          <a class="btn btn-outline" href="/dashboard">Open Student Dashboard →</a>
        </div>
      </div>

      <div class="stage-wrap reveal in d3">
        <div class="float-quiz">✓ End of video → 4 MCQ Quiz</div>
        <div class="stage">
          <div class="screen">
            <div class="screen-glow"></div>
            <div class="scr-top">
              <span>Exam in 2 days · 14 min plan</span>
              <div class="pt-pill"><strong>PIXEL TITANS</strong><small>built by Mayank Manrow</small></div>
            </div>
            <div class="scr-center">
              <div class="scr-kicker">★ Golden Exam Match · 12:40</div>
              <div class="scr-title">Newton's Second Law</div>
              <span class="scr-eq">F = m · a</span>
            </div>
            <div class="playline-box">
              <div class="playline">
                <div class="played"></div>
                <div class="playhead"></div>
                <div class="g-mark" style="left: 22%; width: 13%;"></div>
                <div class="g-mark" style="left: 60%; width: 16%;"></div>
              </div>
            </div>
          </div>
          <div class="cbar">
            <span class="s1"></span><span class="s2"></span><span class="s3"></span><span class="s4"></span>
          </div>
          <div class="stage-bar">
            <span><b style="color:var(--accent)">●</b> Key &nbsp; <b style="color:var(--gold)">●</b> Def &nbsp; <b style="color:var(--pink)">●</b> Example</span>
            <div class="stage-btns">
              <span class="mini-btn">Got it</span>
              <span class="mini-btn">Lost</span>
              <span class="mini-btn">Park doubt</span>
            </div>
          </div>
        </div>
        <div class="float-stuck">
          <strong>Stuck Detector · 2 rewinds</strong>
          <span>"Want an easier explanation or a 1-min basics check?"</span>
        </div>
      </div>
    </section>

    <section class="metrics">
      <div class="metric reveal"><strong>1 tap</strong><span>Exam date check when a lecture opens</span></div>
      <div class="metric reveal d1"><strong>4 layers</strong><span>Automatic YouTube caption reading</span></div>
      <div class="metric reveal d2"><strong>2 rewinds</strong><span>Live Stuck Detector pops up</span></div>
      <div class="metric reveal d3"><strong>1 page</strong><span>Printable Exam Night Sheet</span></div>
    </section>

    <section id="features">
      <div class="sec-head reveal">
        <h2>Motion that explains the product in 5 seconds</h2>
        <p>Every animation is GPU-composited (<code>transform</code> + <code>opacity</code>), respects <code>prefers-reduced-motion</code>, and stays calm enough for real studying.</p>
      </div>
      <div class="feat-grid">
        <article class="feat reveal"><span class="tag t1">Phase 1</span><h3>Golden Playline Marks</h3><p>Subtle pulsing gold ★ markers sit directly on YouTube's scrub bar for exam-matched concepts.</p></article>
        <article class="feat reveal d1"><span class="tag t1">Phase 1</span><h3>Upload PDF / TXT Notes</h3><p>Drop your own class notes right under Ask so the tutor cites both video timestamps and your notes.</p></article>
        <article class="feat reveal d2"><span class="tag t2">Phase 2</span><h3>End-of-Video MCQ Quiz</h3><p>Automatically launches a short quiz when the lecture finishes and saves misses to your sheet.</p></article>
        <article class="feat reveal d3"><span class="tag t3">Phase 3</span><h3>Capture Board &amp; Explain</h3><p>Explains paused slides and formulas in easy words (English or Hinglish) plus interactive formula graphs.</p></article>
      </div>
    </section>

    <footer>
      <div>© 2026 <strong>Built by team PIXEL TITANS (Mayank Manrow)</strong>. All rights reserved.</div>
      <div><a href="/dashboard" style="color:inherit;text-decoration:none;margin-right:14px;">Dashboard</a><a href="/privacy" style="color:inherit;text-decoration:none;margin-right:14px;">Privacy Policy</a><a href="/download/extension" style="color:inherit;text-decoration:none;">Download ZIP</a></div>
    </footer>
  </main>

  <script>
    const obs = new IntersectionObserver((entries) => {
      for (const e of entries) {
        if (e.isIntersecting) e.target.classList.add("in");
      }
    }, { threshold: 0.14 });
    document.querySelectorAll(".reveal").forEach((el) => obs.observe(el));

    const themeBtn = document.getElementById("theme-btn");
    themeBtn.addEventListener("click", () => {
      const dark = document.documentElement.getAttribute("data-theme") === "dark";
      document.documentElement.setAttribute("data-theme", dark ? "light" : "dark");
      themeBtn.textContent = dark ? "☾ Dark" : "☀ Light";
    });

    document.getElementById("replay-btn").addEventListener("click", () => {
      window.scrollTo({ top: 0, behavior: "smooth" });
      document.querySelectorAll(".played, .playhead, .cbar span, .float-stuck, .float-quiz, h1 em").forEach((el) => {
        el.style.animation = "none";
        void el.offsetHeight;
        el.style.animation = "";
      });
    });
  </script>
</body>
</html>
"""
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
