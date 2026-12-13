# Social Media Manager

A self-hosted social media publishing queue manager for **Instagram**, **Facebook**, **YouTube**, **TikTok**, **LinkedIn**, and **X (Twitter)**. Built with FastAPI, SQLite, and a vanilla JS dashboard.

> **Looking for the full multi-workspace Brand OS & Remote MCP server?** The ideas from this early prototype evolved into [**MUMRO (`mumro.io`)**](https://mumro.io/) — combining persistent Brand Memory, a multilingual website CMS, multi-channel social queues, cohort analytics, and 38+ governed Remote MCP tools (`Prepare -> Confirm` human approval gates) — alongside the open engineering handbook at [**MUMRO Academy (`academy.mumro.io`)**](https://academy.mumro.io/).

## Features

- **All 6 major platforms** — manage **Instagram**, **Facebook** (`instagram_facebook`), **YouTube** (`youtube`), **TikTok** (`tiktok`), **LinkedIn** (`linkedin`, personal profiles & company pages), and **X (Twitter)** (`x`) from one unified dashboard
- **Video queue** with drag-and-drop reordering, direct position editing, cross-account copying across any platform, and estimated publish dates
- **Automated scheduling** — per-account publish times, daily limits, day-of-week rules, and automatic Instagram Stories
- **Long-form film pipeline** — upload multi-GB horizontal films with custom thumbnails, SRT/VTT captions, per-account schedules, and automatic reel-to-film comment linking
- **Platform-specific controls** — IG/FB targeting & Trial Reels, YouTube privacy & SRT captions, TikTok privacy/duet/stitch/comment controls, LinkedIn personal vs. organization URN & visibility, X standard (280 chars) vs. X Premium (25,000 chars)
- **OAuth 2.0 + PKCE & token rotation** — built-in authorization flows for YouTube, TikTok (PKCE S256), LinkedIn, and X (PKCE S256) with automatic refresh token rotation persisted to SQLite
- **Comments & AI replies** — fetch comments/mentions across YouTube, Instagram, Facebook, LinkedIn, and X, draft/edit/import/export replies, or generate replies using Anthropic, OpenAI, or Google Gemini
- **Bulk upload** via SSH/HTTP scripts for batch operations
- **Sync published content** — import existing posts from Instagram, Facebook, YouTube, TikTok, LinkedIn, and X APIs
- **Published video browser** with per-platform filtering and date sorting
- **Dark minimal UI** — responsive, fast, zero frontend build dependencies, works both behind nginx (`/social-admin-v2/`) and directly on `http://127.0.0.1:8902/`

## Requirements

- Python 3.11+
- nginx (reverse proxy, recommended for production HTTPS)
- Developer app credentials for whichever platforms you connect:
  - **Meta (Facebook/Instagram):** Facebook App with Graph API Page Access Token
  - **YouTube:** Google Cloud project with YouTube Data API v3 OAuth 2.0
  - **TikTok:** TikTok for Developers app with Login Kit + Content Posting API v2
  - **LinkedIn:** LinkedIn Developer App with Sign In with LinkedIn using OpenID Connect + Share on LinkedIn (plus Community Management API for company pages)
  - **X (Twitter):** X Developer Portal app with OAuth 2.0 (User Auth, Read & Write + Media Write)

## Quick Start

### 1. Clone and configure

```bash
git clone https://github.com/RolePlayingTech/social-media-manager.git /opt/social-media-manager
cd /opt/social-media-manager

# Install dependencies
pip install -r requirements.txt

# Create environment file with your secrets
cp .env.example .env
nano .env  # Set SMM_API_TOKEN and SMM_PASSWORD
chmod 600 .env
```

### 2. Set up systemd service

```bash
# Edit the service file paths
cp social-media-manager.service.example /etc/systemd/system/social-media-manager.service
nano /etc/systemd/system/social-media-manager.service  # Update paths and User

# Enable and start
sudo systemctl daemon-reload
sudo systemctl enable social-media-manager
sudo systemctl start social-media-manager

# Verify
sudo systemctl status social-media-manager
curl http://127.0.0.1:8902/health
```

### 3. Configure nginx

Add to your nginx site configuration:

```nginx
# Block sensitive files
location ~* /social-admin-v2/.*\.(py|service|md|sqlite3|log|env)$ { deny all; }

# Static files
location /social-admin-v2/static/ {
    alias /opt/social-media-manager/static/;
    expires 1h;
}

# Dashboard
location = /social-admin-v2/ {
    alias /opt/social-media-manager/static/;
    try_files /index.html =404;
}

# API proxy
location /social-admin-v2/api/ {
    proxy_pass http://127.0.0.1:8902/api/;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_read_timeout 600s;
    proxy_send_timeout 600s;
    client_max_body_size 500M;
}
```

Reload nginx: `sudo nginx -t && sudo systemctl reload nginx`

### 4. Log in

Open `https://yourdomain.com/social-admin-v2/` and enter the password from your `.env` file.

## Account Setup

### Instagram + Facebook

1. Go to [Facebook for Developers](https://developers.facebook.com/) and create an app
2. Generate a **Page Access Token** with these permissions:
   - `instagram_basic`, `instagram_content_publish`
   - `pages_manage_posts`, `pages_read_engagement`
   - `publish_video`
3. In the dashboard, go to **Settings** → paste the token → **Save**
4. Click **Refresh** to auto-discover your Page ID, IG User ID, and profile info

### YouTube

1. Go to [Google Cloud Console](https://console.cloud.google.com/) → create a project
2. Enable the **YouTube Data API v3**
3. Create **OAuth 2.0 credentials** (Web Application type)
4. Add this Authorized redirect URI:
   ```
   https://yourdomain.com/social-admin-v2/api/youtube/oauth/callback
   ```
5. In the OAuth consent screen, add scopes:
   - `youtube.upload`, `youtube.force-ssl`, `youtube.readonly`
6. In the dashboard, go to **Settings** → paste Client ID and Client Secret → **Save**
7. Click **Authorize with Google** → complete the consent flow
8. Done — channel info and profile picture will load automatically

### TikTok

1. Go to [TikTok for Developers](https://developers.tiktok.com/) → create an app and enable **Login Kit** and **Content Posting API** (Direct Post)
2. Add this Redirect URI:
   ```
   https://yourdomain.com/social-admin-v2/api/tiktok/oauth/callback
   ```
3. Enable scopes: `user.info.basic`, `user.info.profile`, `user.info.stats`, `video.list`, `video.publish`, `video.upload`
4. In the dashboard, add a **TikTok** account → enter **Client Key** and **Client Secret** → **Save** → click **Autoryzuj przez TikTok**
5. Note: unaudited TikTok apps are restricted by TikTok to `SELF_ONLY` privacy until approved (configurable per account and per video)

### LinkedIn

1. Go to [LinkedIn Developer Portal](https://www.linkedin.com/developers/) → create an app and add **Sign In with LinkedIn using OpenID Connect** and **Share on LinkedIn** (add **Community Management API** if posting to a Company Page)
2. Add this Authorized redirect URL:
   ```
   https://yourdomain.com/social-admin-v2/api/linkedin/oauth/callback
   ```
3. Scopes requested: `openid`, `profile`, `w_member_social` (plus `r_organization_social`, `w_organization_social` when posting as an Organization URN)
4. In the dashboard, add a **LinkedIn** account → enter **Client ID** and **Client Secret** (and optional `urn:li:organization:...` for a company page) → **Save** → click **Autoryzuj przez LinkedIn**

### X (Twitter)

1. Go to [X Developer Portal](https://developer.x.com/) → configure **User authentication settings** with **OAuth 2.0** (Read and write)
2. Add this Callback URI:
   ```
   https://yourdomain.com/social-admin-v2/api/x/oauth/callback
   ```
3. Scopes requested: `tweet.read`, `tweet.write`, `users.read`, `media.write`, `offline.access`
4. In the dashboard, add an **X (Twitter)** account → enter **Client ID** (and **Client Secret** if using a confidential web app) → **Save** → click **Autoryzuj przez X**
5. Enable **X Premium** in account settings if your account supports long posts up to 25,000 characters (otherwise posts are limited to 280 characters)

## Publishing

### How the queue works

Each account has a **schedule** configurable in the **Schedule** tab:
- **Publish times** — e.g., 06:00 and 17:00
- **Days of week** — which days to publish
- **Max per day** — daily publish limit
- **Platform toggles** — Instagram, Facebook, or both (for IG+FB accounts)

Videos in the queue get published in order. The queue view shows **estimated publish dates** calculated from the schedule.

### Optional queue interleaving

When queued filenames start with a topic/series prefix (for example,
`cats_001.mp4` and `dogs_001.mp4`), the standalone interleaving tool can
spread topics apart while keeping the original order **within each topic**.
It minimizes consecutive posts from the same topic when possible. It
changes **queued positions only**; it does not upload or publish anything.

Preview the proposed order before applying it:

```bash
python3 interleave_queue.py --account-id 1 --dry-run
python3 interleave_queue.py --account-id 1
```

Omit `--account-id` to process every queued account. Use `--seed N` to
control reproducible tie-breaking; the default is `42`.
Run regression tests with `python3 -m unittest discover -s tests -v`.

### Per-video platform targeting (Instagram + Facebook)

Each video can be published to Instagram, Facebook, or both:
- Toggle platforms in the **Edit** dialog
- Set a **separate Facebook description** if you want different text per platform
- If Facebook description is empty, the Instagram caption is used

### Manual publish

Click the **Publish** button on any queued video to publish it immediately.

## Bulk Upload

### From the dashboard

Go to the **Upload** tab. Drag and drop video files (MP4, MOV, AVI, MKV, WEBM). You can also drop `.txt` files with matching names for captions and `.srt` files for YouTube subtitles.

### Via SSH (server-side script)

For uploading many videos at once from your local machine:

```bash
# Step 1: Copy videos to the server
scp -r ./videos/ admin@yourserver.com:/tmp/upload/

# Step 2: Run the bulk upload script
ssh admin@yourserver.com 'cd /opt/social-media-manager/scripts && \
  SMM_API_TOKEN=your-token-here ./bulk_upload.sh ACCOUNT_ID /tmp/upload/ TYPE'
```

**Parameters:**
- `ACCOUNT_ID` — numeric account ID (visible in dashboard Settings tab)
- `/tmp/upload/` — directory containing your video files
- `TYPE` — `reel`, `story`, `short`, or `video` (default: `reel`)

**File structure:**

```
videos/
├── my_video.mp4          # Video file
├── my_video.txt          # Caption/description (optional, matched by name)
├── my_video.srt          # SRT subtitles for YouTube (optional)
├── another_video.mp4     # Video without caption
└── third_video.mp4
```

The script auto-matches `.txt` and `.srt` files to videos by filename.

**One-liner (upload + queue):**

```bash
scp -r ./videos/ admin@server:/tmp/upload/ && \
ssh admin@server 'SMM_API_TOKEN=token /opt/social-media-manager/scripts/bulk_upload.sh 1 /tmp/upload/ reel'
```

### Automating bulk uploads with cron

To automatically upload videos dropped into a directory:

```bash
# Add to crontab (crontab -e)
*/30 * * * * SMM_API_TOKEN=your-token /opt/social-media-manager/scripts/bulk_upload.sh 1 /data/auto-upload/ reel && rm -f /data/auto-upload/*.mp4 /data/auto-upload/*.txt
```

## Syncing Published Content

The dashboard can import your already-published videos from platform APIs:

1. Go to the account's **Settings** tab
2. Click **"Sync published videos"**
3. Videos and posts from Instagram, Facebook, YouTube, TikTok, LinkedIn, or X will be imported with metadata, links, and dates

This is useful to see your full publishing history in one place.

## SRT Subtitles (YouTube)

YouTube videos can have SRT subtitle files attached:

- **Dashboard upload:** Include `.srt` files alongside video files
- **Bulk upload:** Place `.srt` files with matching filenames next to `.mp4` files
- **Automatic:** The publisher auto-detects `.srt` files by name and uploads them via the YouTube Captions API

Subtitles are only supported for YouTube. Instagram does not support subtitle files.

## API Reference

All endpoints require `Authorization: Bearer <token>` header (except `/health` and `/api/login`).

| Method | Path | Description |
|--------|------|-------------|
| GET | `/health` | Health check |
| POST | `/api/login` | Login with password, get token |
| GET | `/api/accounts` | List all accounts |
| POST | `/api/accounts` | Create account |
| GET | `/api/accounts/:id` | Get account details |
| PUT | `/api/accounts/:id` | Update account |
| DELETE | `/api/accounts/:id` | Delete account |
| GET | `/api/accounts/:id/tokens` | Get unmasked API tokens |
| POST | `/api/accounts/:id/refresh` | Refresh account info from APIs |
| POST | `/api/accounts/:id/sync-published` | Sync published videos from platform |
| GET | `/api/accounts/:id/videos` | List videos (filter: `?status=queued`) |
| POST | `/api/accounts/:id/videos/upload` | Upload single video |
| POST | `/api/accounts/:id/videos/bulk-upload` | Upload multiple videos |
| POST | `/api/accounts/:id/videos/reorder` | Reorder queue |
| GET | `/api/videos/:id` | Get video details |
| PUT | `/api/videos/:id` | Update video metadata |
| DELETE | `/api/videos/:id` | Delete video |
| POST | `/api/videos/:id/publish` | Publish now |
| GET | `/api/publish/status/:job_id` | Poll publish job status |
| GET | `/api/accounts/:id/schedule` | Get schedule |
| PUT | `/api/accounts/:id/schedule` | Update schedule |
| GET | `/api/youtube/oauth/start` | Start YouTube OAuth flow |
| GET | `/api/youtube/oauth/callback` | YouTube OAuth callback (auto) |
| GET | `/api/tiktok/oauth/start` | Start TikTok OAuth 2.0 PKCE flow |
| GET | `/api/tiktok/oauth/callback` | TikTok OAuth callback (auto) |
| GET | `/api/linkedin/oauth/start` | Start LinkedIn OAuth 2.0 flow (`?include_org=true` optional) |
| GET | `/api/linkedin/oauth/callback` | LinkedIn OAuth callback (auto) |
| GET | `/api/x/oauth/start` | Start X OAuth 2.0 PKCE flow |
| GET | `/api/x/oauth/callback` | X OAuth callback (auto) |

## Architecture

```
social-admin-v2/
├── api.py              # FastAPI application & endpoints
├── database.py         # SQLite schema & CRUD operations
├── publisher.py        # Platform publishing (IG, FB, YouTube, TikTok, LinkedIn, X)
├── scheduler.py        # APScheduler automated publishing & token rotation persistence
├── static/
│   ├── index.html      # SPA entry point
│   ├── css/style.css   # Dark minimal theme
│   └── js/app.js       # Dashboard application
├── scripts/
│   ├── bulk_upload.sh  # Server-side bulk upload
│   └── remote_upload.sh # Remote upload helper
├── uploads/            # Video file storage (gitignored)
│   └── {account_id}/
│       ├── queue/      # Queued videos
│       └── archive/    # Published videos
├── .env                # Secrets (gitignored)
├── .env.example        # Template for .env
├── requirements.txt    # Python dependencies
└── db.sqlite3          # Database (gitignored)
```

## Testing & Quality Checks

Run the full test suite (database, API, scheduler, publisher, AI client, queue interleaving):

```bash
python3 -m unittest discover -s tests -v
```

Run static checks:

```bash
ruff check .
node --check static/js/app.js
bash -n scripts/*.sh
```

## Security Notes

- All API tokens and dashboard credentials are stored in `.env` (never committed) and validated as non-empty at startup
- Login attempts on `/api/login` are rate-limited per client IP against brute-force attacks
- API responses mask stored platform credentials (`***configured***`) outside `/api/accounts/:id/tokens`
- File uploads and media serving enforce strict path containment (`os.path.commonpath`) and streaming size limits
- Platform OAuth tokens (Facebook/Instagram, YouTube, TikTok, LinkedIn, X) are stored in the SQLite database; rotated refresh tokens are persisted atomically and stripped from publish logs
- The `.gitignore` excludes `.env`, `db.sqlite3`, `uploads/`, and `app.log`
- nginx is configured to deny access to `.py`, `.env`, `.sqlite3`, and `.log` files
- HTTPS is required (tokens are sent in Authorization headers)

## License

MIT
