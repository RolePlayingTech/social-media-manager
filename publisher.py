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

import httpx

logger = logging.getLogger("publisher")

GRAPH_API_BASE = "https://graph.facebook.com/v21.0"
UPLOAD_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "uploads")
TMPFILES_UPLOAD_URL = "https://tmpfiles.org/api/v1/upload"

# Use resumable for any video >= 40 MB to be safe (FB rejects ~100MB+ via simple POST)
RESUMABLE_THRESHOLD = 40 * 1024 * 1024
STREAM_CHUNK_SIZE = 4 * 1024 * 1024  # 4 MB chunks for streaming uploads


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
