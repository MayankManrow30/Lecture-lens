"""Comprehensive unit & integration tests for LectureLens 2.0 API.

Run with:
    python3 -m unittest discover -s server/tests -v
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# Use isolated temp DB for every test run
_TMP_DB = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_TMP_DB.close()
os.environ["DB_PATH"] = _TMP_DB.name
os.environ["GEMINI_API_KEY"] = ""
os.environ["GROQ_API_KEY"] = ""
os.environ["ALLOW_OFFLINE_FALLBACK"] = "true"

SERVER_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SERVER_DIR))

from fastapi.testclient import TestClient  # noqa: E402

import ai  # noqa: E402
import db  # noqa: E402
import main  # noqa: E402

db.init_db(_TMP_DB.name)
client = TestClient(main.app)


SAMPLE_LECTURE = {
    "video_id": "test-newton-01",
    "title": "Newton Laws Crash Course",
    "duration": 360,
    "channel": "Physics Tutor",
    "transcript": [
        {"start": 0, "duration": 20, "text": "Inertia is defined as resistance to any change in motion."},
        {"start": 25, "duration": 25, "text": "Newton second law gives force equals mass times acceleration, F = m * a."},
        {"start": 60, "duration": 30, "text": "For example, let's solve a 5 kg block with 2 m/s^2 acceleration giving 10 N."},
        {"start": 100, "duration": 30, "text": "Momentum is defined as mass times velocity p = m * v."},
        {"start": 140, "duration": 30, "text": "Kinetic energy is given by KE = 1/2 m v^2 and grows quadratically with speed."},
        {"start": 190, "duration": 30, "text": "Thanks for subscribing and check the course links in the description."},
    ],
}


class TestLectureLensAPI(unittest.TestCase):
    def test_01_health_and_dashboard(self):
        r = client.get("/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "ok")

        d = client.get("/dashboard")
        self.assertEqual(d.status_code, 200)
        self.assertIn("LectureLens", d.text)
        self.assertIn("PIXEL TITANS", d.text)
        self.assertNotIn("AI Provider Status", d.text)
        self.assertNotIn("Extension Sync", d.text)

    def test_02_bad_ai_output_does_not_crash(self):
        # Verify safe_parse_json handles junk gracefully
        self.assertIsNone(ai.safe_parse_json("not json at all {{{"))
        self.assertIsNone(ai.safe_parse_json("```json\n[1, 2, 3]\n```"))
        self.assertEqual(ai.safe_parse_json('here you go: ```json\n{"ok": true}\n```'), {"ok": True})

        # Simulate Gemini returning garbage string -> server falls back safely without crashing
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"}), mock.patch.object(
            ai, "_call_gemini", return_value="COMPLETELY BROKEN OUTPUT !!!"
        ):
            data, source = ai.generate_topics("Broken Test", SAMPLE_LECTURE["transcript"], 240)
            self.assertEqual(source, "offline-fallback")
            self.assertTrue(len(data["topics"]) >= 1)

    def test_03_create_lecture_and_caching(self):
        r1 = client.post("/lectures", json=SAMPLE_LECTURE)
        self.assertEqual(r1.status_code, 200)
        body1 = r1.json()
        self.assertFalse(body1["cached"])
        self.assertGreaterEqual(len(body1["topics"]), 2)
        for t in body1["topics"]:
            self.assertIn(t["type"], ("key", "definition", "example"))
            self.assertLess(t["start"], t["end"])

        # Second call returns cached topics
        r2 = client.post("/lectures", json=SAMPLE_LECTURE)
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.json()["cached"])

    def test_04_tutor_timestamps_and_off_topic_refusal(self):
        # On-topic English
        r_on = client.post(
            "/ask",
            json={"video_id": "test-newton-01", "question": "What is momentum?", "language": "English"},
        )
        self.assertEqual(r_on.status_code, 200)
        self.assertTrue(r_on.json()["covered"])
        self.assertGreaterEqual(len(r_on.json()["timestamps"]), 1)

        # On-topic Hinglish
        r_hi = client.post(
            "/ask",
            json={"video_id": "test-newton-01", "question": "What is inertia?", "language": "Hinglish"},
        )
        self.assertEqual(r_hi.status_code, 200)
        self.assertEqual(r_hi.json()["language"], "Hinglish")
        self.assertTrue(r_hi.json()["covered"])

        # Off-topic politely refused
        r_off = client.post(
            "/ask",
            json={"video_id": "test-newton-01", "question": "How do I bake chocolate cake?", "language": "English"},
        )
        self.assertEqual(r_off.status_code, 200)
        self.assertFalse(r_off.json()["covered"])
        self.assertEqual(r_off.json()["timestamps"], [])
        self.assertIn("not cover", r_off.json()["answer"].lower())

    def test_05_quiz_and_mistake_replay(self):
        topics = client.get("/lectures/test-newton-01").json()["topics"]
        tid = topics[0]["id"]
        q1 = client.post("/quiz", json={"topic_id": tid})
        self.assertEqual(q1.status_code, 200)
        qs = q1.json()["questions"]
        self.assertGreaterEqual(len(qs), 2)
        for q in qs:
            self.assertIn("start", q)
            self.assertGreaterEqual(len(q["options"]), 2)

        # Mistake replay: similar question
        q2 = client.post("/quiz", json={"topic_id": tid, "similar_to": qs[0]["question"]})
        self.assertEqual(q2.status_code, 200)
        self.assertGreaterEqual(len(q2.json()["questions"]), 1)

    def test_06_exam_plan_and_exam_match(self):
        r = client.post(
            "/plan",
            json={
                "device_id": "dev-test",
                "video_id": "test-newton-01",
                "date": "2026-12-30",
                "level": "Intermediate",
                "syllabus": "Momentum and Newton laws",
                "papers": "Q1. State the formula for momentum and define it.\nQ2. Explain quantum teleportation in detail.",
            },
        )
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertGreaterEqual(len(body["matches"]), 1)
        # Actual question text must be preserved
        matched_questions = " ".join(m["exam_question"] for m in body["matches"])
        self.assertIn("momentum", matched_questions.lower())
        # Quantum teleportation has no match and must not appear
        self.assertNotIn("quantum", matched_questions.lower())
        self.assertGreater(body["recommended_minutes"], 0)

    def test_07_marks_search_and_sheet(self):
        m1 = client.post(
            "/marks",
            json={"device_id": "dev-test", "video_id": "test-newton-01", "second": 100, "kind": "lost", "note": "Missed momentum units"},
        )
        m2 = client.post(
            "/marks",
            json={"device_id": "dev-test", "video_id": "test-newton-01", "second": 25, "kind": "got", "note": "Clear"},
        )
        m3 = client.post(
            "/marks",
            json={"device_id": "dev-test", "video_id": "test-newton-01", "second": 140, "kind": "wrong", "note": "Forgot 1/2"},
        )
        self.assertEqual(m1.status_code, 200)
        self.assertEqual(m2.status_code, 200)
        self.assertEqual(m3.status_code, 200)

        s = client.get("/search?q=momentum")
        self.assertEqual(s.status_code, 200)
        self.assertGreaterEqual(s.json()["count"], 1)
        self.assertIn("&t=100s", s.json()["results"][0]["url"])

        sheet = client.get("/sheet/test-newton-01?device_id=dev-test")
        self.assertEqual(sheet.status_code, 200)
        self.assertGreaterEqual(len(sheet.json()["lost_marks"]), 1)
        self.assertGreaterEqual(len(sheet.json()["wrong_answers"]), 1)

        sheet_html = client.get("/sheet/test-newton-01/print?device_id=dev-test")
        self.assertEqual(sheet_html.status_code, 200)
        self.assertIn("Exam Night Sheet", sheet_html.text)

    def test_08_phase3_and_dashboard_summary(self):
        topics = client.get("/lectures/test-newton-01").json()["topics"]
        tid = topics[0]["id"]

        tb = client.post("/teachback", json={"topic_id": tid, "explanation": "Inertia resists change in motion."})
        self.assertEqual(tb.status_code, 200)
        self.assertIn("score", tb.json())

        ex = client.post("/explain", json={"video_id": "test-newton-01", "second": 25, "language": "English"})
        self.assertEqual(ex.status_code, 200)
        self.assertTrue(len(ex.json()["explanation"]) > 10)

        br = client.post("/board", json={"image": "data:image/jpeg;base64,tiny", "video_id": "test-newton-01", "second": 30})
        self.assertEqual(br.status_code, 200)
        self.assertFalse(br.json()["readable"])

        mb = client.post("/basics", json={"topic_id": tid})
        self.assertEqual(mb.status_code, 200)
        self.assertGreaterEqual(len(mb.json()["checks"]), 1)

        mw = client.post("/mywords", json={"video_id": "test-newton-01", "second_teacher_text": "inertia, linear momentum"})
        self.assertEqual(mw.status_code, 200)
        self.assertGreaterEqual(len(mw.json()["mappings"]), 2)

        df = client.post("/derive", json={"formula": "KE = 1/2 m v^2"})
        self.assertEqual(df.status_code, 200)
        self.assertIn("ai-generated", df.json()["ai_notice"].lower())
        self.assertTrue(df.json()["graph"]["enabled"])

        dash = client.get("/dashboard/summary?device_id=dev-test")
        self.assertEqual(dash.status_code, 200)
        stats = dash.json()["stats"]
        self.assertEqual(stats["lectures_count"], 1)
        self.assertEqual(stats["lost_count"], 1)
        self.assertEqual(stats["wrong_count"], 1)
        self.assertEqual(stats["got_count"], 1)

    def test_09_final_lecture_quiz_and_install_routes(self):
        lq = client.post("/quiz/lecture", json={"video_id": "test-newton-01", "count": 3})
        self.assertEqual(lq.status_code, 200)
        qs = lq.json()["questions"]
        self.assertGreaterEqual(len(qs), 1)
        self.assertIn("start", qs[0])
        self.assertIn("topic_title", qs[0])

        inst = client.get("/install")
        self.assertEqual(inst.status_code, 200)
        self.assertIn("/download/extension", inst.text)
        self.assertIn("/download/firefox", inst.text)
        self.assertIn("/download/safari", inst.text)
        self.assertIn('<div class="intro-sub">built by PIXEL TITANS</div>', inst.text)
        for member in ("Mayank Manrow", "Krish Bansal", "Harjot Singh", "Japsimran"):
            self.assertIn(member, inst.text)

        zp = client.get("/download/extension")
        self.assertEqual(zp.status_code, 200)
        self.assertIn("application/zip", zp.headers.get("content-type", ""))

        import io, json, zipfile
        fz = client.get("/download/firefox")
        self.assertEqual(fz.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(fz.content)) as z:
            fm = json.loads(z.read("manifest.json"))
            self.assertIn("gecko", fm["browser_specific_settings"])

        sz = client.get("/download/safari")
        self.assertEqual(sz.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(sz.content)) as z:
            self.assertIn("README-MAC-SAFARI.txt", z.namelist())
            self.assertIn("extension/manifest.json", z.namelist())

    def test_10_notes_upload_and_tutor_integration(self):
        saved = client.post(
            "/notes",
            json={
                "device_id": "dev-notes",
                "video_id": "test-newton-01",
                "filename": "class-notes.txt",
                "content": "Planck constant is approximately 6.626e-34 joule seconds.",
            },
        )
        self.assertEqual(saved.status_code, 200)
        nid = saved.json()["note"]["id"]

        listed = client.get("/notes?device_id=dev-notes&video_id=test-newton-01")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(len(listed.json()["notes"]), 1)

        ask_notes = client.post(
            "/ask",
            json={
                "video_id": "test-newton-01",
                "device_id": "dev-notes",
                "question": "What is Planck constant?",
                "language": "English",
            },
        )
        self.assertEqual(ask_notes.status_code, 200)
        self.assertTrue(ask_notes.json()["covered"])
        self.assertTrue(ask_notes.json().get("from_notes"))

        deleted = client.delete(f"/notes/{nid}")
        self.assertEqual(deleted.status_code, 200)

    def test_11_token_efficiency_caching(self):
        topics = client.get("/lectures/test-newton-01").json()["topics"]
        tid = topics[0]["id"]

        # Explain simpler caches per 30s bucket & language
        e1 = client.post("/explain", json={"video_id": "test-newton-01", "second": 145, "language": "English"}).json()
        e2 = client.post("/explain", json={"video_id": "test-newton-01", "second": 148, "language": "English"}).json()
        self.assertFalse(e1.get("cached"))
        self.assertTrue(e2.get("cached"))

        # Missing basics caches per topic_id
        b1 = client.post("/basics", json={"topic_id": tid}).json()
        b2 = client.post("/basics", json={"topic_id": tid}).json()
        self.assertTrue(b2.get("cached"))

        # My Words caches per video + input text
        m1 = client.post("/mywords", json={"video_id": "test-newton-01", "second_teacher_text": "inertia mass"}).json()
        m2 = client.post("/mywords", json={"video_id": "test-newton-01", "second_teacher_text": "inertia mass"}).json()
        self.assertTrue(m2.get("cached"))

        # Teach It Back caches per topic + explanation
        t1 = client.post("/teachback", json={"topic_id": tid, "explanation": "Inertia resists any change."}).json()
        t2 = client.post("/teachback", json={"topic_id": tid, "explanation": "Inertia resists any change."}).json()
        self.assertTrue(t2.get("cached"))

    def test_12_store_config_privacy_and_minified_bundle(self):
        import io, zipfile

        cfg = client.get("/config/stores")
        self.assertEqual(cfg.status_code, 200)
        cfg_json = cfg.json()
        for key in ("edge_url", "firefox_url", "github_url", "linkedin_url"):
            self.assertIn(key, cfg_json)
        self.assertIn("github.com/MayankManrow30", cfg_json["github_url"])
        self.assertIn("linkedin.com/in/mayankmanrow", cfg_json["linkedin_url"])

        priv = client.get("/privacy")
        self.assertEqual(priv.status_code, 200)
        self.assertIn("Contact the Creator", priv.text)
        self.assertIn("GitHub", priv.text)
        self.assertIn("https://www.linkedin.com/in/mayankmanrow/", priv.text)
        for member in ("Mayank Manrow", "Krish Bansal", "Harjot Singh", "Japsimran"):
            self.assertIn(member, priv.text)

        raw_content_js = (SERVER_DIR.parent / "extension" / "content.js").read_bytes()

        # Verify Chrome/Edge ZIP streams minified content from dist-extension/
        zp = client.get("/download/extension")
        self.assertEqual(zp.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(zp.content)) as z:
            min_js = z.read("content.js")
            self.assertLess(len(min_js), len(raw_content_js))
            self.assertNotIn(b"/*", min_js)

        # Verify Firefox ZIP also uses minified content
        fz = client.get("/download/firefox")
        self.assertEqual(fz.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(fz.content)) as z:
            fmin_js = z.read("content.js")
            self.assertLess(len(fmin_js), len(raw_content_js))
            self.assertNotIn(b"/*", fmin_js)

        # Verify Safari/Mac ZIP also uses minified content & includes bash launcher
        sz = client.get("/download/safari")
        self.assertEqual(sz.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(sz.content)) as z:
            smin_js = z.read("extension/content.js")
            self.assertLess(len(smin_js), len(raw_content_js))
            self.assertNotIn(b"/*", smin_js)
            self.assertIn("run-lecturelens.sh", z.namelist())

        # Verify Chrome/Edge ZIP bundles both Unix and Windows launchers
        with zipfile.ZipFile(io.BytesIO(zp.content)) as z:
            self.assertIn("run-lecturelens.sh", z.namelist())
            self.assertIn("run-lecturelens.ps1", z.namelist())

        # Verify terminal installer endpoints
        sh = client.get("/script/install.sh")
        self.assertEqual(sh.status_code, 200)
        self.assertIn("safari-web-extension-converter", sh.text)
        self.assertIn("--load-extension=", sh.text)

        ps = client.get("/script/install.ps1")
        self.assertEqual(ps.status_code, 200)
        self.assertIn("msedge.exe", ps.text)
        self.assertIn("--load-extension=", ps.text)

        # Verify How to Use & Terminal Run drawer exists on /install
        inst = client.get("/install")
        self.assertIn("How to Use &amp; Run via Terminal", inst.text)
        self.assertIn("/script/install.sh", inst.text)
        self.assertIn("/script/install.ps1", inst.text)

    def test_13_auth_and_billing_foundation(self):
        # Signup
        su = client.post(
            "/auth/signup",
            json={"email": "student@pec.edu.in", "password": "strongpassword123", "name": "Test Student"},
        )
        self.assertEqual(su.status_code, 200)
        token = su.json()["token"]
        self.assertEqual(su.json()["user"]["plan"], "free")

        # Duplicate rejected
        dup = client.post(
            "/auth/signup",
            json={"email": "student@pec.edu.in", "password": "strongpassword123"},
        )
        self.assertEqual(dup.status_code, 409)

        # Wrong password rejected
        bad = client.post("/auth/login", json={"email": "student@pec.edu.in", "password": "wrong"})
        self.assertEqual(bad.status_code, 401)

        # Login & /auth/me
        li = client.post("/auth/login", json={"email": "student@pec.edu.in", "password": "strongpassword123"})
        self.assertEqual(li.status_code, 200)
        me = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(me.status_code, 200)
        self.assertTrue(me.json()["authenticated"])

        # Checkout in free-beta mode unlocks Pro preview safely without charging
        co = client.post("/billing/checkout", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(co.status_code, 200)
        self.assertEqual(co.json()["action"], "beta_unlocked")
        self.assertEqual(co.json()["user"]["plan"], "pro")

    def test_14_pec_exam_packs(self):
        # Create a Pro test user via admin verify
        with mock.patch.dict(os.environ, {"ADMIN_SECRET": "test-admin-secret"}):
            su = client.post("/auth/signup", json={"email": "pro@pec.edu.in", "password": "strongpassword123"})
            tok = su.json()["token"] if su.status_code == 200 else client.post("/auth/login", json={"email": "pro@pec.edu.in", "password": "strongpassword123"}).json()["token"]
            client.post("/admin/verify-payment", headers={"X-Admin-Secret": "test-admin-secret"}, json={"email": "pro@pec.edu.in", "plan": "pro"})
        hdr = {"Authorization": f"Bearer {tok}"}

        packs = client.get("/packs", headers=hdr).json()["packs"]
        self.assertGreaterEqual(len(packs), 3)

        created = client.post(
            "/packs",
            json={
                "course_code": "EC102",
                "title": "Digital Electronics Crash Pack",
                "branch": "ECE",
                "semester": "Sem 2",
                "description": "K-Maps, flip-flops, and counters.",
                "items": [{"topic": "K-Map Simplification", "url": "https://www.youtube.com", "tag": "PYQ High"}],
            },
        )
        self.assertEqual(created.status_code, 200)
        pid = created.json()["pack"]["id"]
        self.assertFalse(created.json()["pack"]["verified"])

        verified = client.post(f"/packs/{pid}/verify", json={"verified_by": "Harjot Singh"})
        self.assertEqual(verified.status_code, 200)
        self.assertTrue(verified.json()["pack"]["verified"])

        filtered = client.get("/packs?branch=ECE&semester=Sem+2", headers=hdr).json()["packs"]
        self.assertTrue(any(p["id"] == pid for p in filtered))

        deleted = client.delete(f"/packs/{pid}")
        self.assertEqual(deleted.status_code, 200)

    def test_15_night_before_rescue(self):
        tok = client.post("/auth/login", json={"email": "pro@pec.edu.in", "password": "strongpassword123"}).json()["token"]
        hdr = {"Authorization": f"Bearer {tok}"}
        rp = client.post("/rescue/plan", headers=hdr, json={"device_id": "dev-test", "hours_available": 3.0})
        self.assertEqual(rp.status_code, 200)
        body = rp.json()
        self.assertTrue(body["has_lectures"])
        self.assertGreaterEqual(len(body["blocks"]), 2)
        self.assertEqual(body["blocks"][-1]["kind"], "mock")

        mk = client.post("/rescue/mock", headers=hdr, json={"device_id": "dev-test", "question_count": 4})
        self.assertEqual(mk.status_code, 200)
        self.assertGreaterEqual(mk.json()["question_count"], 1)
        self.assertGreaterEqual(mk.json()["duration_minutes"], 5)
        self.assertIn("video_id", mk.json()["questions"][0])

    def test_16_batch_confusion_map_opt_in_privacy(self):
        tok = client.post("/auth/login", json={"email": "pro@pec.edu.in", "password": "strongpassword123"}).json()["token"]
        hdr = {"Authorization": f"Bearer {tok}"}
        # Default is opted out -> dev-test marks not counted yet
        st0 = client.get("/confusion/opt-in?device_id=dev-test").json()
        self.assertFalse(st0["opt_in"])
        hm0 = client.get("/confusion/test-newton-01", headers=hdr).json()
        self.assertEqual(hm0["total_signals"], 0)

        # Opt in -> marks aggregated anonymously (no device_id leaked!)
        client.post("/confusion/opt-in", json={"device_id": "dev-test", "opt_in": True})
        hm1 = client.get("/confusion/test-newton-01", headers=hdr).json()
        self.assertTrue(hm1["anonymous"])
        self.assertGreaterEqual(hm1["total_signals"], 2)
        self.assertNotIn("dev-test", str(hm1))

        # Opt back out -> immediately excluded
        client.post("/confusion/opt-in", json={"device_id": "dev-test", "opt_in": False})
        hm2 = client.get("/confusion/test-newton-01", headers=hdr).json()
        self.assertEqual(hm2["total_signals"], 0)

    def test_17_upi_billing_flow(self):
        tok = client.post("/auth/login", json={"email": "student@pec.edu.in", "password": "strongpassword123"}).json()["token"]
        with mock.patch.dict(os.environ, {"UPI_ID": "pixeltitans@upi", "UPI_NAME": "PIXEL TITANS", "PRO_PRICE_INR": "99"}):
            cfg = client.get("/billing/config").json()
            self.assertEqual(cfg["mode"], "upi")
            self.assertIn("upi://pay?pa=pixeltitans%40upi", cfg["upi_uri"])
            co = client.post("/billing/checkout", headers={"Authorization": f"Bearer {tok}"}).json()
            self.assertEqual(co["action"], "upi")
            sub = client.post("/billing/upi-submit", headers={"Authorization": f"Bearer {tok}"}, json={"utr": "123456789012"}).json()
            self.assertEqual(sub["status"], "pending_verification")
            self.assertIn("upi-pending:123456789012", sub["user"]["payment_ref"])

    def test_18_strict_pro_gating_and_admin_verification(self):
        import io, zipfile

        # 1. Guest (no token) -> 401 blocked on all paid routes
        self.assertEqual(client.get("/packs").status_code, 401)
        self.assertEqual(client.post("/rescue/plan", json={"device_id": "dev-test"}).status_code, 401)
        self.assertEqual(client.post("/rescue/mock", json={"device_id": "dev-test"}).status_code, 401)
        self.assertEqual(client.get("/confusion/test-newton-01").status_code, 401)

        # 2. Free user who submitted UTR but is NOT yet verified -> 402 Payment Required
        free_tok = client.post("/auth/login", json={"email": "student@pec.edu.in", "password": "strongpassword123"}).json()["token"]
        free_hdr = {"Authorization": f"Bearer {free_tok}"}
        self.assertEqual(client.get("/packs", headers=free_hdr).status_code, 402)
        self.assertEqual(client.post("/rescue/plan", headers=free_hdr, json={"device_id": "dev-test"}).status_code, 402)
        self.assertEqual(client.post("/rescue/mock", headers=free_hdr, json={"device_id": "dev-test"}).status_code, 402)
        self.assertEqual(client.get("/confusion/test-newton-01", headers=free_hdr).status_code, 402)

        # 3. Wrong admin secret -> 403 Forbidden
        with mock.patch.dict(os.environ, {"ADMIN_SECRET": "real-admin-key"}):
            bad_admin = client.post("/admin/verify-payment", headers={"X-Admin-Secret": "wrong-key"}, json={"email": "student@pec.edu.in", "plan": "pro"})
            self.assertEqual(bad_admin.status_code, 403)
            # Real admin secret approves payment -> Pro unlocked!
            ok_admin = client.post("/admin/verify-payment", headers={"X-Admin-Secret": "real-admin-key"}, json={"email": "student@pec.edu.in", "plan": "pro"})
            self.assertEqual(ok_admin.status_code, 200)
            self.assertEqual(ok_admin.json()["user"]["plan"], "pro")

        # 4. Now verified user gets 200 OK on all paid routes
        self.assertEqual(client.get("/packs", headers=free_hdr).status_code, 200)
        self.assertEqual(client.post("/rescue/plan", headers=free_hdr, json={"device_id": "dev-test"}).status_code, 200)
        self.assertEqual(client.get("/confusion/test-newton-01", headers=free_hdr).status_code, 200)

        # 5. Extension ZIP contains zero admin/payment secrets
        zp = client.get("/download/extension")
        with zipfile.ZipFile(io.BytesIO(zp.content)) as z:
            bundle = b"".join(z.read(n) for n in z.namelist() if n.endswith((".js", ".html", ".json")))
            self.assertNotIn(b"ADMIN_SECRET", bundle)
            self.assertNotIn(b"RAZORPAY_KEY_SECRET", bundle)
            self.assertNotIn(b"/admin/verify-payment", bundle)

    def test_19_admin_console_rate_limit_metrics_and_rag(self):
        # /admin HTML page loads cleanly and contains no hardcoded secrets
        page = client.get("/admin")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Admin Sign In", page.text)
        self.assertIn("X-Process-Time-Ms", page.headers)
        self.assertEqual(page.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertIn("X-RateLimit-Limit", page.headers)

        # Protected endpoints reject bad secret
        with mock.patch.dict(os.environ, {"ADMIN_SECRET": "top-secret-admin"}):
            self.assertEqual(client.get("/admin/overview").status_code, 403)
            hdr = {"X-Admin-Secret": "top-secret-admin"}
            ov = client.get("/admin/overview", headers=hdr)
            self.assertEqual(ov.status_code, 200)
            self.assertIn("users_total", ov.json()["stats"])
            self.assertIn("avg_latency_ms", ov.json()["metrics"])

            users = client.get("/admin/users", headers=hdr).json()["users"]
            self.assertGreaterEqual(len(users), 1)
            packs = client.get("/admin/packs", headers=hdr).json()["packs"]
            self.assertGreaterEqual(len(packs), 3)
            lecs = client.get("/admin/lectures", headers=hdr).json()["lectures"]
            self.assertGreaterEqual(len(lecs), 1)

            # Audit log records actions
            self.assertGreaterEqual(len(ov.json()["audit_logs"]), 1)

        # Lightweight RAG retrieves most relevant note chunk
        sample_notes = [
            {"filename": "history.txt", "content": "Ancient empires traded spices along the silk road for centuries."},
            {"filename": "physics.txt", "content": "Planck constant h equals 6.626e-34 J*s and defines photon energy E = h f."},
        ]
        rag_out = main._retrieve_relevant_note_chunks(sample_notes, "What is Planck constant?", max_chars=250)
        self.assertIn("physics.txt", rag_out)
        self.assertIn("Planck", rag_out)


if __name__ == "__main__":
    unittest.main()
