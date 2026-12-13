"""Unit and regression tests for scheduler.py."""

import os
import tempfile
import unittest
from unittest.mock import patch

import database as db
import scheduler as sched


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_db_path = db.DB_PATH
        self._orig_upload_dir = sched.UPLOAD_DIR

        db.DB_PATH = os.path.join(self._tmpdir.name, "sched_test.sqlite3")
        sched.UPLOAD_DIR = os.path.join(self._tmpdir.name, "uploads")
        os.makedirs(sched.UPLOAD_DIR, exist_ok=True)
        db.init_db()

    def tearDown(self):
        db.DB_PATH = self._orig_db_path
        sched.UPLOAD_DIR = self._orig_upload_dir
        self._tmpdir.cleanup()

    def test_check_film_publishes_exception_no_unbound_local_error(self):
        """Regression: exception during film publish previously raised UnboundLocalError on `result`."""
        acc = db.create_account({
            "name": "FB", "type": "instagram_facebook",
            "fb_access_token": "tok", "fb_page_id": "p1",
        })
        film = db.add_film({
            "video_filename": "video.mp4",
            "title": "Film 1",
            "fb_description": "Desc",
            "thumbnail_filename": "thumb.jpg",
            "subtitle_filename": "subs.srt",
            "fb_account_id": acc["id"],
            "fb_publish_date": "2020-01-01 12:00",
        })
        film_dir = os.path.join(sched.UPLOAD_DIR, "films", str(film["id"]))
        os.makedirs(film_dir, exist_ok=True)
        with open(os.path.join(film_dir, "video.mp4"), "wb") as f:
            f.write(b"v")
        with open(os.path.join(film_dir, "thumb.jpg"), "wb") as f:
            f.write(b"t")
        with open(os.path.join(film_dir, "subs.srt"), "wb") as f:
            f.write(b"s")

        with patch.object(sched.publisher, "publish_film_to_facebook", side_effect=RuntimeError("network boom")):
            # Must NOT raise UnboundLocalError
            sched.check_film_publishes()

        updated = db.get_film(film["id"])
        self.assertEqual(updated["fb_status"], "failed")
        self.assertIn("network boom", updated["fb_error"])

    def test_story_from_queue_skip_never_deletes_queued_video(self):
        """Regression: story_source=queue_skip used to unlink the queued video and .txt sidecar."""
        acc = db.create_account({
            "name": "IG", "type": "instagram_facebook",
            "fb_access_token": "tok", "ig_user_id": "ig1",
        })
        db.update_schedule(acc["id"], {
            "enabled": True,
            "publish_times": ["12:00"],
            "story_enabled": True,
            "story_times": ["09:00"],
            "story_source": "queue_skip",
            "story_queue_skip": 0,
        })
        qdir = os.path.join(sched.UPLOAD_DIR, str(acc["id"]), "queue")
        os.makedirs(qdir, exist_ok=True)
        vpath = os.path.join(qdir, "queued_reel.mp4")
        tpath = os.path.join(qdir, "queued_reel.txt")
        with open(vpath, "wb") as f:
            f.write(b"original-video")
        with open(tpath, "w", encoding="utf-8") as f:
            f.write("caption")
        db.add_video({"account_id": acc["id"], "filename": "queued_reel.mp4"})

        with patch.object(sched, "_video_duration", return_value=30.0), \
             patch.object(sched.publisher, "upload_file_to_tmpfiles", return_value="https://tmpfiles.org/dl/1/q.mp4"), \
             patch.object(sched.publisher, "publish_story_to_instagram", return_value={"success": True, "media_id": "m1"}):
            sched.process_account_story(acc["id"])

        # Queued video & caption MUST still exist intact!
        self.assertTrue(os.path.exists(vpath))
        self.assertTrue(os.path.exists(tpath))

    def test_do_publish_preserves_partial_success_ids_on_failure(self):
        acc = db.create_account({
            "name": "IGFB", "type": "instagram_facebook",
            "fb_access_token": "tok", "ig_user_id": "ig1", "fb_page_id": "fb1",
        })
        qdir = os.path.join(sched.UPLOAD_DIR, str(acc["id"]), "queue")
        os.makedirs(qdir, exist_ok=True)
        vpath = os.path.join(qdir, "clip.mp4")
        with open(vpath, "wb") as f:
            f.write(b"v")
        video = db.add_video({"account_id": acc["id"], "filename": "clip.mp4"})

        partial_results = {
            "instagram": {"success": True, "media_id": "ig_123", "permalink": "https://ig/123"},
            "facebook": {"success": False, "error": "FB rate limit"},
        }
        with patch.object(sched.publisher, "publish_video", return_value=partial_results):
            sched.do_publish(acc, video)

        updated = db.get_video(video["id"])
        self.assertEqual(updated["status"], "failed")
        self.assertEqual(updated["ig_media_id"], "ig_123")
        self.assertEqual(updated["ig_permalink"], "https://ig/123")
        # File must remain in queue/ so FB retry can succeed without re-posting IG
        self.assertTrue(os.path.exists(vpath))

    def test_story_jobs_scheduled_even_when_main_schedule_disabled(self):
        acc = db.create_account({"name": "IGOnlyStory", "type": "instagram_facebook"})
        db.update_schedule(acc["id"], {
            "enabled": False,
            "publish_times": ["12:00"],
            "story_enabled": True,
            "story_times": ["09:00"],
        })
        sched.build_jobs()
        job_ids = {j["job_id"] for j in sched.get_active_jobs()}
        self.assertIn(f"story_{acc['id']}_0900", job_ids)
        self.assertNotIn(f"publish_{acc['id']}_1200", job_ids)

    def test_do_publish_persists_rotated_tokens_and_strips_secrets_from_logs(self):
        cases = [
            (
                {"name": "TT", "type": "tiktok", "tt_access_token": "old_tt", "tt_refresh_token": "old_tt_r"},
                "tiktok",
                {
                    "success": True, "publish_id": "p1", "video_id": "tt_v1",
                    "url": "https://www.tiktok.com/@u/video/tt_v1",
                    "new_access_token": "rot_tt_acc", "new_refresh_token": "rot_tt_ref",
                },
                ("tt_access_token", "rot_tt_acc", "tt_refresh_token", "rot_tt_ref"),
                ("tt_video_id", "tt_v1"),
            ),
            (
                {"name": "LI", "type": "linkedin", "li_access_token": "old_li", "li_person_urn": "urn:li:person:1"},
                "linkedin",
                {
                    "success": True, "video_urn": "urn:li:video:1", "post_urn": "urn:li:share:1",
                    "url": "https://www.linkedin.com/feed/update/urn:li:share:1/",
                    "new_access_token": "rot_li_acc", "new_refresh_token": "rot_li_ref",
                },
                ("li_access_token", "rot_li_acc", "li_refresh_token", "rot_li_ref"),
                ("li_post_urn", "urn:li:share:1"),
            ),
            (
                {"name": "X", "type": "x", "x_access_token": "old_x", "x_refresh_token": "old_x_r"},
                "x",
                {
                    "success": True, "media_id": "m_1", "tweet_id": "tw_1",
                    "url": "https://x.com/u/status/tw_1",
                    "new_access_token": "rot_x_acc", "new_refresh_token": "rot_x_ref",
                },
                ("x_access_token", "rot_x_acc", "x_refresh_token", "rot_x_ref"),
                ("x_tweet_id", "tw_1"),
            ),
        ]

        for acc_data, plat, res_payload, tok_check, vid_check in cases:
            acc = db.create_account(acc_data)
            qdir = os.path.join(sched.UPLOAD_DIR, str(acc["id"]), "queue")
            os.makedirs(qdir, exist_ok=True)
            vpath = os.path.join(qdir, "clip.mp4")
            with open(vpath, "wb") as f:
                f.write(b"video-bytes")
            video = db.add_video({"account_id": acc["id"], "filename": "clip.mp4", "video_type": "video"})

            with patch.object(sched.publisher, "publish_video", return_value={plat: res_payload}):
                sched.do_publish(acc, video)

            updated_vid = db.get_video(video["id"])
            self.assertEqual(updated_vid["status"], "published")
            self.assertEqual(updated_vid[vid_check[0]], vid_check[1])

            updated_acc = db.get_account(acc["id"])
            self.assertEqual(updated_acc[tok_check[0]], tok_check[1])
            self.assertEqual(updated_acc[tok_check[2]], tok_check[3])

            logs = db.get_publish_logs(account_id=acc["id"])
            self.assertEqual(len(logs), 1)
            raw_log = logs[0]["response_data"] or ""
            self.assertNotIn(tok_check[1], raw_log)
            self.assertNotIn(tok_check[3], raw_log)


if __name__ == "__main__":
    unittest.main()
