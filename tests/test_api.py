"""Integration tests for FastAPI endpoints in api.py."""

import io
import json
import os
import tempfile
import unittest
from unittest.mock import patch

# Ensure required env vars exist before importing api
os.environ.setdefault("SMM_API_TOKEN", "test-secret-token-123")
os.environ.setdefault("SMM_PASSWORD", "test-dashboard-pass-456")

from fastapi.testclient import TestClient

import api
import database as db
import scheduler as sched


class ApiIntegrationTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_db_path = db.DB_PATH
        self._orig_upload_dir = api.UPLOAD_DIR
        self._orig_films_dir = api.FILMS_DIR
        self._orig_sched_upload = sched.UPLOAD_DIR

        db.DB_PATH = os.path.join(self._tmpdir.name, "api_test.sqlite3")
        api.UPLOAD_DIR = os.path.join(self._tmpdir.name, "uploads")
        api.FILMS_DIR = os.path.join(api.UPLOAD_DIR, "films")
        sched.UPLOAD_DIR = api.UPLOAD_DIR
        os.makedirs(api.FILMS_DIR, exist_ok=True)
        db.init_db()

        with api._login_lock:
            api._login_failures.clear()

        self.headers = {"Authorization": f"Bearer {api.API_TOKEN}"}
        # Use TestClient without triggering background scheduler startup
        self.client = TestClient(api.app)

    def tearDown(self):
        db.DB_PATH = self._orig_db_path
        api.UPLOAD_DIR = self._orig_upload_dir
        api.FILMS_DIR = self._orig_films_dir
        sched.UPLOAD_DIR = self._orig_sched_upload
        self._tmpdir.cleanup()

    def test_health_and_auth_enforcement(self):
        r = self.client.get("/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "ok")

        self.assertEqual(self.client.get("/api/accounts").status_code, 401)
        self.assertEqual(
            self.client.get("/api/accounts", headers={"Authorization": "Bearer wrong"}).status_code,
            401,
        )
        self.assertEqual(self.client.get("/api/accounts", headers=self.headers).status_code, 200)

    def test_login_and_rate_limiting(self):
        ip_hdr = {"X-Real-IP": "198.51.100.77"}
        for _ in range(api.LOGIN_MAX_ATTEMPTS):
            r = self.client.post("/api/login", json={"password": "wrong"}, headers=ip_hdr)
            self.assertEqual(r.status_code, 401)

        # Next attempt must be rate-limited with 429
        r_blocked = self.client.post("/api/login", json={"password": api.DASHBOARD_PASSWORD}, headers=ip_hdr)
        self.assertEqual(r_blocked.status_code, 429)
        self.assertIn("Retry-After", r_blocked.headers)

        # A different IP can still log in cleanly
        r_ok = self.client.post(
            "/api/login",
            json={"password": api.DASHBOARD_PASSWORD},
            headers={"X-Real-IP": "198.51.100.88"},
        )
        self.assertEqual(r_ok.status_code, 200)
        self.assertEqual(r_ok.json()["token"], api.API_TOKEN)

    def test_account_crud_masks_secrets(self):
        with patch.object(api.sched, "reload"), \
             patch.object(api.publisher, "fetch_ig_account_info", return_value={"ig_username": "creator"}):
            r = self.client.post(
                "/api/accounts",
                json={"name": "Creator", "type": "instagram_facebook", "fb_access_token": "EAA_SECRET"},
                headers=self.headers,
            )
        self.assertEqual(r.status_code, 200)
        acc = r.json()
        self.assertEqual(acc["fb_access_token"], "***configured***")

        with patch.object(api.sched, "reload"):
            r_upd = self.client.put(
                f"/api/accounts/{acc['id']}",
                json={"name": "Creator Updated"},
                headers=self.headers,
            )
        self.assertEqual(r_upd.status_code, 200)
        self.assertEqual(r_upd.json()["name"], "Creator Updated")
        self.assertEqual(r_upd.json()["fb_access_token"], "***configured***")

        r_tok = self.client.get(f"/api/accounts/{acc['id']}/tokens", headers=self.headers)
        self.assertEqual(r_tok.status_code, 200)
        self.assertEqual(r_tok.json()["fb_access_token"], "EAA_SECRET")

        # Invalid account type rejected with 422
        r_bad = self.client.post("/api/accounts", json={"name": "Bad", "type": "tiktok"}, headers=self.headers)
        self.assertEqual(r_bad.status_code, 422)

    def test_schedule_validation(self):
        acc = db.create_account({"name": "A", "type": "instagram_facebook"})
        r_bad = self.client.put(
            f"/api/accounts/{acc['id']}/schedule",
            json={"publish_times": ["25:99"], "max_per_day": 1, "enabled": True},
            headers=self.headers,
        )
        self.assertEqual(r_bad.status_code, 422)

        with patch.object(api.sched, "reload"):
            r_ok = self.client.put(
                f"/api/accounts/{acc['id']}/schedule",
                json={"publish_times": ["09:15", "18:30"], "max_per_day": 2, "enabled": True},
                headers=self.headers,
            )
        self.assertEqual(r_ok.status_code, 200)
        self.assertEqual(r_ok.json()["publish_times"], ["09:15", "18:30"])

    def test_video_upload_validation_copy_update_and_media_serving(self):
        acc1 = db.create_account({"name": "IG1", "type": "instagram_facebook"})
        acc2 = db.create_account({"name": "YT1", "type": "youtube"})

        # Empty file rejected
        r_empty = self.client.post(
            f"/api/accounts/{acc1['id']}/videos/upload",
            files={"file": ("empty.mp4", io.BytesIO(b""), "video/mp4")},
            headers=self.headers,
        )
        self.assertEqual(r_empty.status_code, 400)

        # Valid upload with UTF-8 caption and subtitle
        r_up = self.client.post(
            f"/api/accounts/{acc1['id']}/videos/upload",
            files={
                "file": ("polish_clip.mov", io.BytesIO(b"fake-video-bytes"), "video/quicktime"),
                "subtitle": ("polish_clip.srt", io.BytesIO(b"1\n00:00:00,000 --> 00:00:01,000\nCze\xc5\x9b\xc4\x87\n"), "text/plain"),
            },
            data={"caption": "Zażółć gęślą jaźń", "yt_tags": '["historia","polska"]'},
            headers=self.headers,
        )
        self.assertEqual(r_up.status_code, 200)
        vid = r_up.json()
        self.assertEqual(vid["subtitle_file"], "polish_clip.srt")

        # Duplicate upload rejected with 409
        r_dup = self.client.post(
            f"/api/accounts/{acc1['id']}/videos/upload",
            files={"file": ("polish_clip.mov", io.BytesIO(b"fake-video-bytes"), "video/quicktime")},
            headers=self.headers,
        )
        self.assertEqual(r_dup.status_code, 409)

        # Serve video returns correct MIME type for .mov and blocks traversal
        r_media = self.client.get(
            f"/api/video-file/{acc1['id']}/queue/{vid['filename']}",
            headers=self.headers,
        )
        self.assertEqual(r_media.status_code, 200)
        self.assertEqual(r_media.headers["content-type"], "video/quicktime")

        r_trav = self.client.get(
            f"/api/video-file/{acc1['id']}/queue/..",
            headers=self.headers,
        )
        self.assertIn(r_trav.status_code, (400, 404))

        # Copy to YouTube account preserves yt_tags without double-encoding
        r_copy = self.client.post(
            f"/api/videos/{vid['id']}/copy",
            json={"target_account_id": acc2["id"]},
            headers=self.headers,
        )
        self.assertEqual(r_copy.status_code, 200)
        copied = r_copy.json()["video"]
        self.assertEqual(copied["video_type"], "short")
        self.assertEqual(json.loads(copied["yt_tags"]), ["historia", "polska"])

        # Explicit null clears nullable fields via PUT
        r_set = self.client.put(f"/api/videos/{vid['id']}", json={"is_trial": True}, headers=self.headers)
        self.assertEqual(r_set.json()["is_trial"], 1)
        r_clr = self.client.put(f"/api/videos/{vid['id']}", json={"is_trial": None}, headers=self.headers)
        self.assertIsNone(r_clr.json()["is_trial"])

    def test_film_upload_streaming_schedule_and_upload_file_auto_slot(self):
        acc = db.create_account({"name": "FB Docs", "type": "instagram_facebook"})
        r_sched = self.client.put(
            f"/api/films/schedule/fb/{acc['id']}",
            json={"publish_time": "12:00", "day_of_week": "*", "enabled": True},
            headers=self.headers,
        )
        self.assertEqual(r_sched.status_code, 200)

        # Upload film without thumbnail/srt -> stays draft
        r_film = self.client.post(
            "/api/films/upload",
            files={"video": ("doc.mp4", io.BytesIO(b"long-film-bytes"), "video/mp4")},
            data={"title": "Doc 1", "fb_description": "Long FB description", "fb_account_id": str(acc["id"])},
            headers=self.headers,
        )
        self.assertEqual(r_film.status_code, 200)
        film = r_film.json()
        self.assertEqual(film["fb_status"], "draft")

        # Invalid thumbnail extension rejected with 400
        r_bad_thumb = self.client.post(
            f"/api/films/{film['id']}/upload-file",
            files={"thumbnail": ("bad.exe", io.BytesIO(b"nope"), "application/octet-stream")},
            headers=self.headers,
        )
        self.assertEqual(r_bad_thumb.status_code, 400)

        # Uploading missing thumbnail + SRT auto-schedules the film
        r_files = self.client.post(
            f"/api/films/{film['id']}/upload-file",
            files={
                "thumbnail": ("thumb.jpg", io.BytesIO(b"\xff\xd8\xff\xd9"), "image/jpeg"),
                "subtitle": ("subs.srt", io.BytesIO(b"1\n00:00:00,000 --> 00:00:01,000\nHi\n"), "text/plain"),
            },
            headers=self.headers,
        )
        self.assertEqual(r_files.status_code, 200)
        self.assertEqual(r_files.json()["fb_status"], "scheduled")
        self.assertIsNotNone(r_files.json()["fb_publish_date"])

    def test_comments_isolation_import_and_ai_settings_model_switch(self):
        acc1 = db.create_account({"name": "Acc1", "type": "youtube"})
        acc2 = db.create_account({"name": "Acc2", "type": "youtube"})

        c1 = db.upsert_comment({
            "account_id": acc1["id"], "platform": "youtube",
            "platform_comment_id": "yt_c1", "comment_text": "Hello",
        })
        c2 = db.upsert_comment({
            "account_id": acc2["id"], "platform": "youtube",
            "platform_comment_id": "yt_c2", "comment_text": "Other account",
        })
        db.update_comment(c2["id"], {"reply_text": "Other reply", "reply_status": "draft"})

        # Import updates reply cleanly and handles null reply_text without crashing
        r_imp = self.client.post(
            f"/api/accounts/{acc1['id']}/comments/import",
            json={"comments": [
                {"platform_comment_id": "yt_c1", "reply_text": "Imported reply"},
                {"platform_comment_id": "yt_c1", "reply_text": None},
            ]},
            headers=self.headers,
        )
        self.assertEqual(r_imp.status_code, 200)
        self.assertEqual(r_imp.json()["updated"], 1)
        self.assertEqual(r_imp.json()["skipped"], 1)
        self.assertEqual(db.get_comment(c1["id"])["reply_text"], "Imported reply")

        # send-all for acc1 must NOT include acc2's comment even if passed in comment_ids
        with patch.object(api.publisher, "send_yt_reply", return_value={"success": True, "reply_id": "r1"}):
            r_send = self.client.post(
                f"/api/accounts/{acc1['id']}/comments/send-all",
                json={"comment_ids": [c2["id"]]},
                headers=self.headers,
            )
        self.assertEqual(r_send.status_code, 200)
        self.assertEqual(r_send.json()["pending"], 0)

        # AI settings: set key once, then change model without re-sending key
        r_ai1 = self.client.put(
            "/api/ai-settings",
            json={"provider": "google", "api_key": "AIza-secret", "model_name": "gemini-2.5-flash"},
            headers=self.headers,
        )
        self.assertEqual(r_ai1.status_code, 200)
        self.assertEqual(r_ai1.json()["api_key"], "***configured***")

        r_ai2 = self.client.put(
            "/api/ai-settings",
            json={"provider": "google", "model_name": "gemini-2.5-pro"},
            headers=self.headers,
        )
        self.assertEqual(r_ai2.status_code, 200)
        self.assertEqual(r_ai2.json()["model_name"], "gemini-2.5-pro")
        self.assertEqual(db.get_ai_settings()["api_key"], "AIza-secret")


if __name__ == "__main__":
    unittest.main()
