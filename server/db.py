"""SQLite database layer for LectureLens 2.0.

Tables match the specification:
  - lectures (video_id, title, transcript_json, duration, created_at)
  - topics   (id, video_id, title, start, end, type, exam_question, ...)
  - quizzes  (id, topic_id, question, options, answer, start, explanation)
  - marks    (id, device_id, video_id, second, kind, note, created_at)
  - exams    (device_id, date, level, syllabus, papers, updated_at)
Plus:
  - ai_cache (cache_key, response_json, source, created_at)
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

DEFAULT_DB_PATH = str(Path(__file__).resolve().parent / os.getenv("DB_PATH", "lecturelens.db"))


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_db_path() -> str:
    env_path = os.getenv("DB_PATH")
    if not env_path:
        return DEFAULT_DB_PATH
    p = Path(env_path)
    return str(p if p.is_absolute() else Path(__file__).resolve().parent / p)


@contextmanager
def connect(db_path: str | None = None) -> Iterator[sqlite3.Connection]:
    path = db_path or get_db_path()
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: str | None = None) -> None:
    with connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS lectures (
                video_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                transcript_json TEXT NOT NULL,
                duration INTEGER DEFAULT 0,
                channel TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS topics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                video_id TEXT NOT NULL,
                title TEXT NOT NULL,
                start INTEGER NOT NULL,
                end INTEGER NOT NULL,
                type TEXT NOT NULL DEFAULT 'key',
                exam_question TEXT DEFAULT '',
                summary TEXT DEFAULT '',
                definitions_json TEXT DEFAULT '[]',
                formulas_json TEXT DEFAULT '[]',
                priority TEXT DEFAULT 'medium',
                FOREIGN KEY (video_id) REFERENCES lectures(video_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS quizzes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic_id INTEGER NOT NULL,
                question TEXT NOT NULL,
                options TEXT NOT NULL,
                answer INTEGER NOT NULL,
                start INTEGER NOT NULL DEFAULT 0,
                explanation TEXT DEFAULT '',
                FOREIGN KEY (topic_id) REFERENCES topics(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS marks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id TEXT NOT NULL,
                video_id TEXT NOT NULL,
                second INTEGER NOT NULL,
                kind TEXT NOT NULL CHECK (kind IN ('lost', 'got', 'wrong', 'doubt')),
                note TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS exams (
                device_id TEXT PRIMARY KEY,
                date TEXT DEFAULT '',
                level TEXT DEFAULT 'Intermediate',
                syllabus TEXT DEFAULT '',
                papers TEXT DEFAULT '',
                auto_skip INTEGER DEFAULT 1,
                language TEXT DEFAULT 'English',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS ai_cache (
                cache_key TEXT PRIMARY KEY,
                response_json TEXT NOT NULL,
                source TEXT DEFAULT 'ai',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                device_id TEXT NOT NULL,
                video_id TEXT NOT NULL DEFAULT '',
                filename TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL DEFAULT '',
                password_hash TEXT NOT NULL,
                salt TEXT NOT NULL,
                plan TEXT NOT NULL DEFAULT 'free' CHECK (plan IN ('free', 'pro')),
                payment_ref TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS exam_packs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                course_code TEXT NOT NULL,
                title TEXT NOT NULL,
                branch TEXT NOT NULL DEFAULT 'CSE',
                semester TEXT NOT NULL DEFAULT 'Sem 1',
                description TEXT DEFAULT '',
                items_json TEXT DEFAULT '[]',
                verified INTEGER NOT NULL DEFAULT 0,
                verified_by TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS confusion_opt_in (
                device_id TEXT PRIMARY KEY,
                opt_in INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                action TEXT NOT NULL,
                target TEXT NOT NULL DEFAULT '',
                detail TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_topics_video ON topics(video_id);
            CREATE INDEX IF NOT EXISTS idx_quizzes_topic ON quizzes(topic_id);
            CREATE INDEX IF NOT EXISTS idx_marks_device_video ON marks(device_id, video_id);
            CREATE INDEX IF NOT EXISTS idx_marks_video ON marks(video_id);
            CREATE INDEX IF NOT EXISTS idx_marks_kind ON marks(kind);
            CREATE INDEX IF NOT EXISTS idx_notes_device_video ON notes(device_id, video_id);
            CREATE INDEX IF NOT EXISTS idx_users_plan ON users(plan);
            CREATE INDEX IF NOT EXISTS idx_packs_branch ON exam_packs(branch);
            CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at DESC);
            """
        )


def _row_to_topic(row: sqlite3.Row) -> dict[str, Any]:
    def _safe_list(val: Any) -> list[str]:
        if isinstance(val, list):
            return val
        try:
            parsed = json.loads(val or "[]")
            return parsed if isinstance(parsed, list) else []
        except Exception:
            return []

    return {
        "id": row["id"],
        "video_id": row["video_id"],
        "title": row["title"],
        "start": int(row["start"]),
        "end": int(row["end"]),
        "type": row["type"] if row["type"] in ("key", "definition", "example") else "key",
        "exam_question": row["exam_question"] or "",
        "summary": row["summary"] or "",
        "definitions": _safe_list(row["definitions_json"]),
        "formulas": _safe_list(row["formulas_json"]),
        "priority": row["priority"] if row["priority"] in ("high", "medium", "low") else "medium",
    }


def _row_to_quiz(row: sqlite3.Row) -> dict[str, Any]:
    try:
        options = json.loads(row["options"] or "[]")
    except Exception:
        options = []
    return {
        "id": row["id"],
        "topic_id": row["topic_id"],
        "question": row["question"],
        "options": options if isinstance(options, list) else [],
        "answer": int(row["answer"]),
        "start": int(row["start"]),
        "explanation": row["explanation"] or "",
    }


def save_lecture(
    video_id: str,
    title: str,
    transcript: list[dict[str, Any]],
    duration: int = 0,
    channel: str = "",
    db_path: str | None = None,
) -> dict[str, Any]:
    clean_transcript = []
    for seg in transcript:
        if not isinstance(seg, dict):
            continue
        text = str(seg.get("text", "")).strip()
        if not text:
            continue
        start = max(0, int(float(seg.get("start", 0))))
        seg_dur = max(0.0, float(seg.get("duration", 0)))
        clean_transcript.append({"start": start, "duration": round(seg_dur, 2), "text": text})

    if not duration and clean_transcript:
        last = clean_transcript[-1]
        duration = int(last["start"] + max(last.get("duration", 0), 5))

    with connect(db_path) as conn:
        existing = conn.execute("SELECT video_id FROM lectures WHERE video_id = ?", (video_id,)).fetchone()
        if existing:
            conn.execute(
                "UPDATE lectures SET title = ?, transcript_json = ?, duration = ?, channel = ? WHERE video_id = ?",
                (title, json.dumps(clean_transcript), duration, channel, video_id),
            )
        else:
            conn.execute(
                "INSERT INTO lectures (video_id, title, transcript_json, duration, channel, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (video_id, title, json.dumps(clean_transcript), duration, channel, _utc_now()),
            )
    return {
        "video_id": video_id,
        "title": title,
        "transcript": clean_transcript,
        "duration": duration,
        "channel": channel,
    }


def get_lecture(video_id: str, db_path: str | None = None) -> dict[str, Any] | None:
    with connect(db_path) as conn:
        row = conn.execute("SELECT * FROM lectures WHERE video_id = ?", (video_id,)).fetchone()
        if not row:
            return None
        try:
            transcript = json.loads(row["transcript_json"] or "[]")
        except Exception:
            transcript = []
        return {
            "video_id": row["video_id"],
            "title": row["title"],
            "transcript": transcript,
            "duration": int(row["duration"] or 0),
            "channel": row["channel"] or "",
            "created_at": row["created_at"],
        }


def list_lectures(device_id: str | None = None, db_path: str | None = None) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        rows = conn.execute("SELECT * FROM lectures ORDER BY created_at DESC").fetchall()
        results = []
        for row in rows:
            vid = row["video_id"]
            topic_count = conn.execute("SELECT COUNT(*) FROM topics WHERE video_id = ?", (vid,)).fetchone()[0]
            matched_count = conn.execute(
                "SELECT COUNT(*) FROM topics WHERE video_id = ? AND TRIM(COALESCE(exam_question, '')) != ''",
                (vid,),
            ).fetchone()[0]
            high_count = conn.execute(
                "SELECT COUNT(*) FROM topics WHERE video_id = ? AND priority = 'high'", (vid,)
            ).fetchone()[0]
            mark_counts = {"got": 0, "lost": 0, "wrong": 0, "doubt": 0}
            if device_id:
                m_rows = conn.execute(
                    "SELECT kind, COUNT(*) AS c FROM marks WHERE video_id = ? AND device_id = ? GROUP BY kind",
                    (vid, device_id),
                ).fetchall()
            else:
                m_rows = conn.execute(
                    "SELECT kind, COUNT(*) AS c FROM marks WHERE video_id = ? GROUP BY kind", (vid,)
                ).fetchall()
            for mr in m_rows:
                if mr["kind"] in mark_counts:
                    mark_counts[mr["kind"]] = int(mr["c"])
            try:
                seg_count = len(json.loads(row["transcript_json"] or "[]"))
            except Exception:
                seg_count = 0
            results.append(
                {
                    "video_id": vid,
                    "title": row["title"],
                    "duration": int(row["duration"] or 0),
                    "channel": row["channel"] or "",
                    "created_at": row["created_at"],
                    "segment_count": seg_count,
                    "topic_count": int(topic_count),
                    "exam_matched_count": int(matched_count),
                    "high_priority_count": int(high_count),
                    "marks": mark_counts,
                }
            )
        return results


def delete_lecture(video_id: str, db_path: str | None = None) -> bool:
    with connect(db_path) as conn:
        cur = conn.execute("DELETE FROM lectures WHERE video_id = ?", (video_id,))
        conn.execute("DELETE FROM marks WHERE video_id = ?", (video_id,))
        conn.execute("DELETE FROM ai_cache WHERE cache_key LIKE ?", (f"%{video_id}%",))
        return cur.rowcount > 0


def replace_topics(video_id: str, topics: list[dict[str, Any]], db_path: str | None = None) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        conn.execute("DELETE FROM topics WHERE video_id = ?", (video_id,))
        for t in topics:
            t_type = t.get("type", "key")
            if t_type not in ("key", "definition", "example"):
                t_type = "key"
            prio = t.get("priority", "medium")
            if prio not in ("high", "medium", "low"):
                prio = "medium"
            start = max(0, int(t.get("start", 0)))
            end = max(start + 1, int(t.get("end", start + 30)))
            conn.execute(
                """
                INSERT INTO topics (video_id, title, start, end, type, exam_question, summary, definitions_json, formulas_json, priority)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    video_id,
                    str(t.get("title", "Lecture Section"))[:140],
                    start,
                    end,
                    t_type,
                    str(t.get("exam_question", "")),
                    str(t.get("summary", "")),
                    json.dumps(t.get("definitions", []) if isinstance(t.get("definitions"), list) else []),
                    json.dumps(t.get("formulas", []) if isinstance(t.get("formulas"), list) else []),
                    prio,
                ),
            )
        rows = conn.execute("SELECT * FROM topics WHERE video_id = ? ORDER BY start ASC", (video_id,)).fetchall()
        return [_row_to_topic(r) for r in rows]


def get_topics(video_id: str, db_path: str | None = None) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        rows = conn.execute("SELECT * FROM topics WHERE video_id = ? ORDER BY start ASC", (video_id,)).fetchall()
        return [_row_to_topic(r) for r in rows]


def get_topic(topic_id: int, db_path: str | None = None) -> dict[str, Any] | None:
    with connect(db_path) as conn:
        row = conn.execute("SELECT * FROM topics WHERE id = ?", (topic_id,)).fetchone()
        return _row_to_topic(row) if row else None


def update_topic_match(topic_id: int, exam_question: str, priority: str, db_path: str | None = None) -> None:
    if priority not in ("high", "medium", "low"):
        priority = "medium"
    with connect(db_path) as conn:
        conn.execute(
            "UPDATE topics SET exam_question = ?, priority = ? WHERE id = ?",
            (exam_question.strip(), priority, topic_id),
        )


def clear_video_matches(video_id: str, db_path: str | None = None) -> None:
    with connect(db_path) as conn:
        conn.execute("UPDATE topics SET exam_question = '' WHERE video_id = ?", (video_id,))


def save_quizzes(topic_id: int, questions: list[dict[str, Any]], replace: bool = True, db_path: str | None = None) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        if replace:
            conn.execute("DELETE FROM quizzes WHERE topic_id = ?", (topic_id,))
        inserted_ids = []
        for q in questions:
            opts = q.get("options", [])
            if not isinstance(opts, list) or len(opts) < 2:
                continue
            opts = [str(o) for o in opts[:4]]
            ans = int(q.get("answer", 0))
            if ans < 0 or ans >= len(opts):
                ans = 0
            cur = conn.execute(
                "INSERT INTO quizzes (topic_id, question, options, answer, start, explanation) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    topic_id,
                    str(q.get("question", "")).strip(),
                    json.dumps(opts),
                    ans,
                    max(0, int(q.get("start", 0))),
                    str(q.get("explanation", "")).strip(),
                ),
            )
            inserted_ids.append(cur.lastrowid)
        if replace:
            rows = conn.execute("SELECT * FROM quizzes WHERE topic_id = ? ORDER BY id ASC", (topic_id,)).fetchall()
        else:
            placeholders = ",".join("?" for _ in inserted_ids) or "0"
            rows = conn.execute(f"SELECT * FROM quizzes WHERE id IN ({placeholders}) ORDER BY id ASC", inserted_ids).fetchall()
        return [_row_to_quiz(r) for r in rows]


def get_quizzes(topic_id: int, db_path: str | None = None) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        rows = conn.execute("SELECT * FROM quizzes WHERE topic_id = ? ORDER BY id ASC", (topic_id,)).fetchall()
        return [_row_to_quiz(r) for r in rows]


def add_mark(
    device_id: str,
    video_id: str,
    second: int,
    kind: str,
    note: str = "",
    db_path: str | None = None,
) -> dict[str, Any]:
    if kind not in ("lost", "got", "wrong", "doubt"):
        raise ValueError(f"Invalid mark kind: {kind}")
    now = _utc_now()
    sec = max(0, int(second))
    with connect(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO marks (device_id, video_id, second, kind, note, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (device_id, video_id, sec, kind, note.strip()[:1000], now),
        )
        return {
            "id": cur.lastrowid,
            "device_id": device_id,
            "video_id": video_id,
            "second": sec,
            "kind": kind,
            "note": note.strip()[:1000],
            "created_at": now,
        }


def get_marks(
    device_id: str | None = None,
    video_id: str | None = None,
    kind: str | None = None,
    db_path: str | None = None,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if device_id:
        clauses.append("m.device_id = ?")
        params.append(device_id)
    if video_id:
        clauses.append("m.video_id = ?")
        params.append(video_id)
    if kind and kind in ("lost", "got", "wrong", "doubt"):
        clauses.append("m.kind = ?")
        params.append(kind)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"""
        SELECT m.*, COALESCE(l.title, m.video_id) AS lecture_title
        FROM marks m
        LEFT JOIN lectures l ON l.video_id = m.video_id
        {where}
        ORDER BY m.created_at DESC
    """
    with connect(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
        return [
            {
                "id": r["id"],
                "device_id": r["device_id"],
                "video_id": r["video_id"],
                "lecture_title": r["lecture_title"],
                "second": int(r["second"]),
                "kind": r["kind"],
                "note": r["note"] or "",
                "created_at": r["created_at"],
            }
            for r in rows
        ]


def delete_mark(mark_id: int, db_path: str | None = None) -> bool:
    with connect(db_path) as conn:
        cur = conn.execute("DELETE FROM marks WHERE id = ?", (mark_id,))
        return cur.rowcount > 0


def save_exam_profile(
    device_id: str,
    date: str,
    level: str,
    syllabus: str,
    papers: str,
    auto_skip: bool = True,
    language: str = "English",
    db_path: str | None = None,
) -> dict[str, Any]:
    now = _utc_now()
    lang = "Hinglish" if language.lower().startswith("hing") else "English"
    with connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO exams (device_id, date, level, syllabus, papers, auto_skip, language, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(device_id) DO UPDATE SET
                date = excluded.date,
                level = excluded.level,
                syllabus = excluded.syllabus,
                papers = excluded.papers,
                auto_skip = excluded.auto_skip,
                language = excluded.language,
                updated_at = excluded.updated_at
            """,
            (device_id, date, level, syllabus, papers, 1 if auto_skip else 0, lang, now),
        )
    return {
        "device_id": device_id,
        "date": date,
        "level": level,
        "syllabus": syllabus,
        "papers": papers,
        "auto_skip": auto_skip,
        "language": lang,
        "updated_at": now,
    }


def get_exam_profile(device_id: str, db_path: str | None = None) -> dict[str, Any]:
    with connect(db_path) as conn:
        row = conn.execute("SELECT * FROM exams WHERE device_id = ?", (device_id,)).fetchone()
        if not row:
            return {
                "device_id": device_id,
                "date": "",
                "level": "Intermediate",
                "syllabus": "",
                "papers": "",
                "auto_skip": True,
                "language": "English",
                "updated_at": "",
            }
        return {
            "device_id": row["device_id"],
            "date": row["date"] or "",
            "level": row["level"] or "Intermediate",
            "syllabus": row["syllabus"] or "",
            "papers": row["papers"] or "",
            "auto_skip": bool(row["auto_skip"]),
            "language": row["language"] or "English",
            "updated_at": row["updated_at"] or "",
        }


def search_lectures(query: str, limit: int = 30, db_path: str | None = None) -> list[dict[str, Any]]:
    q = query.strip().lower()
    if not q:
        return []
    tokens = [t for t in re.split(r"\W+", q) if len(t) >= 2]
    if not tokens:
        tokens = [q]
    matches: list[dict[str, Any]] = []
    with connect(db_path) as conn:
        rows = conn.execute("SELECT video_id, title, transcript_json FROM lectures ORDER BY created_at DESC").fetchall()
        for row in rows:
            vid = row["video_id"]
            title = row["title"]
            try:
                transcript = json.loads(row["transcript_json"] or "[]")
            except Exception:
                continue
            for seg in transcript:
                text = str(seg.get("text", ""))
                lower = text.lower()
                if q in lower:
                    score = 10
                else:
                    hits = sum(1 for t in tokens if t in lower)
                    if hits == 0:
                        continue
                    score = hits
                sec = int(float(seg.get("start", 0)))
                matches.append(
                    {
                        "video_id": vid,
                        "title": title,
                        "second": sec,
                        "snippet": text[:220],
                        "score": score,
                        "url": f"https://www.youtube.com/watch?v={vid}&t={sec}s",
                    }
                )
    matches.sort(key=lambda m: (-m["score"], m["second"]))
    return matches[:limit]


def get_cache(cache_key: str, db_path: str | None = None) -> tuple[dict[str, Any], str] | None:
    with connect(db_path) as conn:
        row = conn.execute("SELECT response_json, source FROM ai_cache WHERE cache_key = ?", (cache_key,)).fetchone()
        if not row:
            return None
        try:
            return json.loads(row["response_json"]), row["source"]
        except Exception:
            return None


def set_cache(cache_key: str, data: dict[str, Any], source: str, db_path: str | None = None) -> None:
    with connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO ai_cache (cache_key, response_json, source, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(cache_key) DO UPDATE SET
                response_json = excluded.response_json,
                source = excluded.source,
                created_at = excluded.created_at
            """,
            (cache_key, json.dumps(data), source, _utc_now()),
        )


def save_note(
    device_id: str,
    filename: str,
    content: str,
    video_id: str = "",
    db_path: str | None = None,
) -> dict[str, Any]:
    now = _utc_now()
    clean_name = filename.strip()[:160] or "Study Notes"
    clean_content = content.strip()[:50000]
    with connect(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO notes (device_id, video_id, filename, content, created_at) VALUES (?, ?, ?, ?, ?)",
            (device_id, video_id, clean_name, clean_content, now),
        )
        return {
            "id": cur.lastrowid,
            "device_id": device_id,
            "video_id": video_id,
            "filename": clean_name,
            "preview": clean_content[:180],
            "char_count": len(clean_content),
            "created_at": now,
        }


def get_notes(
    device_id: str | None = None,
    video_id: str | None = None,
    db_path: str | None = None,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if device_id:
        clauses.append("device_id = ?")
        params.append(device_id)
    if video_id is not None and video_id != "":
        clauses.append("(video_id = ? OR video_id = '')")
        params.append(video_id)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with connect(db_path) as conn:
        rows = conn.execute(f"SELECT * FROM notes {where} ORDER BY created_at DESC", params).fetchall()
        return [
            {
                "id": r["id"],
                "device_id": r["device_id"],
                "video_id": r["video_id"],
                "filename": r["filename"],
                "content": r["content"],
                "preview": (r["content"] or "")[:180],
                "char_count": len(r["content"] or ""),
                "created_at": r["created_at"],
            }
            for r in rows
        ]


def delete_note(note_id: int, db_path: str | None = None) -> bool:
    with connect(db_path) as conn:
        cur = conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
        return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Update 4: Users & Billing helpers
# ---------------------------------------------------------------------------
def create_user(
    email: str,
    password_hash: str,
    salt: str,
    name: str = "",
    db_path: str | None = None,
) -> dict[str, Any] | None:
    clean_email = email.strip().lower()
    now = _utc_now()
    with connect(db_path) as conn:
        try:
            cur = conn.execute(
                "INSERT INTO users (email, name, password_hash, salt, plan, payment_ref, created_at) VALUES (?, ?, ?, ?, 'free', '', ?)",
                (clean_email, name.strip()[:80], password_hash, salt, now),
            )
            return {
                "id": cur.lastrowid,
                "email": clean_email,
                "name": name.strip()[:80],
                "plan": "free",
                "payment_ref": "",
                "created_at": now,
            }
        except sqlite3.IntegrityError:
            return None


def get_user_by_email(email: str, db_path: str | None = None) -> dict[str, Any] | None:
    with connect(db_path) as conn:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (email.strip().lower(),)).fetchone()
        return dict(row) if row else None


def get_user_by_id(user_id: int, db_path: str | None = None) -> dict[str, Any] | None:
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT id, email, name, plan, payment_ref, created_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        return dict(row) if row else None


def set_user_plan(
    user_id: int,
    plan: str,
    payment_ref: str = "",
    db_path: str | None = None,
) -> dict[str, Any] | None:
    if plan not in ("free", "pro"):
        raise ValueError("Invalid plan")
    with connect(db_path) as conn:
        conn.execute(
            "UPDATE users SET plan = ?, payment_ref = ? WHERE id = ?",
            (plan, payment_ref[:160], user_id),
        )
        row = conn.execute(
            "SELECT id, email, name, plan, payment_ref, created_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        return dict(row) if row else None


# ---------------------------------------------------------------------------
# Update 4: PEC Exam Packs helpers
# ---------------------------------------------------------------------------
_DEFAULT_PEC_PACKS: list[dict[str, Any]] = [
    {
        "course_code": "CS101",
        "title": "Programming & Problem Solving (C/Python)",
        "branch": "CSE",
        "semester": "Sem 1",
        "description": "High-yield recursion, pointers, arrays, and time-complexity lectures mapped to end-sem style questions. Replace links with senior-picked videos.",
        "items": [
            {"topic": "Pointers & Memory Layout", "url": "https://www.youtube.com/results?search_query=pointers+in+c+lecture", "tag": "PYQ High"},
            {"topic": "Recursion & Call Stack", "url": "https://www.youtube.com/results?search_query=recursion+call+stack+explained", "tag": "Mid-Sem"},
            {"topic": "Sorting & Time Complexity", "url": "https://www.youtube.com/results?search_query=time+complexity+sorting+lecture", "tag": "End-Sem"},
        ],
        "verified": 0,
        "verified_by": "Template — ready for senior verification",
    },
    {
        "course_code": "MA101",
        "title": "Engineering Mathematics I (Calculus & Matrices)",
        "branch": "All Branches",
        "semester": "Sem 1",
        "description": "Eigenvalues, Taylor series, partial derivatives, and multiple integrals — structured for fast revision.",
        "items": [
            {"topic": "Eigenvalues & Cayley-Hamilton", "url": "https://www.youtube.com/results?search_query=cayley+hamilton+theorem+engineering+maths", "tag": "PYQ High"},
            {"topic": "Taylor & Maclaurin Series", "url": "https://www.youtube.com/results?search_query=taylor+series+engineering+mathematics", "tag": "Mid-Sem"},
            {"topic": "Jacobian & Double Integrals", "url": "https://www.youtube.com/results?search_query=double+integrals+change+of+order", "tag": "End-Sem"},
        ],
        "verified": 0,
        "verified_by": "Template — ready for senior verification",
    },
    {
        "course_code": "PH101",
        "title": "Engineering Physics (Optics & Quantum Basics)",
        "branch": "All Branches",
        "semester": "Sem 1",
        "description": "Interference, diffraction, Schrödinger equation, and laser fundamentals curated for PEC first-year revision.",
        "items": [
            {"topic": "Michelson Interferometer & Thin Films", "url": "https://www.youtube.com/results?search_query=thin+film+interference+engineering+physics", "tag": "PYQ High"},
            {"topic": "1D Infinite Potential Well", "url": "https://www.youtube.com/results?search_query=particle+in+a+box+schrodinger+equation", "tag": "Derivation"},
            {"topic": "He-Ne & Ruby Laser", "url": "https://www.youtube.com/results?search_query=he+ne+laser+working+engineering+physics", "tag": "Short Note"},
        ],
        "verified": 0,
        "verified_by": "Template — ready for senior verification",
    },
]


def _row_to_pack(row: sqlite3.Row) -> dict[str, Any]:
    try:
        items = json.loads(row["items_json"] or "[]")
    except Exception:
        items = []
    return {
        "id": row["id"],
        "course_code": row["course_code"],
        "title": row["title"],
        "branch": row["branch"],
        "semester": row["semester"],
        "description": row["description"] or "",
        "items": items if isinstance(items, list) else [],
        "verified": bool(row["verified"]),
        "verified_by": row["verified_by"] or "",
        "created_at": row["created_at"],
    }


def ensure_default_packs(db_path: str | None = None) -> None:
    now = _utc_now()
    with connect(db_path) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM exam_packs").fetchone()[0]
        if cnt == 0:
            for p in _DEFAULT_PEC_PACKS:
                conn.execute(
                    "INSERT INTO exam_packs (course_code, title, branch, semester, description, items_json, verified, verified_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        p["course_code"],
                        p["title"],
                        p["branch"],
                        p["semester"],
                        p["description"],
                        json.dumps(p["items"]),
                        p["verified"],
                        p["verified_by"],
                        now,
                    ),
                )


def list_packs(branch: str = "", semester: str = "", db_path: str | None = None) -> list[dict[str, Any]]:
    ensure_default_packs(db_path)
    clauses: list[str] = []
    params: list[Any] = []
    if branch:
        clauses.append("(LOWER(branch) = LOWER(?) OR branch = 'All Branches')")
        params.append(branch)
    if semester:
        clauses.append("LOWER(semester) = LOWER(?)")
        params.append(semester)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with connect(db_path) as conn:
        rows = conn.execute(f"SELECT * FROM exam_packs {where} ORDER BY verified DESC, id ASC", params).fetchall()
        return [_row_to_pack(r) for r in rows]


def create_pack(
    course_code: str,
    title: str,
    branch: str = "CSE",
    semester: str = "Sem 1",
    description: str = "",
    items: list[dict[str, str]] | None = None,
    db_path: str | None = None,
) -> dict[str, Any]:
    now = _utc_now()
    clean_items = [
        {"topic": str(it.get("topic", "")).strip()[:160], "url": str(it.get("url", "")).strip()[:400], "tag": str(it.get("tag", "Topic")).strip()[:40]}
        for it in (items or [])
        if str(it.get("topic", "")).strip()
    ]
    with connect(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO exam_packs (course_code, title, branch, semester, description, items_json, verified, verified_by, created_at) VALUES (?, ?, ?, ?, ?, ?, 0, 'Pending senior review', ?)",
            (course_code.strip().upper()[:24], title.strip()[:160], branch.strip()[:40], semester.strip()[:24], description.strip()[:600], json.dumps(clean_items), now),
        )
        row = conn.execute("SELECT * FROM exam_packs WHERE id = ?", (cur.lastrowid,)).fetchone()
        return _row_to_pack(row)


def verify_pack(pack_id: int, verified_by: str, db_path: str | None = None) -> dict[str, Any] | None:
    with connect(db_path) as conn:
        conn.execute(
            "UPDATE exam_packs SET verified = 1, verified_by = ? WHERE id = ?",
            (verified_by.strip()[:80] or "PEC Senior", pack_id),
        )
        row = conn.execute("SELECT * FROM exam_packs WHERE id = ?", (pack_id,)).fetchone()
        return _row_to_pack(row) if row else None


def delete_pack(pack_id: int, db_path: str | None = None) -> bool:
    with connect(db_path) as conn:
        cur = conn.execute("DELETE FROM exam_packs WHERE id = ?", (pack_id,))
        return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Update 4: Anonymous opt-in Batch Confusion Map helpers
# ---------------------------------------------------------------------------
def set_confusion_opt_in(device_id: str, opt_in: bool, db_path: str | None = None) -> dict[str, Any]:
    now = _utc_now()
    with connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO confusion_opt_in (device_id, opt_in, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(device_id) DO UPDATE SET opt_in = excluded.opt_in, updated_at = excluded.updated_at
            """,
            (device_id, 1 if opt_in else 0, now),
        )
    return {"device_id": device_id, "opt_in": bool(opt_in), "updated_at": now}


def get_confusion_opt_in(device_id: str, db_path: str | None = None) -> bool:
    with connect(db_path) as conn:
        row = conn.execute("SELECT opt_in FROM confusion_opt_in WHERE device_id = ?", (device_id,)).fetchone()
        return bool(row["opt_in"]) if row else False


def get_confusion_heatmap(video_id: str, bucket_seconds: int = 30, db_path: str | None = None) -> dict[str, Any]:
    """Return strictly anonymous aggregated confusion counts across opted-in devices."""
    bsize = max(10, min(120, int(bucket_seconds or 30)))
    with connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT m.second, m.kind, m.device_id
            FROM marks m
            INNER JOIN confusion_opt_in c ON c.device_id = m.device_id
            WHERE m.video_id = ? AND c.opt_in = 1 AND m.kind IN ('lost', 'wrong', 'doubt')
            ORDER BY m.second ASC
            """,
            (video_id,),
        ).fetchall()

    buckets: dict[int, dict[str, Any]] = {}
    contributors: set[str] = set()
    for r in rows:
        contributors.add(r["device_id"])
        start = (int(r["second"]) // bsize) * bsize
        entry = buckets.setdefault(start, {"start": start, "end": start + bsize, "count": 0, "lost": 0, "wrong": 0, "doubt": 0})
        entry["count"] += 1
        entry[r["kind"]] += 1

    ordered = sorted(buckets.values(), key=lambda x: x["start"])
    return {
        "video_id": video_id,
        "bucket_seconds": bsize,
        "anonymous": True,
        "opt_in_contributors": len(contributors),
        "total_signals": sum(b["count"] for b in ordered),
        "buckets": ordered,
    }


# ---------------------------------------------------------------------------
# Admin Console & Audit Log helpers
# ---------------------------------------------------------------------------
def list_users(q: str = "", plan: str = "", db_path: str | None = None) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if q.strip():
        like = f"%{q.strip().lower()}%"
        clauses.append("(LOWER(email) LIKE ? OR LOWER(name) LIKE ? OR LOWER(payment_ref) LIKE ?)")
        params.extend([like, like, like])
    if plan in ("free", "pro"):
        clauses.append("plan = ?")
        params.append(plan)
    elif plan == "pending":
        clauses.append("payment_ref LIKE 'upi-pending:%'")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with connect(db_path) as conn:
        rows = conn.execute(
            f"SELECT id, email, name, plan, payment_ref, created_at FROM users {where} ORDER BY created_at DESC",
            params,
        ).fetchall()
        return [dict(r) for r in rows]


def delete_user(user_id: int, db_path: str | None = None) -> bool:
    with connect(db_path) as conn:
        cur = conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        return cur.rowcount > 0


def log_admin_action(action: str, target: str = "", detail: str = "", db_path: str | None = None) -> None:
    with connect(db_path) as conn:
        conn.execute(
            "INSERT INTO audit_logs (action, target, detail, created_at) VALUES (?, ?, ?, ?)",
            (action[:60], target[:160], detail[:300], _utc_now()),
        )


def list_admin_logs(limit: int = 50, db_path: str | None = None) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        rows = conn.execute(
            "SELECT id, action, target, detail, created_at FROM audit_logs ORDER BY id DESC LIMIT ?",
            (max(1, min(200, int(limit))),),
        ).fetchall()
        return [dict(r) for r in rows]


def get_admin_stats(db_path: str | None = None) -> dict[str, Any]:
    with connect(db_path) as conn:
        return {
            "users_total": conn.execute("SELECT COUNT(*) FROM users").fetchone()[0],
            "users_pro": conn.execute("SELECT COUNT(*) FROM users WHERE plan = 'pro'").fetchone()[0],
            "users_pending_upi": conn.execute("SELECT COUNT(*) FROM users WHERE payment_ref LIKE 'upi-pending:%'").fetchone()[0],
            "lectures_total": conn.execute("SELECT COUNT(*) FROM lectures").fetchone()[0],
            "topics_total": conn.execute("SELECT COUNT(*) FROM topics").fetchone()[0],
            "marks_total": conn.execute("SELECT COUNT(*) FROM marks").fetchone()[0],
            "notes_total": conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0],
            "cache_entries": conn.execute("SELECT COUNT(*) FROM ai_cache").fetchone()[0],
            "packs_total": conn.execute("SELECT COUNT(*) FROM exam_packs").fetchone()[0],
            "packs_verified": conn.execute("SELECT COUNT(*) FROM exam_packs WHERE verified = 1").fetchone()[0],
            "confusion_opt_ins": conn.execute("SELECT COUNT(*) FROM confusion_opt_in WHERE opt_in = 1").fetchone()[0],
        }
