# LectureLens 2.0

Turn any YouTube lecture into an exam-focused study session. Includes:
1. **Chrome Extension (Manifest V3, no framework)** — resizable study sidebar, under-video colour bar, Got it / Lost / Park a doubt buttons, Stuck Detector, Auto-skip, Checkpoint Quizzes + Mistake Replay, Lecture Tutor (Simple English / Hinglish), Exam Match, Teach It Back, Board Reader, Missing Basics, My Words, Why This Formula (with interactive slider graph), and Search My Lectures.
2. **FastAPI + SQLite Backend** — Gemini (`gemini-4-hydrogen` via `google-genai` Interactions API) primary, Groq backup, resilient JSON parsing (bad AI output never crashes the server), per-video caching, and transparent offline fallback so every feature works even before adding API keys.
3. **Student Dashboard Website** — manage opened lectures, inspect topic colour bars, run Exam Match across lectures, track weak spots & parked doubts, print one-page Exam Night Sheets, search transcripts, and sync via Device ID.

## Folder Structure

```text
lecturelens/
├── extension/              # Load unpacked in chrome://extensions
│   ├── manifest.json       # MV3 manifest (Chrome Web Store ready)
│   ├── icons/              # 16×16, 48×48, 128×128 PNG icons
│   ├── background.js       # Service worker talking to FastAPI
│   ├── captions.js         # 3-layer YouTube caption reader
│   ├── content.js          # Sidebar, colour bar, player events, quizzes
│   ├── sidebar.css         # Teal accent, light/dark mode, resizable
│   ├── popup.html / .js / .css
├── server/
│   ├── main.py             # FastAPI routes + serves Student Dashboard
│   ├── ai.py               # Gemini -> Groq -> safe fallback
│   ├── db.py               # SQLite tables + caching
│   ├── prompts/            # One text file per AI prompt
│   ├── tests/test_api.py   # Automated API & resilience tests
│   ├── requirements.txt
│   ├── .env.example        # Copy to .env (never commit .env!)
│   └── .env
├── dashboard/              # Student Dashboard web site
│   ├── index.html
│   ├── styles.css
│   └── app.js
├── CHROMEWEBSTORE.md       # Store listing copy, justifications & checklist
├── PRIVACY.md              # Privacy policy ready to host
├── lecturelens-extension.zip
└── .gitignore
```

## Live Production Deployment (Railway)
- **Student Dashboard**: https://lecture-lens-production-090b8775.up.railway.app/dashboard
- **Health Check**: https://lecture-lens-production-090b8775.up.railway.app/health
- **Privacy Policy**: https://lecture-lens-production-090b8775.up.railway.app/privacy
- **API Docs**: https://lecture-lens-production-090b8775.up.railway.app/docs

## Quick Start (3 Steps)

### 1. Start the FastAPI Server + Student Dashboard
```bash
cd server
pip install -r requirements.txt
# Optional: add GEMINI_API_KEY (and/or GROQ_API_KEY) to server/.env
uvicorn main:app --reload --port 8000
```
- **Student Dashboard**: open <http://localhost:8000/dashboard>
- **Interactive API Docs**: open <http://localhost:8000/docs>

> **No API key yet?** The server runs in safe `offline-fallback` mode out of the box so you can test every tab, quiz, Exam Match, search, and dashboard flow immediately. Add `GEMINI_API_KEY` in `server/.env` and restart for live AI responses.

### 2. Load the Chrome Extension Locally
1. Open Chrome and go to `chrome://extensions`.
2. Turn on **Developer mode** (top-right toggle).
3. Click **Load unpacked** and choose the `lecturelens/extension/` folder.
4. Click the **LectureLens 2.0** toolbar icon — it will show **Server online** and a one-click **Open Student Dashboard** button (automatically passing your Device ID so extension & dashboard stay synced!).
5. Open any YouTube lecture video with captions.

### 3. Run the Automated Tests
```bash
python3 -m unittest discover -s server/tests -v
```

## Publishing to the Chrome Web Store
1. Deploy `server/` (with `dashboard/`) to an HTTPS host (e.g., Render, Railway, Fly.io, or Cloud Run).
2. Update `extension/manifest.json` `host_permissions` to include your production HTTPS domain (and remove `localhost` entries for public review).
3. Zip only the **contents** of `extension/` (a pre-built local dev zip is already generated at `lecturelens-extension.zip`).
4. Host `PRIVACY.md` at a public URL.
5. Follow `CHROMEWEBSTORE.md` to fill out the Chrome Developer Dashboard listing, permissions justifications, and data disclosure form.
6. Capture at least one `1280×800` screenshot showing the extension active on a YouTube lecture.

## Security Note
Never commit `server/.env` or place API keys inside `extension/`. The random `device_id` is designed for local testing and small beta groups — add real authentication before exposing the backend publicly with shared user data.
