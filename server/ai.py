"""AI orchestration layer for LectureLens 2.0.

Priority order:
  1. Google Gemini (google-genai Interactions API, default model: gemini-4-hydrogen)
  2. Groq backup (OpenAI-compatible REST API via httpx)
  3. Safe deterministic transcript-based fallback (when keys are absent or providers fail)

Every response is parsed and validated safely so malformed AI output NEVER crashes the server.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Callable

import httpx

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"

STOPWORDS = {
    "the", "and", "for", "that", "this", "with", "from", "your", "have", "what",
    "when", "where", "which", "about", "into", "over", "then", "than", "also",
    "just", "like", "very", "more", "some", "such", "only", "does", "done",
    "will", "would", "could", "should", "been", "being", "they", "them", "their",
    "there", "here", "make", "made", "know", "need", "want", "tell", "give",
    "explain", "video", "lecture", "please", "mean", "means", "how", "why", "are",
    "was", "were", "can", "you", "our", "its", "not", "but", "all", "any", "per",
}


def load_prompt(name: str, **vars: str) -> str:
    path = PROMPTS_DIR / f"{name}.txt"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    for k, v in vars.items():
        text = text.replace("{{" + k + "}}", str(v))
    return text


def format_timestamp(seconds: int) -> str:
    s = max(0, int(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{sec:02d}"
    return f"{m}:{sec:02d}"


def format_transcript(transcript: list[dict[str, Any]], max_chars: int = 24000) -> str:
    lines = []
    total = 0
    for seg in transcript:
        sec = int(float(seg.get("start", 0)))
        txt = str(seg.get("text", "")).strip()
        if not txt:
            continue
        line = f"[{sec}s | {format_timestamp(sec)}] {txt}"
        if total + len(line) > max_chars:
            lines.append("... (transcript truncated to fit prompt budget)")
            break
        lines.append(line)
        total += len(line) + 1
    return "\n".join(lines)


def safe_parse_json(raw: str) -> dict[str, Any] | None:
    """Extract and parse a JSON object from potentially noisy LLM output."""
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    # Remove markdown fences if present
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        pass
    # Find first { ... } block
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(cleaned[start : end + 1])
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            return None
    return None


def _call_gemini(prompt_text: str, image_b64: str | None = None, mime_type: str = "image/jpeg") -> str:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY not configured")
    primary = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
    candidates = list(dict.fromkeys([primary, "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]))

    from google import genai  # lazy import keeps tests fast

    client = genai.Client(api_key=api_key, http_options={"timeout": 20_000})
    if image_b64:
        inp: Any = [
            {"type": "text", "text": prompt_text},
            {"type": "image", "data": image_b64, "mime_type": mime_type},
        ]
    else:
        inp = prompt_text

    last_err: Exception | None = None
    for model in candidates:
        try:
            interaction = client.interactions.create(
                model=model,
                input=inp,
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                },
            )
            text = interaction.output_text or ""
            if text.strip():
                return text
        except Exception as exc:
            last_err = exc
            continue
    raise last_err or RuntimeError("All Gemini fallback models failed")


def _call_groq(prompt_text: str) -> str:
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GROQ_API_KEY not configured")
    primary = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip() or "openai/gpt-oss-120b"
    candidates = list(dict.fromkeys([primary, "openai/gpt-oss-120b", "openai/gpt-oss-20b"]))

    last_err: Exception | None = None
    with httpx.Client(timeout=25.0) as client:
        for model in candidates:
            try:
                resp = client.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": model,
                        "messages": [
                            {"role": "system", "content": "Return ONLY a valid JSON object matching the requested schema."},
                            {"role": "user", "content": prompt_text},
                        ],
                        "temperature": 0.2,
                        "response_format": {"type": "json_object"},
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                return str(data["choices"][0]["message"]["content"])
            except Exception as exc:
                last_err = exc
                continue
    raise last_err or RuntimeError("All Groq fallback models failed")


def run_ai_json(
    prompt_text: str,
    fallback_fn: Callable[[], dict[str, Any]],
    image_b64: str | None = None,
    mime_type: str = "image/jpeg",
    validator: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], str]:
    """Call Gemini -> Groq backup -> fallback. Never raises on bad AI output."""
    errors: list[str] = []

    if os.getenv("GEMINI_API_KEY", "").strip():
        try:
            raw = _call_gemini(prompt_text, image_b64=image_b64, mime_type=mime_type)
            parsed = safe_parse_json(raw)
            if parsed is not None:
                return (validator(parsed) if validator else parsed), "gemini"
            errors.append("Gemini returned invalid JSON")
        except Exception as exc:
            errors.append(f"Gemini error: {exc}")

    # Groq backup (text-only prompts)
    if not image_b64 and os.getenv("GROQ_API_KEY", "").strip():
        try:
            raw = _call_groq(prompt_text)
            parsed = safe_parse_json(raw)
            if parsed is not None:
                return (validator(parsed) if validator else parsed), "groq"
            errors.append("Groq returned invalid JSON")
        except Exception as exc:
            errors.append(f"Groq error: {exc}")

    allow_fallback = os.getenv("ALLOW_OFFLINE_FALLBACK", "true").lower() in ("1", "true", "yes")
    if not allow_fallback and errors:
        raise RuntimeError("; ".join(errors))

    data = fallback_fn()
    if errors:
        data["_warning"] = errors[0]
    return data, "offline-fallback"


def get_ai_status() -> dict[str, Any]:
    gemini_ready = bool(os.getenv("GEMINI_API_KEY", "").strip())
    groq_ready = bool(os.getenv("GROQ_API_KEY", "").strip())
    return {
        "gemini_configured": gemini_ready,
        "gemini_model": os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        "groq_configured": groq_ready,
        "groq_model": os.getenv("GROQ_MODEL", "openai/gpt-oss-120b"),
        "active_mode": "gemini" if gemini_ready else ("groq" if groq_ready else "offline-fallback"),
    }


def _keywords(text: str) -> set[str]:
    words = re.findall(r"[a-zA-Z0-9]{3,}", text.lower())
    return {w for w in words if w not in STOPWORDS}


def _chunk_text_slice(transcript: list[dict[str, Any]], start: int, end: int) -> list[dict[str, Any]]:
    sliced = [s for s in transcript if start <= int(float(s.get("start", 0))) <= end]
    return sliced if sliced else transcript[: min(12, len(transcript))]


def _classify_segment(text: str) -> str:
    low = text.lower()
    if any(k in low for k in ("defined as", "definition", "is called", "refers to", "means ", "what is ")):
        return "definition"
    if any(k in low for k in ("for example", "example", "let's solve", "suppose", "consider ", "calculate", "problem ")):
        return "example"
    return "key"


def _extract_title(text: str, idx: int) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9\s\-:]", " ", text).strip()
    words = [w for w in cleaned.split() if len(w) > 1][:6]
    if not words:
        return f"Topic {idx + 1}"
    return " ".join(words).capitalize()


def _extract_definitions(text: str) -> list[str]:
    out = []
    for sent in re.split(r"(?<=[.!?])\s+", text):
        if any(k in sent.lower() for k in ("is defined as", "means ", "is called", "refers to")):
            out.append(sent.strip()[:160])
    return out[:3]


def _extract_formulas(text: str) -> list[str]:
    formulas = []
    for m in re.finditer(r"([A-Za-z][A-Za-z0-9_\s]{0,16}=\s*[^.,;]{1,36})", text):
        cand = m.group(1).strip()
        if any(ch in cand for ch in "+-*/^0123456789()") or len(cand.split()) <= 5:
            formulas.append(cand)
    return list(dict.fromkeys(formulas))[:3]


# ---------------------------------------------------------------------------
# 1. Topics Generation
# ---------------------------------------------------------------------------
def generate_topics(title: str, transcript: list[dict[str, Any]], duration: int = 0) -> tuple[dict[str, Any], str]:
    prompt = (
        load_prompt("topics")
        + f"\n\nLecture title: {title}\nDuration (seconds): {duration}\n\nTranscript:\n{format_transcript(transcript)}"
    )

    def _validate(data: dict[str, Any]) -> dict[str, Any]:
        raw_topics = data.get("topics")
        if not isinstance(raw_topics, list) or not raw_topics:
            return _fallback()
        cleaned = []
        for idx, t in enumerate(raw_topics):
            if not isinstance(t, dict):
                continue
            start = max(0, int(float(t.get("start", 0))))
            end = max(start + 1, int(float(t.get("end", start + 60))))
            if duration and end > duration:
                end = max(start + 1, duration)
            ttype = str(t.get("type", "key")).lower()
            if ttype not in ("key", "definition", "example"):
                ttype = "key"
            prio = str(t.get("priority", "medium")).lower()
            if prio not in ("high", "medium", "low"):
                prio = "medium"
            cleaned.append(
                {
                    "title": str(t.get("title", f"Topic {idx + 1}")).strip()[:120] or f"Topic {idx + 1}",
                    "start": start,
                    "end": end,
                    "type": ttype,
                    "summary": str(t.get("summary", "")).strip()[:300],
                    "definitions": [str(x)[:160] for x in (t.get("definitions") or []) if isinstance(x, str)][:4],
                    "formulas": [str(x)[:120] for x in (t.get("formulas") or []) if isinstance(x, str)][:4],
                    "priority": prio,
                }
            )
        if not cleaned:
            return _fallback()
        cleaned.sort(key=lambda x: x["start"])
        return {"topics": cleaned}

    def _fallback() -> dict[str, Any]:
        if not transcript:
            return {
                "topics": [
                    {
                        "title": title[:60] or "Lecture Overview",
                        "start": 0,
                        "end": max(duration, 60),
                        "type": "key",
                        "summary": "Add a transcript or enable captions to split this lecture into topics.",
                        "definitions": [],
                        "formulas": [],
                        "priority": "medium",
                    }
                ]
            }
        count = min(max(3, len(transcript) // 4), 8)
        count = min(count, len(transcript))
        step = max(1, len(transcript) // count)
        topics = []
        for i in range(0, len(transcript), step):
            chunk = transcript[i : i + step]
            if not chunk:
                continue
            start = int(float(chunk[0].get("start", 0)))
            end_seg = chunk[-1]
            if i + step < len(transcript):
                end = int(float(transcript[i + step].get("start", start + 30)))
            else:
                end = max(duration, int(float(end_seg.get("start", 0)) + max(float(end_seg.get("duration", 10)), 10)))
            combined = " ".join(str(c.get("text", "")) for c in chunk)
            ttype = _classify_segment(combined)
            topics.append(
                {
                    "title": _extract_title(combined, len(topics)),
                    "start": start,
                    "end": max(start + 5, end),
                    "type": ttype,
                    "summary": combined[:180].strip() + ("..." if len(combined) > 180 else ""),
                    "definitions": _extract_definitions(combined),
                    "formulas": _extract_formulas(combined),
                    "priority": "high" if ttype in ("key", "definition") else "medium",
                }
            )
        return {"topics": topics[:10]}

    return run_ai_json(prompt, _fallback, validator=_validate)


# ---------------------------------------------------------------------------
# 2. Lecture Tutor
# ---------------------------------------------------------------------------
def answer_doubt(
    question: str,
    transcript: list[dict[str, Any]],
    language: str = "English",
    title: str = "",
    notes_text: str = "",
) -> tuple[dict[str, Any], str]:
    lang_label = "Hinglish" if language.lower().startswith("hing") else "Simple English"
    notes_block = f"\n\nStudent uploaded notes/material:\n{notes_text[:10000]}" if notes_text.strip() else ""
    prompt = (
        load_prompt("tutor", language=lang_label)
        + f"\n\nLecture title: {title}\nStudent question: {question}\n\nTranscript:\n{format_transcript(transcript)}{notes_block}"
    )

    def _validate(data: dict[str, Any]) -> dict[str, Any]:
        covered = bool(data.get("covered", False))
        from_notes = bool(data.get("from_notes", False))
        ts_list = []
        for t in (data.get("timestamps") or []):
            if isinstance(t, dict) and "second" in t:
                try:
                    ts_list.append({"second": max(0, int(float(t["second"]))), "label": str(t.get("label", "Jump to part"))[:80]})
                except Exception:
                    continue
        if covered and not ts_list and not from_notes:
            covered = False
        return {
            "answer": str(data.get("answer", "This lecture does not cover that topic.")).strip(),
            "covered": covered,
            "from_notes": from_notes,
            "timestamps": ts_list[:4],
            "language": lang_label,
        }

    def _fallback() -> dict[str, Any]:
        q_kw = _keywords(question)
        scored = []
        for seg in transcript:
            txt = str(seg.get("text", ""))
            seg_kw = _keywords(txt)
            overlap = len(q_kw & seg_kw)
            if overlap > 0:
                scored.append((overlap, int(float(seg.get("start", 0))), txt))
        scored.sort(key=lambda x: (-x[0], x[1]))
        if not scored and notes_text.strip():
            note_lines = [ln.strip() for ln in notes_text.splitlines() if ln.strip()]
            note_hits = []
            for ln in note_lines:
                ov = len(q_kw & _keywords(ln))
                if ov > 0:
                    note_hits.append((ov, ln))
            note_hits.sort(key=lambda x: -x[0])
            if note_hits:
                excerpt = " ".join(x[1] for x in note_hits[:2])[:280]
                return {
                    "answer": f"From your uploaded notes: \"{excerpt}\"",
                    "covered": True,
                    "from_notes": True,
                    "timestamps": [],
                    "language": lang_label,
                }
        if not scored:
            msg = (
                "Is lecture ke transcript ya uploaded notes mein yeh topic cover nahi hua hai. Kripya relevant sawal poochein."
                if lang_label == "Hinglish"
                else "This lecture (and your uploaded notes) do not cover that question."
            )
            return {"answer": msg, "covered": False, "from_notes": False, "timestamps": [], "language": lang_label}
        best = scored[:2]
        snippet = " ".join(s[2] for s in best)[:260]
        if lang_label == "Hinglish":
            answer = f"Is lecture ke mutabik ({format_timestamp(best[0][1])} par): \"{snippet}\" — exact part dekhne ke liye neeche timestamp par click karein."
        else:
            answer = f"According to this lecture (around {format_timestamp(best[0][1])}): \"{snippet}\" — click the timestamp below to replay the exact explanation."
        return {
            "answer": answer,
            "covered": True,
            "from_notes": False,
            "timestamps": [{"second": s[1], "label": s[2][:55]} for s in best],
            "language": lang_label,
        }

    return run_ai_json(prompt, _fallback, validator=_validate)


# ---------------------------------------------------------------------------
# 3. Checkpoint Quizzes & Mistake Replay
# ---------------------------------------------------------------------------
def generate_quiz(
    topic: dict[str, Any],
    transcript: list[dict[str, Any]],
    similar_to: str | None = None,
) -> tuple[dict[str, Any], str]:
    sliced = _chunk_text_slice(transcript, int(topic.get("start", 0)), int(topic.get("end", 120)))
    extra = f"\n\nGenerate 1 fresh SIMILAR question to re-test this missed question:\n{similar_to}" if similar_to else ""
    prompt = (
        load_prompt("quiz")
        + f"\n\nTopic: {topic.get('title', 'Topic')}\nSummary: {topic.get('summary', '')}{extra}\n\nTranscript slice:\n{format_transcript(sliced)}"
    )

    def _validate(data: dict[str, Any]) -> dict[str, Any]:
        raw_q = data.get("questions")
        if not isinstance(raw_q, list) or not raw_q:
            return _fallback()
        cleaned = []
        for q in raw_q[:3]:
            if not isinstance(q, dict):
                continue
            opts = q.get("options")
            if not isinstance(opts, list) or len(opts) < 2:
                continue
            opts = [str(o).strip()[:180] for o in opts[:4]]
            ans = int(q.get("answer", 0))
            if ans < 0 or ans >= len(opts):
                ans = 0
            cleaned.append(
                {
                    "question": str(q.get("question", "")).strip()[:280],
                    "options": opts,
                    "answer": ans,
                    "start": max(0, int(float(q.get("start", topic.get("start", 0))))),
                    "explanation": str(q.get("explanation", "")).strip()[:220],
                }
            )
        return {"questions": cleaned} if cleaned else _fallback()

    def _fallback() -> dict[str, Any]:
        base_start = int(topic.get("start", 0))
        title = str(topic.get("title", "this topic"))
        summary = str(topic.get("summary") or (sliced[0]["text"] if sliced else title)).strip()[:110]
        if similar_to:
            return {
                "questions": [
                    {
                        "question": f"Re-check ({title}): Which statement best captures the idea discussed at {format_timestamp(base_start)}?",
                        "options": [
                            summary or f"The core concept explained in {title}",
                            "An unrelated topic from a different chapter",
                            "A rule that contradicts the lecture example",
                            "None of the concepts introduced here",
                        ],
                        "answer": 0,
                        "start": base_start,
                        "explanation": f"Rewatch {format_timestamp(base_start)} to reinforce {title}.",
                    }
                ]
            }
        questions = [
            {
                "question": f"What is the main focus of '{title}'?",
                "options": [
                    summary or f"Understanding {title}",
                    "Skipping directly to unrelated exercises",
                    "Ignoring definitions and formulas",
                    "Memorizing dates not covered in class",
                ],
                "answer": 0,
                "start": base_start,
                "explanation": f"The teacher introduces this at {format_timestamp(base_start)}.",
            },
            {
                "question": f"At which point should you review '{title}' if you feel stuck?",
                "options": [
                    f"Around {format_timestamp(base_start)}",
                    "Close the lecture and guess on the exam",
                    "Only after the exam ends",
                    "There is no explanation in the video",
                ],
                "answer": 0,
                "start": base_start,
                "explanation": f"This topic runs from {format_timestamp(base_start)} to {format_timestamp(int(topic.get('end', base_start + 60)))}.",
            },
        ]
        return {"questions": questions}

    return run_ai_json(prompt, _fallback, validator=_validate)


# ---------------------------------------------------------------------------
# 4. Exam Plan & Exam Match
# ---------------------------------------------------------------------------
def build_exam_plan(
    topics: list[dict[str, Any]],
    exam_date: str,
    level: str,
    syllabus: str,
    papers: str,
) -> tuple[dict[str, Any], str]:
    topic_lines = [
        f"ID={t['id']} | [{format_timestamp(t['start'])}-{format_timestamp(t['end'])}] ({t['type']}) {t['title']} :: {t.get('summary','')}"
        for t in topics
    ]
    prompt = (
        load_prompt("exam_match")
        + f"\n\nExam date: {exam_date or 'Not set'}\nStudent level: {level}\n\nSyllabus:\n{syllabus}\n\nPast-paper questions:\n{papers}\n\nLecture topics:\n"
        + "\n".join(topic_lines)
    )

    valid_ids = {int(t["id"]) for t in topics if "id" in t}

    def _validate(data: dict[str, Any]) -> dict[str, Any]:
        matches = []
        for m in (data.get("matches") or []):
            if not isinstance(m, dict):
                continue
            try:
                tid = int(m.get("topic_id", -1))
            except Exception:
                continue
            if tid not in valid_ids:
                continue
            qtext = str(m.get("exam_question", "")).strip()
            if not qtext:
                continue
            prio = str(m.get("priority", "high")).lower()
            if prio not in ("high", "medium", "low"):
                prio = "high"
            matches.append(
                {
                    "topic_id": tid,
                    "exam_question": qtext[:400],
                    "priority": prio,
                    "reason": str(m.get("reason", ""))[:180],
                }
            )
        rec_min = int(float(data.get("recommended_minutes", 0) or 0))
        if rec_min <= 0:
            rec_min = max(1, sum(max(10, t["end"] - t["start"]) for t in topics if t.get("priority") == "high") // 60)
        return {
            "matches": matches,
            "recommended_minutes": rec_min,
            "study_tip": str(data.get("study_tip", "Focus on matched past-paper topics first."))[:240],
        }

    def _fallback() -> dict[str, Any]:
        # Split pasted past-paper questions by newline or numbered list
        raw_lines = [ln.strip() for ln in re.split(r"[\n\r]+", papers or "") if ln.strip()]
        questions = [re.sub(r"^\s*(?:Q?\d+[\).:\-]\s*|[-•]\s*)", "", ln).strip() for ln in raw_lines]
        questions = [q for q in questions if len(q) >= 8]
        syllabus_kw = _keywords(syllabus or "")

        matches = []
        recommended_secs = 0
        for t in topics:
            t_text = f"{t.get('title', '')} {t.get('summary', '')} {' '.join(t.get('definitions', []))}"
            t_kw = _keywords(t_text)
            best_q = ""
            best_overlap = 0
            for q in questions:
                ov = len(t_kw & _keywords(q))
                if ov > best_overlap:
                    best_overlap = ov
                    best_q = q
            syl_hit = len(t_kw & syllabus_kw) > 0
            if best_overlap >= 1 and best_q:
                matches.append(
                    {
                        "topic_id": int(t["id"]),
                        "exam_question": best_q,
                        "priority": "high",
                        "reason": f"Matches past-paper keywords ({best_overlap} shared term{'s' if best_overlap != 1 else ''})",
                    }
                )
                recommended_secs += max(30, int(t["end"]) - int(t["start"]))
            elif syl_hit or t.get("type") in ("key", "definition"):
                recommended_secs += max(30, int(t["end"]) - int(t["start"]))

        rec_min = max(1, round(recommended_secs / 60)) if topics else 0
        tip = (
            f"Matched {len(matches)} topic(s) to your past-paper questions — prioritize those first."
            if matches
            else "No exact past-paper questions matched; watch key & definition segments first."
        )
        return {"matches": matches, "recommended_minutes": rec_min, "study_tip": tip}

    return run_ai_json(prompt, _fallback, validator=_validate)


# ---------------------------------------------------------------------------
# 5. Teach It Back
# ---------------------------------------------------------------------------
def evaluate_teachback(
    topic: dict[str, Any],
    explanation: str,
    transcript: list[dict[str, Any]],
) -> tuple[dict[str, Any], str]:
    sliced = _chunk_text_slice(transcript, int(topic.get("start", 0)), int(topic.get("end", 120)))
    prompt = (
        load_prompt("teachback")
        + f"\n\nTopic: {topic.get('title','')}\nStudent explanation:\n{explanation}\n\nTranscript slice:\n{format_transcript(sliced)}"
    )

    def _validate(data: dict[str, Any]) -> dict[str, Any]:
        score = max(0, min(100, int(float(data.get("score", 50)))))
        def _clean_items(arr: Any) -> list[dict[str, Any]]:
            out = []
            for item in (arr or []):
                if isinstance(item, dict):
                    out.append({"point": str(item.get("point", ""))[:220], "second": max(0, int(float(item.get("second", topic.get("start", 0)))))})
            return out[:5]
        return {
            "score": score,
            "summary": str(data.get("summary", "Good effort! Review the highlighted points below."))[:240],
            "correct": [str(x)[:180] for x in (data.get("correct") or []) if isinstance(x, str)][:5],
            "missing": _clean_items(data.get("missing")),
            "wrong": _clean_items(data.get("wrong")),
        }

    def _fallback() -> dict[str, Any]:
        user_kw = _keywords(explanation)
        all_txt = " ".join(str(s.get("text", "")) for s in sliced)
        topic_kw = _keywords(f"{topic.get('title','')} {all_txt}")
        overlap = sorted(user_kw & topic_kw)
        missing_segs = []
        for s in sliced:
            s_kw = _keywords(str(s.get("text", "")))
            if s_kw and len(s_kw & user_kw) == 0:
                missing_segs.append({"point": str(s.get("text", ""))[:130], "second": int(float(s.get("start", 0)))})
        denom = max(4, min(12, len(topic_kw)))
        score = min(95, max(20, int(round((len(overlap) / denom) * 100)))) if explanation.strip() else 0
        return {
            "score": score,
            "summary": f"You covered {len(overlap)} key term(s) from '{topic.get('title', 'this topic')}'. Review the missing timestamp(s) below.",
            "correct": [f"Correctly mentioned '{w}'" for w in overlap[:4]] or ["Attempted to summarize the topic in your own words"],
            "missing": missing_segs[:3],
            "wrong": [],
        }

    return run_ai_json(prompt, _fallback, validator=_validate)


# ---------------------------------------------------------------------------
# 6. Explain Simpler (Stuck Detector & button)
# ---------------------------------------------------------------------------
def explain_simpler(
    transcript: list[dict[str, Any]],
    second: int,
    language: str = "English",
    topic_title: str = "",
) -> tuple[dict[str, Any], str]:
    lang_label = "Hinglish" if language.lower().startswith("hing") else "Simple English"
    window = [s for s in transcript if max(0, second - 60) <= int(float(s.get("start", 0))) <= second + 45]
    if not window:
        window = transcript[:8]
    prompt = (
        load_prompt("explain_simpler", language=lang_label)
        + f"\n\nTopic: {topic_title}\nCurrent second: {second}\n\nTranscript window:\n{format_transcript(window)}"
    )

    def _validate(data: dict[str, Any]) -> dict[str, Any]:
        return {
            "explanation": str(data.get("explanation", "")).strip(),
            "analogy": str(data.get("analogy", "")).strip()[:200],
            "key_second": max(0, int(float(data.get("key_second", second)))),
            "language": lang_label,
        }

    def _fallback() -> dict[str, Any]:
        excerpt = " ".join(str(s.get("text", "")) for s in window[:3]).strip()[:200]
        if lang_label == "Hinglish":
            exp = f"Simple bhasha mein ({format_timestamp(second)} ke aas-paas): {excerpt or topic_title}. Pehle main rule ko ek chhote step mein tod kar samjho, phir example dekho."
            analogy = "Jaise recipe ke steps — pehle ingredients samjho, phir cooking order."
        else:
            exp = f"In simple words (around {format_timestamp(second)}): {excerpt or topic_title}. Break the idea into two small pieces: what goes in, and what changes as a result."
            analogy = "Think of it like following a recipe step by step instead of memorizing the whole dish at once."
        return {"explanation": exp, "analogy": analogy, "key_second": max(0, second), "language": lang_label}

    return run_ai_json(prompt, _fallback, validator=_validate)


# ---------------------------------------------------------------------------
# 7. Board Reader (Phase 3 - multimodal)
# ---------------------------------------------------------------------------
def read_board_image(image_data_url: str, context: str = "", language: str = "English") -> tuple[dict[str, Any], str]:
    raw = image_data_url.strip()
    mime = "image/jpeg"
    b64 = raw
    m = re.match(r"^data:(image/[a-zA-Z0-9.+-]+);base64,(.+)$", raw, flags=re.DOTALL)
    if m:
        mime = m.group(1)
        b64 = m.group(2)

    lang_label = "Hinglish" if language.lower().startswith("hing") else "Simple English"
    prompt = load_prompt("board", language=lang_label) + (f"\n\nLecture context: {context}" if context else "")

    def _validate(data: dict[str, Any]) -> dict[str, Any]:
        return {
            "readable": bool(data.get("readable", False)),
            "title": str(data.get("title", "Captured Frame"))[:100],
            "extracted_text": str(data.get("extracted_text", ""))[:800],
            "explanation": str(data.get("explanation", "Frame could not be read clearly."))[:1200],
            "tips": [str(x)[:160] for x in (data.get("tips") or []) if isinstance(x, str)][:4],
        }

    def _fallback() -> dict[str, Any]:
        if len(b64) < 500:
            return {
                "readable": False,
                "title": "Frame Unreadable",
                "extracted_text": "",
                "explanation": "The captured frame appears blank or too small to read. Pause on a clear board or slide and try again.",
                "tips": ["Try pausing the video when the board is fully visible."],
            }
        return {
            "readable": False,
            "title": "AI Vision Key Needed",
            "extracted_text": "",
            "explanation": "Board Reader captured your video frame, but reading equations/diagrams requires GEMINI_API_KEY in server/.env. Once added, this frame will be analyzed automatically.",
            "tips": ["Add GEMINI_API_KEY in server/.env and restart FastAPI."],
        }

    return run_ai_json(prompt, _fallback, image_b64=b64, mime_type=mime, validator=_validate)


# ---------------------------------------------------------------------------
# 8. Missing Basics (Phase 3)
# ---------------------------------------------------------------------------
def generate_missing_basics(topic: dict[str, Any], transcript: list[dict[str, Any]]) -> tuple[dict[str, Any], str]:
    prompt = (
        load_prompt("missing_basics")
        + f"\n\nTopic: {topic.get('title','')}\nSummary: {topic.get('summary','')}\nFormulas: {topic.get('formulas', [])}"
    )

    def _validate(data: dict[str, Any]) -> dict[str, Any]:
        checks = []
        for c in (data.get("checks") or [])[:3]:
            if not isinstance(c, dict):
                continue
            opts = [str(o)[:140] for o in (c.get("options") or []) if isinstance(o, str)][:4]
            if len(opts) < 2:
                continue
            ans = int(c.get("answer", 0))
            if ans < 0 or ans >= len(opts):
                ans = 0
            checks.append(
                {
                    "concept": str(c.get("concept", "Core Basic"))[:80],
                    "question": str(c.get("question", ""))[:220],
                    "options": opts,
                    "answer": ans,
                    "refresher": str(c.get("refresher", ""))[:320],
                }
            )
        return {"checks": checks} if checks else _fallback()

    def _fallback() -> dict[str, Any]:
        title = str(topic.get("title", "this concept"))
        return {
            "checks": [
                {
                    "concept": "Core definition check",
                    "question": f"Before studying '{title}', can you recall the key term it depends on?",
                    "options": ["Yes, I can define it briefly", "Not sure — show refresher", "No, I skipped that earlier"],
                    "answer": 0,
                    "refresher": f"Quick refresher: Pause and write a 1-line meaning of the main term in '{title}' using everyday words before moving forward.",
                },
                {
                    "concept": "Units & relationships",
                    "question": "If the main input doubles in a direct relationship, what happens to the output?",
                    "options": ["It also doubles", "It becomes zero", "It stays unrelated"],
                    "answer": 0,
                    "refresher": "In a direct (proportional) relationship y = k·x, doubling x doubles y. Check whether the lecture's rule is direct or inverse.",
                },
            ]
        }

    return run_ai_json(prompt, _fallback, validator=_validate)


# ---------------------------------------------------------------------------
# 9. My Words (Phase 3)
# ---------------------------------------------------------------------------
def map_teacher_terms(second_teacher_text: str, transcript: list[dict[str, Any]]) -> tuple[dict[str, Any], str]:
    prompt = (
        load_prompt("my_words")
        + f"\n\nTeacher 2 notes/terms:\n{second_teacher_text}\n\nTeacher 1 (current lecture) transcript:\n{format_transcript(transcript, max_chars=12000)}"
    )

    def _validate(data: dict[str, Any]) -> dict[str, Any]:
        mappings = []
        for m in (data.get("mappings") or [])[:8]:
            if isinstance(m, dict):
                mappings.append(
                    {
                        "teacher_one_term": str(m.get("teacher_one_term", ""))[:100],
                        "teacher_two_term": str(m.get("teacher_two_term", ""))[:100],
                        "same_meaning": str(m.get("same_meaning", ""))[:220],
                        "second": max(0, int(float(m.get("second", 0)))),
                    }
                )
        return {"mappings": mappings, "note": str(data.get("note", ""))[:220]}

    def _fallback() -> dict[str, Any]:
        terms = [t.strip() for t in re.split(r"[,;\n]+", second_teacher_text) if t.strip()][:6]
        mappings = []
        for term in terms:
            kw = _keywords(term)
            best_seg = None
            best_ov = 0
            for seg in transcript:
                ov = len(kw & _keywords(str(seg.get("text", ""))))
                if ov > best_ov:
                    best_ov = ov
                    best_seg = seg
            if best_seg:
                mappings.append(
                    {
                        "teacher_one_term": str(best_seg.get("text", ""))[:55],
                        "teacher_two_term": term,
                        "same_meaning": "Likely refers to the same idea mentioned at this timestamp.",
                        "second": int(float(best_seg.get("start", 0))),
                    }
                )
            else:
                mappings.append(
                    {
                        "teacher_one_term": "No exact match in transcript",
                        "teacher_two_term": term,
                        "same_meaning": "Add GEMINI_API_KEY in server/.env for semantic synonym matching across teachers.",
                        "second": 0,
                    }
                )
        return {"mappings": mappings, "note": "Side-by-side comparison generated from overlapping terms."}

    return run_ai_json(prompt, _fallback, validator=_validate)


# ---------------------------------------------------------------------------
# 10. Why This Formula (Phase 3)
# ---------------------------------------------------------------------------
def derive_formula(formula: str, context: str = "") -> tuple[dict[str, Any], str]:
    prompt = load_prompt("derive_formula") + f"\n\nFormula / Concept: {formula}\nContext: {context}"

    def _validate(data: dict[str, Any]) -> dict[str, Any]:
        steps = []
        for idx, s in enumerate(data.get("steps") or []):
            if isinstance(s, dict):
                steps.append(
                    {
                        "step": int(s.get("step", idx + 1)),
                        "title": str(s.get("title", f"Step {idx + 1}"))[:80],
                        "detail": str(s.get("detail", ""))[:300],
                    }
                )
        graph = data.get("graph") if isinstance(data.get("graph"), dict) else {"enabled": False, "type": "none"}
        gtype = str(graph.get("type", "none")).lower()
        if gtype not in ("linear", "power", "inverse", "exp", "sine", "none"):
            gtype = "none"
        return {
            "formula": str(data.get("formula", formula))[:120],
            "ai_notice": "AI-generated steps — verify against your textbook.",
            "intuition": str(data.get("intuition", ""))[:320],
            "steps": steps[:8],
            "graph": {
                "enabled": bool(graph.get("enabled", False)) and gtype != "none",
                "type": gtype,
                "label": str(graph.get("label", formula))[:60],
                "param_name": str(graph.get("param_name", "k"))[:12],
                "param_min": float(graph.get("param_min", 0.5)),
                "param_max": float(graph.get("param_max", 4.0)),
                "param_step": float(graph.get("param_step", 0.1)),
                "param_default": float(graph.get("param_default", 1.0)),
                "x_min": float(graph.get("x_min", -5.0)),
                "x_max": float(graph.get("x_max", 5.0)),
                "x_label": str(graph.get("x_label", "x"))[:20],
                "y_label": str(graph.get("y_label", "y"))[:20],
            },
        }

    def _fallback() -> dict[str, Any]:
        low = formula.lower()
        if "sin" in low or "wave" in low or "osc" in low:
            gtype, label, xmin, xmax = "sine", "y = sin(k·x)", -6.28, 6.28
        elif "/" in low or "inverse" in low or "ohm" in low:
            gtype, label, xmin, xmax = "inverse", "y = k / x", 0.5, 6.0
        elif "e^" in low or "exp" in low or "decay" in low or "growth" in low:
            gtype, label, xmin, xmax = "exp", "y = exp(0.3·k·x)", -3.0, 5.0
        elif "^2" in low or "x²" in low or "kinetic" in low or "1/2" in low:
            gtype, label, xmin, xmax = "power", "y = k · x²", -4.0, 4.0
        else:
            gtype, label, xmin, xmax = "linear", "y = k · x", -5.0, 5.0

        return {
            "formula": formula,
            "ai_notice": "AI-generated steps — verify against your textbook.",
            "intuition": f"Slide the parameter k below to see how scaling affects {formula}.",
            "steps": [
                {"step": 1, "title": "Identify variables", "detail": f"List what stays constant and what changes inside: {formula}."},
                {"step": 2, "title": "Check limiting cases", "detail": "Test what happens when the main input approaches 0 or grows large."},
                {"step": 3, "title": "Verify units", "detail": "Confirm both sides of the equation have identical physical/mathematical units."},
            ],
            "graph": {
                "enabled": True,
                "type": gtype,
                "label": label,
                "param_name": "k",
                "param_min": 0.5,
                "param_max": 4.0,
                "param_step": 0.1,
                "param_default": 1.0,
                "x_min": xmin,
                "x_max": xmax,
                "x_label": "x",
                "y_label": "y",
            },
        }

    return run_ai_json(prompt, _fallback, validator=_validate)
