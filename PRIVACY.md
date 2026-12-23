# LectureLens 2.0 — Privacy Policy

_Last updated: 2026-12-22_

LectureLens 2.0 helps students turn YouTube lectures into exam-focused study sessions. We collect only the minimum data needed to deliver the features you explicitly use.

## What Data Is Stored
1. **Local browser preferences** (stored in Chrome local storage):
   - Sidebar width, light/dark theme preference, open/collapsed state
   - Your configured LectureLens server URL
   - A randomly generated Device ID (no name, email, or password is required)
2. **Study session data** (stored in your configured LectureLens server's SQLite database):
   - YouTube lecture ID, title, and transcript captions for lectures you open
   - Your exam date, level, pasted syllabus, and past-paper questions
   - Confidence marks (`Got it`, `Lost`), missed quiz answers, and parked doubts with timestamps
3. **Captured video frames (Board Reader)**:
   - Only captured when you explicitly click **Capture board**.
   - Sent to your configured server strictly to explain the visible formula or diagram and not saved permanently.

## How AI Providers Are Used
The Chrome extension never holds AI API keys. If the operator of the LectureLens server configures `GEMINI_API_KEY` or `GROQ_API_KEY`, lecture transcripts, questions, and user-triggered board captures are forwarded to that provider solely to generate the requested study aid.

## Data Sharing & Selling
- We do **not** sell user data to anyone.
- We do **not** use data for advertising, analytics tracking, or creditworthiness.
- We do **not** share browsing history outside YouTube watch pages you open.

## Deleting Your Data
You can delete any saved lecture or study mark directly from the Student Dashboard (`My Lectures` → `Delete`, or `Revise & Weak Spots` → `Resolve`), or clear the extension's local storage by removing the extension in `chrome://extensions`.

## Contact
- **GitHub:** https://github.com/MayankManrow30
- **LinkedIn:** https://www.linkedin.com/in/mayankmanrow/
- **Team:** PIXEL TITANS (Mayank Manrow, Krish Bansal, Harjot Singh, Japsimran)
