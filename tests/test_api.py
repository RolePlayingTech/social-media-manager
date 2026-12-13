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
        body = r.json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual(
            set(body["platforms"]),
            {"instagram", "facebook", "youtube", "tiktok", "linkedin", "x"},
        )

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
        r_bad = self.client.post("/api/accounts", json={"name": "Bad", "type": "snapchat"}, headers=self.headers)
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

    def test_tiktok_linkedin_x_crud_masking_and_cross_copy(self):
        with patch.object(api.sched, "reload"), \
             patch.object(api.publisher, "fetch_tt_account_info", return_value={"tt_username": "tt_user"}), \
             patch.object(api.publisher, "fetch_li_account_info", return_value={"li_person_urn": "urn:li:person:abc", "li_display_name": "Jane Doe"}), \
             patch.object(api.publisher, "fetch_x_account_info", return_value={"x_user_id": "42", "x_username": "x_user"}):
            r_tt = self.client.post("/api/accounts", json={
                "name": "My TikTok", "type": "tiktok",
                "tt_client_key": "tt_k", "tt_client_secret": "tt_sec", "tt_access_token": "tt_tok",
            }, headers=self.headers)
            r_li = self.client.post("/api/accounts", json={
                "name": "My LinkedIn", "type": "linkedin",
                "li_client_id": "li_cid", "li_client_secret": "li_sec", "li_access_token": "li_tok",
                "li_organization_urn": "urn:li:organization:777",
            }, headers=self.headers)
            r_x = self.client.post("/api/accounts", json={
                "name": "My X", "type": "x",
                "x_client_id": "x_cid", "x_client_secret": "x_sec", "x_access_token": "x_tok",
                "x_long_posts": True,
            }, headers=self.headers)

        self.assertEqual(r_tt.status_code, 200)
        self.assertEqual(r_tt.json()["tt_access_token"], "***configured***")
        self.assertEqual(r_tt.json()["tt_client_secret"], "***configured***")
        self.assertEqual(r_tt.json()["tt_username"], "tt_user")

        self.assertEqual(r_li.status_code, 200)
        self.assertEqual(r_li.json()["li_access_token"], "***configured***")
        self.assertEqual(r_li.json()["li_person_urn"], "urn:li:person:abc")

        self.assertEqual(r_x.status_code, 200)
        self.assertEqual(r_x.json()["x_access_token"], "***configured***")
        self.assertEqual(r_x.json()["x_username"], "x_user")
        self.assertEqual(r_x.json()["x_long_posts"], 1)

        # Tokens endpoint reveals real secrets
        self.assertEqual(self.client.get(f"/api/accounts/{r_tt.json()['id']}/tokens", headers=self.headers).json()["tt_access_token"], "tt_tok")
        self.assertEqual(self.client.get(f"/api/accounts/{r_li.json()['id']}/tokens", headers=self.headers).json()["li_access_token"], "li_tok")
        self.assertEqual(self.client.get(f"/api/accounts/{r_x.json()['id']}/tokens", headers=self.headers).json()["x_access_token"], "x_tok")

        # Upload video to TikTok, toggle tt_privacy_level, and copy to LinkedIn and X
        r_up = self.client.post(
            f"/api/accounts/{r_tt.json()['id']}/videos/upload",
            files={"file": ("clip.mp4", io.BytesIO(b"video-data"), "video/mp4")},
            data={"caption": "Cross-platform post", "video_type": "video"},
            headers=self.headers,
        )
        self.assertEqual(r_up.status_code, 200)
        vid = r_up.json()

        r_priv = self.client.put(f"/api/videos/{vid['id']}", json={"tt_privacy_level": "SELF_ONLY"}, headers=self.headers)
        self.assertEqual(r_priv.status_code, 200)
        self.assertEqual(r_priv.json()["tt_privacy_level"], "SELF_ONLY")

        r_priv_clr = self.client.put(f"/api/videos/{vid['id']}", json={"tt_privacy_level": None}, headers=self.headers)
        self.assertEqual(r_priv_clr.status_code, 200)
        self.assertIsNone(r_priv_clr.json()["tt_privacy_level"])

        for target_id in (r_li.json()["id"], r_x.json()["id"]):
            r_cp = self.client.post(
                f"/api/videos/{vid['id']}/copy",
                json={"target_account_id": target_id},
                headers=self.headers,
            )
            self.assertEqual(r_cp.status_code, 200)
            self.assertEqual(r_cp.json()["video"]["video_type"], "video")

    def test_oauth_flows_for_tiktok_linkedin_and_x(self):
        from urllib.parse import parse_qs, urlparse

        tt = db.create_account({"name": "TT", "type": "tiktok", "tt_client_key": "k1", "tt_client_secret": "s1"})
        li = db.create_account({"name": "LI", "type": "linkedin", "li_client_id": "c1", "li_client_secret": "s2"})
        x_acc = db.create_account({"name": "X", "type": "x", "x_client_id": "xc1", "x_client_secret": "xs1"})

        class FakeResp:
            def __init__(self, payload, status_code=200):
                self._payload = payload
                self.status_code = status_code
                self.text = json.dumps(payload)
            def json(self):
                return self._payload

        class FakeAsyncClient:
            def __init__(self, *a, **kw):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self, *a):
                return False
            async def post(self, url, **kw):
                if "tiktok" in url:
                    return FakeResp({"access_token": "tt_acc_new", "refresh_token": "tt_ref_new", "open_id": "oid_1"})
                if "linkedin" in url:
                    return FakeResp({"access_token": "li_acc_new", "refresh_token": "li_ref_new"})
                if "oauth2/token" in url:
                    return FakeResp({"access_token": "x_acc_new", "refresh_token": "x_ref_new"})
                return FakeResp({}, 404)

        # 1. TikTok OAuth PKCE
        r_tt_start = self.client.get(f"/api/tiktok/oauth/start?account_id={tt['id']}", headers=self.headers)
        self.assertEqual(r_tt_start.status_code, 200)
        tt_qs = parse_qs(urlparse(r_tt_start.json()["url"]).query)
        self.assertIn("code_challenge", tt_qs)
        with patch.object(api.httpx, "AsyncClient", FakeAsyncClient), \
             patch.object(api.publisher, "fetch_tt_account_info", return_value={"tt_username": "tt_oauth"}), \
             patch.object(api.sched, "reload"):
            r_tt_cb = self.client.get(
                f"/api/tiktok/oauth/callback?code=c_tt&state={tt_qs['state'][0]}",
                follow_redirects=False,
            )
        self.assertEqual(r_tt_cb.status_code, 302)
        self.assertTrue(r_tt_cb.headers["location"].endswith("#oauth-success-tiktok"))
        self.assertEqual(db.get_account(tt["id"])["tt_access_token"], "tt_acc_new")
        self.assertEqual(db.get_account(tt["id"])["tt_username"], "tt_oauth")

        # 2. LinkedIn OAuth (with include_org=true)
        r_li_start = self.client.get(
            f"/api/linkedin/oauth/start?account_id={li['id']}&include_org=true",
            headers=self.headers,
        )
        self.assertEqual(r_li_start.status_code, 200)
        li_qs = parse_qs(urlparse(r_li_start.json()["url"]).query)
        self.assertIn("w_organization_social", li_qs["scope"][0])
        with patch.object(api.httpx, "AsyncClient", FakeAsyncClient), \
             patch.object(api.publisher, "fetch_li_account_info", return_value={"li_person_urn": "urn:li:person:9"}), \
             patch.object(api.sched, "reload"):
            r_li_cb = self.client.get(
                f"/api/linkedin/oauth/callback?code=c_li&state={li_qs['state'][0]}",
                follow_redirects=False,
            )
        self.assertEqual(r_li_cb.status_code, 302)
        self.assertTrue(r_li_cb.headers["location"].endswith("#oauth-success-linkedin"))
        self.assertEqual(db.get_account(li["id"])["li_person_urn"], "urn:li:person:9")

        # 3. X OAuth PKCE
        r_x_start = self.client.get(f"/api/x/oauth/start?account_id={x_acc['id']}", headers=self.headers)
        self.assertEqual(r_x_start.status_code, 200)
        x_qs = parse_qs(urlparse(r_x_start.json()["url"]).query)
        self.assertIn("code_challenge", x_qs)
        with patch.object(api.httpx, "AsyncClient", FakeAsyncClient), \
             patch.object(api.publisher, "fetch_x_account_info", return_value={"x_user_id": "900", "x_username": "x_oauth"}), \
             patch.object(api.sched, "reload"):
            r_x_cb = self.client.get(
                f"/api/x/oauth/callback?code=c_x&state={x_qs['state'][0]}",
                follow_redirects=False,
            )
        self.assertEqual(r_x_cb.status_code, 302)
        self.assertTrue(r_x_cb.headers["location"].endswith("#oauth-success-x"))
        self.assertEqual(db.get_account(x_acc["id"])["x_username"], "x_oauth")

    def test_sync_published_tiktok_linkedin_and_x(self):
        tt = db.create_account({"name": "TT", "type": "tiktok", "tt_access_token": "tok"})
        li = db.create_account({"name": "LI", "type": "linkedin", "li_access_token": "tok", "li_person_urn": "urn:li:person:1"})
        x_acc = db.create_account({"name": "X", "type": "x", "x_access_token": "tok", "x_user_id": "55", "x_username": "xuser"})

        class FakeResp:
            def __init__(self, payload, status_code=200):
                self._payload = payload
                self.status_code = status_code
                self.text = json.dumps(payload)
            def json(self):
                return self._payload

        class FakeSyncClient:
            def __init__(self, *a, **kw):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self, *a):
                return False
            async def post(self, url, **kw):
                return FakeResp({
                    "data": {
                        "videos": [{
                            "id": "tt_99", "title": "TT Vid", "video_description": "Desc",
                            "create_time": 1700000000, "share_url": "https://www.tiktok.com/@u/video/99", "duration": 15,
                        }],
                        "has_more": False,
                    },
                    "error": {"code": "ok"},
                })
            async def get(self, url, **kw):
                if "/rest/posts" in url:
                    return FakeResp({
                        "elements": [{
                            "id": "urn:li:share:88", "commentary": "LI Post", "publishedAt": 1700000000000,
                            "content": {"media": {"id": "urn:li:video:88"}},
                        }]
                    })
                if "/users/55/tweets" in url:
                    return FakeResp({
                        "data": [{"id": "tw_77", "text": "Hello X!", "created_at": "2026-01-01T12:00:00Z"}]
                    })
                return FakeResp({}, 404)

        with patch.object(api.httpx, "AsyncClient", FakeSyncClient):
            r_tt = self.client.post(f"/api/accounts/{tt['id']}/sync-published", headers=self.headers)
            r_tt_dup = self.client.post(f"/api/accounts/{tt['id']}/sync-published", headers=self.headers)
            r_li = self.client.post(f"/api/accounts/{li['id']}/sync-published", headers=self.headers)
            r_x = self.client.post(f"/api/accounts/{x_acc['id']}/sync-published", headers=self.headers)

        self.assertEqual(r_tt.json()["synced"], 1)
        self.assertEqual(r_tt_dup.json()["synced"], 0)
        self.assertEqual(r_li.json()["synced"], 1)
        self.assertEqual(r_x.json()["synced"], 1)
        self.assertEqual(db.get_videos(tt["id"])[0]["tt_video_id"], "tt_99")
        self.assertEqual(db.get_videos(li["id"])[0]["li_post_urn"], "urn:li:share:88")
        self.assertEqual(db.get_videos(x_acc["id"])[0]["x_tweet_id"], "tw_77")


if __name__ == "__main__":
    unittest.main()
