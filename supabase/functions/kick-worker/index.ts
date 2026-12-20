// POST /functions/v1/kick-worker — safety net for run-on-save, called every 5 minutes by the
// pg_cron job "kick-reel-worker" (only while reels have waited in the queue for 3+ minutes).
// Auth: header x-kick-token must match private.worker_kick (checked by public.worker_kick_due).
// Starts the GitHub Actions worker unless a run is already queued or running.
import { createClient } from "jsr:@supabase/supabase-js@2";
import { dispatchWorker, workerBusy } from "../_shared/github_dispatch.ts";

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

Deno.serve(async (req) => {
  if (req.method !== "POST") return json({ detail: "Method Not Allowed" }, 405);
  const db = createClient(Deno.env.get("SUPABASE_URL")!, Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!, {
    auth: { persistSession: false },
  });
  const { data: due, error } = await db.rpc("worker_kick_due", { kick_token: req.headers.get("x-kick-token") ?? "" });
  if (error) {
    console.error("worker_kick_due failed", error.code);
    return json({ detail: "Queue check failed" }, 500);
  }
  if (due === null) return json({ detail: "Invalid token" }, 401);
  if (!due) return json({ status: "idle" });
  try {
    if (await workerBusy()) return json({ status: "worker_busy" });
  } catch (exc) {
    console.warn("Worker status check failed", (exc as Error).message);
    return json({ detail: "Could not check the worker" }, 503);
  }
  return (await dispatchWorker("cron_safety_net")) ? json({ status: "dispatched" }) : json({ detail: "Dispatch failed" }, 503);
});
