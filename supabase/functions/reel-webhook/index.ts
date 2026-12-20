// POST /functions/v1/reel-webhook — replaces Railway's POST /api/webhook/reel.
// Body: {"url": "<instagram reel url>", "secret": "<WEBHOOK_SECRET>"} (what the iOS Shortcut sends).
// Responses match the FastAPI endpoint: {"status":"queued","video_id"} |
// {"status":"already_exists","video_id","processing_status"} | {"detail": "..."} on error.
// After queuing, it also starts the GitHub Actions worker (run on save).
import "jsr:@supabase/functions-js/edge-runtime.d.ts";
import { createClient } from "jsr:@supabase/supabase-js@2";
import { InvalidReelUrl, queueReel, safeEqual, stripSecret } from "../_shared/reel_queue.ts";
import { dispatchWorker } from "../_shared/github_dispatch.ts";

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

Deno.serve(async (req) => {
  if (req.method !== "POST") return json({ detail: "Method Not Allowed" }, 405);

  let payload: { url?: unknown; secret?: unknown };
  try {
    payload = await req.json();
  } catch {
    return json({ detail: "Request body must be JSON with url and secret" }, 422);
  }
  if (typeof payload?.url !== "string" || typeof payload?.secret !== "string") {
    return json({ detail: "Request body must be JSON with url and secret" }, 422);
  }

  const expected = stripSecret(Deno.env.get("WEBHOOK_SECRET"));
  if (!expected) return json({ detail: "WEBHOOK_SECRET is not configured" }, 503);
  if (!safeEqual(payload.secret, expected)) return json({ detail: "Invalid secret" }, 401);

  const db = createClient(Deno.env.get("SUPABASE_URL")!, Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!, {
    auth: { persistSession: false },
  });
  try {
    const result = await queueReel(db, payload.url);
    if (result.status === "queued") {
      // Run on save: start the GitHub Actions worker without delaying the Shortcut's reply.
      // If this fails, the reel stays queued and the kick-worker cron (every 5 min) retries.
      EdgeRuntime.waitUntil(dispatchWorker("reel_saved"));
    }
    return json(result);
  } catch (exc) {
    if (exc instanceof InvalidReelUrl) return json({ detail: exc.message }, 400);
    console.error("Reel queue failed", (exc as { code?: string })?.code ?? (exc as Error)?.name);
    return json({ detail: "Could not queue the Reel" }, 500);
  }
});
