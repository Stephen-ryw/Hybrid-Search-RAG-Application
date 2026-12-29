-- Run once in the Supabase SQL Editor AFTER 001_production.sql (safe to re-run).
--
-- Two fixes to hybrid_search:
-- 1) It only returns chunks of documents whose status is 'ready', so a half-ingested
--    document can never appear in answers.
-- 2) The keyword branch now orders explicitly before applying LIMIT. The previous version
--    only worked because PostgreSQL happens to emit window-function rows in sorted order;
--    that is not guaranteed by SQL, so the ordering is now stated outright.

create or replace function hybrid_search(
  query_text text,
  query_embedding vector(384),
  match_count int default 20,
  rrf_k int default 60
)
returns table (id uuid, content text, metadata jsonb, score float)
language sql stable as $$
  with semantic as (
    select t.id, row_number() over (order by t.dist) as rnk
    from (
      select c.id, c.embedding <=> query_embedding as dist
      from chunks c
      join documents d on d.id = c.document_id and d.status = 'ready'
      order by c.embedding <=> query_embedding
      limit match_count * 2
    ) t
  ),
  keyword as (
    select t.id, row_number() over (order by t.r desc) as rnk
    from (
      select c.id,
             ts_rank_cd(c.fts, websearch_to_tsquery('english', query_text)) as r
      from chunks c
      join documents d on d.id = c.document_id and d.status = 'ready'
      where c.fts @@ websearch_to_tsquery('english', query_text)
      order by r desc
      limit match_count * 2
    ) t
  )
  select c.id, c.content, c.metadata,
         (coalesce(1.0 / (rrf_k + s.rnk), 0) + coalesce(1.0 / (rrf_k + k.rnk), 0))::float as score
  from semantic s
  full outer join keyword k on s.id = k.id
  join chunks c on c.id = coalesce(s.id, k.id)
  order by score desc
  limit match_count;
$$;

-- Only the server's service key may run searches (PUBLIC can execute functions by default).
revoke execute on function hybrid_search(text, vector, int, int) from public, anon, authenticated;
grant execute on function hybrid_search(text, vector, int, int) to service_role;
