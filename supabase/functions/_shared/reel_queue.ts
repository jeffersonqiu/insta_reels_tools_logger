// Port of backend/services/ingestion.py + backend/routers/webhook.py (queue-only mode).
// Inserts/returns the durable `videos` row; the GitHub Actions worker
// (.github/workflows/process-reels.yml) picks up rows with status = 'queued'.

const HOSTS = new Set(["instagram.com", "www.instagram.com", "m.instagram.com"]);
// Optional leading username segment (instagram.com/<user>/reel/<code>); shortcodes are case-sensitive.
const PATH_RE = /^\/(?:[^/]+\/)?(?:reels?|p)\/([A-Za-z0-9_-]+)\/?$/;
const COLUMNS = "id, status, canonical_url, instagram_url";

export class InvalidReelUrl extends Error {}

/** https://www.instagram.com/reel/<shortcode>/ — query, fragment and host variants stripped. */
export function canonicalizeReelUrl(url: string): string {
  let parts: URL;
  try {
    parts = new URL(url.trim());
  } catch {
    throw new InvalidReelUrl("Not a valid URL");
  }
  const host = parts.hostname.toLowerCase();
  if (!["http:", "https:"].includes(parts.protocol) || !HOSTS.has(host)) {
    throw new InvalidReelUrl("Not an Instagram URL");
  }
  const match = PATH_RE.exec(parts.pathname);
  if (!match) throw new InvalidReelUrl("Not an Instagram post or Reel URL");
  return `https://www.instagram.com/reel/${match[1]}/`;
}

/** Constant-time string comparison. */
export function safeEqual(a: string, b: string): boolean {
  const enc = new TextEncoder();
  const x = enc.encode(a), y = enc.encode(b);
  let diff = x.length ^ y.length;
  for (let i = 0; i < Math.max(x.length, y.length); i++) diff |= (x[i] ?? 0) ^ (y[i] ?? 0);
  return diff === 0;
}

/** Same trimming/quote stripping as backend/config.py `_strip_secret`. */
export function stripSecret(v: string | undefined): string {
  let s = (v ?? "").trim();
  if (s.length >= 2 && s[0] === s[s.length - 1] && (s[0] === '"' || s[0] === "'")) s = s.slice(1, -1).trim();
  return s;
}

// deno-lint-ignore no-explicit-any
type Client = any;
type Video = { id: string; status: string; canonical_url: string | null; instagram_url: string };

async function findVideo(db: Client, canonicalUrl: string): Promise<Video | null> {
  for (const column of ["canonical_url", "instagram_url"]) {
    const { data, error } = await db.from("videos").select(COLUMNS).eq(column, canonicalUrl).limit(1);
    if (error) throw error;
    if (data?.length) return data[0];
  }
  return null;
}

async function createOrGetVideo(db: Client, canonicalUrl: string): Promise<[Video, boolean]> {
  const existing = await findVideo(db, canonicalUrl);
  if (existing) return [existing, false];
  const { data, error } = await db.from("videos")
    .insert({ instagram_url: canonicalUrl, canonical_url: canonicalUrl, status: "queued" })
    .select(COLUMNS);
  if (!error) return [data[0], true];
  if (error.code !== "23505") throw error;
  const raced = await findVideo(db, canonicalUrl);
  if (!raced) throw error;
  return [raced, false];
}

async function requeueFailed(db: Client, videoId: string): Promise<boolean> {
  const { data, error } = await db.from("videos").update({ status: "queued" })
    .eq("id", videoId).eq("status", "failed").select("id");
  if (error) throw error;
  return Boolean(data?.length);
}

export type QueueResult =
  | { status: "queued"; video_id: string; retry: boolean }
  | { status: "already_exists"; video_id: string; processing_status: string };

/** Mirrors receive_reel() after the secret check. Throws InvalidReelUrl for bad links. */
export async function queueReel(db: Client, url: string): Promise<QueueResult> {
  const canonicalUrl = canonicalizeReelUrl(url);
  const [video, created] = await createOrGetVideo(db, canonicalUrl);
  // Resharing a post whose last run failed puts it back in the queue.
  const retry = !created && video.status === "failed" && await requeueFailed(db, video.id);
  if (created) {
    console.log(`Reel accepted video_id=${video.id} status=queued`);
  } else if (retry) {
    console.log(`Reel requeued video_id=${video.id} status=failed->queued`);
  } else {
    return { status: "already_exists", video_id: video.id, processing_status: video.status };
  }
  return { status: "queued", video_id: video.id, retry };
}
