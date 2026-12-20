// Starts the "Process queued Reels" GitHub Actions workflow (.github/workflows/process-reels.yml).
// Needs the Edge Function secret GITHUB_DISPATCH_TOKEN: a fine-grained token limited to this
// repository with "Actions: Read and write". The token is never logged.

const REPO = "jeffersonqiu/insta_reels_tools_logger";
const WORKFLOW = "process-reels.yml";
const REF = "master";
const API = `https://api.github.com/repos/${REPO}/actions/workflows/${WORKFLOW}`;

function headers(token: string) {
  return {
    Accept: "application/vnd.github+json",
    Authorization: `Bearer ${token}`,
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "reel-inbox-edge-function",
  };
}

function token(): string | null {
  return (Deno.env.get("GITHUB_DISPATCH_TOKEN") ?? "").trim() || null;
}

/** True when a run of the worker is already waiting or running (checks the 20 newest runs). */
export async function workerBusy(): Promise<boolean> {
  const t = token();
  if (!t) throw new Error("GITHUB_DISPATCH_TOKEN is not configured");
  const res = await fetch(`${API}/runs?per_page=20`, { headers: headers(t) });
  if (!res.ok) throw new Error(`GitHub runs lookup returned HTTP ${res.status}`);
  const runs: { id: number; status: string }[] = (await res.json()).workflow_runs ?? [];
  const active = runs.filter((r) => r.status !== "completed");
  if (active.length) console.log(`Worker busy runs=${active.map((r) => `${r.id}:${r.status}`).join(",")}`);
  return active.length > 0;
}

/** Dispatch one real (non-dry-run) batch. Returns false, never throws, on failure. */
export async function dispatchWorker(reason: string): Promise<boolean> {
  const t = token();
  if (!t) {
    console.warn("Worker dispatch skipped: GITHUB_DISPATCH_TOKEN is not configured");
    return false;
  }
  try {
    const res = await fetch(`${API}/dispatches`, {
      method: "POST",
      headers: { ...headers(t), "Content-Type": "application/json" },
      body: JSON.stringify({ ref: REF, inputs: { dry_run: "false", batch_size: "3", video_id: "" } }),
    });
    if (res.status !== 204 && res.status !== 200) {
      console.warn(`Worker dispatch failed reason=${reason} http_status=${res.status}`);
      return false;
    }
    console.log(`Worker dispatched reason=${reason}`);
    return true;
  } catch (exc) {
    console.warn(`Worker dispatch failed reason=${reason} error=${(exc as Error)?.name}`);
    return false;
  }
}
