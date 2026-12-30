// POST /functions/v1/reel-webhook — replaces Railway's POST /api/webhook/reel.
// Body: {"url": "<instagram reel url>", "secret": "<WEBHOOK_SECRET>"} (what the iOS Shortcut sends).
// Every response, errors included, has a short `message` for the Shortcut to show as a notification.
// The rest is for debugging: {"status":"queued","video_id","retry"} |
// {"status":"already_exists","video_id","processing_status"} | {"detail": "..."} on error.
// After queuing, it also starts the GitHub Actions worker (run on save).
import "jsr:@supabase/functions-js/edge-runtime.d.ts";
import { createClient } from "jsr:@supabase/supabase-js@2";
import { InvalidReelUrl, type QueueResult, queueReel, safeEqual, stripSecret } from "../_shared/reel_queue.ts";
import { dispatchWorker } from "../_shared/github_dispatch.ts";

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const fail = (status: number, detail: string, message: string) => json({ message, detail }, status);

const badBody = () =>
  fail(422, "Request body must be JSON with url and secret", "Not saved. The shortcut didn't send a link and secret.");

function successMessage(result: QueueResult): string {
  if (result.status === "queued") {
    return result.retry ? "Trying this one again. It didn't go through last time." : "Saved to your AI tools library.";
  }
  return result.processing_status === "completed"
    ? "Already saved to your library."
    : "Already saved. It's still being processed.";
}

Deno.serve(async (req) => {
  if (req.method !== "POST") return fail(405, "Method Not Allowed", "Not saved. Set the shortcut's method to POST.");

  let payload: { url?: unknown; secret?: unknown };
  try {
    payload = await req.json();
  } catch {
    return badBody();
  }
  if (typeof payload?.url !== "string" || typeof payload?.secret !== "string") {
    return badBody();
  }

  const expected = stripSecret(Deno.env.get("WEBHOOK_SECRET"));
  if (!expected) {
    return fail(503, "WEBHOOK_SECRET is not configured", "Not saved. The server is missing its secret.");
  }
  if (!safeEqual(payload.secret, expected)) {
    return fail(401, "Invalid secret", "Not saved. The secret in your shortcut is wrong.");
  }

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
    return json({ message: successMessage(result), ...result });
  } catch (exc) {
    if (exc instanceof InvalidReelUrl) {
      return fail(400, exc.message, "Not saved. That isn't a link to an Instagram post or reel.");
    }
    console.error("Reel queue failed", (exc as { code?: string })?.code ?? (exc as Error)?.name);
    return fail(500, "Could not queue the post", "Not saved. Something went wrong, please try again.");
  }
});
