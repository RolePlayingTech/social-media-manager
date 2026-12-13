"""Unit and regression tests for database.py (SQLite layer)."""

import json
import os
import tempfile
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

import database as db


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_db_path = db.DB_PATH
        db.DB_PATH = os.path.join(self._tmpdir.name, "test.sqlite3")
        db.init_db()

    def tearDown(self):
        db.DB_PATH = self._orig_db_path
        self._tmpdir.cleanup()

    def test_update_film_schedule_fb_insert_and_update(self):
        """Regression: first-time insert used to crash with duplicate column name: account_id."""
        acc = db.create_account({"name": "FB Page", "type": "instagram_facebook"})
        created = db.update_film_schedule_fb(acc["id"], {
            "publish_time": "14:30",
            "day_of_week": "mon,wed,fri",
            "enabled": True,
            "start_date": "2027-01-10",
        })
        self.assertIsNotNone(created)
        self.assertEqual(created["account_id"], acc["id"])
        self.assertEqual(created["publish_time"], "14:30")
        self.assertEqual(created["enabled"], 1)

        updated = db.update_film_schedule_fb(acc["id"], {
            "publish_time": "16:00",
            "day_of_week": "*",
            "enabled": False,
            "start_date": None,
        })
        self.assertEqual(updated["publish_time"], "16:00")
        self.assertEqual(updated["enabled"], 0)

    def test_updates_return_committed_fresh_data(self):
        """Regression: update_* helpers previously queried on a second connection before commit."""
        acc = db.create_account({"name": "Old Name", "type": "instagram_facebook"})
        acc_updated = db.update_account(acc["id"], {"name": "New Name", "ig_followers": 999})
        self.assertEqual(acc_updated["name"], "New Name")
        self.assertEqual(acc_updated["ig_followers"], 999)

        vid = db.add_video({"account_id": acc["id"], "filename": "clip.mp4", "title": "V1"})
        vid_updated = db.update_video(vid["id"], {"title": "V2", "caption": "Updated"})
        self.assertEqual(vid_updated["title"], "V2")
        self.assertEqual(vid_updated["caption"], "Updated")

        c = db.upsert_comment({
            "account_id": acc["id"],
            "platform": "instagram",
            "platform_comment_id": "c_1",
            "comment_text": "Nice!",
        })
        c_updated = db.update_comment(c["id"], {"reply_text": "Thanks!", "reply_status": "draft"})
        self.assertEqual(c_updated["reply_text"], "Thanks!")
        self.assertEqual(c_updated["reply_status"], "draft")

        tone = db.upsert_comment_tone(acc["id"], {"tone_preset": "casual", "custom_tone": "yo"})
        self.assertEqual(tone["tone_preset"], "casual")
        self.assertEqual(tone["custom_tone"], "yo")

        ai = db.upsert_ai_settings({"provider": "openai", "api_key": "sk-test", "model_name": "gpt-4o"})
        self.assertEqual(ai["provider"], "openai")
        self.assertEqual(ai["model_name"], "gpt-4o")

        # Switching model without re-entering API key preserves stored key
        ai2 = db.upsert_ai_settings({"provider": "openai", "api_key": "", "model_name": "gpt-4o-mini"})
        self.assertEqual(ai2["api_key"], "sk-test")
        self.assertEqual(ai2["model_name"], "gpt-4o-mini")

        # New provider without key fails clearly
        with self.assertRaises(ValueError):
            db.upsert_ai_settings({"provider": "anthropic", "api_key": "", "model_name": "claude-haiku-4-5-20251001"})

    def test_add_video_yt_tags_no_double_encoding(self):
        acc = db.create_account({"name": "YT", "type": "youtube"})
        v1 = db.add_video({"account_id": acc["id"], "filename": "a.mp4", "yt_tags": ["history", "poland"]})
        self.assertEqual(json.loads(v1["yt_tags"]), ["history", "poland"])

        # Passing an already-encoded JSON string (as returned from DB) must not double-encode
        v2 = db.add_video({"account_id": acc["id"], "filename": "b.mp4", "yt_tags": v1["yt_tags"]})
        self.assertEqual(json.loads(v2["yt_tags"]), ["history", "poland"])

    def test_atomic_claims_and_stuck_recovery(self):
        acc = db.create_account({"name": "Acc", "type": "instagram_facebook"})
        v = db.add_video({"account_id": acc["id"], "filename": "v.mp4"})

        first = db.claim_video_for_publish(v["id"])
        self.assertIsNotNone(first)
        self.assertEqual(first["status"], "publishing")
        second = db.claim_video_for_publish(v["id"])
        self.assertIsNone(second)

        film = db.add_film({
            "video_filename": "film.mp4",
            "title": "Long Film",
            "fb_account_id": acc["id"],
            "fb_publish_date": "2026-01-01 12:00",
        })
        f_claim1 = db.claim_film_for_publish(film["id"], "fb")
        self.assertIsNotNone(f_claim1)
        self.assertEqual(f_claim1["fb_status"], "publishing")
        self.assertIsNone(db.claim_film_for_publish(film["id"], "fb"))

        c = db.upsert_comment({
            "account_id": acc["id"], "platform": "facebook",
            "platform_comment_id": "fb_1", "comment_text": "Hi",
        })
        db.update_comment(c["id"], {"reply_status": "sending"})

        recovered = db.recover_stuck_publishing()
        self.assertEqual(recovered["videos"], 1)
        self.assertEqual(recovered["films_fb"], 1)
        self.assertEqual(recovered["comments"], 1)
        self.assertEqual(db.get_video(v["id"])["status"], "queued")
        self.assertEqual(db.get_film(film["id"])["fb_status"], "scheduled")
        self.assertEqual(db.get_comment(c["id"])["reply_status"], "failed")

    def test_upsert_comment_ex_tracks_created_and_updates_dynamic_fields(self):
        acc = db.create_account({"name": "YT", "type": "youtube"})
        row1, created1 = db.upsert_comment_ex({
            "account_id": acc["id"], "platform": "youtube",
            "platform_comment_id": "yt_1", "comment_text": "Great!",
            "like_count": 1, "has_owner_reply": 0,
        })
        self.assertTrue(created1)
        self.assertEqual(row1["like_count"], 1)

        row2, created2 = db.upsert_comment_ex({
            "account_id": acc["id"], "platform": "youtube",
            "platform_comment_id": "yt_1", "comment_text": "Great!",
            "like_count": 5, "has_owner_reply": 1,
        })
        self.assertFalse(created2)
        self.assertEqual(row2["like_count"], 5)
        self.assertEqual(row2["has_owner_reply"], 1)

    def test_platform_validation_and_auto_slots(self):
        with self.assertRaises(ValueError):
            db.get_films_due_for_publish("tiktok", "2026-01-01 00:00")

        acc = db.create_account({"name": "FB", "type": "instagram_facebook"})
        db.update_film_schedule_fb(acc["id"], {
            "publish_time": "12:00",
            "day_of_week": "*",
            "enabled": True,
            "start_date": None,
        })
        film = db.add_film({
            "video_filename": "movie.mp4",
            "title": "Documentary",
            "fb_description": "Full description",
            "thumbnail_filename": "thumbnail.jpg",
            "subtitle_filename": "subtitles.srt",
            "fb_account_id": acc["id"],
        })
        self.assertEqual(film["fb_status"], "draft")
        assigned = db.auto_assign_film_slots(film["id"])
        self.assertEqual(assigned["fb_status"], "scheduled")
        self.assertIsNotNone(assigned["fb_publish_date"])

    def test_count_published_and_stories_today_timezone(self):
        acc = db.create_account({"name": "Acc", "type": "instagram_facebook"})
        tz = ZoneInfo("Europe/Warsaw")
        now_iso = datetime.now(tz).isoformat()
        db.add_video({
            "account_id": acc["id"], "filename": "a.mp4",
            "status": "published", "published_at": now_iso,
        })
        self.assertEqual(db.count_published_today(acc["id"], "Europe/Warsaw"), 1)

        db.add_publish_log({
            "video_id": None, "account_id": acc["id"],
            "platform": "ig_story", "status": "success",
        })
        self.assertEqual(db.count_stories_today(acc["id"], "Europe/Warsaw"), 1)

    def test_legacy_schema_migration_expands_check_constraints_without_data_loss(self):
        """Existing DBs with 2-platform accounts CHECK and 3-platform comments CHECK migrate cleanly."""
        import sqlite3

        legacy_path = os.path.join(self._tmpdir.name, "legacy.sqlite3")
        conn = sqlite3.connect(legacy_path)
        conn.executescript("""
            CREATE TABLE accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                type TEXT NOT NULL CHECK(type IN ('instagram_facebook', 'youtube')),
                fb_access_token TEXT,
                ig_username TEXT,
                active INTEGER DEFAULT 1,
                created_at TEXT DEFAULT (datetime('now'))
            );
            CREATE TABLE schedules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL UNIQUE REFERENCES accounts(id) ON DELETE CASCADE,
                day_of_week TEXT DEFAULT '*',
                publish_times TEXT DEFAULT '["09:00"]',
                max_per_day INTEGER DEFAULT 1,
                enabled INTEGER DEFAULT 1
            );
            CREATE TABLE videos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                filename TEXT NOT NULL,
                title TEXT DEFAULT '',
                caption TEXT DEFAULT '',
                video_type TEXT DEFAULT 'reel' CHECK(video_type IN ('reel', 'story', 'short', 'video')),
                queue_position INTEGER DEFAULT 0,
                status TEXT DEFAULT 'queued',
                created_at TEXT DEFAULT (datetime('now'))
            );
            CREATE TABLE comments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                platform TEXT NOT NULL CHECK(platform IN ('youtube', 'instagram', 'facebook')),
                platform_comment_id TEXT NOT NULL,
                comment_text TEXT NOT NULL,
                UNIQUE(account_id, platform, platform_comment_id)
            );
            INSERT INTO accounts (name, type, fb_access_token, ig_username)
            VALUES ('Legacy IG', 'instagram_facebook', 'legacy_tok', 'legacy_user');
            INSERT INTO schedules (account_id) VALUES (1);
            INSERT INTO videos (account_id, filename, title) VALUES (1, 'old.mp4', 'Old Video');
            INSERT INTO comments (account_id, platform, platform_comment_id, comment_text)
            VALUES (1, 'instagram', 'ig_old_1', 'Legacy comment');
        """)
        conn.commit()
        conn.close()

        db.DB_PATH = legacy_path
        db.init_db()

        # Legacy data must still be intact
        legacy_acc = db.get_account(1)
        self.assertIsNotNone(legacy_acc)
        self.assertEqual(legacy_acc["name"], "Legacy IG")
        self.assertEqual(legacy_acc["fb_access_token"], "legacy_tok")
        self.assertEqual(len(db.get_videos(1)), 1)
        self.assertEqual(len(db.get_comments(1, "all")), 1)

        # New platform accounts and comments must now be accepted
        tt = db.create_account({
            "name": "TT Channel", "type": "tiktok",
            "tt_client_key": "k", "tt_privacy_level": "SELF_ONLY",
        })
        li = db.create_account({
            "name": "LI Page", "type": "linkedin",
            "li_organization_urn": "urn:li:organization:99", "li_visibility": "PUBLIC",
        })
        x_acc = db.create_account({
            "name": "X Handle", "type": "x",
            "x_client_id": "xcid", "x_long_posts": True,
        })
        self.assertEqual(tt["tt_privacy_level"], "SELF_ONLY")
        self.assertEqual(li["li_organization_urn"], "urn:li:organization:99")
        self.assertEqual(x_acc["x_long_posts"], 1)

        for acc_obj, plat in ((tt, "tiktok"), (li, "linkedin"), (x_acc, "x")):
            c = db.upsert_comment({
                "account_id": acc_obj["id"], "platform": plat,
                "platform_comment_id": f"{plat}_c1", "comment_text": f"Hello {plat}",
            })
            self.assertEqual(c["platform"], plat)

    def test_tiktok_linkedin_x_video_fields(self):
        tt = db.create_account({"name": "TT", "type": "tiktok"})
        v = db.add_video({
            "account_id": tt["id"], "filename": "clip.mp4",
            "video_type": "video", "tt_privacy_level": "MUTUAL_FOLLOW_FRIENDS",
        })
        self.assertEqual(v["tt_privacy_level"], "MUTUAL_FOLLOW_FRIENDS")
        updated = db.update_video(v["id"], {
            "tt_publish_id": "pub_1", "tt_video_id": "vid_1", "tt_url": "https://www.tiktok.com/@u/video/1",
            "li_video_urn": "urn:li:video:1", "li_post_urn": "urn:li:share:1", "li_url": "https://linkedin.com/feed/update/1/",
            "x_media_id": "m_1", "x_tweet_id": "tw_1", "x_url": "https://x.com/u/status/tw_1",
        })
        self.assertEqual(updated["tt_video_id"], "vid_1")
        self.assertEqual(updated["li_post_urn"], "urn:li:share:1")
        self.assertEqual(updated["x_tweet_id"], "tw_1")


if __name__ == "__main__":
    unittest.main()
