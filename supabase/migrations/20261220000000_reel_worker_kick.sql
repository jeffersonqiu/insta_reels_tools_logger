-- Run-on-save safety net: every 5 minutes, if reels have waited 3+ minutes in the queue,
-- pg_cron calls the kick-worker Edge Function, which starts the GitHub Actions worker
-- unless a run is already queued or running. Free-tier extensions only.
create extension if not exists pg_cron;
create extension if not exists pg_net;

-- Shared token between this cron job and kick-worker. Lives in a schema the API does not expose.
create schema if not exists private;
revoke all on schema private from public, anon, authenticated;
create table if not exists private.worker_kick (
  id boolean primary key default true check (id),
  token text not null default encode(extensions.gen_random_bytes(32), 'hex')
);
insert into private.worker_kick default values on conflict do nothing;

-- NULL = bad token; otherwise whether reels have been waiting 3+ minutes.
create or replace function public.worker_kick_due(kick_token text)
returns boolean
language sql
security definer
set search_path = ''
as $$
  select case
    when kick_token is null or kick_token <> (select token from private.worker_kick) then null
    else exists (
      select 1 from public.videos
      where status = 'queued' and processed_at < now() - interval '3 minutes'
    )
  end;
$$;
revoke all on function public.worker_kick_due(text) from public, anon, authenticated;
grant execute on function public.worker_kick_due(text) to service_role;

select cron.unschedule('kick-reel-worker') where exists (select 1 from cron.job where jobname = 'kick-reel-worker');
select cron.schedule(
  'kick-reel-worker',
  '*/5 * * * *',
  $cron$
  select net.http_post(
    url := 'https://jypbhnevvqlbnhnwseaa.supabase.co/functions/v1/kick-worker',
    headers := jsonb_build_object('Content-Type', 'application/json',
                                  'x-kick-token', (select token from private.worker_kick)),
    body := '{}'::jsonb,
    timeout_milliseconds := 15000
  )
  where exists (
    select 1 from public.videos
    where status = 'queued' and processed_at < now() - interval '3 minutes'
  );
  $cron$
);
