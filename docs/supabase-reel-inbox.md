# Reel inbox on Supabase (replaces the Railway webhook)

The Railway API (`https://instareelstoolslogger-production.up.railway.app`) is gone; it returns
404 "Application not found". No reels were saved between 17 Oct and 20 Dec 2026 because the
iOS Shortcut still pointed there.

Reel intake now runs as a **Supabase Edge Function** in the `insta_reels_tools_logger` project:

```
POST https://jypbhnevvqlbnhnwseaa.supabase.co/functions/v1/reel-webhook
Content-Type: application/json

{"url": "https://www.instagram.com/reel/<shortcode>/", "secret": "<WEBHOOK_SECRET>"}
```

It behaves like the old `POST /api/webhook/reel` in `PROCESSING_MODE=github_actions`. It checks the
secret, canonicalises the URL and inserts a `videos` row with `status='queued'`. If the reel
already exists it returns that row, and it re-queues the reel if the earlier run failed. The
GitHub Actions worker (`.github/workflows/process-reels.yml`) then processes the reel unchanged.

| Response | Meaning |
|---|---|
| `200 {"status":"queued","video_id":…}` | New reel queued (or a failed one re-queued) |
| `200 {"status":"already_exists","video_id":…,"processing_status":…}` | Already saved; nothing changed |
| `400 {"detail":"Not an Instagram Reel URL"}` (etc.) | URL rejected |
| `401 {"detail":"Invalid secret"}` | Wrong `secret` |
| `422` | Body is not JSON with string `url` and `secret` |
| `503 {"detail":"WEBHOOK_SECRET is not configured"}` | Function secret missing |

Difference from Railway: an empty or missing `WEBHOOK_SECRET` now refuses every request (503).
Before, it would have accepted an empty secret.

## Source and deployment

- Code: `supabase/functions/reel-webhook/index.ts` and `supabase/functions/_shared/reel_queue.ts`
  (a port of `backend/services/ingestion.py` and `backend/routers/webhook.py`).
- Deploy with JWT verification **off**, because the Shortcut sends no Supabase JWT and the function checks
  `WEBHOOK_SECRET` itself:
  `supabase functions deploy reel-webhook --no-verify-jwt --project-ref jypbhnevvqlbnhnwseaa`
- Secret: Supabase dashboard → Edge Functions → **Secrets** → `WEBHOOK_SECRET` (same value as the
  Shortcut's `secret` field). `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` are provided automatically.

## When the worker runs

1. **On save.** After queuing a reel, `reel-webhook` starts `process-reels.yml` through the GitHub API
   (`workflow_dispatch`, batch of 3, not a dry run). The Shortcut's reply is not delayed.
2. **Every 5 minutes (Supabase safety net).** The pg_cron job `kick-reel-worker` calls the
   `kick-worker` Edge Function, but only while reels have waited 3+ minutes in the queue. The function
   starts the worker unless a run is already queued or running. Setup:
   `supabase/migrations/20261220000000_reel_worker_kick.sql` (pg_cron, pg_net, `private.worker_kick` token,
   `public.worker_kick_due()`).
3. **Hourly GitHub schedule (backup).** It needs no token, so processing continues (slowly; GitHub
   schedules are best effort) if `GITHUB_DISPATCH_TOKEN` expires.

Steps 1 and 2 need the Edge Function secret `GITHUB_DISPATCH_TOKEN`: a fine-grained GitHub token limited
to this repository with **Actions: Read and write**. When it expires, create a new one and replace the
secret. Until you do, reels are processed only by the hourly schedule.

Public repo: Actions minutes are free, and run logs (which include reel links) are publicly readable.

## iOS Shortcut

In **Track AI Reels** → **Get Contents of URL**, the URL is
`https://jypbhnevvqlbnhnwseaa.supabase.co/functions/v1/reel-webhook`. Method, JSON body, `url` and
`secret` are unchanged from the Railway setup.

## Still on Railway (currently down)

- **Web app API.** The Vercel frontend's `VITE_API_BASE_URL` pointed at Railway, so the web UI cannot load data.
- **Telegram bot** (`/api/webhook/telegram`, library Q&A). It is offline until it is moved; see
  [step-9-telegram.md](step-9-telegram.md).
