"""Shared Supabase client and an executor that retries transient network failures."""

from functools import lru_cache

import httpx
from tenacity import (
    Retrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.config import get_settings


@lru_cache
def get_client():
    from supabase import create_client  # imported lazily so tests can run without it

    s = get_settings()
    return create_client(s.supabase_url, s.supabase_service_key)


def execute(builder, attempts: int = 4, base_delay: float = 0.5):
    """Run a Supabase/PostgREST request, retrying connection-level failures only.

    Application errors (bad query, constraint violations) are not retried.
    """
    for attempt in Retrying(
        retry=retry_if_exception_type(httpx.TransportError),
        stop=stop_after_attempt(attempts),
        wait=wait_exponential(multiplier=base_delay, max=4),
        reraise=True,
    ):
        with attempt:
            return builder.execute()
