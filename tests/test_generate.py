"""Tests for app/generate.py (loaded from its real file) with a scripted fake LLM."""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import openai
import pytest

FAKE = sys.modules["app.db"].get_client()
RETRIEVAL = sys.modules["app.retrieval"]


def _load():
    path = Path(__file__).resolve().parents[1] / "app" / "generate.py"
    spec = importlib.util.spec_from_file_location("real_generate", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["real_generate"] = mod
    spec.loader.exec_module(mod)
    return mod


gen = _load()
REQ = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")


def rate_limited():
    return openai.RateLimitError(
        "rate limited", response=httpx.Response(429, request=REQ), body=None
    )


def conn_error():
    return openai.APIConnectionError(request=REQ)


class FakeStream:
    def __init__(self, deltas, fail_after=None):
        self.deltas, self.fail_after = deltas, fail_after

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        for i, d in enumerate(self.deltas):
            if self.fail_after is not None and i == self.fail_after:
                raise conn_error()
            yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=d))])


class FakeCompletions:
    def __init__(self, script):
        self.script, self.calls = script, []

    def create(self, **kw):
        self.calls.append(kw["model"])
        behavior = self.script[kw["model"]].pop(0)
        if isinstance(behavior, Exception):
            raise behavior
        if kw.get("stream"):
            return behavior
        return SimpleNamespace(
            model=kw["model"],
            choices=[SimpleNamespace(message=SimpleNamespace(content=behavior))],
        )


def install(script):
    comp = FakeCompletions(script)
    gen.llm = SimpleNamespace(chat=SimpleNamespace(completions=comp))
    gen._cache = gen._LRUCache(512)
    return comp


MSG = [{"role": "user", "content": "hi"}]
ROWS = [
    {"content": "LoRA freezes the weights and trains small low-rank matrices.", "metadata": {"source": "lora.pdf", "page": 2}},
    {"content": "Another passage about adapters and parameter-efficient tuning.", "metadata": {"source": "peft.pdf", "page": None}},
]


def usage():
    rows = FAKE.tables.get("llm_usage", [])
    return rows[0]["calls"] if rows else 0


# ------------------------------------------------------------ call_llm
def test_call_llm_falls_back_and_counts_every_attempt():
    comp = install({"model-a:free": [rate_limited()], "model-b:free": ["good answer"]})
    text, model = gen.call_llm(MSG)
    assert (text, model) == ("good answer", "model-b:free")
    assert comp.calls == ["model-a:free", "model-b:free"]
    assert usage() == 2


def test_call_llm_skips_empty_reply():
    install({"model-a:free": [""], "model-b:free": ["second model answer"]})
    assert gen.call_llm(MSG)[0] == "second model answer"


def test_call_llm_cache_avoids_second_call():
    comp = install({"model-a:free": ["cached answer"], "model-b:free": []})
    assert gen.call_llm(MSG)[0] == "cached answer"
    assert gen.call_llm(MSG)[0] == "cached answer"
    assert comp.calls == ["model-a:free"]
    assert usage() == 1  # cache hits do not consume budget


def test_call_llm_returns_empty_when_every_model_fails():
    install({"model-a:free": [conn_error()], "model-b:free": [rate_limited()]})
    assert gen.call_llm(MSG)[0] == ""


def test_call_llm_respects_total_deadline(monkeypatch):
    comp = install({"model-a:free": ["a"], "model-b:free": ["b"]})
    monkeypatch.setattr(gen.s, "llm_total_timeout_s", -1)
    assert gen.call_llm(MSG)[0] == ""
    assert comp.calls == []


def test_cache_is_bounded():
    cache = gen._LRUCache(3)
    for i in range(10):
        cache.put(i, i)
    assert len(cache._data) == 3
    assert cache.get(0) is None and cache.get(9) == 9


def test_llm_calls_today_reads_the_counter():
    assert gen.llm_calls_today() == 0
    install({"model-a:free": ["x"], "model-b:free": []})
    gen.call_llm(MSG)
    assert gen.llm_calls_today() == 1


def test_llm_calls_today_fails_open(monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(gen, "execute", broken)
    assert gen.llm_calls_today() == 0


# ------------------------------------------------------------ stream_llm
def test_stream_llm_yields_tokens_then_meta():
    install({"model-a:free": [FakeStream(["Hel", "lo"])], "model-b:free": []})
    events = list(gen.stream_llm(MSG))
    assert [e["text"] for e in events if e["type"] == "token"] == ["Hel", "lo"]
    assert events[-1] == {"type": "meta", "model": "model-a:free"}


def test_stream_llm_falls_back_before_first_token():
    install({"model-a:free": [conn_error()], "model-b:free": [FakeStream(["ok"])]})
    events = list(gen.stream_llm(MSG))
    assert events[-1]["model"] == "model-b:free"


def test_stream_llm_falls_back_on_empty_stream():
    install({"model-a:free": [FakeStream([])], "model-b:free": [FakeStream(["ok"])]})
    assert list(gen.stream_llm(MSG))[-1]["model"] == "model-b:free"


def test_stream_llm_midstream_failure_raises():
    install({"model-a:free": [FakeStream(["Hel", "lo"], fail_after=1)], "model-b:free": []})
    with pytest.raises(gen.LLMUnavailable):
        list(gen.stream_llm(MSG))


def test_stream_llm_all_models_fail():
    install({"model-a:free": [conn_error()], "model-b:free": [rate_limited()]})
    with pytest.raises(gen.LLMUnavailable):
        list(gen.stream_llm(MSG))


def test_stream_llm_serves_from_cache_after_first_stream():
    comp = install({"model-a:free": [FakeStream(["cached ", "text"])], "model-b:free": []})
    list(gen.stream_llm(MSG))
    events = list(gen.stream_llm(MSG))
    assert "".join(e["text"] for e in events if e["type"] == "token") == "cached text"
    assert comp.calls == ["model-a:free"]


# ------------------------------------------------------------ answer / stream_answer
def test_answer_returns_sources():
    RETRIEVAL.ROWS = ROWS
    install({"model-a:free": ["LoRA trains low-rank matrices [1]."], "model-b:free": []})
    out = gen.answer("What is LoRA?")
    assert out["answer"].startswith("LoRA")
    assert [s["source"] for s in out["sources"]] == ["lora.pdf", "peft.pdf"]
    assert out["sources"][0]["page"] == 2


def test_answer_refusal_has_no_sources():
    RETRIEVAL.ROWS = ROWS
    install({"model-a:free": [gen.NO_ANSWER], "model-b:free": []})
    out = gen.answer("Best pizza topping?")
    assert out["sources"] == []


def test_answer_without_retrieval_hits_skips_the_llm():
    RETRIEVAL.ROWS = []
    comp = install({"model-a:free": [], "model-b:free": []})
    out = gen.answer("anything")
    assert out["answer"] == gen.NO_ANSWER and comp.calls == []


def test_answer_raises_when_llm_unavailable():
    RETRIEVAL.ROWS = ROWS
    install({"model-a:free": [conn_error()], "model-b:free": [conn_error()]})
    with pytest.raises(gen.LLMUnavailable):
        gen.answer("What is LoRA?")


def test_stream_answer_event_order():
    RETRIEVAL.ROWS = ROWS
    install({"model-a:free": [FakeStream(["LoRA ", "works [1]."])], "model-b:free": []})
    events = list(gen.stream_answer("What is LoRA?"))
    assert events[0]["type"] == "sources" and len(events[0]["sources"]) == 2
    assert [e["type"] for e in events[1:-1]] == ["token", "token"]
    assert events[-1] == {"type": "done", "model": "model-a:free"}


def test_stream_answer_clears_sources_on_refusal():
    RETRIEVAL.ROWS = ROWS
    install({"model-a:free": [FakeStream([gen.NO_ANSWER])], "model-b:free": []})
    events = list(gen.stream_answer("Best pizza topping?"))
    sources_events = [e for e in events if e["type"] == "sources"]
    assert sources_events[-1]["sources"] == []


def test_stream_answer_reports_unavailable_model():
    RETRIEVAL.ROWS = ROWS
    install({"model-a:free": [conn_error()], "model-b:free": [conn_error()]})
    events = list(gen.stream_answer("What is LoRA?"))
    assert [e["type"] for e in events][-2:] == ["error", "done"]
    assert "temporarily unavailable" in events[-2]["message"]
