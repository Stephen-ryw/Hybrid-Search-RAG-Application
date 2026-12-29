-- Run once in the Supabase SQL Editor (safe to re-run).

-- 1) Documents get a status so a crash mid-ingest never blocks re-ingestion.
alter table documents add column if not exists status text not null default 'ready';
create index if not exists documents_status_idx on documents (status);
create index if not exists documents_source_idx on documents (source);

-- 2) Persisted ingestion jobs (survive restarts, visible to the admin).
create table if not exists ingest_jobs (
  id text primary key,
  target text not null,
  status text not null default 'queued',
  result text,
  error text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

-- 3) Daily LLM usage counter so the free-tier budget survives restarts.
create table if not exists llm_usage (
  day date primary key,
  calls int not null default 0
);

create or replace function bump_llm_usage() returns int
language sql as $$
  insert into llm_usage (day, calls)
  values ((now() at time zone 'utc')::date, 1)
  on conflict (day) do update set calls = llm_usage.calls + 1
  returning calls;
$$;

-- 4) Lock everything down: only the server's service key may touch these.
alter table ingest_jobs enable row level security;
alter table llm_usage enable row level security;

revoke all on ingest_jobs, llm_usage from anon, authenticated;
grant select, insert, update, delete on ingest_jobs, llm_usage to service_role;
revoke execute on function bump_llm_usage() from public, anon, authenticated;
grant execute on function bump_llm_usage() to service_role;
