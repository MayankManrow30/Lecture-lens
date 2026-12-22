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
from fastapi import FastAPI, HTTPException, Query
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
    cache_key = f"ask:{payload.video_id}:{_hash_key(payload.language, payload.question.lower().strip())}"
    cached = db.get_cache(cache_key)
    if cached:
        data, source = cached
        return {**data, "source": source, "cached": True}
    data, source = ai.answer_doubt(
        question=payload.question,
        transcript=lecture["transcript"],
        language=payload.language,
        title=lecture["title"],
    )
    db.set_cache(cache_key, data, source)
    return {**data, "source": source, "cached": False}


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
    data, source = ai.read_board_image(payload.image, context=ctx)
    return {**data, "second": payload.second, "source": source}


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
