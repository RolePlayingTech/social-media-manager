"""Unit tests for publisher.py and ai_client.py (all external HTTP mocked)."""

import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import httpx

import ai_client
import publisher


def _mock_response(status_code=200, json_data=None, text="", headers=None):
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    resp.headers = headers or {}
    if json_data is not None:
        resp.json.return_value = json_data
        resp.text = text or str(json_data)
    else:
        resp.json.side_effect = ValueError("No JSON")
        resp.text = text
    return resp


class AIClientTests(unittest.TestCase):
    def test_google_uses_header_not_query_param(self):
        captured = {}

        class FakeClient:
            def __init__(self, *a, **kw):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def post(self, url, **kwargs):
                captured["url"] = url
                captured["kwargs"] = kwargs
                return _mock_response(200, {
                    "candidates": [{"content": {"parts": [{"text": "Super komentarz!"}]}}]
                })

        with patch.object(ai_client.httpx, "Client", FakeClient):
            reply = ai_client.generate_reply(
                "google", "MY_GEMINI_KEY", "gemini-2.5-flash",
                "Title", "Desc", "Cool video!", "Jan", "friendly"
            )
        self.assertEqual(reply, "Super komentarz!")
        self.assertNotIn("params", captured["kwargs"])
        self.assertEqual(captured["kwargs"]["headers"]["x-goog-api-key"], "MY_GEMINI_KEY")

    def test_handles_non_json_and_empty_candidates(self):
        class BadGatewayClient:
            def __init__(self, *a, **kw):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def post(self, url, **kwargs):
                return _mock_response(502, json_data=None, text="<html>Bad Gateway</html>")

        with patch.object(ai_client.httpx, "Client", BadGatewayClient):
            with self.assertRaises(RuntimeError) as ctx:
                ai_client.generate_reply("openai", "sk", "gpt-4o", "T", "D", "Hi", "U", "friendly")
            self.assertIn("502", str(ctx.exception))

        class EmptyCandidatesClient:
            def __init__(self, *a, **kw):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def post(self, url, **kwargs):
                return _mock_response(200, {"candidates": []})

        with patch.object(ai_client.httpx, "Client", EmptyCandidatesClient):
            with self.assertRaises(RuntimeError) as ctx:
                ai_client.generate_reply("google", "key", "gemini-2.5-flash", "T", "D", "Hi", "U", "friendly")
            self.assertIn("no candidates", str(ctx.exception))


class PublisherTests(unittest.TestCase):
    def test_resolve_companion_srt_matches_only_same_basename(self):
        """Regression: FB SRT auto-detect previously grabbed arbitrary srts[0] from queue/."""
        with tempfile.TemporaryDirectory() as tmp:
            v1 = os.path.join(tmp, "alpha.mp4")
            other_srt = os.path.join(tmp, "beta.srt")
            with open(v1, "wb") as f:
                f.write(b"v")
            with open(other_srt, "wb") as f:
                f.write(b"other")

            # Must NOT pick beta.srt for alpha.mp4
            self.assertIsNone(publisher._resolve_companion_srt({}, v1))

            # Must pick alpha.srt when present
            own_srt = os.path.join(tmp, "alpha.srt")
            with open(own_srt, "wb") as f:
                f.write(b"own")
            self.assertEqual(publisher._resolve_companion_srt({}, v1), own_srt)

    def test_publish_to_facebook_uses_httpx_without_curl_injection(self):
        """Regression: descriptions starting with @/etc/passwd must be sent safely via httpx."""
        with tempfile.TemporaryDirectory() as tmp:
            vid = os.path.join(tmp, "small.mp4")
            with open(vid, "wb") as f:
                f.write(b"video-bytes")

            calls = []

            class FakeClient:
                def __init__(self, *a, **kw):
                    pass
                def __enter__(self):
                    return self
                def __exit__(self, *a):
                    return False
                def get(self, url, **kw):
                    return _mock_response(200, {"access_token": "PAGE_TOK"})
                def post(self, url, **kw):
                    calls.append((url, kw))
                    return _mock_response(200, {"id": "fb_vid_123"})

            with patch.object(publisher.httpx, "Client", FakeClient):
                res = publisher.publish_to_facebook("USER_TOK", "page1", vid, "@/etc/passwd")

            self.assertTrue(res["success"])
            self.assertEqual(res["video_id"], "fb_vid_123")
            self.assertEqual(calls[0][1]["data"]["description"], "@/etc/passwd")

    def test_publish_to_youtube_streams_chunks(self):
        with tempfile.TemporaryDirectory() as tmp:
            vid = os.path.join(tmp, "film.mp4")
            with open(vid, "wb") as f:
                f.write(b"A" * 1024)

            seen_content = {}

            class FakeClient:
                def __init__(self, *a, **kw):
                    pass
                def __enter__(self):
                    return self
                def __exit__(self, *a):
                    return False
                def post(self, url, **kw):
                    return _mock_response(200, {}, headers={"Location": "https://upload.example/resumable"})
                def put(self, url, **kw):
                    content = kw["content"]
                    # Must be a generator/iterator, not a single bytes buffer
                    seen_content["is_bytes"] = isinstance(content, (bytes, bytearray))
                    seen_content["total"] = sum(len(c) for c in content)
                    return _mock_response(200, {"id": "yt_abc"})

            with patch.object(publisher, "_get_yt_access_token", return_value="YT_TOK"), \
                 patch.object(publisher.httpx, "Client", FakeClient):
                res = publisher.publish_to_youtube("cid", "csec", "ref", vid, "Title", "Desc")

            self.assertTrue(res["success"])
            self.assertEqual(res["video_id"], "yt_abc")
            self.assertFalse(seen_content["is_bytes"])
            self.assertEqual(seen_content["total"], 1024)

    def test_publish_video_idempotent_retry_skips_already_published_platform(self):
        with tempfile.TemporaryDirectory() as tmp:
            vid = os.path.join(tmp, "reel.mp4")
            with open(vid, "wb") as f:
                f.write(b"v")
            account = {
                "id": 1, "type": "instagram_facebook",
                "publish_to_ig": 1, "publish_to_fb": 1,
                "ig_user_id": "ig1", "fb_page_id": "fb1", "fb_access_token": "tok",
            }
            # Simulate retry where IG already succeeded previously
            video = {
                "id": 10, "filename": "reel.mp4", "caption": "Cap",
                "target_ig": 1, "target_fb": 1,
                "ig_media_id": "existing_ig_99", "ig_permalink": "https://ig/p/99",
            }
            with patch.object(publisher, "publish_to_instagram") as mock_ig, \
                 patch.object(publisher, "publish_film_to_facebook", return_value={
                     "success": True, "video_id": "fb_55", "permalink": "https://fb/55"
                 }) as mock_fb:
                results = publisher.publish_video(account, video, vid)

            mock_ig.assert_not_called()
            mock_fb.assert_called_once()
            self.assertTrue(results["instagram"]["success"])
            self.assertTrue(results["facebook"]["success"])

    def test_send_replies_use_post_data_not_query_params(self):
        captured = []

        class FakeClient:
            def __init__(self, *a, **kw):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def get(self, url, **kw):
                return _mock_response(200, {"access_token": "PAGE_TOK"})
            def post(self, url, **kw):
                captured.append(kw)
                return _mock_response(200, {"id": "reply_1"})

        with patch.object(publisher.httpx, "Client", FakeClient):
            r_ig = publisher.send_ig_reply("TOK", "m1", "c1", "Hi IG!")
            r_fb = publisher.send_fb_reply("TOK", "p1", "c2", "Hi FB!")

        self.assertTrue(r_ig["success"])
        self.assertTrue(r_fb["success"])
        for kw in captured:
            self.assertNotIn("params", kw)
            self.assertIn("data", kw)

    def test_fetch_yt_comments_batches_video_metadata(self):
        video_calls = []

        class FakeClient:
            def __init__(self, *a, **kw):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def get(self, url, **kw):
                if "commentThreads" in url:
                    return _mock_response(200, {
                        "items": [
                            {
                                "id": "t1",
                                "snippet": {
                                    "totalReplyCount": 0,
                                    "topLevelComment": {
                                        "id": "c1",
                                        "snippet": {"videoId": "v1", "textDisplay": "One"},
                                    },
                                },
                            },
                            {
                                "id": "t2",
                                "snippet": {
                                    "totalReplyCount": 1,
                                    "topLevelComment": {
                                        "id": "c2",
                                        "snippet": {"videoId": "v2", "textDisplay": "Two"},
                                    },
                                },
                            },
                        ]
                    })
                if "youtube/v3/videos" in url:
                    video_calls.append(kw["params"]["id"])
                    return _mock_response(200, {
                        "items": [
                            {"id": "v1", "snippet": {"title": "Video 1", "description": "D1"}},
                            {"id": "v2", "snippet": {"title": "Video 2", "description": "D2"}},
                        ]
                    })
                return _mock_response(404, {})

        with patch.object(publisher, "_get_yt_access_token", return_value="TOK"), \
             patch.object(publisher.httpx, "Client", FakeClient):
            comments = publisher.fetch_yt_comments("cid", "csec", "ref", "ch1")

        self.assertEqual(len(comments), 2)
        # Batched into a single videos.list request instead of 2 separate requests
        self.assertEqual(len(video_calls), 1)
        self.assertEqual(set(video_calls[0].split(",")), {"v1", "v2"})


if __name__ == "__main__":
    unittest.main()
