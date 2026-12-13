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

    def test_compute_tiktok_chunks_boundaries(self):
        mb = 1024 * 1024
        # Small files (<= 64 MB): single chunk
        self.assertEqual(publisher._compute_tiktok_chunks(5 * mb), (5 * mb, 1))
        self.assertEqual(publisher._compute_tiktok_chunks(64 * mb), (64 * mb, 1))
        # Exact multiple above 64 MB
        self.assertEqual(publisher._compute_tiktok_chunks(70 * mb), (10 * mb, 7))
        # Trailing remainder absorbed into last chunk (75 MB -> 7 chunks of 10MB, final chunk 15MB)
        self.assertEqual(publisher._compute_tiktok_chunks(75 * mb), (10 * mb, 7))

    def test_publish_to_tiktok_token_rotation_and_privacy_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            vid = os.path.join(tmp, "tt.mp4")
            with open(vid, "wb") as f:
                f.write(b"T" * 2048)

            put_headers = []
            init_payloads = []
            poll_count = {"n": 0}

            class FakeClient:
                def __init__(self, *a, **kw):
                    pass
                def __enter__(self):
                    return self
                def __exit__(self, *a):
                    return False
                def post(self, url, **kw):
                    if "oauth/token" in url:
                        return _mock_response(200, {
                            "access_token": "NEW_TT_ACC",
                            "refresh_token": "NEW_TT_REF",
                        })
                    if "creator_info/query" in url:
                        # Unaudited app only permits SELF_ONLY
                        return _mock_response(200, {
                            "data": {"privacy_level_options": ["SELF_ONLY"]},
                            "error": {"code": "ok"},
                        })
                    if "video/init" in url:
                        init_payloads.append(kw["json"])
                        return _mock_response(200, {
                            "data": {
                                "publish_id": "v_pub_123",
                                "upload_url": "https://upload.tiktok.example/part",
                            },
                            "error": {"code": "ok"},
                        })
                    if "status/fetch" in url:
                        poll_count["n"] += 1
                        if poll_count["n"] == 1:
                            return _mock_response(200, {"data": {"status": "PROCESSING_UPLOAD"}})
                        return _mock_response(200, {
                            "data": {
                                "status": "PUBLISH_COMPLETE",
                                "publicaly_available_post_id": ["74123456789"],
                            }
                        })
                    return _mock_response(404, {})

                def put(self, url, **kw):
                    put_headers.append(kw["headers"])
                    return _mock_response(201, {})

            with patch.object(publisher.httpx, "Client", FakeClient), \
                 patch.object(publisher.time, "sleep"):
                res = publisher.publish_to_tiktok(
                    access_token=None,
                    client_key="ckey",
                    client_secret="csec",
                    refresh_token="OLD_REF",
                    video_path=vid,
                    title="Hello TikTok #test",
                    privacy_level="PUBLIC_TO_EVERYONE",
                    username="mycreator",
                )

            self.assertTrue(res["success"])
            self.assertEqual(res["publish_id"], "v_pub_123")
            self.assertEqual(res["video_id"], "74123456789")
            self.assertEqual(res["url"], "https://www.tiktok.com/@mycreator/video/74123456789")
            self.assertEqual(res["new_access_token"], "NEW_TT_ACC")
            self.assertEqual(res["new_refresh_token"], "NEW_TT_REF")
            # Requested PUBLIC_TO_EVERYONE fell back to allowed SELF_ONLY
            self.assertEqual(init_payloads[0]["post_info"]["privacy_level"], "SELF_ONLY")
            self.assertEqual(put_headers[0]["Content-Range"], "bytes 0-2047/2048")

    def test_publish_to_linkedin_personal_and_organization(self):
        with tempfile.TemporaryDirectory() as tmp:
            vid = os.path.join(tmp, "li.mp4")
            with open(vid, "wb") as f:
                f.write(b"L" * 1024)

            captured_posts = []
            captured_headers = []

            class FakeClient:
                def __init__(self, *a, **kw):
                    pass
                def __enter__(self):
                    return self
                def __exit__(self, *a):
                    return False
                def post(self, url, **kw):
                    captured_headers.append(kw.get("headers", {}))
                    if "action=initializeUpload" in url:
                        return _mock_response(200, {
                            "value": {
                                "video": "urn:li:video:999",
                                "uploadToken": "utok",
                                "uploadInstructions": [{
                                    "uploadUrl": "https://upload.linkedin.example/part0",
                                    "firstByte": 0,
                                    "lastByte": 1023,
                                }],
                            }
                        })
                    if "action=finalizeUpload" in url:
                        return _mock_response(200, {})
                    if url.endswith("/rest/posts"):
                        captured_posts.append(kw["json"])
                        return _mock_response(201, {}, headers={"x-restli-id": "urn:li:share:555"})
                    return _mock_response(404, {})

                def put(self, url, **kw):
                    return _mock_response(200, {}, headers={"ETag": '"etag-0"'})

                def get(self, url, **kw):
                    if "/rest/videos/" in url:
                        return _mock_response(200, {"status": "AVAILABLE"})
                    return _mock_response(404, {})

            with patch.object(publisher.httpx, "Client", FakeClient), \
                 patch.object(publisher.time, "sleep"):
                res = publisher.publish_to_linkedin(
                    access_token="LI_TOK",
                    author_urn="urn:li:organization:42",
                    video_path=vid,
                    commentary="Company update!",
                    title="Quarterly Video",
                    visibility="PUBLIC",
                )

            self.assertTrue(res["success"])
            self.assertEqual(res["video_urn"], "urn:li:video:999")
            self.assertEqual(res["post_urn"], "urn:li:share:555")
            self.assertIn("urn:li:share:555", res["url"])
            self.assertEqual(captured_posts[0]["author"], "urn:li:organization:42")
            self.assertEqual(captured_posts[0]["content"]["media"]["id"], "urn:li:video:999")
            self.assertEqual(captured_headers[0]["LinkedIn-Version"], publisher.LINKEDIN_API_VERSION)

    def test_publish_to_x_chunked_upload_and_length_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            vid = os.path.join(tmp, "x.mp4")
            with open(vid, "wb") as f:
                f.write(b"X" * 512)

            tweet_payloads = []

            class FakeClient:
                def __init__(self, *a, **kw):
                    pass
                def __enter__(self):
                    return self
                def __exit__(self, *a):
                    return False
                def post(self, url, **kw):
                    if "media/upload/initialize" in url:
                        return _mock_response(202, {"data": {"id": "media_77"}})
                    if "/append" in url:
                        return _mock_response(204, {})
                    if "/finalize" in url:
                        return _mock_response(200, {
                            "data": {"id": "media_77", "processing_info": {"state": "pending", "check_after_secs": 1}}
                        })
                    if url.endswith("/tweets"):
                        tweet_payloads.append(kw["json"])
                        return _mock_response(201, {"data": {"id": "1888888888"}})
                    return _mock_response(404, {})

                def get(self, url, **kw):
                    if "media/upload" in url:
                        return _mock_response(200, {"data": {"processing_info": {"state": "succeeded"}}})
                    return _mock_response(404, {})

            long_text = "A" * 400
            with patch.object(publisher.httpx, "Client", FakeClient), \
                 patch.object(publisher.time, "sleep"):
                res_short = publisher.publish_to_x(
                    access_token="X_TOK", video_path=vid, text=long_text,
                    username="tester", long_posts=False,
                )
                res_long = publisher.publish_to_x(
                    access_token="X_TOK", video_path=vid, text=long_text,
                    username="tester", long_posts=True,
                )

            self.assertTrue(res_short["success"])
            self.assertEqual(res_short["media_id"], "media_77")
            self.assertEqual(res_short["tweet_id"], "1888888888")
            self.assertEqual(res_short["url"], "https://x.com/tester/status/1888888888")
            self.assertEqual(len(tweet_payloads[0]["text"]), 280)
            self.assertTrue(tweet_payloads[0]["text"].endswith("..."))
            self.assertTrue(res_long["success"])
            self.assertEqual(len(tweet_payloads[1]["text"]), 400)

    def test_linkedin_and_x_comments_and_replies(self):
        class FakeClient:
            def __init__(self, *a, **kw):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def get(self, url, **kw):
                if "/rest/posts" in url:
                    return _mock_response(200, {"elements": [{"id": "urn:li:share:1", "commentary": "Post 1"}]})
                if "/rest/socialActions/" in url:
                    return _mock_response(200, {
                        "elements": [{
                            "commentUrn": "urn:li:comment:10",
                            "actor": "urn:li:person:other",
                            "message": {"text": "Great insight!"},
                            "created": {"time": 1700000000000},
                        }]
                    })
                if "/mentions" in url:
                    return _mock_response(200, {
                        "data": [{
                            "id": "tw_m1",
                            "text": "@me awesome video!",
                            "author_id": "u_99",
                            "conversation_id": "tw_orig",
                            "created_at": "2026-01-01T10:00:00Z",
                            "public_metrics": {"like_count": 3},
                        }],
                        "includes": {"users": [{"id": "u_99", "username": "fan99", "name": "Fan 99"}]},
                    })
                return _mock_response(404, {})

            def post(self, url, **kw):
                if "/rest/socialActions/" in url:
                    return _mock_response(201, {"id": "li_rep_1"})
                if url.endswith("/tweets"):
                    return _mock_response(201, {"data": {"id": "x_rep_1"}})
                return _mock_response(404, {})

        with patch.object(publisher.httpx, "Client", FakeClient):
            li_comments = publisher.fetch_li_comments("LI_TOK", "urn:li:person:me")
            li_rep = publisher.send_li_reply("LI_TOK", "urn:li:person:me", "urn:li:share:1", "Thanks!")
            x_comments = publisher.fetch_x_comments("X_TOK", "u_me")
            x_rep = publisher.send_x_reply("X_TOK", "tw_m1", "Thank you!")

        self.assertEqual(len(li_comments), 1)
        self.assertEqual(li_comments[0]["platform"], "linkedin")
        self.assertEqual(li_comments[0]["comment_text"], "Great insight!")
        self.assertTrue(li_rep["success"])

        self.assertEqual(len(x_comments), 1)
        self.assertEqual(x_comments[0]["platform"], "x")
        self.assertEqual(x_comments[0]["commenter_name"], "Fan 99")
        self.assertEqual(x_comments[0]["commenter_profile_url"], "https://x.com/fan99")
        self.assertTrue(x_rep["success"])
        self.assertEqual(x_rep["reply_id"], "x_rep_1")

    def test_publish_video_idempotent_retry_for_tiktok_linkedin_and_x(self):
        with tempfile.TemporaryDirectory() as tmp:
            vid = os.path.join(tmp, "v.mp4")
            with open(vid, "wb") as f:
                f.write(b"v")

            tt_acc = {"id": 1, "type": "tiktok", "tt_access_token": "tok"}
            tt_vid = {"id": 1, "filename": "v.mp4", "tt_video_id": "tt_existing", "tt_url": "https://tt/1"}
            with patch.object(publisher, "publish_to_tiktok") as m_tt:
                r = publisher.publish_video(tt_acc, tt_vid, vid)
                m_tt.assert_not_called()
                self.assertTrue(r["tiktok"]["success"])

            li_acc = {"id": 2, "type": "linkedin", "li_access_token": "tok", "li_person_urn": "urn:li:person:1"}
            li_vid = {"id": 2, "filename": "v.mp4", "li_post_urn": "urn:li:share:1", "li_url": "https://li/1"}
            with patch.object(publisher, "publish_to_linkedin") as m_li:
                r = publisher.publish_video(li_acc, li_vid, vid)
                m_li.assert_not_called()
                self.assertTrue(r["linkedin"]["success"])

            x_acc = {"id": 3, "type": "x", "x_access_token": "tok"}
            x_vid = {"id": 3, "filename": "v.mp4", "x_tweet_id": "x_existing", "x_url": "https://x.com/i/web/status/1"}
            with patch.object(publisher, "publish_to_x") as m_x:
                r = publisher.publish_video(x_acc, x_vid, vid)
                m_x.assert_not_called()
                self.assertTrue(r["x"]["success"])


if __name__ == "__main__":
    unittest.main()
