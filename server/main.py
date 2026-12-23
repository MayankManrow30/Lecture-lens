"""FastAPI server for LectureLens 2.0 + Student Dashboard website.

Run locally:
    cd server
    uvicorn main:app --reload --port 8000

Then open:
    http://localhost:8000/dashboard  -> Student Dashboard website
    http://localhost:8000/docs       -> Interactive API documentation
"""

from __future__ import annotations

import base64
import collections
import hashlib
import hmac
import os
import re
import secrets
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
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
# Rate Limiting & Live Monitoring Middleware (in-memory, zero Redis cost)
# ---------------------------------------------------------------------------
_APP_STARTED_AT = time.time()
_RATE_BUCKETS: dict[str, collections.deque[float]] = collections.defaultdict(collections.deque)
_METRICS: dict[str, Any] = {
    "requests_total": 0,
    "errors_4xx": 0,
    "errors_5xx": 0,
    "total_latency_ms": 0.0,
    "by_route": collections.Counter(),
    "recent_errors": collections.deque(maxlen=30),
}


def _rate_limit_rule(path: str) -> tuple[str, int, int] | None:
    if path.startswith(("/dashboard/assets", "/health", "/favicon")):
        return None
    if path.startswith(("/auth/login", "/auth/signup", "/admin/verify-payment")):
        return ("auth", 20, 60)  # 20 req/min per IP
    if path.startswith(("/ask", "/lectures", "/board", "/rescue/mock")):
        return ("ai", 40, 60)    # 40 req/min per IP
    if path.startswith("/admin/"):
        return ("admin", 60, 60)
    return ("general", 180, 60)


@app.middleware("http")
async def security_and_monitoring_middleware(request: Request, call_next):
    t0 = time.perf_counter()
    path = request.url.path
    client_ip = (request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (request.client.host if request.client else "local"))
    rule = _rate_limit_rule(path)
    rl_headers: dict[str, str] = {}

    if rule and os.getenv("DISABLE_RATE_LIMIT", "").lower() != "true":
        bucket_name, max_req, window_s = rule
        now = time.time()
        q = _RATE_BUCKETS[f"{client_ip}:{bucket_name}"]
        cutoff = now - window_s
        while q and q[0] < cutoff:
            q.popleft()
        if len(q) >= max_req:
            _METRICS["requests_total"] += 1
            _METRICS["errors_4xx"] += 1
            return JSONResponse(
                status_code=429,
                content={"detail": f"Rate limit exceeded ({max_req}/{window_s}s). Please wait a moment."},
                headers={"Retry-After": str(window_s), "X-RateLimit-Limit": str(max_req), "X-RateLimit-Remaining": "0"},
            )
        q.append(now)
        rl_headers = {
            "X-RateLimit-Limit": str(max_req),
            "X-RateLimit-Remaining": str(max(0, max_req - len(q))),
        }

    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    _METRICS["requests_total"] += 1
    _METRICS["total_latency_ms"] += elapsed_ms
    _METRICS["by_route"][f"{request.method} {path}"] += 1
    if 400 <= response.status_code < 500:
        _METRICS["errors_4xx"] += 1
    elif response.status_code >= 500:
        _METRICS["errors_5xx"] += 1
        _METRICS["recent_errors"].appendleft({"path": path, "status": response.status_code, "ts": datetime.now().isoformat(timespec="seconds")})

    response.headers["X-Process-Time-Ms"] = f"{elapsed_ms:.1f}"
    response.headers["X-Content-Type-Options"] = "nosniff"
    for k, v in rl_headers.items():
        response.headers[k] = v
    return response


# ---------------------------------------------------------------------------
# Lightweight Chunked RAG Helper (no Vector DB needed at current scale)
# ---------------------------------------------------------------------------
_STOP_WORDS = {"the", "is", "are", "was", "were", "a", "an", "of", "to", "in", "for", "and", "or", "on", "at", "what", "how", "why", "this", "that", "it", "from", "with", "explain"}


def _retrieve_relevant_note_chunks(notes: list[dict[str, Any]], query: str, max_chars: int = 3800) -> str:
    if not notes:
        return ""
    q_terms = {t for t in re.findall(r"[a-zA-Z0-9]{2,}", query.lower()) if t not in _STOP_WORDS}
    chunks: list[tuple[int, str]] = []
    for n in notes[:10]:
        content = n.get("content", "")
        fname = n.get("filename", "Notes")
        # Split into ~600-char overlapping chunks for focused retrieval
        step = 500
        for i in range(0, len(content), step):
            seg = content[i : i + 650].strip()
            if not seg:
                continue
            words = set(re.findall(r"[a-zA-Z0-9]{2,}", seg.lower()))
            score = len(q_terms & words) if q_terms else 1
            chunks.append((score, f"[{fname}]\n{seg}"))
    chunks.sort(key=lambda c: -c[0])
    out: list[str] = []
    used = 0
    for _score, text in chunks:
        if used + len(text) > max_chars and out:
            break
        out.append(text)
        used += len(text)
    return "\n\n".join(out)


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


class SignupIn(BaseModel):
    email: str = Field(..., min_length=5, max_length=160)
    password: str = Field(..., min_length=6, max_length=128)
    name: str = ""


class LoginIn(BaseModel):
    email: str = Field(..., min_length=5, max_length=160)
    password: str = Field(..., min_length=1, max_length=128)


class RazorpayVerifyIn(BaseModel):
    razorpay_order_id: str
    razorpay_payment_id: str
    razorpay_signature: str


class UpiSubmitIn(BaseModel):
    utr: str = Field(..., min_length=6, max_length=40)


class AdminVerifyIn(BaseModel):
    email: str = Field(..., min_length=5, max_length=160)
    plan: str = Field("pro", pattern="^(free|pro)$")
    payment_ref: str = ""


class PackItemIn(BaseModel):
    topic: str
    url: str = ""
    tag: str = "Topic"


class PackIn(BaseModel):
    course_code: str = Field(..., min_length=2, max_length=24)
    title: str = Field(..., min_length=3, max_length=160)
    branch: str = "CSE"
    semester: str = "Sem 1"
    description: str = ""
    items: list[PackItemIn] = []


class PackVerifyIn(BaseModel):
    verified_by: str = Field(..., min_length=2, max_length=80)


class RescuePlanIn(BaseModel):
    device_id: str = "default-device"
    hours_available: float = Field(4.0, ge=0.5, le=12.0)
    video_id: str | None = None


class RescueMockIn(BaseModel):
    device_id: str = "default-device"
    question_count: int = Field(5, ge=3, le=12)
    video_id: str | None = None


class ConfusionOptIn(BaseModel):
    device_id: str = "default-device"
    opt_in: bool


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
    return RedirectResponse(url="/install")


@app.get("/dashboard", include_in_schema=False)
def serve_dashboard():
    index = DASHBOARD_DIR / "index.html"
    if not index.exists():
        raise HTTPException(status_code=404, detail="Dashboard files not found")
    return FileResponse(str(index))


def _get_extension_dir() -> Path:
    """Prefer the minified/mangled dist-extension/ bundle so downloads hide readable source."""
    dist_dir = BASE_DIR.parent / "dist-extension"
    if dist_dir.exists() and (dist_dir / "manifest.json").exists():
        return dist_dir
    return BASE_DIR.parent / "extension"


@app.get("/config/stores")
def get_store_links():
    """Return configured public store & contact links (editable via Railway env vars)."""
    return {
        "edge_url": os.getenv("EDGE_STORE_URL", "").strip(),
        "firefox_url": os.getenv("FIREFOX_STORE_URL", "").strip(),
        "github_url": os.getenv("GITHUB_URL", "https://github.com/MayankManrow30").strip(),
        "linkedin_url": os.getenv("LINKEDIN_URL", "https://www.linkedin.com/in/mayankmanrow/").strip(),
    }


def _build_unix_launcher_script(base_url: str = "https://lecture-lens-production-090b8775.up.railway.app") -> str:
    return f"""#!/usr/bin/env bash
set -euo pipefail

# LectureLens Terminal Launcher (macOS & Linux)
# Usage:
#   bash run-lecturelens.sh [chrome|edge|brave|chromium|firefox|safari]
#   curl -fsSL {base_url}/script/install.sh | bash -s -- chrome

BROWSER="${{1:-edge}}"
BASE_URL="${{LL_BASE_URL:-{base_url}}}"
SCRIPT_DIR="$(cd "$(dirname "${{BASH_SOURCE[0]:-$PWD}}")" 2>/dev/null && pwd || pwd)"
OS="$(uname -s)"

print_usage() {{
  echo "Supported browsers: chrome, edge, brave, chromium, firefox, safari"
}}

case "$BROWSER" in
  firefox)
    DEST="$HOME/.lecturelens/firefox"
    mkdir -p "$DEST"
    if [ -f "$SCRIPT_DIR/manifest.json" ] && grep -q '"gecko"' "$SCRIPT_DIR/manifest.json" 2>/dev/null; then
      cp -R "$SCRIPT_DIR"/. "$DEST"/
    else
      TMP_ZIP="$(mktemp /tmp/ll-firefox-XXXXXX.zip)"
      echo "Downloading LectureLens for Firefox..."
      curl -fsSL "$BASE_URL/download/firefox" -o "$TMP_ZIP"
      rm -rf "$DEST" && mkdir -p "$DEST"
      unzip -q "$TMP_ZIP" -d "$DEST"
      rm -f "$TMP_ZIP"
    fi
    echo "Extracted to: $DEST/manifest.json"
    echo "NOTE: Release Firefox blocks silent unsigned installs."
    echo "In the opened tab, click 'Load Temporary Add-on...' and select:"
    echo "  $DEST/manifest.json"
    if [ "$OS" = "Darwin" ]; then
      open -a "Firefox" "about:debugging#/runtime/this-firefox" 2>/dev/null || open "about:debugging#/runtime/this-firefox" || true
    else
      firefox "about:debugging#/runtime/this-firefox" >/dev/null 2>&1 &
    fi
    ;;

  safari)
    if [ "$OS" != "Darwin" ]; then
      echo "Safari is only available on macOS. Try: bash $0 edge  (or chrome / firefox)"
      exit 1
    fi
    DEST="$HOME/.lecturelens/safari"
    mkdir -p "$DEST"
    if [ -f "$SCRIPT_DIR/extension/manifest.json" ]; then
      SRC_EXT="$SCRIPT_DIR/extension"
    elif [ -f "$SCRIPT_DIR/manifest.json" ]; then
      SRC_EXT="$SCRIPT_DIR"
    else
      TMP_ZIP="$(mktemp /tmp/ll-safari-XXXXXX.zip)"
      echo "Downloading LectureLens Mac/Safari bundle..."
      curl -fsSL "$BASE_URL/download/safari" -o "$TMP_ZIP"
      rm -rf "$DEST" && mkdir -p "$DEST"
      unzip -q "$TMP_ZIP" -d "$DEST"
      rm -f "$TMP_ZIP"
      SRC_EXT="$DEST/extension"
    fi
    if command -v xcrun >/dev/null 2>&1 && xcrun --find safari-web-extension-converter >/dev/null 2>&1; then
      OUT_PROJ="$HOME/LectureLensSafari"
      rm -rf "$OUT_PROJ"
      echo "Converting extension for native Safari (free local Xcode project)..."
      xcrun safari-web-extension-converter "$SRC_EXT" --project-location "$OUT_PROJ" --app-name "LectureLens" --bundle-identifier "app.pixeltitans.lecturelens" --no-prompt --force
      echo "Done! Press Run (Play) in Xcode, then enable LectureLens in Safari -> Settings -> Extensions."
      open -a Xcode "$OUT_PROJ" 2>/dev/null || open "$OUT_PROJ"
    else
      echo "Xcode Command Line Tools / Xcode is required to build a native Safari extension locally."
      echo "Install free Xcode from the Mac App Store, OR run instantly in Edge/Brave/Chrome:"
      echo "  curl -fsSL $BASE_URL/script/install.sh | bash -s -- edge"
      exit 1
    fi
    ;;

  chrome|edge|brave|chromium)
    DEST="$HOME/.lecturelens/extension"
    PROFILE="$HOME/.lecturelens/profile-$BROWSER"
    mkdir -p "$DEST" "$PROFILE"
    if [ -f "$SCRIPT_DIR/manifest.json" ]; then
      cp -R "$SCRIPT_DIR"/. "$DEST"/
    elif [ -f "$SCRIPT_DIR/extension/manifest.json" ]; then
      cp -R "$SCRIPT_DIR/extension"/. "$DEST"/
    else
      TMP_ZIP="$(mktemp /tmp/ll-ext-XXXXXX.zip)"
      echo "Downloading LectureLens extension..."
      curl -fsSL "$BASE_URL/download/extension" -o "$TMP_ZIP"
      rm -rf "$DEST" && mkdir -p "$DEST"
      unzip -q "$TMP_ZIP" -d "$DEST"
      rm -f "$TMP_ZIP"
    fi

    BIN=""
    if [ "$OS" = "Darwin" ]; then
      case "$BROWSER" in
        chrome) BIN="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" ;;
        edge) BIN="/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge" ;;
        brave) BIN="/Applications/Brave Browser.app/Contents/MacOS/Brave Browser" ;;
        chromium) BIN="/Applications/Chromium.app/Contents/MacOS/Chromium" ;;
      esac
    else
      case "$BROWSER" in
        chrome) BIN="$(command -v google-chrome || command -v google-chrome-stable || true)" ;;
        edge) BIN="$(command -v microsoft-edge || command -v microsoft-edge-stable || true)" ;;
        brave) BIN="$(command -v brave-browser || command -v brave || true)" ;;
        chromium) BIN="$(command -v chromium || command -v chromium-browser || true)" ;;
      esac
    fi

    if [ -z "$BIN" ] || [ ! -x "$BIN" ]; then
      echo "Could not find $BROWSER on this machine."
      echo "Extension folder is ready at: $DEST"
      echo "Open your browser's Extensions page -> Enable Developer Mode -> Load unpacked -> select $DEST"
      exit 1
    fi

    echo "Launching $BROWSER with LectureLens loaded from: $DEST"
    echo "(Tip: If Chrome 137+ hides --load-extension, run with 'edge', 'brave', or 'chromium'.)"
    "$BIN" --user-data-dir="$PROFILE" --load-extension="$DEST" "https://www.youtube.com" >/dev/null 2>&1 &
    ;;

  *)
    print_usage
    exit 1
    ;;
esac
"""


def _build_windows_launcher_script(base_url: str = "https://lecture-lens-production-090b8775.up.railway.app") -> str:
    return f"""param(
  [ValidateSet("chrome","edge","brave","firefox")]
  [string]$Browser = "edge"
)

# LectureLens Terminal Launcher (Windows PowerShell)
# Usage:
#   powershell -ExecutionPolicy Bypass -File .\\run-lecturelens.ps1 -Browser edge
#   $env:LL_BROWSER="edge"; irm {base_url}/script/install.ps1 | iex

$ErrorActionPreference = "Stop"
if ($env:LL_BROWSER) {{ $Browser = $env:LL_BROWSER.ToLower() }}
$BaseUrl = if ($env:LL_BASE_URL) {{ $env:LL_BASE_URL }} else {{ "{base_url}" }}
$Root = Join-Path $env:LOCALAPPDATA "LectureLens"
New-Item -ItemType Directory -Force -Path $Root | Out-Null

$ScriptDir = if ($PSScriptRoot) {{ $PSScriptRoot }} else {{ (Get-Location).Path }}

if ($Browser -eq "firefox") {{
  $Dest = Join-Path $Root "firefox"
  if (Test-Path $Dest) {{ Remove-Item $Dest -Recurse -Force }}
  New-Item -ItemType Directory -Force -Path $Dest | Out-Null
  $ZipPath = Join-Path $env:TEMP "ll-firefox.zip"
  Write-Host "Downloading LectureLens for Firefox..."
  Invoke-WebRequest -Uri "$BaseUrl/download/firefox" -OutFile $ZipPath
  Expand-Archive -Path $ZipPath -DestinationPath $Dest -Force
  Remove-Item $ZipPath -Force -ErrorAction SilentlyContinue
  $Manifest = Join-Path $Dest "manifest.json"
  Write-Host "Extracted! In Firefox click 'Load Temporary Add-on...' and select: $Manifest"
  $FfExe = @("$env:ProgramFiles\\Mozilla Firefox\\firefox.exe", "${{env:ProgramFiles(x86)}}\\Mozilla Firefox\\firefox.exe") | Where-Object {{ Test-Path $_ }} | Select-Object -First 1
  if ($FfExe) {{ Start-Process $FfExe "about:debugging#/runtime/this-firefox" }}
  exit 0
}}

$Dest = Join-Path $Root "extension"
$Profile = Join-Path $Root "profile-$Browser"
if (Test-Path $Dest) {{ Remove-Item $Dest -Recurse -Force }}
New-Item -ItemType Directory -Force -Path $Dest | Out-Null
New-Item -ItemType Directory -Force -Path $Profile | Out-Null

$LocalManifest = Join-Path $ScriptDir "manifest.json"
if (Test-Path $LocalManifest) {{
  Copy-Item -Path (Join-Path $ScriptDir "*") -Destination $Dest -Recurse -Force
}} else {{
  $ZipPath = Join-Path $env:TEMP "ll-extension.zip"
  Write-Host "Downloading LectureLens extension..."
  Invoke-WebRequest -Uri "$BaseUrl/download/extension" -OutFile $ZipPath
  Expand-Archive -Path $ZipPath -DestinationPath $Dest -Force
  Remove-Item $ZipPath -Force -ErrorAction SilentlyContinue
}}

$Candidates = switch ($Browser) {{
  "edge"   {{ @("$env:ProgramFiles\\Microsoft\\Edge\\Application\\msedge.exe", "${{env:ProgramFiles(x86)}}\\Microsoft\\Edge\\Application\\msedge.exe") }}
  "chrome" {{ @("$env:ProgramFiles\\Google\\Chrome\\Application\\chrome.exe", "${{env:ProgramFiles(x86)}}\\Google\\Chrome\\Application\\chrome.exe", "$env:LOCALAPPDATA\\Google\\Chrome\\Application\\chrome.exe") }}
  "brave"  {{ @("$env:ProgramFiles\\BraveSoftware\\Brave-Browser\\Application\\brave.exe", "$env:LOCALAPPDATA\\BraveSoftware\\Brave-Browser\\Application\\brave.exe") }}
}}
$Exe = $Candidates | Where-Object {{ Test-Path $_ }} | Select-Object -First 1
if (-not $Exe) {{
  Write-Host "Could not find $Browser. Load unpacked manually from: $Dest"
  exit 1
}}
Write-Host "Launching $Browser with LectureLens from: $Dest"
Start-Process -FilePath $Exe -ArgumentList "--user-data-dir=`"$Profile`"", "--load-extension=`"$Dest`"", "https://www.youtube.com"
"""


def _write_exec_zip_entry(zf, name: str, content: str) -> None:
    import zipfile

    info = zipfile.ZipInfo(name)
    info.create_system = 3  # Unix permissions
    info.external_attr = 0o755 << 16
    zf.writestr(info, content.encode("utf-8"))


@app.get("/script/install.sh", include_in_schema=False)
def serve_unix_installer():
    from fastapi.responses import PlainTextResponse

    return PlainTextResponse(
        content=_build_unix_launcher_script(),
        media_type="text/x-shellscript; charset=utf-8",
        headers={"Content-Disposition": 'inline; filename="run-lecturelens.sh"'},
    )


@app.get("/script/install.ps1", include_in_schema=False)
def serve_windows_installer():
    from fastapi.responses import PlainTextResponse

    return PlainTextResponse(
        content=_build_windows_launcher_script(),
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": 'inline; filename="run-lecturelens.ps1"'},
    )


@app.get("/download/extension", include_in_schema=False)
def download_extension():
    """Dynamically build and stream the protected minified lecturelens-extension.zip."""
    import io
    import zipfile
    from fastapi.responses import StreamingResponse

    ext_dir = _get_extension_dir()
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
        _write_exec_zip_entry(zf, "run-lecturelens.sh", _build_unix_launcher_script())
        zf.writestr("run-lecturelens.ps1", _build_windows_launcher_script())
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="lecturelens-extension.zip"'},
    )


@app.get("/download/firefox", include_in_schema=False)
def download_firefox_extension():
    """Stream a protected Firefox-compatible WebExtension ZIP (free $0 install & AMO ready)."""
    import io
    import json
    import zipfile
    from fastapi.responses import StreamingResponse

    ext_dir = _get_extension_dir()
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
            if rel_str == "manifest.json":
                manifest = json.loads(file_path.read_text(encoding="utf-8"))
                manifest["browser_specific_settings"] = {
                    "gecko": {
                        "id": "lecturelens@pixeltitans.app",
                        "strict_min_version": "121.0",
                    }
                }
                manifest["background"] = {"scripts": ["background.js"]}
                zf.writestr("manifest.json", json.dumps(manifest, indent=2))
            else:
                zf.write(file_path, arcname=rel_str)
        zf.writestr(
            "INSTALL-FIREFOX.txt",
            "LectureLens for Firefox (100% Free - $0)\n"
            "========================================\n"
            "1. Unzip this folder.\n"
            "2. Open Firefox and go to: about:debugging#/runtime/this-firefox\n"
            "3. Click 'Load Temporary Add-on...' and select manifest.json inside this folder.\n"
            "4. For permanent 1-click direct install: publish this ZIP free ($0) at https://addons.mozilla.org/developers/\n"
            "\nBuilt by team PIXEL TITANS (Mayank Manrow, Krish Bansal, Harjot Singh, Japsimran)\n",
        )
        _write_exec_zip_entry(zf, "run-lecturelens.sh", _build_unix_launcher_script())
        zf.writestr("run-lecturelens.ps1", _build_windows_launcher_script())
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="lecturelens-firefox.zip"'},
    )


@app.get("/download/safari", include_in_schema=False)
def download_safari_mac_bundle():
    """Stream the protected Mac / Safari converter bundle with free local Xcode instructions."""
    import io
    import zipfile
    from fastapi.responses import StreamingResponse

    ext_dir = _get_extension_dir()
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
            zf.write(file_path, arcname=f"extension/{rel_str}")
        zf.writestr(
            "README-MAC-SAFARI.txt",
            "LectureLens for Mac & Safari (Free Local Method - $0)\n"
            "=====================================================\n"
            "Option A (Fastest on Mac - 30 sec, $0):\n"
            "  Use Chrome, Brave, Edge, or Arc on Mac -> Load unpacked from the extension/ folder.\n\n"
            "Option B (Native Safari on Mac - $0 locally with Xcode):\n"
            "  1. Install free Xcode from the Mac App Store.\n"
            "  2. In Terminal inside this unzipped folder, run:\n"
            "       xcrun safari-web-extension-converter ./extension --project-location ./LectureLensSafari\n"
            "  3. Click Run (Play) in Xcode -> Safari -> Settings -> Extensions -> enable LectureLens!\n"
            "  4. Note: Apple charges $99/yr only to publish publicly on the App Store.\n"
            "     Running locally on your own Mac is 100% free ($0).\n"
            "\nBuilt by team PIXEL TITANS (Mayank Manrow, Krish Bansal, Harjot Singh, Japsimran)\n",
        )
        _write_exec_zip_entry(zf, "run-lecturelens.sh", _build_unix_launcher_script())
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="lecturelens-mac-safari.zip"'},
    )


@app.get("/install", response_class=HTMLResponse, include_in_schema=False)
def serve_install_page():
    """Serve the 3s liquid-chrome intro + 3D interactive Book Library landing page."""
    install_file = DASHBOARD_DIR / "install.html"
    if not install_file.exists():
        raise HTTPException(status_code=404, detail="Install page not found")
    return FileResponse(str(install_file))


@app.get("/privacy", include_in_schema=False)
def serve_privacy():
    import html as html_lib

    privacy = BASE_DIR.parent / "PRIVACY.md"
    raw = privacy.read_text(encoding="utf-8") if privacy.exists() else "LectureLens Privacy Policy"
    content = html_lib.escape(raw)
    gh = html_lib.escape(os.getenv("GITHUB_URL", "https://github.com/MayankManrow30").strip())
    li = os.getenv("LINKEDIN_URL", "https://www.linkedin.com/in/mayankmanrow/").strip()
    li_html = (
        f'<a class="btn" href="{html_lib.escape(li)}" target="_blank" rel="noopener">LinkedIn ↗</a>'
        if li
        else '<span class="btn muted">LinkedIn (add URL soon)</span>'
    )
    return HTMLResponse(
        f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>LectureLens — Privacy Policy &amp; Contact</title>
<style>
  :root {{ color-scheme: dark light; }}
  body {{ font-family: "Inter", system-ui, sans-serif; max-width: 780px; margin: 0 auto; padding: 36px 20px 60px; line-height: 1.65; background: light-dark(#f4f1ea, #0b0b0d); color: light-dark(#141414, #f4f4f5); }}
  .card {{ background: light-dark(#fff, #141416); border: 1px solid light-dark(rgba(20,20,20,.1), rgba(255,255,255,.1)); border-radius: 14px; padding: 26px; margin-bottom: 18px; }}
  h1 {{ margin: 0 0 10px; font-size: 24px; letter-spacing: -.02em; }}
  pre {{ white-space: pre-wrap; font-family: inherit; margin: 0; font-size: 14px; }}
  .contact-row {{ display: flex; flex-wrap: wrap; gap: 10px; margin-top: 12px; }}
  .btn {{ display: inline-flex; align-items: center; gap: 6px; padding: 9px 16px; border-radius: 8px; border: 1px solid light-dark(rgba(20,20,20,.16), rgba(255,255,255,.16)); text-decoration: none; color: inherit; font-weight: 600; font-size: 13.5px; background: light-dark(#f8f5ee, #1d1d21); }}
  .btn.muted {{ opacity: .6; }}
  .back {{ display: inline-block; margin-bottom: 16px; color: inherit; text-decoration: none; opacity: .75; font-size: 13px; }}
  footer {{ margin-top: 24px; font-size: 12px; opacity: .65; }}
</style></head><body>
<a class="back" href="/install">← Back to LectureLens</a>
<div class="card"><h1>Contact the Creator</h1><p style="margin:0;opacity:.75;">Questions, feedback, or hackathon collaborations — reach out directly:</p>
<div class="contact-row"><a class="btn" href="{gh}" target="_blank" rel="noopener">GitHub ↗</a>{li_html}</div></div>
<div class="card"><pre>{content}</pre></div>
<footer>© 2026 Team PIXEL TITANS · Members: Mayank Manrow, Krish Bansal, Harjot Singh, Japsimran</footer>
</body></html>"""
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
    notes_text = _retrieve_relevant_note_chunks(notes, payload.question)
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
        plan_hash = _hash_key(vid, payload.date, payload.level, payload.syllabus.strip(), payload.papers.strip(), str(len(topics)))
        plan_cache_key = f"plan:{vid}:{plan_hash}"
        cached_plan = db.get_cache(plan_cache_key)
        if cached_plan:
            plan_data, source = cached_plan
        else:
            plan_data, source = ai.build_exam_plan(
                topics=topics,
                exam_date=payload.date,
                level=payload.level,
                syllabus=payload.syllabus,
                papers=payload.papers,
            )
            db.set_cache(plan_cache_key, plan_data, source)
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
    cache_key = f"teachback:{payload.topic_id}:{_hash_key(payload.explanation.lower().strip())}"
    cached = db.get_cache(cache_key)
    if cached:
        data, source = cached
        return {**data, "topic_id": payload.topic_id, "topic_title": topic["title"], "source": source, "cached": True}
    data, source = ai.evaluate_teachback(topic, payload.explanation, lecture["transcript"])
    db.set_cache(cache_key, data, source)
    return {**data, "topic_id": payload.topic_id, "topic_title": topic["title"], "source": source, "cached": False}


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
    bucket = max(0, payload.second // 30)
    cache_key = f"explain:{payload.video_id}:{bucket}:{payload.language.lower().strip()}"
    cached = db.get_cache(cache_key)
    if cached:
        data, source = cached
        return {**data, "source": source, "cached": True}
    data, source = ai.explain_simpler(
        transcript=lecture["transcript"],
        second=payload.second,
        language=payload.language,
        topic_title=payload.topic_title or lecture["title"],
    )
    db.set_cache(cache_key, data, source)
    return {**data, "source": source, "cached": False}


@app.post("/basics")
def missing_basics(payload: BasicsIn):
    topic = db.get_topic(payload.topic_id)
    if not topic:
        raise HTTPException(status_code=404, detail="Topic not found")
    lecture = db.get_lecture(topic["video_id"])
    if not lecture:
        raise HTTPException(status_code=404, detail="Lecture not found")
    cache_key = f"basics:{payload.topic_id}"
    cached = db.get_cache(cache_key)
    if cached:
        data, source = cached
        return {**data, "topic_id": payload.topic_id, "source": source, "cached": True}
    data, source = ai.generate_missing_basics(topic, lecture["transcript"])
    db.set_cache(cache_key, data, source)
    return {**data, "topic_id": payload.topic_id, "source": source, "cached": False}


@app.post("/mywords")
def my_words(payload: MyWordsIn):
    lecture = db.get_lecture(payload.video_id)
    if not lecture:
        raise HTTPException(status_code=404, detail="Lecture not found")
    cache_key = f"mywords:{payload.video_id}:{_hash_key(payload.second_teacher_text.lower().strip())}"
    cached = db.get_cache(cache_key)
    if cached:
        data, source = cached
        return {**data, "source": source, "cached": True}
    data, source = ai.map_teacher_terms(payload.second_teacher_text, lecture["transcript"])
    db.set_cache(cache_key, data, source)
    return {**data, "source": source, "cached": False}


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
# Update 4: Auth & Billing (zero secrets in Git or extension)
# ---------------------------------------------------------------------------
_RUNTIME_AUTH_SECRET = os.getenv("AUTH_SECRET", "").strip() or secrets.token_hex(32)


def _hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    use_salt = salt or secrets.token_hex(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=use_salt.encode("utf-8"), n=2**14, r=8, p=1)
    return dk.hex(), use_salt


def _make_session_token(user_id: int, email: str) -> str:
    payload = base64.urlsafe_b64encode(f"{user_id}:{email}".encode("utf-8")).decode("ascii").rstrip("=")
    sig = hmac.new(_RUNTIME_AUTH_SECRET.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def _verify_session_token(auth_header: str | None) -> dict[str, Any] | None:
    if not auth_header:
        return None
    token = auth_header.replace("Bearer ", "", 1).strip()
    if "." not in token:
        return None
    payload, sig = token.split(".", 1)
    expected = hmac.new(_RUNTIME_AUTH_SECRET.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    padded = payload + "=" * (-len(payload) % 4)
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
        uid_str, _email = decoded.split(":", 1)
        return db.get_user_by_id(int(uid_str))
    except Exception:
        return None


def _require_user(authorization: str | None) -> dict[str, Any]:
    user = _verify_session_token(authorization)
    if not user:
        raise HTTPException(status_code=401, detail="Please sign in first.")
    return user


def _require_pro(authorization: str | None) -> dict[str, Any]:
    user = _require_user(authorization)
    if user.get("plan") != "pro":
        raise HTTPException(
            status_code=402,
            detail="Pro plan required. Complete payment and wait for verification to unlock this feature.",
        )
    return user


def _require_admin(x_admin_secret: str | None) -> None:
    expected = os.getenv("ADMIN_SECRET", "").strip()
    if not expected:
        raise HTTPException(status_code=503, detail="ADMIN_SECRET is not configured on the server.")
    if not x_admin_secret or not hmac.compare_digest(x_admin_secret.strip(), expected):
        raise HTTPException(status_code=403, detail="Invalid admin secret.")


def _billing_status() -> dict[str, Any]:
    from urllib.parse import quote

    rzp_id = os.getenv("RAZORPAY_KEY_ID", "").strip()
    rzp_secret = os.getenv("RAZORPAY_KEY_SECRET", "").strip()
    pay_link = os.getenv("PAYMENT_LINK_URL", "").strip()
    upi_id = os.getenv("UPI_ID", "").strip()
    upi_name = os.getenv("UPI_NAME", "LectureLens PIXEL TITANS").strip()
    raw_price = os.getenv("PRO_PRICE_INR", "1").strip()
    digits = re.sub(r"[^\d]", "", raw_price.split(".")[0])
    price_inr = int(digits) if digits else 1
    upi_uri = (
        f"upi://pay?pa={quote(upi_id)}&pn={quote(upi_name)}&am={price_inr}&cu=INR&tn={quote('LectureLens Pro')}"
        if upi_id
        else ""
    )
    live = bool((rzp_id and rzp_secret) or pay_link or upi_id)
    mode = "upi" if upi_id else ("live" if live else "free-beta-preview")
    return {
        "payments_configured": live,
        "mode": mode,
        "price_inr": price_inr,
        "currency": "INR",
        "razorpay_key_id": rzp_id,
        "payment_link_url": pay_link,
        "upi_id": upi_id,
        "upi_name": upi_name,
        "upi_uri": upi_uri,
    }


@app.post("/auth/signup")
def auth_signup(payload: SignupIn):
    if "@" not in payload.email or "." not in payload.email.split("@")[-1]:
        raise HTTPException(status_code=400, detail="Enter a valid email address.")
    pw_hash, salt = _hash_password(payload.password)
    user = db.create_user(payload.email, pw_hash, salt, name=payload.name)
    if not user:
        raise HTTPException(status_code=409, detail="An account with this email already exists.")
    token = _make_session_token(user["id"], user["email"])
    return {"token": token, "user": user, "billing": _billing_status()}


@app.post("/auth/login")
def auth_login(payload: LoginIn):
    row = db.get_user_by_email(payload.email)
    if not row:
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    pw_hash, _ = _hash_password(payload.password, salt=row["salt"])
    if not hmac.compare_digest(pw_hash, row["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    user = {k: row[k] for k in ("id", "email", "name", "plan", "payment_ref", "created_at")}
    token = _make_session_token(user["id"], user["email"])
    return {"token": token, "user": user, "billing": _billing_status()}


@app.get("/auth/me")
def auth_me(authorization: str | None = Header(default=None)):
    user = _verify_session_token(authorization)
    return {"authenticated": bool(user), "user": user, "billing": _billing_status()}


@app.get("/billing/config")
def billing_config():
    return _billing_status()


@app.post("/billing/checkout")
def billing_checkout(authorization: str | None = Header(default=None)):
    user = _require_user(authorization)
    status = _billing_status()
    if status["upi_id"]:
        return {
            "action": "upi",
            "upi_id": status["upi_id"],
            "upi_name": status["upi_name"],
            "upi_uri": status["upi_uri"],
            "price_inr": status["price_inr"],
            "billing": status,
        }
    if status["payment_link_url"]:
        return {"action": "redirect", "url": status["payment_link_url"], "billing": status}
    if status["payments_configured"] and status["razorpay_key_id"]:
        return {
            "action": "razorpay_ready",
            "key_id": status["razorpay_key_id"],
            "amount_paise": status["price_inr"] * 100,
            "currency": "INR",
            "billing": status,
        }
    # Safe free-beta preview unlock when payment keys aren't configured yet
    updated = db.set_user_plan(user["id"], "pro", payment_ref="beta-preview")
    return {
        "action": "beta_unlocked",
        "message": "Payments aren't live yet — Pro preview unlocked free for your account!",
        "user": updated,
        "billing": status,
    }


@app.post("/billing/upi-submit")
def billing_upi_submit(payload: UpiSubmitIn, authorization: str | None = Header(default=None)):
    """Record a student's UPI UTR/transaction reference for manual verification."""
    user = _require_user(authorization)
    clean_utr = payload.utr.strip()
    updated = db.set_user_plan(user["id"], "free", payment_ref=f"upi-pending:{clean_utr}")
    return {
        "submitted": True,
        "status": "pending_verification",
        "message": "UTR submitted! Your Pro access will activate once the payment is verified.",
        "user": updated,
    }


@app.post("/admin/verify-payment")
def admin_verify_payment(payload: AdminVerifyIn, x_admin_secret: str | None = Header(default=None)):
    """Admin-only endpoint to approve a verified UPI payment and unlock Pro."""
    _require_admin(x_admin_secret)
    row = db.get_user_by_email(payload.email)
    if not row:
        raise HTTPException(status_code=404, detail="User not found.")
    ref = payload.payment_ref.strip() or row.get("payment_ref", "").replace("upi-pending:", "upi-verified:")
    updated = db.set_user_plan(row["id"], payload.plan, payment_ref=ref)
    db.log_admin_action("verify_payment", payload.email, f"plan={payload.plan} ref={ref}")
    return {"verified": True, "user": updated}


# ---------------------------------------------------------------------------
# Admin Console UI & Management API (protected by ADMIN_SECRET)
# ---------------------------------------------------------------------------
@app.get("/admin", response_class=HTMLResponse, include_in_schema=False)
def serve_admin_console():
    admin_file = DASHBOARD_DIR / "admin.html"
    if not admin_file.exists():
        raise HTTPException(status_code=404, detail="Admin console not found")
    return FileResponse(str(admin_file))


def _metrics_snapshot() -> dict[str, Any]:
    total = _METRICS["requests_total"]
    return {
        "uptime_seconds": int(time.time() - _APP_STARTED_AT),
        "requests_total": total,
        "errors_4xx": _METRICS["errors_4xx"],
        "errors_5xx": _METRICS["errors_5xx"],
        "avg_latency_ms": round(_METRICS["total_latency_ms"] / total, 2) if total else 0.0,
        "top_routes": [{"route": r, "count": c} for r, c in _METRICS["by_route"].most_common(8)],
        "recent_errors": list(_METRICS["recent_errors"]),
    }


@app.get("/admin/metrics")
def admin_metrics(x_admin_secret: str | None = Header(default=None)):
    _require_admin(x_admin_secret)
    return _metrics_snapshot()


@app.get("/admin/overview")
def admin_overview(x_admin_secret: str | None = Header(default=None)):
    _require_admin(x_admin_secret)
    return {
        "stats": db.get_admin_stats(),
        "metrics": _metrics_snapshot(),
        "audit_logs": db.list_admin_logs(limit=40),
        "billing": _billing_status(),
        "ai": ai.get_ai_status(),
    }


@app.get("/admin/users")
def admin_list_users(q: str = "", plan: str = "", x_admin_secret: str | None = Header(default=None)):
    _require_admin(x_admin_secret)
    return {"users": db.list_users(q=q, plan=plan)}


@app.delete("/admin/users/{user_id}")
def admin_delete_user(user_id: int, x_admin_secret: str | None = Header(default=None)):
    _require_admin(x_admin_secret)
    target = db.get_user_by_id(user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found.")
    db.delete_user(user_id)
    db.log_admin_action("delete_user", target["email"], f"id={user_id}")
    return {"deleted": True, "id": user_id}


@app.get("/admin/packs")
def admin_list_packs(x_admin_secret: str | None = Header(default=None)):
    _require_admin(x_admin_secret)
    return {"packs": db.list_packs()}


@app.post("/admin/packs/{pack_id}/verify")
def admin_verify_pack(pack_id: int, payload: PackVerifyIn, x_admin_secret: str | None = Header(default=None)):
    _require_admin(x_admin_secret)
    updated = db.verify_pack(pack_id, payload.verified_by)
    if not updated:
        raise HTTPException(status_code=404, detail="Exam pack not found.")
    db.log_admin_action("verify_pack", updated["course_code"], f"by={payload.verified_by}")
    return {"pack": updated}


@app.delete("/admin/packs/{pack_id}")
def admin_delete_pack(pack_id: int, x_admin_secret: str | None = Header(default=None)):
    _require_admin(x_admin_secret)
    if not db.delete_pack(pack_id):
        raise HTTPException(status_code=404, detail="Exam pack not found.")
    db.log_admin_action("delete_pack", f"pack:{pack_id}", "deleted")
    return {"deleted": True, "id": pack_id}


@app.get("/admin/lectures")
def admin_list_lectures(x_admin_secret: str | None = Header(default=None)):
    _require_admin(x_admin_secret)
    return {"lectures": db.list_lectures()}


@app.delete("/admin/lectures/{video_id}")
def admin_delete_lecture(video_id: str, x_admin_secret: str | None = Header(default=None)):
    _require_admin(x_admin_secret)
    if not db.delete_lecture(video_id):
        raise HTTPException(status_code=404, detail="Lecture not found.")
    db.log_admin_action("delete_lecture", video_id, "deleted")
    return {"deleted": True, "video_id": video_id}


@app.post("/billing/verify-razorpay")
def billing_verify_razorpay(payload: RazorpayVerifyIn, authorization: str | None = Header(default=None)):
    user = _require_user(authorization)
    secret = os.getenv("RAZORPAY_KEY_SECRET", "").strip()
    if not secret:
        raise HTTPException(status_code=503, detail="RAZORPAY_KEY_SECRET is not configured on the server.")
    body = f"{payload.razorpay_order_id}|{payload.razorpay_payment_id}".encode("utf-8")
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, payload.razorpay_signature):
        raise HTTPException(status_code=400, detail="Invalid payment signature.")
    updated = db.set_user_plan(user["id"], "pro", payment_ref=payload.razorpay_payment_id)
    return {"verified": True, "user": updated}


# ---------------------------------------------------------------------------
# Update 4: PEC Exam Packs Endpoints (Pro-gated on server)
# ---------------------------------------------------------------------------
@app.get("/packs")
def list_exam_packs(branch: str = "", semester: str = "", authorization: str | None = Header(default=None)):
    _require_pro(authorization)
    return {"packs": db.list_packs(branch=branch, semester=semester)}


@app.post("/packs")
def create_exam_pack(payload: PackIn):
    pack = db.create_pack(
        course_code=payload.course_code,
        title=payload.title,
        branch=payload.branch,
        semester=payload.semester,
        description=payload.description,
        items=[it.model_dump() for it in payload.items],
    )
    return {"pack": pack}


@app.post("/packs/{pack_id}/verify")
def verify_exam_pack(pack_id: int, payload: PackVerifyIn):
    updated = db.verify_pack(pack_id, payload.verified_by)
    if not updated:
        raise HTTPException(status_code=404, detail="Exam pack not found")
    return {"pack": updated}


@app.delete("/packs/{pack_id}")
def delete_exam_pack(pack_id: int):
    if not db.delete_pack(pack_id):
        raise HTTPException(status_code=404, detail="Exam pack not found")
    return {"deleted": True, "id": pack_id}


# ---------------------------------------------------------------------------
# Update 4: Night-Before Rescue (Timed Plan + Mock Test)
# ---------------------------------------------------------------------------
@app.post("/rescue/plan")
def night_before_rescue_plan(payload: RescuePlanIn, authorization: str | None = Header(default=None)):
    _require_pro(authorization)
    total_minutes = max(30, int(round(payload.hours_available * 60)))
    mock_minutes = min(30, max(15, total_minutes // 5))
    study_budget = max(15, total_minutes - mock_minutes)

    lectures = [db.get_lecture(payload.video_id)] if payload.video_id else db.list_lectures(device_id=payload.device_id)
    lectures = [l for l in lectures if l]
    marks = db.get_marks(device_id=payload.device_id)

    candidates: list[dict[str, Any]] = []
    for lec in lectures:
        vid = lec["video_id"]
        topics = db.get_topics(vid)
        lec_marks = [m for m in marks if m["video_id"] == vid and m["kind"] in ("lost", "wrong", "doubt")]
        for t in topics:
            weak_hits = sum(1 for m in lec_marks if t["start"] - 15 <= m["second"] <= t["end"] + 15)
            score = (5 if t.get("exam_question") else 0) + (3 if t.get("priority") == "high" else 1) + (weak_hits * 4)
            candidates.append(
                {
                    "video_id": vid,
                    "lecture_title": lec["title"],
                    "topic_id": t["id"],
                    "title": t["title"],
                    "start": t["start"],
                    "end": t["end"],
                    "priority": t["priority"],
                    "exam_question": t.get("exam_question", ""),
                    "weak_hits": weak_hits,
                    "score": score,
                }
            )

    candidates.sort(key=lambda c: (-c["score"], -c["weak_hits"], c["start"]))
    selected = candidates[: max(1, min(len(candidates), max(3, study_budget // 15)))]

    blocks: list[dict[str, Any]] = []
    cursor = 0
    if selected:
        total_score = sum(max(1, s["score"]) for s in selected)
        for idx, s in enumerate(selected):
            alloc = max(10, int(round(study_budget * (max(1, s["score"]) / total_score))))
            if idx == len(selected) - 1:
                alloc = max(5, study_budget - cursor)
            if cursor >= study_budget:
                break
            alloc = min(alloc, study_budget - cursor)
            blocks.append(
                {
                    "kind": "study",
                    "start_min": cursor,
                    "end_min": cursor + alloc,
                    "minutes": alloc,
                    "video_id": s["video_id"],
                    "lecture_title": s["lecture_title"],
                    "topic_id": s["topic_id"],
                    "title": s["title"],
                    "timestamp": s["start"],
                    "reason": "Exam match" if s["exam_question"] else ("Weak spot" if s["weak_hits"] else "High priority"),
                }
            )
            cursor += alloc

    blocks.append(
        {
            "kind": "mock",
            "start_min": cursor,
            "end_min": cursor + mock_minutes,
            "minutes": mock_minutes,
            "video_id": payload.video_id or "",
            "lecture_title": "Timed Mock Test",
            "topic_id": None,
            "title": "Run Night-Before Timed Mock Test",
            "timestamp": 0,
            "reason": "Test retention & fix last mistakes",
        }
    )

    return {
        "hours_available": payload.hours_available,
        "total_minutes": cursor + mock_minutes,
        "study_minutes": cursor,
        "mock_minutes": mock_minutes,
        "blocks": blocks,
        "has_lectures": bool(selected),
    }


@app.post("/rescue/mock")
def night_before_rescue_mock(payload: RescueMockIn, authorization: str | None = Header(default=None)):
    _require_pro(authorization)
    lectures = [db.get_lecture(payload.video_id)] if payload.video_id else db.list_lectures(device_id=payload.device_id)
    lectures = [l for l in lectures if l]
    if not lectures:
        raise HTTPException(status_code=404, detail="Open at least one YouTube lecture first to generate a mock test.")

    marks = db.get_marks(device_id=payload.device_id)
    topic_pool: list[tuple[dict[str, Any], dict[str, Any], int]] = []
    for lec in lectures:
        vid = lec["video_id"]
        full_lec = db.get_lecture(vid)
        if not full_lec:
            continue
        lec_marks = [m for m in marks if m["video_id"] == vid and m["kind"] in ("lost", "wrong")]
        for t in db.get_topics(vid):
            hits = sum(1 for m in lec_marks if t["start"] - 15 <= m["second"] <= t["end"] + 15)
            score = (5 if t.get("exam_question") else 0) + (3 if t.get("priority") == "high" else 1) + (hits * 4)
            topic_pool.append((full_lec, t, score))

    topic_pool.sort(key=lambda x: (-x[2], x[1]["start"]))
    questions: list[dict[str, Any]] = []
    source = "cache"

    for full_lec, tp, _ in topic_pool:
        if len(questions) >= payload.question_count:
            break
        existing = db.get_quizzes(tp["id"])
        if existing:
            for q in existing:
                if len(questions) >= payload.question_count:
                    break
                questions.append({**q, "video_id": full_lec["video_id"], "lecture_title": full_lec["title"], "topic_title": tp["title"]})
        else:
            data, src = ai.generate_quiz(tp, full_lec["transcript"])
            source = src
            saved = db.save_quizzes(tp["id"], data.get("questions", []), replace=True)
            for q in saved:
                if len(questions) >= payload.question_count:
                    break
                questions.append({**q, "video_id": full_lec["video_id"], "lecture_title": full_lec["title"], "topic_title": tp["title"]})

    duration_minutes = max(5, len(questions) * 2)
    return {
        "question_count": len(questions),
        "duration_minutes": duration_minutes,
        "questions": questions[: payload.question_count],
        "source": source,
    }


# ---------------------------------------------------------------------------
# Update 4: Anonymous Opt-In Batch Confusion Map
# ---------------------------------------------------------------------------
@app.get("/confusion/opt-in")
def confusion_opt_in_status(device_id: str = "default-device"):
    return {"device_id": device_id, "opt_in": db.get_confusion_opt_in(device_id)}


@app.post("/confusion/opt-in")
def confusion_opt_in_update(payload: ConfusionOptIn):
    return db.set_confusion_opt_in(payload.device_id, payload.opt_in)


@app.get("/confusion/{video_id}")
def confusion_heatmap(
    video_id: str,
    bucket_seconds: int = Query(30, ge=10, le=120),
    authorization: str | None = Header(default=None),
):
    _require_pro(authorization)
    return db.get_confusion_heatmap(video_id, bucket_seconds=bucket_seconds)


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
