"""
Social Media Manager - Publisher
Handles publishing videos to Instagram, Facebook, and YouTube.
"""

import json
import logging
import os
import subprocess
import tempfile
import time
import uuid
from urllib.parse import quote

import httpx

logger = logging.getLogger("publisher")

GRAPH_API_BASE = "https://graph.facebook.com/v21.0"
TIKTOK_API_BASE = "https://open.tiktokapis.com/v2"
LINKEDIN_API_BASE = "https://api.linkedin.com"
LINKEDIN_API_VERSION = os.environ.get("SMM_LINKEDIN_API_VERSION", "202611")
X_API_BASE = "https://api.x.com/2"
UPLOAD_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "uploads")
TMPFILES_UPLOAD_URL = "https://tmpfiles.org/api/v1/upload"

# Use resumable for any video >= 40 MB to be safe (FB rejects ~100MB+ via simple POST)
RESUMABLE_THRESHOLD = 40 * 1024 * 1024
STREAM_CHUNK_SIZE = 4 * 1024 * 1024  # 4 MB chunks for streaming uploads
TIKTOK_SINGLE_CHUNK_MAX = 64 * 1024 * 1024  # 64 MB
TIKTOK_CHUNK_SIZE = 10 * 1024 * 1024  # 10 MB chunks for large TikTok uploads
X_CHUNK_SIZE = 4 * 1024 * 1024  # < 5 MB required by X media upload v2


def _safe_json(resp: httpx.Response) -> dict:
    """Parse JSON response safely, returning a structured error dict on non-JSON bodies."""
    try:
        data = resp.json()
        return data if isinstance(data, dict) else {"data": data}
    except ValueError:
        return {
            "error": {
                "message": f"HTTP {resp.status_code} non-JSON response: {(resp.text or '')[:200]}"
            }
        }


def _iter_file_chunks(path: str, chunk_size: int = STREAM_CHUNK_SIZE):
    """Stream a file in fixed-size chunks to avoid loading multi-GB videos into RAM."""
    with open(path, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            yield chunk


def _get_fb_page_token(client: httpx.Client, access_token: str, page_id: str) -> str:
    """Exchange a user/system token for a Page Access Token, falling back to the given token."""
    try:
        resp = client.get(f"{GRAPH_API_BASE}/{page_id}", params={
            "access_token": access_token,
            "fields": "access_token",
        })
        return _safe_json(resp).get("access_token") or access_token
    except Exception as e:
        logger.warning(f"FB page token fetch failed: {e}")
        return access_token


def get_video_path(account_id: int, filename: str, subdir: str = "queue") -> str:
    return os.path.join(UPLOAD_DIR, str(account_id), subdir, filename)


def upload_file_to_tmpfiles(path: str, filename: str | None = None) -> str | None:
    """Upload a local video file to tmpfiles.org and return a direct download URL."""
    if not os.path.exists(path):
        logger.error(f"Video file not found: {path}")
        return None
    upload_name = filename or os.path.basename(path)
    try:
        with open(path, "rb") as f:
            resp = httpx.post(
                TMPFILES_UPLOAD_URL,
                files={"file": (upload_name, f, "video/mp4")},
                timeout=300,
            )
        if resp.status_code == 200:
            data = _safe_json(resp)
            url = (data.get("data") or {}).get("url", "")
            if not url:
                logger.error(f"tmpfiles upload returned empty URL: {data}")
                return None
            # Convert tmpfiles.org page URL to direct download URL (avoid double /dl/)
            if "tmpfiles.org/" in url and "tmpfiles.org/dl/" not in url:
                url = url.replace("tmpfiles.org/", "tmpfiles.org/dl/", 1)
            logger.info(f"Uploaded to tmpfiles: {url}")
            return url
        logger.error(f"tmpfiles upload failed: {resp.status_code} {resp.text[:300]}")
    except Exception as e:
        logger.error(f"tmpfiles upload error: {e}")
    return None


def get_video_url_for_api(account_id: int, filename: str, subdir: str = "queue") -> str | None:
    """Upload video from account queue/archive to tmpfiles.org and return URL for API consumption."""
    path = get_video_path(account_id, filename, subdir)
    return upload_file_to_tmpfiles(path, filename=filename)


# ── Instagram Publishing ────────────────────────────────────────────

def fetch_ig_account_info(access_token: str, ig_user_id: str = None) -> dict:
    """Fetch Instagram account info from Graph API. If ig_user_id is not provided, discover it."""
    result = {}
    try:
        with httpx.Client(timeout=30) as client:
            if not ig_user_id:
                pages_resp = client.get(f"{GRAPH_API_BASE}/me/accounts", params={
                    "access_token": access_token,
                    "fields": "id,name,instagram_business_account,followers_count",
                })
                pages_data = _safe_json(pages_resp)
                if "error" in pages_data:
                    return {"error": pages_data["error"].get("message", str(pages_data["error"]))}
                if pages_data.get("data"):
                    page = pages_data["data"][0]
                    result["fb_page_id"] = page["id"]
                    result["fb_page_name"] = page.get("name", "")
                    result["fb_followers"] = page.get("followers_count", 0)
                    ig_biz = page.get("instagram_business_account") or {}
                    ig_user_id = ig_biz.get("id")

            if ig_user_id:
                ig_resp = client.get(f"{GRAPH_API_BASE}/{ig_user_id}", params={
                    "access_token": access_token,
                    "fields": "id,username,name,profile_picture_url,followers_count,media_count",
                })
                ig_data = _safe_json(ig_resp)
                if "error" in ig_data:
                    result["error"] = ig_data["error"].get("message", str(ig_data["error"]))
                else:
                    result["ig_user_id"] = ig_data.get("id", ig_user_id)
                    result["ig_username"] = ig_data.get("username", "")
                    result["ig_profile_pic"] = ig_data.get("profile_picture_url", "")
                    result["ig_followers"] = ig_data.get("followers_count", 0)
                    result["ig_media_count"] = ig_data.get("media_count", 0)

            # Also get FB page info if we have it
            if result.get("fb_page_id") and not result.get("fb_page_name"):
                fb_resp = client.get(f"{GRAPH_API_BASE}/{result['fb_page_id']}", params={
                    "access_token": access_token,
                    "fields": "name,followers_count",
                })
                fb_data = _safe_json(fb_resp)
                if "error" not in fb_data:
                    result["fb_page_name"] = fb_data.get("name", "")
                    result["fb_followers"] = fb_data.get("followers_count", 0)

    except Exception as e:
        logger.error(f"Error fetching IG account info: {e}")
        result["error"] = str(e)
    return result


def publish_to_instagram(access_token: str, ig_user_id: str, video_url: str, caption: str, is_trial: bool = False) -> dict:
    """Publish a Reel to Instagram using the Content Publishing API."""
    IG_CAPTION_LIMIT = 2200
    if caption and len(caption) > IG_CAPTION_LIMIT:
        orig_len = len(caption)
        truncated = caption[:IG_CAPTION_LIMIT]
        # Try to cut at the last sentence boundary
        last_dot = truncated.rfind(". ")
        if last_dot > IG_CAPTION_LIMIT // 2:
            truncated = truncated[:last_dot + 1]
        caption = truncated
        logger.info(f"IG caption truncated from {orig_len} to {len(caption)} chars")
    try:
        with httpx.Client(timeout=300) as client:
            # Step 1: Create media container
            container_data = {
                "access_token": access_token,
                "media_type": "REELS",
                "video_url": video_url,
                "caption": caption,
            }
            if is_trial:
                container_data["trial_params"] = json.dumps({"graduation_strategy": "SS_PERFORMANCE"})
                logger.info("Publishing as trial reel (SS_PERFORMANCE)")
            create_resp = client.post(f"{GRAPH_API_BASE}/{ig_user_id}/media", data=container_data)
            create_data = _safe_json(create_resp)
            if "id" not in create_data:
                return {"success": False, "error": f"Container creation failed: {json.dumps(create_data)}"}

            container_id = create_data["id"]
            logger.info(f"IG container created: {container_id}")

            # Step 2: Wait for processing
            for _attempt in range(60):  # max 5 minutes
                status_resp = client.get(f"{GRAPH_API_BASE}/{container_id}", params={
                    "access_token": access_token,
                    "fields": "status_code,status",
                })
                status_data = _safe_json(status_resp)
                status_code = status_data.get("status_code", "")

                if status_code == "FINISHED":
                    break
                if status_code == "ERROR":
                    return {"success": False, "error": f"Processing failed: {status_data.get('status', '')}"}
                time.sleep(5)
            else:
                return {"success": False, "error": "Processing timeout"}

            # Step 3: Publish
            publish_resp = client.post(f"{GRAPH_API_BASE}/{ig_user_id}/media_publish", data={
                "access_token": access_token,
                "creation_id": container_id,
            })
            publish_data = _safe_json(publish_resp)
            if "id" not in publish_data:
                return {"success": False, "error": f"Publish failed: {json.dumps(publish_data)}"}

            media_id = publish_data["id"]

            # Get permalink
            media_resp = client.get(f"{GRAPH_API_BASE}/{media_id}", params={
                "access_token": access_token,
                "fields": "permalink",
            })
            permalink = _safe_json(media_resp).get("permalink", "")

            return {
                "success": True,
                "media_id": media_id,
                "permalink": permalink,
            }

    except Exception as e:
        logger.error(f"Instagram publish error: {e}")
        return {"success": False, "error": str(e)}


def publish_story_to_instagram(access_token: str, ig_user_id: str, video_url: str) -> dict:
    """Publish a Story to Instagram."""
    try:
        with httpx.Client(timeout=300) as client:
            create_resp = client.post(f"{GRAPH_API_BASE}/{ig_user_id}/media", data={
                "access_token": access_token,
                "media_type": "STORIES",
                "video_url": video_url,
            })
            create_data = _safe_json(create_resp)
            if "id" not in create_data:
                return {"success": False, "error": f"Story container failed: {json.dumps(create_data)}"}

            container_id = create_data["id"]

            for _attempt in range(60):
                status_resp = client.get(f"{GRAPH_API_BASE}/{container_id}", params={
                    "access_token": access_token,
                    "fields": "status_code,status",
                })
                status_data = _safe_json(status_resp)
                status_code = status_data.get("status_code", "")
                if status_code == "FINISHED":
                    break
                if status_code == "ERROR":
                    return {"success": False, "error": f"Story processing failed: {status_data.get('status', '')}"}
                time.sleep(5)
            else:
                return {"success": False, "error": "Story processing timeout"}

            publish_resp = client.post(f"{GRAPH_API_BASE}/{ig_user_id}/media_publish", data={
                "access_token": access_token,
                "creation_id": container_id,
            })
            publish_data = _safe_json(publish_resp)
            if "id" not in publish_data:
                return {"success": False, "error": f"Story publish failed: {json.dumps(publish_data)}"}

            return {"success": True, "media_id": publish_data["id"]}

    except Exception as e:
        return {"success": False, "error": str(e)}


def publish_story_to_facebook(access_token: str, page_id: str, video_path: str) -> dict:
    """Publish a photo story to a Facebook Page (extracted frame from video).
    Note: FB video story upload (rupload.facebook.com) requires special app access
    not available here; we use a photo story extracted from the video frame instead."""
    thumb_path = None
    try:
        with httpx.Client(timeout=60) as client:
            page_token = _get_fb_page_token(client, access_token, page_id)

        # Extract a frame at 5 seconds, falling back to 0 seconds for short videos
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tf:
            thumb_path = tf.name

        for seek_sec in ("5", "0"):
            subprocess.run(
                ["ffmpeg", "-y", "-ss", seek_sec, "-i", video_path,
                 "-vframes", "1", "-q:v", "2", thumb_path],
                capture_output=True, timeout=30,
            )
            if os.path.exists(thumb_path) and os.path.getsize(thumb_path) > 0:
                break

        if not os.path.exists(thumb_path) or os.path.getsize(thumb_path) == 0:
            return {"success": False, "error": "Could not extract frame from video for FB photo story"}

        with httpx.Client(timeout=60) as client:
            # Upload photo (unpublished)
            with open(thumb_path, "rb") as f:
                r = client.post(f"{GRAPH_API_BASE}/{page_id}/photos", data={
                    "access_token": page_token,
                    "published": "false",
                }, files={"source": ("frame.jpg", f, "image/jpeg")})
            photo_data = _safe_json(r)
            photo_id = photo_data.get("id")
            if not photo_id:
                return {"success": False, "error": f"FB photo upload failed: {json.dumps(photo_data)}"}

            # Create photo story
            r2 = client.post(f"{GRAPH_API_BASE}/{page_id}/photo_stories", data={
                "access_token": page_token,
                "photo_id": photo_id,
            })
            result = _safe_json(r2)
            if not result.get("success"):
                return {"success": False, "error": f"FB photo story failed: {json.dumps(result)}"}

            logger.info(f"FB photo story published: post_id={result.get('post_id')}")
            return {"success": True, "post_id": result.get("post_id")}

    except Exception as e:
        logger.error(f"FB photo story error: {e}")
        return {"success": False, "error": str(e)}
    finally:
        if thumb_path and os.path.exists(thumb_path):
            try:
                os.unlink(thumb_path)
            except OSError:
                pass


# ── Facebook Publishing ─────────────────────────────────────────────

def _publish_to_facebook_resumable(page_token: str, page_id: str, video_path: str, description: str) -> dict:
    """Resumable upload for large FB videos (>=40MB). Uses upload_phase=start/transfer/finish."""
    file_size = os.path.getsize(video_path)
    endpoint = f"{GRAPH_API_BASE}/{page_id}/videos"

    with httpx.Client(timeout=600) as client:
        # 1. start
        r = client.post(endpoint, data={
            "access_token": page_token,
            "upload_phase": "start",
            "file_size": str(file_size),
        })
        start = _safe_json(r)
        if "upload_session_id" not in start:
            return {"success": False, "error": f"FB resumable start failed: {json.dumps(start)}"}
        session_id = start["upload_session_id"]
        video_id = start.get("video_id")
        start_off = int(start["start_offset"])
        end_off = int(start["end_offset"])
        logger.info(f"FB resumable start: session={session_id} video_id={video_id} size={file_size}B")

        # 2. transfer chunks
        with open(video_path, "rb") as f:
            while start_off < end_off:
                f.seek(start_off)
                chunk = f.read(end_off - start_off)
                files = {"video_file_chunk": ("chunk", chunk, "application/octet-stream")}
                r = client.post(endpoint, data={
                    "access_token": page_token,
                    "upload_phase": "transfer",
                    "upload_session_id": session_id,
                    "start_offset": str(start_off),
                }, files=files)
                t = _safe_json(r)
                if "start_offset" not in t or "end_offset" not in t:
                    return {"success": False, "error": f"FB resumable transfer failed at {start_off}: {json.dumps(t)}"}
                new_start = int(t["start_offset"])
                new_end = int(t["end_offset"])
                logger.debug(f"FB resumable chunk: {start_off}..{end_off} -> next {new_start}..{new_end}")
                if new_start == new_end:
                    break
                start_off, end_off = new_start, new_end
        logger.info(f"FB resumable: all chunks uploaded ({file_size} bytes), finalizing...")

        # 3. finish
        r = client.post(endpoint, data={
            "access_token": page_token,
            "upload_phase": "finish",
            "upload_session_id": session_id,
            "description": description or "",
        })
        fin = _safe_json(r)
        if not fin.get("success"):
            return {"success": False, "error": f"FB resumable finish failed: {json.dumps(fin)}"}

        return {
            "success": True,
            "video_id": video_id,
            "permalink": f"https://www.facebook.com/{page_id}/videos/{video_id}",
        }


def publish_to_facebook(access_token: str, page_id: str, video_path: str, description: str) -> dict:
    """Publish a video to Facebook Page. Uses resumable upload for large files and httpx multipart for small files."""
    try:
        with httpx.Client(timeout=30) as client:
            page_token = _get_fb_page_token(client, access_token, page_id)

        file_size = os.path.getsize(video_path)
        if file_size >= RESUMABLE_THRESHOLD:
            logger.info(f"FB upload: using resumable protocol (size={file_size})")
            return _publish_to_facebook_resumable(page_token, page_id, video_path, description)

        # Direct multipart upload via httpx (avoids curl config temp files and -F @/< injection)
        with httpx.Client(timeout=300) as client:
            with open(video_path, "rb") as vf:
                resp = client.post(
                    f"{GRAPH_API_BASE}/{page_id}/videos",
                    data={
                        "access_token": page_token,
                        "description": description or "",
                    },
                    files={"source": (os.path.basename(video_path), vf, "video/mp4")},
                )

        data = _safe_json(resp)
        if "id" in data:
            return {
                "success": True,
                "video_id": data["id"],
                "permalink": f"https://www.facebook.com/{page_id}/videos/{data['id']}",
            }

        error = data.get("error") or {}
        if isinstance(error, dict) and error.get("code") == 1:
            logger.warning("FB returned rate-limit error — upload may have succeeded")
            return {
                "success": True,
                "video_id": "pending",
                "permalink": f"https://www.facebook.com/{page_id}/videos/",
            }

        return {"success": False, "error": f"FB publish failed: {json.dumps(data)}"}

    except Exception as e:
        logger.error(f"Facebook publish error: {e}")
        return {"success": False, "error": str(e)}


def post_fb_video_comment(access_token: str, page_id: str, video_id: str, message: str) -> dict:
    """Post a comment under a freshly-published Facebook video, using a Page token."""
    try:
        with httpx.Client(timeout=30) as client:
            page_token = _get_fb_page_token(client, access_token, page_id)

            # Wait briefly for the video object to become available for comments
            for attempt in range(6):
                resp = client.post(f"{GRAPH_API_BASE}/{video_id}/comments", data={
                    "access_token": page_token,
                    "message": message,
                })
                data = _safe_json(resp)
                if "id" in data:
                    return {"success": True, "comment_id": data["id"]}
                err = data.get("error") or {}
                if isinstance(err, dict) and err.get("code") in (100, 1, 2) and attempt < 5:
                    time.sleep(5 * (attempt + 1))
                    continue
                msg = err.get("message") if isinstance(err, dict) else None
                return {"success": False, "error": msg or json.dumps(data)}
        return {"success": False, "error": "Comment post: out of retries"}
    except Exception as e:
        logger.error(f"FB comment post error: {e}")
        return {"success": False, "error": str(e)}


def fetch_fb_page_info(access_token: str) -> dict:
    """Fetch Facebook page info."""
    try:
        with httpx.Client(timeout=30) as client:
            resp = client.get(f"{GRAPH_API_BASE}/me/accounts", params={
                "access_token": access_token,
                "fields": "id,name,followers_count,fan_count,picture",
            })
            data = _safe_json(resp)
            if data.get("data"):
                page = data["data"][0]
                return {
                    "fb_page_id": page["id"],
                    "fb_page_name": page.get("name", ""),
                    "fb_followers": page.get("followers_count", page.get("fan_count", 0)),
                }
    except Exception as e:
        logger.error(f"Error fetching FB page info: {e}")
    return {}


# ── YouTube Publishing ──────────────────────────────────────────────

def fetch_yt_channel_info(client_id: str, client_secret: str, refresh_token: str) -> dict:
    """Fetch YouTube channel info using OAuth2 credentials."""
    try:
        with httpx.Client(timeout=30) as client:
            token_resp = client.post("https://oauth2.googleapis.com/token", data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            })
            token_data = _safe_json(token_resp)
            access_token = token_data.get("access_token")
            if not access_token:
                return {"error": f"Token refresh failed: {json.dumps(token_data)}"}

            ch_resp = client.get("https://www.googleapis.com/youtube/v3/channels", params={
                "part": "snippet,statistics",
                "mine": "true",
            }, headers={"Authorization": f"Bearer {access_token}"})
            ch_data = _safe_json(ch_resp)
            if ch_data.get("items"):
                channel = ch_data["items"][0]
                snippet = channel.get("snippet", {})
                stats = channel.get("statistics", {})
                return {
                    "yt_channel_id": channel["id"],
                    "yt_channel_name": snippet.get("title", ""),
                    "yt_channel_pic": snippet.get("thumbnails", {}).get("default", {}).get("url", ""),
                    "yt_subscribers": int(stats.get("subscriberCount", 0)),
                    "yt_video_count": int(stats.get("videoCount", 0)),
                }
    except Exception as e:
        logger.error(f"Error fetching YT channel info: {e}")
    return {"error": "Failed to fetch channel info"}


def _get_yt_access_token(client_id: str, client_secret: str, refresh_token: str) -> str | None:
    """Get a fresh YouTube access token from refresh token."""
    try:
        with httpx.Client(timeout=30) as client:
            resp = client.post("https://oauth2.googleapis.com/token", data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            })
            data = _safe_json(resp)
            if "error" in data:
                logger.error(f"YouTube token refresh failed: {data.get('error')} - {data.get('error_description', '')}")
                return None
            return data.get("access_token")
    except Exception as e:
        logger.error(f"YouTube token refresh error: {e}")
        return None


def publish_to_youtube(client_id: str, client_secret: str, refresh_token: str,
                       video_path: str, title: str, description: str,
                       tags: list = None, category: str = "22",
                       privacy: str = "public", is_short: bool = False,
                       subtitle_path: str = None) -> dict:
    """Upload a video to YouTube using streaming resumable upload, optionally with SRT subtitles."""
    try:
        access_token = _get_yt_access_token(client_id, client_secret, refresh_token)
        if not access_token:
            return {"success": False, "error": "Token refresh failed"}

        if is_short and "#Shorts" not in title:
            title = f"{title} #Shorts"

        # YouTube limits: title 100 chars, description 5000 chars
        if len(title) > 100:
            title = title[:97] + "..."
        if description and len(description) > 5000:
            description = description[:4990] + "\n..."

        metadata = {
            "snippet": {
                "title": title,
                "description": description or "",
                "tags": tags or [],
                "categoryId": category,
            },
            "status": {
                "privacyStatus": privacy,
                "selfDeclaredMadeForKids": False,
            },
        }

        file_size = os.path.getsize(video_path)

        with httpx.Client(timeout=600) as client:
            # Step 1: Initialize resumable upload
            init_resp = client.post(
                "https://www.googleapis.com/upload/youtube/v3/videos",
                params={"uploadType": "resumable", "part": "snippet,status"},
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json; charset=UTF-8",
                    "X-Upload-Content-Type": "video/mp4",
                    "X-Upload-Content-Length": str(file_size),
                },
                content=json.dumps(metadata),
            )
            upload_url = init_resp.headers.get("Location")
            if not upload_url:
                return {"success": False, "error": f"Init failed: {init_resp.text[:300]}"}

            # Step 2: Stream video file in chunks (avoids OOM on large films)
            upload_resp = client.put(
                upload_url,
                content=_iter_file_chunks(video_path),
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "video/mp4",
                    "Content-Length": str(file_size),
                },
            )
            upload_data = _safe_json(upload_resp)
            if "id" not in upload_data:
                return {"success": False, "error": f"Upload failed: {json.dumps(upload_data)}"}

            video_id = upload_data["id"]

            # Step 3: Upload subtitles if provided
            subtitle_uploaded = False
            if subtitle_path and os.path.exists(subtitle_path):
                try:
                    subtitle_uploaded = upload_youtube_subtitles(
                        access_token, video_id, subtitle_path
                    )
                except Exception as e:
                    logger.warning(f"Subtitle upload failed for {video_id}: {e}")

            return {
                "success": True,
                "video_id": video_id,
                "url": f"https://www.youtube.com/watch?v={video_id}",
                "subtitles": subtitle_uploaded,
            }

    except Exception as e:
        logger.error(f"YouTube publish error: {e}")
        return {"success": False, "error": str(e)}


def post_yt_video_comment(client_id: str, client_secret: str, refresh_token: str,
                           video_id: str, message: str) -> dict:
    """Post a top-level comment under a YouTube video as the channel owner."""
    try:
        access_token = _get_yt_access_token(client_id, client_secret, refresh_token)
        if not access_token:
            return {"success": False, "error": "Token refresh failed"}
        with httpx.Client(timeout=30) as client:
            for attempt in range(6):
                resp = client.post(
                    "https://www.googleapis.com/youtube/v3/commentThreads",
                    params={"part": "snippet"},
                    headers={"Authorization": f"Bearer {access_token}",
                             "Content-Type": "application/json"},
                    json={"snippet": {
                        "videoId": video_id,
                        "topLevelComment": {"snippet": {"textOriginal": message}},
                    }},
                )
                data = _safe_json(resp)
                if "id" in data:
                    return {"success": True, "comment_id": data["id"]}
                err = data.get("error") or {}
                code = err.get("code") if isinstance(err, dict) else None
                msg = err.get("message", "") if isinstance(err, dict) else str(err)
                # videoNotFound is transient right after upload
                if (code == 404 or "video" in msg.lower()) and attempt < 5:
                    time.sleep(10 * (attempt + 1))
                    continue
                return {"success": False, "error": msg or json.dumps(data)}
        return {"success": False, "error": "YouTube comment: out of retries"}
    except Exception as e:
        logger.error(f"YouTube comment post error: {e}")
        return {"success": False, "error": str(e)}


def upload_youtube_subtitles(access_token: str, video_id: str, srt_path: str,
                              language: str = "en", name: str = "English") -> bool:
    """Upload SRT subtitles to a YouTube video via Captions API."""
    with open(srt_path, "rb") as f:
        srt_content = f.read()

    boundary = f"smm_boundary_{uuid.uuid4().hex}"
    boundary_bytes = boundary.encode("ascii")

    with httpx.Client(timeout=60) as client:
        metadata = json.dumps({
            "snippet": {
                "videoId": video_id,
                "language": language,
                "name": name,
                "isDraft": False,
            }
        })
        body = (
            b"--" + boundary_bytes + b"\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
            + metadata.encode("utf-8")
            + b"\r\n--" + boundary_bytes + b"\r\nContent-Type: application/x-subrip\r\n\r\n"
            + srt_content
            + b"\r\n--" + boundary_bytes + b"--"
        )
        resp = client.post(
            "https://www.googleapis.com/upload/youtube/v3/captions",
            params={"uploadType": "multipart", "part": "snippet"},
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": f"multipart/related; boundary={boundary}",
            },
            content=body,
        )
        if resp.status_code == 200:
            logger.info(f"Subtitles uploaded for video {video_id}")
            return True
        logger.warning(f"Subtitle upload returned {resp.status_code}: {resp.text[:200]}")
        return False


# ── YouTube Thumbnail ──────────────────────────────────────────────

def upload_youtube_thumbnail(access_token: str, video_id: str, thumbnail_path: str) -> bool:
    """Upload a custom thumbnail for a YouTube video."""
    try:
        with open(thumbnail_path, "rb") as f:
            thumb_data = f.read()
        content_type = "image/png" if thumbnail_path.lower().endswith(".png") else "image/jpeg"
        with httpx.Client(timeout=60) as client:
            resp = client.post(
                "https://www.googleapis.com/upload/youtube/v3/thumbnails/set",
                params={"videoId": video_id, "uploadType": "media"},
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": content_type,
                },
                content=thumb_data,
            )
            if resp.status_code == 200:
                logger.info(f"Thumbnail uploaded for video {video_id}")
                return True
            logger.warning(f"Thumbnail upload returned {resp.status_code}: {resp.text[:200]}")
            return False
    except Exception as e:
        logger.warning(f"Thumbnail upload error for {video_id}: {e}")
        return False


# ── Facebook Captions ──────────────────────────────────────────────

def upload_facebook_captions(access_token: str, video_id: str, srt_path: str, locale: str = "pl_PL") -> bool:
    """Upload SRT captions to a Facebook video."""
    try:
        with open(srt_path, "rb") as f:
            srt_data = f.read()
        with httpx.Client(timeout=60) as client:
            resp = client.post(
                f"{GRAPH_API_BASE}/{video_id}/captions",
                data={"access_token": access_token, "locale": locale, "default": "true"},
                files={"captions_file": (f"captions.{locale}.srt", srt_data, "text/plain")},
            )
            if resp.status_code == 200:
                logger.info(f"FB captions uploaded for video {video_id}")
                return True
            logger.warning(f"FB caption upload returned {resp.status_code}: {resp.text[:200]}")
            return False
    except Exception as e:
        logger.warning(f"FB caption upload error for {video_id}: {e}")
        return False


def upload_facebook_thumbnail(access_token: str, video_id: str, thumbnail_path: str) -> bool:
    """Upload a custom thumbnail for a Facebook video."""
    try:
        content_type = "image/png" if thumbnail_path.lower().endswith(".png") else "image/jpeg"
        with open(thumbnail_path, "rb") as f:
            thumb_data = f.read()
        with httpx.Client(timeout=60) as client:
            resp = client.post(
                f"{GRAPH_API_BASE}/{video_id}",
                data={"access_token": access_token},
                files={"thumb": ("thumbnail", thumb_data, content_type)},
            )
            if resp.status_code == 200 and _safe_json(resp).get("success"):
                logger.info(f"FB thumbnail uploaded for video {video_id}")
                return True
            logger.warning(f"FB thumbnail upload returned {resp.status_code}: {resp.text[:200]}")
            return False
    except Exception as e:
        logger.warning(f"FB thumbnail upload error for {video_id}: {e}")
        return False


# ── Film Publishing ────────────────────────────────────────────────

def publish_film_to_facebook(access_token: str, page_id: str, video_path: str,
                              description: str, subtitle_path: str = None,
                              thumbnail_path: str = None) -> dict:
    """Publish a long video to Facebook Page, optionally with thumbnail and SRT subtitles."""
    result = publish_to_facebook(access_token, page_id, video_path, description)
    if not result.get("success"):
        return result

    video_id = result.get("video_id")
    if not video_id or video_id == "pending":
        return result

    with httpx.Client(timeout=30) as client:
        page_token = _get_fb_page_token(client, access_token, page_id)

    if thumbnail_path and os.path.exists(thumbnail_path):
        upload_facebook_thumbnail(page_token, video_id, thumbnail_path)

    if subtitle_path and os.path.exists(subtitle_path):
        upload_facebook_captions(page_token, video_id, subtitle_path)

    return result


def publish_film_to_youtube(client_id: str, client_secret: str, refresh_token: str,
                             video_path: str, title: str, description: str,
                             tags: list = None, category: str = "22",
                             privacy: str = "public",
                             thumbnail_path: str = None,
                             subtitle_path: str = None) -> dict:
    """Publish a long video to YouTube with optional thumbnail and Polish SRT subtitles."""
    result = publish_to_youtube(
        client_id, client_secret, refresh_token,
        video_path, title, description,
        tags=tags, category=category, privacy=privacy,
        is_short=False, subtitle_path=None
    )
    if not result.get("success"):
        return result

    video_id = result["video_id"]
    access_token = _get_yt_access_token(client_id, client_secret, refresh_token)

    if access_token and thumbnail_path and os.path.exists(thumbnail_path):
        upload_youtube_thumbnail(access_token, video_id, thumbnail_path)

    if access_token and subtitle_path and os.path.exists(subtitle_path):
        try:
            result["subtitles"] = upload_youtube_subtitles(
                access_token, video_id, subtitle_path, language="pl", name="Polski"
            )
        except Exception as e:
            logger.warning(f"Polish subtitle upload failed: {e}")

    return result


# ── TikTok Publishing (Content Posting API v2) ──────────────────────

def _refresh_tt_access_token(client_key: str, client_secret: str, refresh_token: str) -> tuple[str | None, str | None]:
    """Refresh TikTok OAuth2 access token. Returns (access_token, rotated_refresh_token)."""
    if not (client_key and client_secret and refresh_token):
        return None, None
    try:
        with httpx.Client(timeout=30) as client:
            resp = client.post(
                f"{TIKTOK_API_BASE}/oauth/token/",
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                data={
                    "client_key": client_key,
                    "client_secret": client_secret,
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                },
            )
        data = _safe_json(resp)
        access_token = data.get("access_token")
        if not access_token:
            logger.error(f"TikTok token refresh failed: {json.dumps(data)}")
            return None, None
        return access_token, data.get("refresh_token") or refresh_token
    except Exception as e:
        logger.error(f"TikTok token refresh error: {e}")
        return None, None


def _resolve_tt_token(access_token: str | None, client_key: str | None = None,
                      client_secret: str | None = None,
                      refresh_token: str | None = None) -> tuple[str | None, str | None, str | None]:
    """Return (active_access_token, new_access_token_if_rotated, new_refresh_token_if_rotated)."""
    if client_key and client_secret and refresh_token:
        new_acc, new_ref = _refresh_tt_access_token(client_key, client_secret, refresh_token)
        if new_acc:
            return new_acc, new_acc, new_ref
    return access_token, None, None


def fetch_tt_account_info(access_token: str | None, client_key: str | None = None,
                          client_secret: str | None = None, refresh_token: str | None = None) -> dict:
    """Fetch TikTok creator profile & stats via Display API v2."""
    token, new_acc, new_ref = _resolve_tt_token(access_token, client_key, client_secret, refresh_token)
    if not token:
        return {"error": "TikTok access token unavailable. Re-authorize via OAuth."}
    try:
        with httpx.Client(timeout=30) as client:
            resp = client.get(
                f"{TIKTOK_API_BASE}/user/info/",
                params={"fields": "open_id,union_id,avatar_url,display_name,username,follower_count,video_count"},
                headers={"Authorization": f"Bearer {token}"},
            )
        data = _safe_json(resp)
        err = data.get("error") or {}
        if isinstance(err, dict) and err.get("code") not in (None, "", "ok"):
            return {"error": err.get("message") or json.dumps(err)}
        user = (data.get("data") or {}).get("user") or {}
        if not user:
            return {"error": f"TikTok user info missing: {json.dumps(data)}"}
        result = {
            "tt_open_id": user.get("open_id", ""),
            "tt_username": user.get("username", ""),
            "tt_display_name": user.get("display_name", ""),
            "tt_avatar_url": user.get("avatar_url", ""),
            "tt_followers": int(user.get("follower_count", 0) or 0),
            "tt_video_count": int(user.get("video_count", 0) or 0),
        }
        if new_acc:
            result["tt_access_token"] = new_acc
        if new_ref:
            result["tt_refresh_token"] = new_ref
        return result
    except Exception as e:
        logger.error(f"Error fetching TikTok account info: {e}")
        return {"error": str(e)}


def _compute_tiktok_chunks(file_size: int) -> tuple[int, int]:
    """Compute (chunk_size, total_chunk_count) obeying TikTok Content Posting API v2 rules."""
    if file_size <= TIKTOK_SINGLE_CHUNK_MAX:
        return file_size, 1
    chunk_size = TIKTOK_CHUNK_SIZE
    total_chunks = max(1, file_size // chunk_size)
    return chunk_size, total_chunks


def publish_to_tiktok(access_token: str | None, video_path: str, title: str,
                      privacy_level: str = "PUBLIC_TO_EVERYONE",
                      disable_duet: bool = False, disable_stitch: bool = False,
                      disable_comment: bool = False,
                      client_key: str | None = None, client_secret: str | None = None,
                      refresh_token: str | None = None, username: str = "") -> dict:
    """Publish a video directly to TikTok via Content Posting API v2 (FILE_UPLOAD)."""
    token, new_acc, new_ref = _resolve_tt_token(access_token, client_key, client_secret, refresh_token)
    if not token:
        return {"success": False, "error": "TikTok access token unavailable. Re-authorize via OAuth."}

    caption = (title or "").strip()
    if len(caption) > 2200:
        caption = caption[:2197] + "..."

    file_size = os.path.getsize(video_path)
    chunk_size, total_chunks = _compute_tiktok_chunks(file_size)

    try:
        with httpx.Client(timeout=600) as client:
            auth_headers = {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=UTF-8",
            }

            # Step 1: Query creator_info (best-effort) to ensure privacy_level is permitted
            effective_privacy = privacy_level or "PUBLIC_TO_EVERYONE"
            try:
                ci_resp = client.post(
                    f"{TIKTOK_API_BASE}/post/publish/creator_info/query/",
                    headers=auth_headers,
                )
                ci_data = _safe_json(ci_resp)
                options = ((ci_data.get("data") or {}).get("privacy_level_options") or [])
                if options and effective_privacy not in options:
                    logger.info(f"TikTok privacy '{effective_privacy}' not in {options}; falling back to '{options[0]}'")
                    effective_privacy = options[0]
            except Exception as exc:
                logger.debug(f"TikTok creator_info check skipped: {exc}")

            # Step 2: Initialize direct post FILE_UPLOAD
            init_payload = {
                "post_info": {
                    "title": caption,
                    "privacy_level": effective_privacy,
                    "disable_duet": bool(disable_duet),
                    "disable_comment": bool(disable_comment),
                    "disable_stitch": bool(disable_stitch),
                },
                "source_info": {
                    "source": "FILE_UPLOAD",
                    "video_size": file_size,
                    "chunk_size": chunk_size,
                    "total_chunk_count": total_chunks,
                },
            }
            init_resp = client.post(
                f"{TIKTOK_API_BASE}/post/publish/video/init/",
                headers=auth_headers,
                json=init_payload,
            )
            init_data = _safe_json(init_resp)
            err = init_data.get("error") or {}
            if isinstance(err, dict) and err.get("code") not in (None, "", "ok"):
                return {"success": False, "error": f"TikTok init failed: {err.get('message') or json.dumps(err)}"}

            init_body = init_data.get("data") or {}
            publish_id = init_body.get("publish_id")
            upload_url = init_body.get("upload_url")
            if not publish_id or not upload_url:
                return {"success": False, "error": f"TikTok init missing upload_url/publish_id: {json.dumps(init_data)}"}

            # Step 3: Stream video chunks to upload_url
            with open(video_path, "rb") as vf:
                for idx in range(total_chunks):
                    start = idx * chunk_size
                    # Final chunk absorbs trailing remainder bytes per TikTok spec
                    read_len = (file_size - start) if idx == total_chunks - 1 else chunk_size
                    vf.seek(start)
                    chunk = vf.read(read_len)
                    end = start + len(chunk) - 1
                    put_resp = client.put(
                        upload_url,
                        content=chunk,
                        headers={
                            "Content-Type": "video/mp4",
                            "Content-Length": str(len(chunk)),
                            "Content-Range": f"bytes {start}-{end}/{file_size}",
                        },
                    )
                    if put_resp.status_code not in (200, 201, 204, 206):
                        return {
                            "success": False,
                            "error": f"TikTok chunk {idx + 1}/{total_chunks} failed: HTTP {put_resp.status_code} {put_resp.text[:200]}",
                        }

            # Step 4: Poll publish status
            video_id = ""
            for _attempt in range(60):
                st_resp = client.post(
                    f"{TIKTOK_API_BASE}/post/publish/status/fetch/",
                    headers=auth_headers,
                    json={"publish_id": publish_id},
                )
                st_data = _safe_json(st_resp)
                st_body = st_data.get("data") or {}
                status = st_body.get("status", "")
                if status in ("PUBLISH_COMPLETE", "SEND_TO_USER_INBOX"):
                    post_ids = st_body.get("publicaly_available_post_id") or []
                    if isinstance(post_ids, list) and post_ids:
                        video_id = str(post_ids[0])
                    elif isinstance(post_ids, (str, int)):
                        video_id = str(post_ids)
                    break
                if status == "FAILED":
                    reason = st_body.get("fail_reason") or json.dumps(st_body)
                    return {"success": False, "error": f"TikTok publish failed: {reason}"}
                time.sleep(5)
            else:
                return {"success": False, "error": "TikTok processing timeout"}

            if video_id and username:
                url = f"https://www.tiktok.com/@{username}/video/{video_id}"
            elif username:
                url = f"https://www.tiktok.com/@{username}"
            else:
                url = ""

            res = {
                "success": True,
                "publish_id": publish_id,
                "video_id": video_id or publish_id,
                "url": url,
            }
            if new_acc:
                res["new_access_token"] = new_acc
            if new_ref:
                res["new_refresh_token"] = new_ref
            return res
    except Exception as e:
        logger.error(f"TikTok publish error: {e}")
        return {"success": False, "error": str(e)}


# ── LinkedIn Publishing (REST Videos API + Posts API) ───────────────

def _li_headers(access_token: str) -> dict:
    return {
        "Authorization": f"Bearer {access_token}",
        "LinkedIn-Version": LINKEDIN_API_VERSION,
        "X-Restli-Protocol-Version": "2.0.0",
        "Content-Type": "application/json",
    }


def _refresh_li_access_token(client_id: str, client_secret: str, refresh_token: str) -> tuple[str | None, str | None]:
    """Refresh LinkedIn OAuth2 access token if a refresh token is available."""
    if not (client_id and client_secret and refresh_token):
        return None, None
    try:
        with httpx.Client(timeout=30) as client:
            resp = client.post(
                "https://www.linkedin.com/oauth/v2/accessToken",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": client_id,
                    "client_secret": client_secret,
                },
            )
        data = _safe_json(resp)
        access_token = data.get("access_token")
        if not access_token:
            logger.warning(f"LinkedIn token refresh failed: {json.dumps(data)}")
            return None, None
        return access_token, data.get("refresh_token") or refresh_token
    except Exception as e:
        logger.warning(f"LinkedIn token refresh error: {e}")
        return None, None


def _resolve_li_token(access_token: str | None, client_id: str | None = None,
                      client_secret: str | None = None,
                      refresh_token: str | None = None) -> tuple[str | None, str | None, str | None]:
    if client_id and client_secret and refresh_token:
        new_acc, new_ref = _refresh_li_access_token(client_id, client_secret, refresh_token)
        if new_acc:
            return new_acc, new_acc, new_ref
    return access_token, None, None


def fetch_li_account_info(access_token: str | None, client_id: str | None = None,
                          client_secret: str | None = None, refresh_token: str | None = None) -> dict:
    """Fetch LinkedIn member profile via OIDC /v2/userinfo."""
    token, new_acc, new_ref = _resolve_li_token(access_token, client_id, client_secret, refresh_token)
    if not token:
        return {"error": "LinkedIn access token unavailable. Re-authorize via OAuth."}
    try:
        with httpx.Client(timeout=30) as client:
            resp = client.get(
                f"{LINKEDIN_API_BASE}/v2/userinfo",
                headers={"Authorization": f"Bearer {token}"},
            )
        data = _safe_json(resp)
        if resp.status_code >= 400 or "sub" not in data:
            return {"error": f"LinkedIn profile fetch failed: {json.dumps(data)}"}
        sub = data["sub"]
        person_urn = sub if sub.startswith("urn:li:") else f"urn:li:person:{sub}"
        result = {
            "li_person_urn": person_urn,
            "li_display_name": data.get("name") or f"{data.get('given_name', '')} {data.get('family_name', '')}".strip(),
            "li_profile_pic": data.get("picture", ""),
        }
        if new_acc:
            result["li_access_token"] = new_acc
        if new_ref:
            result["li_refresh_token"] = new_ref
        return result
    except Exception as e:
        logger.error(f"Error fetching LinkedIn account info: {e}")
        return {"error": str(e)}


def publish_to_linkedin(access_token: str | None, author_urn: str, video_path: str,
                        commentary: str, title: str = "", visibility: str = "PUBLIC",
                        client_id: str | None = None, client_secret: str | None = None,
                        refresh_token: str | None = None) -> dict:
    """Publish a native video post to LinkedIn via REST Videos API + Posts API."""
    token, new_acc, new_ref = _resolve_li_token(access_token, client_id, client_secret, refresh_token)
    if not token:
        return {"success": False, "error": "LinkedIn access token unavailable. Re-authorize via OAuth."}
    if not author_urn:
        return {"success": False, "error": "LinkedIn author URN (person or organization) not configured."}

    text = (commentary or "").strip()
    if len(text) > 3000:
        text = text[:2997] + "..."
    media_title = (title or os.path.splitext(os.path.basename(video_path))[0])[:400]
    file_size = os.path.getsize(video_path)
    headers = _li_headers(token)

    try:
        with httpx.Client(timeout=600) as client:
            # Step 1: Initialize video upload
            init_resp = client.post(
                f"{LINKEDIN_API_BASE}/rest/videos?action=initializeUpload",
                headers=headers,
                json={
                    "initializeUploadRequest": {
                        "owner": author_urn,
                        "fileSizeBytes": file_size,
                        "uploadCaptions": False,
                        "uploadThumbnail": False,
                    }
                },
            )
            init_data = _safe_json(init_resp)
            val = init_data.get("value") or {}
            video_urn = val.get("video")
            upload_instructions = val.get("uploadInstructions") or []
            upload_token = val.get("uploadToken", "")
            if init_resp.status_code >= 400 or not video_urn or not upload_instructions:
                return {"success": False, "error": f"LinkedIn initializeUpload failed: {json.dumps(init_data)}"}

            # Step 2: Upload each byte range chunk and collect ETags
            uploaded_part_ids = []
            with open(video_path, "rb") as vf:
                for inst in upload_instructions:
                    first_byte = int(inst["firstByte"])
                    last_byte = int(inst["lastByte"])
                    chunk_url = inst["uploadUrl"]
                    vf.seek(first_byte)
                    chunk = vf.read(last_byte - first_byte + 1)
                    put_resp = client.put(
                        chunk_url,
                        content=chunk,
                        headers={"Content-Type": "application/octet-stream"},
                    )
                    if put_resp.status_code >= 400:
                        return {
                            "success": False,
                            "error": f"LinkedIn chunk upload failed at byte {first_byte}: HTTP {put_resp.status_code}",
                        }
                    etag = put_resp.headers.get("etag") or put_resp.headers.get("ETag") or ""
                    uploaded_part_ids.append(etag.strip('"'))

            # Step 3: Finalize video upload
            fin_resp = client.post(
                f"{LINKEDIN_API_BASE}/rest/videos?action=finalizeUpload",
                headers=headers,
                json={
                    "finalizeUploadRequest": {
                        "video": video_urn,
                        "uploadToken": upload_token,
                        "uploadedPartIds": uploaded_part_ids,
                    }
                },
            )
            if fin_resp.status_code >= 400:
                return {"success": False, "error": f"LinkedIn finalizeUpload failed: {fin_resp.text[:300]}"}

            # Step 4: Poll video status until AVAILABLE
            encoded_video = quote(video_urn, safe="")
            for _attempt in range(30):
                st_resp = client.get(f"{LINKEDIN_API_BASE}/rest/videos/{encoded_video}", headers=headers)
                if st_resp.status_code == 200:
                    st_data = _safe_json(st_resp)
                    status = st_data.get("status", "")
                    if status == "AVAILABLE":
                        break
                    if status == "PROCESSING_FAILED":
                        return {"success": False, "error": f"LinkedIn video processing failed: {json.dumps(st_data)}"}
                time.sleep(5)

            # Step 5: Create LinkedIn post referencing video URN
            post_resp = client.post(
                f"{LINKEDIN_API_BASE}/rest/posts",
                headers=headers,
                json={
                    "author": author_urn,
                    "commentary": text,
                    "visibility": visibility or "PUBLIC",
                    "distribution": {
                        "feedDistribution": "MAIN_FEED",
                        "targetEntities": [],
                        "thirdPartyDistributionChannels": [],
                    },
                    "content": {
                        "media": {
                            "id": video_urn,
                            "title": media_title,
                        }
                    },
                    "lifecycleState": "PUBLISHED",
                },
            )
            if post_resp.status_code >= 400:
                return {"success": False, "error": f"LinkedIn post creation failed: {post_resp.text[:300]}"}

            post_urn = post_resp.headers.get("x-restli-id") or _safe_json(post_resp).get("id") or ""
            url = f"https://www.linkedin.com/feed/update/{post_urn}/" if post_urn else ""

            res = {
                "success": True,
                "video_urn": video_urn,
                "post_urn": post_urn,
                "url": url,
            }
            if new_acc:
                res["new_access_token"] = new_acc
            if new_ref:
                res["new_refresh_token"] = new_ref
            return res
    except Exception as e:
        logger.error(f"LinkedIn publish error: {e}")
        return {"success": False, "error": str(e)}


# ── X (Twitter) Publishing (API v2 Chunked Media Upload + Tweets) ───

def _refresh_x_access_token(client_id: str, client_secret: str | None,
                            refresh_token: str) -> tuple[str | None, str | None]:
    """Refresh X OAuth 2.0 PKCE access token. Handles refresh token rotation."""
    if not (client_id and refresh_token):
        return None, None
    try:
        auth = (client_id, client_secret) if client_secret else None
        payload = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
        }
        with httpx.Client(timeout=30) as client:
            resp = client.post(f"{X_API_BASE}/oauth2/token", data=payload, auth=auth)
        data = _safe_json(resp)
        access_token = data.get("access_token")
        if not access_token:
            logger.error(f"X token refresh failed: {json.dumps(data)}")
            return None, None
        return access_token, data.get("refresh_token") or refresh_token
    except Exception as e:
        logger.error(f"X token refresh error: {e}")
        return None, None


def _resolve_x_token(access_token: str | None, client_id: str | None = None,
                     client_secret: str | None = None,
                     refresh_token: str | None = None) -> tuple[str | None, str | None, str | None]:
    if client_id and refresh_token:
        new_acc, new_ref = _refresh_x_access_token(client_id, client_secret, refresh_token)
        if new_acc:
            return new_acc, new_acc, new_ref
    return access_token, None, None


def fetch_x_account_info(access_token: str | None, client_id: str | None = None,
                         client_secret: str | None = None, refresh_token: str | None = None) -> dict:
    """Fetch authenticated X user profile & public metrics via API v2."""
    token, new_acc, new_ref = _resolve_x_token(access_token, client_id, client_secret, refresh_token)
    if not token:
        return {"error": "X access token unavailable. Re-authorize via OAuth."}
    try:
        with httpx.Client(timeout=30) as client:
            resp = client.get(
                f"{X_API_BASE}/users/me",
                params={"user.fields": "profile_image_url,public_metrics,username,name"},
                headers={"Authorization": f"Bearer {token}"},
            )
        data = _safe_json(resp)
        user = data.get("data") or {}
        if resp.status_code >= 400 or not user.get("id"):
            return {"error": f"X user fetch failed: {json.dumps(data)}"}
        metrics = user.get("public_metrics") or {}
        result = {
            "x_user_id": user["id"],
            "x_username": user.get("username", ""),
            "x_display_name": user.get("name", ""),
            "x_profile_pic": user.get("profile_image_url", ""),
            "x_followers": int(metrics.get("followers_count", 0) or 0),
            "x_tweet_count": int(metrics.get("tweet_count", 0) or 0),
        }
        if new_acc:
            result["x_access_token"] = new_acc
        if new_ref:
            result["x_refresh_token"] = new_ref
        return result
    except Exception as e:
        logger.error(f"Error fetching X account info: {e}")
        return {"error": str(e)}


def publish_to_x(access_token: str | None, video_path: str, text: str,
                 username: str = "", long_posts: bool = False,
                 client_id: str | None = None, client_secret: str | None = None,
                 refresh_token: str | None = None) -> dict:
    """Upload a video via X API v2 chunked media upload and publish a post."""
    token, new_acc, new_ref = _resolve_x_token(access_token, client_id, client_secret, refresh_token)
    if not token:
        return {"success": False, "error": "X access token unavailable. Re-authorize via OAuth."}

    max_chars = 25000 if long_posts else 280
    tweet_text = (text or "").strip()
    if len(tweet_text) > max_chars:
        tweet_text = tweet_text[: max_chars - 3].rstrip() + "..."

    file_size = os.path.getsize(video_path)
    auth_header = {"Authorization": f"Bearer {token}"}

    try:
        with httpx.Client(timeout=600) as client:
            # Step 1: Initialize upload session
            init_resp = client.post(
                f"{X_API_BASE}/media/upload/initialize",
                headers={**auth_header, "Content-Type": "application/json"},
                json={
                    "media_type": "video/mp4",
                    "total_bytes": file_size,
                    "media_category": "tweet_video",
                },
            )
            init_data = _safe_json(init_resp)
            media_id = (init_data.get("data") or {}).get("id") or init_data.get("media_id_string")
            if init_resp.status_code >= 400 or not media_id:
                return {"success": False, "error": f"X media initialize failed: {json.dumps(init_data)}"}

            # Step 2: Append chunks (< 5 MB each)
            with open(video_path, "rb") as vf:
                segment_index = 0
                while True:
                    chunk = vf.read(X_CHUNK_SIZE)
                    if not chunk:
                        break
                    app_resp = client.post(
                        f"{X_API_BASE}/media/upload/{media_id}/append",
                        headers=auth_header,
                        data={"segment_index": str(segment_index)},
                        files={"media": ("chunk.mp4", chunk, "application/octet-stream")},
                    )
                    if app_resp.status_code >= 400:
                        return {
                            "success": False,
                            "error": f"X media append segment {segment_index} failed: HTTP {app_resp.status_code} {app_resp.text[:200]}",
                        }
                    segment_index += 1

            # Step 3: Finalize upload
            fin_resp = client.post(
                f"{X_API_BASE}/media/upload/{media_id}/finalize",
                headers=auth_header,
            )
            fin_data = _safe_json(fin_resp)
            if fin_resp.status_code >= 400:
                return {"success": False, "error": f"X media finalize failed: {json.dumps(fin_data)}"}

            # Step 4: Poll STATUS while video is processing
            proc = (fin_data.get("data") or {}).get("processing_info") or fin_data.get("processing_info")
            attempts = 0
            while proc and proc.get("state") in ("pending", "in_progress") and attempts < 60:
                wait_secs = max(1, min(int(proc.get("check_after_secs", 5)), 30))
                time.sleep(wait_secs)
                st_resp = client.get(
                    f"{X_API_BASE}/media/upload",
                    headers=auth_header,
                    params={"command": "STATUS", "media_id": media_id},
                )
                st_data = _safe_json(st_resp)
                proc = (st_data.get("data") or {}).get("processing_info") or st_data.get("processing_info")
                attempts += 1

            if proc and proc.get("state") == "failed":
                err = proc.get("error") or {}
                return {"success": False, "error": f"X media processing failed: {err.get('message') or json.dumps(proc)}"}
            if proc and proc.get("state") in ("pending", "in_progress"):
                return {"success": False, "error": "X media processing timeout"}

            # Step 5: Publish post attaching media_id
            tweet_payload = {"text": tweet_text, "media": {"media_ids": [str(media_id)]}}
            tw_resp = client.post(
                f"{X_API_BASE}/tweets",
                headers={**auth_header, "Content-Type": "application/json"},
                json=tweet_payload,
            )
            tw_data = _safe_json(tw_resp)
            tweet_id = (tw_data.get("data") or {}).get("id")
            if tw_resp.status_code >= 400 or not tweet_id:
                return {"success": False, "error": f"X tweet creation failed: {json.dumps(tw_data)}"}

            url = (
                f"https://x.com/{username}/status/{tweet_id}"
                if username
                else f"https://x.com/i/web/status/{tweet_id}"
            )
            res = {
                "success": True,
                "media_id": str(media_id),
                "tweet_id": str(tweet_id),
                "url": url,
            }
            if new_acc:
                res["new_access_token"] = new_acc
            if new_ref:
                res["new_refresh_token"] = new_ref
            return res
    except Exception as e:
        logger.error(f"X publish error: {e}")
        return {"success": False, "error": str(e)}


# ── Orchestrator ─────────────────────────────────────────────────────

def _resolve_companion_srt(video: dict, video_path: str) -> str | None:
    """Resolve explicit subtitle_file or same-basename .srt next to video_path."""
    if video.get("subtitle_file"):
        candidate = os.path.join(os.path.dirname(video_path), os.path.basename(video["subtitle_file"]))
        if os.path.exists(candidate):
            return candidate
    same_base = os.path.splitext(video_path)[0] + ".srt"
    if os.path.exists(same_base):
        return same_base
    return None


def _parse_tags(raw) -> list:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return parsed
        except json.JSONDecodeError:
            pass
    return []


def publish_video(account: dict, video: dict, video_path: str) -> dict:
    """
    Orchestrate publishing a video to all enabled platforms for the account.
    Skips platforms that already succeeded on an earlier attempt (idempotent retry).
    Returns a dict with results per platform.
    """
    results = {}
    caption = video.get("caption", "") or video.get("title", "")

    if account["type"] == "instagram_facebook":
        do_ig = video.get("target_ig", 1) and account.get("publish_to_ig") and account.get("ig_user_id")
        do_fb = video.get("target_fb", 1) and account.get("publish_to_fb") and account.get("fb_page_id")

        # Publish to Instagram (skip if already published on an earlier partial attempt)
        if do_ig:
            if video.get("ig_media_id"):
                logger.info(f"Video {video.get('id')}: already published on IG ({video['ig_media_id']}), skipping")
                results["instagram"] = {
                    "success": True,
                    "media_id": video["ig_media_id"],
                    "permalink": video.get("ig_permalink", ""),
                    "skipped_already_published": True,
                }
            else:
                video_url = get_video_url_for_api(account["id"], video["filename"])
                if video_url:
                    if video.get("video_type") == "story":
                        ig_result = publish_story_to_instagram(
                            account["fb_access_token"], account["ig_user_id"], video_url
                        )
                    else:
                        use_trial = (
                            bool(video["is_trial"])
                            if video.get("is_trial") is not None
                            else bool(account.get("ig_trial_reels"))
                        )
                        ig_result = publish_to_instagram(
                            account["fb_access_token"], account["ig_user_id"], video_url, caption, is_trial=use_trial
                        )
                    results["instagram"] = ig_result
                else:
                    results["instagram"] = {"success": False, "error": "Failed to upload video for API"}

        # Publish to Facebook (skip if already published on an earlier partial attempt)
        if do_fb:
            if video.get("fb_video_id") and video.get("fb_video_id") != "pending":
                logger.info(f"Video {video.get('id')}: already published on FB ({video['fb_video_id']}), skipping")
                fb_result = {
                    "success": True,
                    "video_id": video["fb_video_id"],
                    "permalink": video.get("fb_permalink", ""),
                    "skipped_already_published": True,
                }
            else:
                fb_caption = video.get("fb_title") or caption
                fb_srt_path = _resolve_companion_srt(video, video_path)

                fb_thumb_path = None
                base_no_ext = os.path.splitext(video_path)[0]
                for ext in (".jpg", ".jpeg", ".png"):
                    candidate = base_no_ext + ext
                    if os.path.exists(candidate):
                        fb_thumb_path = candidate
                        break

                fb_result = publish_film_to_facebook(
                    account["fb_access_token"], account["fb_page_id"], video_path, fb_caption,
                    subtitle_path=fb_srt_path, thumbnail_path=fb_thumb_path,
                )
            results["facebook"] = fb_result

            # Post follow-up comment linking to the source long film, if configured and not already posted
            comment_text = (video.get("fb_comment_text") or "").strip()
            fb_video_id = fb_result.get("video_id")
            if (fb_result.get("success") and comment_text
                    and fb_video_id and fb_video_id != "pending"
                    and not video.get("fb_comment_posted")):
                comment_res = post_fb_video_comment(
                    account["fb_access_token"], account["fb_page_id"],
                    fb_video_id, comment_text,
                )
                results["facebook_comment"] = comment_res

    elif account["type"] == "youtube":
        if video.get("yt_video_id"):
            logger.info(f"Video {video.get('id')}: already published on YT ({video['yt_video_id']}), skipping")
            yt_result = {
                "success": True,
                "video_id": video["yt_video_id"],
                "url": video.get("yt_url", ""),
                "skipped_already_published": True,
            }
        else:
            is_short = video.get("video_type") == "short"
            subtitle_path = _resolve_companion_srt(video, video_path)

            yt_result = publish_to_youtube(
                account["yt_client_id"], account["yt_client_secret"], account["yt_refresh_token"],
                video_path,
                title=video.get("yt_title") or video.get("title", ""),
                description=video.get("yt_description") or caption,
                tags=_parse_tags(video.get("yt_tags")),
                category=video.get("yt_category", "22"),
                privacy=video.get("yt_privacy", "public"),
                is_short=is_short,
                subtitle_path=subtitle_path,
            )
        results["youtube"] = yt_result

        yt_comment = (video.get("yt_comment_text") or "").strip()
        yt_video_id = yt_result.get("video_id")
        if yt_result.get("success") and yt_comment and yt_video_id and not video.get("yt_comment_posted"):
            comment_res = post_yt_video_comment(
                account["yt_client_id"], account["yt_client_secret"],
                account["yt_refresh_token"], yt_video_id, yt_comment,
            )
            results["youtube_comment"] = comment_res

    elif account["type"] == "tiktok":
        if video.get("tt_video_id") or video.get("tt_publish_id"):
            logger.info(f"Video {video.get('id')}: already published on TikTok, skipping")
            results["tiktok"] = {
                "success": True,
                "publish_id": video.get("tt_publish_id"),
                "video_id": video.get("tt_video_id"),
                "url": video.get("tt_url", ""),
                "skipped_already_published": True,
            }
        else:
            results["tiktok"] = publish_to_tiktok(
                access_token=account.get("tt_access_token"),
                video_path=video_path,
                title=caption,
                privacy_level=video.get("tt_privacy_level") or account.get("tt_privacy_level") or "PUBLIC_TO_EVERYONE",
                disable_duet=bool(account.get("tt_disable_duet")),
                disable_stitch=bool(account.get("tt_disable_stitch")),
                disable_comment=bool(account.get("tt_disable_comment")),
                client_key=account.get("tt_client_key"),
                client_secret=account.get("tt_client_secret"),
                refresh_token=account.get("tt_refresh_token"),
                username=account.get("tt_username") or "",
            )

    elif account["type"] == "linkedin":
        if video.get("li_post_urn"):
            logger.info(f"Video {video.get('id')}: already published on LinkedIn, skipping")
            results["linkedin"] = {
                "success": True,
                "video_urn": video.get("li_video_urn"),
                "post_urn": video.get("li_post_urn"),
                "url": video.get("li_url", ""),
                "skipped_already_published": True,
            }
        else:
            author_urn = account.get("li_organization_urn") or account.get("li_person_urn") or ""
            results["linkedin"] = publish_to_linkedin(
                access_token=account.get("li_access_token"),
                author_urn=author_urn,
                video_path=video_path,
                commentary=caption,
                title=video.get("title") or "",
                visibility=account.get("li_visibility") or "PUBLIC",
                client_id=account.get("li_client_id"),
                client_secret=account.get("li_client_secret"),
                refresh_token=account.get("li_refresh_token"),
            )

    elif account["type"] == "x":
        if video.get("x_tweet_id"):
            logger.info(f"Video {video.get('id')}: already published on X, skipping")
            results["x"] = {
                "success": True,
                "media_id": video.get("x_media_id"),
                "tweet_id": video.get("x_tweet_id"),
                "url": video.get("x_url", ""),
                "skipped_already_published": True,
            }
        else:
            results["x"] = publish_to_x(
                access_token=account.get("x_access_token"),
                video_path=video_path,
                text=caption,
                username=account.get("x_username") or "",
                long_posts=bool(account.get("x_long_posts")),
                client_id=account.get("x_client_id"),
                client_secret=account.get("x_client_secret"),
                refresh_token=account.get("x_refresh_token"),
            )

    return results


# ── Comment Fetching ────────────────────────────────────────────────

def fetch_yt_comments(client_id: str, client_secret: str, refresh_token: str,
                      channel_id: str) -> list[dict]:
    """Fetch all comment threads for a YouTube channel's videos (with batched video metadata)."""
    access_token = _get_yt_access_token(client_id, client_secret, refresh_token)
    if not access_token:
        raise RuntimeError("YouTube token refresh failed")

    comments = []
    video_cache = {}
    raw_items = []

    with httpx.Client(timeout=60) as client:
        headers = {"Authorization": f"Bearer {access_token}"}
        page_token = None
        while True:
            params = {
                "part": "snippet",
                "allThreadsRelatedToChannelId": channel_id,
                "maxResults": 100,
                "order": "time",
                "textFormat": "plainText",
            }
            if page_token:
                params["pageToken"] = page_token

            resp = client.get("https://www.googleapis.com/youtube/v3/commentThreads",
                              params=params, headers=headers)
            data = _safe_json(resp)

            if "error" in data:
                logger.error(f"YT commentThreads error: {data['error']}")
                break

            page_items = data.get("items", [])
            raw_items.extend(page_items)

            # Batch-fetch video metadata (up to 50 IDs per request instead of N+1)
            missing_ids = list({
                item["snippet"]["topLevelComment"]["snippet"].get("videoId", "")
                for item in page_items
            } - set(video_cache.keys()) - {""})
            for i in range(0, len(missing_ids), 50):
                batch = missing_ids[i:i + 50]
                vresp = client.get("https://www.googleapis.com/youtube/v3/videos",
                                   params={"part": "snippet", "id": ",".join(batch)},
                                   headers=headers)
                vdata = _safe_json(vresp)
                for vitem in vdata.get("items", []):
                    vs = vitem.get("snippet", {})
                    video_cache[vitem["id"]] = {
                        "title": vs.get("title", ""),
                        "description": vs.get("description", ""),
                    }
                for vid in batch:
                    video_cache.setdefault(vid, {"title": "", "description": ""})

            page_token = data.get("nextPageToken")
            if not page_token:
                break

    for item in raw_items:
        snippet = item["snippet"]["topLevelComment"]["snippet"]
        vid_id = snippet.get("videoId", "")
        vmeta = video_cache.get(vid_id, {"title": "", "description": ""})
        has_reply = item["snippet"].get("totalReplyCount", 0) > 0

        comments.append({
            "platform": "youtube",
            "platform_comment_id": item["snippet"]["topLevelComment"]["id"],
            "platform_video_id": vid_id,
            "platform_parent_id": item["id"],
            "video_title": vmeta["title"],
            "video_description": vmeta["description"],
            "video_url": f"https://www.youtube.com/watch?v={vid_id}" if vid_id else "",
            "commenter_name": snippet.get("authorDisplayName", ""),
            "commenter_profile_url": snippet.get("authorChannelUrl", ""),
            "comment_text": snippet.get("textDisplay", ""),
            "comment_date": snippet.get("publishedAt", ""),
            "like_count": snippet.get("likeCount", 0),
            "has_owner_reply": has_reply,
        })

    logger.info(f"Fetched {len(comments)} YouTube comments")
    return comments


def fetch_ig_comments(access_token: str, ig_user_id: str, owner_username: str = "") -> list[dict]:
    """Fetch comments on all Instagram media for the user."""
    comments = []
    owner_lower = (owner_username or "").strip().lower()
    with httpx.Client(timeout=60) as client:
        media_resp = client.get(f"{GRAPH_API_BASE}/{ig_user_id}/media", params={
            "access_token": access_token,
            "fields": "id,caption,permalink,media_url,media_type,timestamp",
            "limit": 50,
        })
        media_data = _safe_json(media_resp)
        if "error" in media_data:
            logger.error(f"IG media fetch error: {media_data['error']}")
            return comments

        for media in media_data.get("data", []):
            media_id = media["id"]
            c_resp = client.get(f"{GRAPH_API_BASE}/{media_id}/comments", params={
                "access_token": access_token,
                "fields": "id,text,timestamp,username,like_count,replies{id,text,timestamp,username}",
                "limit": 100,
            })
            c_data = _safe_json(c_resp)
            if "error" in c_data:
                logger.warning(f"IG comments fetch error for media {media_id}: {c_data['error']}")
                continue

            for c in c_data.get("data", []):
                replies = (c.get("replies") or {}).get("data", [])
                if owner_lower:
                    has_reply = any((r.get("username") or "").lower() == owner_lower for r in replies)
                else:
                    has_reply = len(replies) > 0

                username = c.get("username") or ""
                comments.append({
                    "platform": "instagram",
                    "platform_comment_id": c["id"],
                    "platform_video_id": media_id,
                    "platform_parent_id": media_id,
                    "video_title": (media.get("caption") or "")[:100],
                    "video_description": media.get("caption") or "",
                    "video_url": media.get("permalink") or "",
                    "commenter_name": username,
                    "commenter_profile_url": f"https://instagram.com/{username}" if username else "",
                    "comment_text": c.get("text", ""),
                    "comment_date": c.get("timestamp", ""),
                    "like_count": c.get("like_count", 0),
                    "has_owner_reply": has_reply,
                })

    logger.info(f"Fetched {len(comments)} Instagram comments")
    return comments


def fetch_fb_comments(access_token: str, page_id: str) -> list[dict]:
    """Fetch comments on all Facebook Page videos."""
    comments = []
    with httpx.Client(timeout=60) as client:
        page_token = _get_fb_page_token(client, access_token, page_id)

        v_resp = client.get(f"{GRAPH_API_BASE}/{page_id}/videos", params={
            "access_token": page_token, "fields": "id,title,description,permalink_url", "limit": 50,
        })
        v_data = _safe_json(v_resp)
        if "error" in v_data:
            logger.error(f"FB videos fetch error: {v_data['error']}")
            return comments

        for video in v_data.get("data", []):
            vid_id = video["id"]
            c_resp = client.get(f"{GRAPH_API_BASE}/{vid_id}/comments", params={
                "access_token": page_token,
                "fields": "id,message,created_time,from,like_count,comment_count",
                "limit": 100,
            })
            c_data = _safe_json(c_resp)
            if "error" in c_data:
                logger.warning(f"FB comments fetch error for video {vid_id}: {c_data['error']}")
                continue

            desc = video.get("description") or ""
            for c in c_data.get("data", []):
                commenter = c.get("from") or {}
                comments.append({
                    "platform": "facebook",
                    "platform_comment_id": c["id"],
                    "platform_video_id": vid_id,
                    "platform_parent_id": vid_id,
                    "video_title": video.get("title") or desc[:100],
                    "video_description": desc,
                    "video_url": video.get("permalink_url") or f"https://www.facebook.com/{vid_id}",
                    "commenter_name": commenter.get("name", ""),
                    "commenter_profile_url": "",
                    "comment_text": c.get("message", ""),
                    "comment_date": c.get("created_time", ""),
                    "like_count": c.get("like_count", 0),
                    "has_owner_reply": (c.get("comment_count", 0) > 0),
                })

    logger.info(f"Fetched {len(comments)} Facebook comments")
    return comments


# ── Comment Reply Sending ──────────────────────────────────────────

def send_yt_reply(client_id: str, client_secret: str, refresh_token: str,
                  parent_comment_id: str, text: str) -> dict:
    """Post a reply to a YouTube comment."""
    access_token = _get_yt_access_token(client_id, client_secret, refresh_token)
    if not access_token:
        return {"success": False, "error": "Token refresh failed"}

    with httpx.Client(timeout=30) as client:
        resp = client.post("https://www.googleapis.com/youtube/v3/comments",
                           params={"part": "snippet"},
                           headers={"Authorization": f"Bearer {access_token}",
                                    "Content-Type": "application/json"},
                           json={"snippet": {"parentId": parent_comment_id, "textOriginal": text}})
        data = _safe_json(resp)
        if "error" in data:
            err = data["error"]
            return {"success": False, "error": err.get("message", str(err)) if isinstance(err, dict) else str(err)}
        return {"success": True, "reply_id": data.get("id")}


def send_ig_reply(access_token: str, media_id: str, comment_id: str, text: str) -> dict:
    """Reply to an Instagram comment (POST form data, never query params)."""
    with httpx.Client(timeout=30) as client:
        resp = client.post(f"{GRAPH_API_BASE}/{comment_id}/replies", data={
            "access_token": access_token,
            "message": text,
        })
        data = _safe_json(resp)
        if "error" in data:
            err = data["error"]
            return {"success": False, "error": err.get("message", str(err)) if isinstance(err, dict) else str(err)}
        return {"success": True, "reply_id": data.get("id")}


def send_fb_reply(access_token: str, page_id: str, comment_id: str, text: str) -> dict:
    """Reply to a Facebook comment (POST form data, never query params)."""
    with httpx.Client(timeout=30) as client:
        page_token = _get_fb_page_token(client, access_token, page_id)
        resp = client.post(f"{GRAPH_API_BASE}/{comment_id}/comments", data={
            "access_token": page_token,
            "message": text,
        })
        data = _safe_json(resp)
        if "error" in data:
            err = data["error"]
            return {"success": False, "error": err.get("message", str(err)) if isinstance(err, dict) else str(err)}
        return {"success": True, "reply_id": data.get("id")}


def fetch_li_comments(access_token: str | None, author_urn: str,
                      client_id: str | None = None, client_secret: str | None = None,
                      refresh_token: str | None = None) -> list[dict]:
    """Fetch comments on recent LinkedIn posts for a member or organization URN."""
    token, _, _ = _resolve_li_token(access_token, client_id, client_secret, refresh_token)
    if not token or not author_urn:
        return []
    comments = []
    headers = _li_headers(token)
    with httpx.Client(timeout=60) as client:
        posts_resp = client.get(
            f"{LINKEDIN_API_BASE}/rest/posts",
            params={"author": author_urn, "q": "author", "count": 20},
            headers=headers,
        )
        posts_data = _safe_json(posts_resp)
        for post in posts_data.get("elements", []):
            post_urn = post.get("id", "")
            if not post_urn:
                continue
            post_text = post.get("commentary", "")
            c_resp = client.get(
                f"{LINKEDIN_API_BASE}/rest/socialActions/{quote(post_urn, safe='')}/comments",
                params={"count": 50},
                headers=headers,
            )
            c_data = _safe_json(c_resp)
            for c in c_data.get("elements", []):
                cid = c.get("$URN") or c.get("commentUrn") or c.get("id") or ""
                if not cid:
                    continue
                actor = c.get("actor", "")
                created_ms = (c.get("created") or {}).get("time")
                created_iso = (
                    time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(created_ms / 1000))
                    if created_ms else ""
                )
                comments.append({
                    "platform": "linkedin",
                    "platform_comment_id": str(cid),
                    "platform_video_id": post_urn,
                    "platform_parent_id": post_urn,
                    "video_title": post_text[:100],
                    "video_description": post_text,
                    "video_url": f"https://www.linkedin.com/feed/update/{post_urn}/",
                    "commenter_name": actor,
                    "commenter_profile_url": "",
                    "comment_text": (c.get("message") or {}).get("text", ""),
                    "comment_date": created_iso,
                    "like_count": (c.get("likesSummary") or {}).get("totalLikes", 0),
                    "has_owner_reply": actor == author_urn,
                })
    logger.info(f"Fetched {len(comments)} LinkedIn comments")
    return comments


def send_li_reply(access_token: str | None, author_urn: str, post_urn: str, text: str,
                  client_id: str | None = None, client_secret: str | None = None,
                  refresh_token: str | None = None) -> dict:
    """Post a comment/reply on a LinkedIn post."""
    token, _, _ = _resolve_li_token(access_token, client_id, client_secret, refresh_token)
    if not token or not author_urn:
        return {"success": False, "error": "LinkedIn token or author URN missing"}
    with httpx.Client(timeout=30) as client:
        resp = client.post(
            f"{LINKEDIN_API_BASE}/rest/socialActions/{quote(post_urn, safe='')}/comments",
            headers=_li_headers(token),
            json={"actor": author_urn, "message": {"text": text}},
        )
        data = _safe_json(resp)
        if resp.status_code >= 400:
            return {"success": False, "error": data.get("message") or json.dumps(data)}
        reply_id = resp.headers.get("x-restli-id") or data.get("id") or data.get("$URN")
        return {"success": True, "reply_id": reply_id}


def fetch_x_comments(access_token: str | None, x_user_id: str, username: str = "",
                     client_id: str | None = None, client_secret: str | None = None,
                     refresh_token: str | None = None) -> list[dict]:
    """Fetch recent mentions/replies for an X user via API v2."""
    token, _, _ = _resolve_x_token(access_token, client_id, client_secret, refresh_token)
    if not token or not x_user_id:
        return []
    comments = []
    with httpx.Client(timeout=60) as client:
        resp = client.get(
            f"{X_API_BASE}/users/{x_user_id}/mentions",
            params={
                "max_results": 50,
                "tweet.fields": "created_at,author_id,conversation_id,public_metrics",
                "expansions": "author_id",
                "user.fields": "username,name",
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        data = _safe_json(resp)
        if resp.status_code >= 400:
            logger.error(f"X mentions fetch error: {json.dumps(data)}")
            return []
        users_map = {
            u["id"]: u for u in ((data.get("includes") or {}).get("users") or [])
        }
        for tw in data.get("data", []):
            author = users_map.get(tw.get("author_id"), {})
            author_handle = author.get("username", "")
            conv_id = tw.get("conversation_id") or tw["id"]
            metrics = tw.get("public_metrics") or {}
            comments.append({
                "platform": "x",
                "platform_comment_id": tw["id"],
                "platform_video_id": conv_id,
                "platform_parent_id": conv_id,
                "video_title": f"Post #{conv_id}",
                "video_description": "",
                "video_url": f"https://x.com/{username or 'i/web'}/status/{conv_id}",
                "commenter_name": author.get("name") or (f"@{author_handle}" if author_handle else ""),
                "commenter_profile_url": f"https://x.com/{author_handle}" if author_handle else "",
                "comment_text": tw.get("text", ""),
                "comment_date": tw.get("created_at", ""),
                "like_count": int(metrics.get("like_count", 0) or 0),
                "has_owner_reply": False,
            })
    logger.info(f"Fetched {len(comments)} X mentions/replies")
    return comments


def send_x_reply(access_token: str | None, parent_tweet_id: str, text: str,
                 client_id: str | None = None, client_secret: str | None = None,
                 refresh_token: str | None = None) -> dict:
    """Reply to an X post/mention via API v2."""
    token, _, _ = _resolve_x_token(access_token, client_id, client_secret, refresh_token)
    if not token:
        return {"success": False, "error": "X access token unavailable"}
    with httpx.Client(timeout=30) as client:
        resp = client.post(
            f"{X_API_BASE}/tweets",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"text": text, "reply": {"in_reply_to_tweet_id": str(parent_tweet_id)}},
        )
        data = _safe_json(resp)
        reply_id = (data.get("data") or {}).get("id")
        if resp.status_code >= 400 or not reply_id:
            return {"success": False, "error": data.get("detail") or json.dumps(data)}
        return {"success": True, "reply_id": str(reply_id)}
