import json

import pytest
from google.genai import types

import analyze
import alt_ai

_SCHEMA = {
    "type": "object",
    "properties": {"subscores": {"type": "object", "properties": {}, "required": ["trend"]}, "reasoning": {}},
    "required": ["subscores", "reasoning"],
}


class _Resp:
    def __init__(self, status, payload, headers=None):
        self.status_code = status
        self._payload = payload
        self.headers = headers or {}
        self.text = json.dumps(payload, ensure_ascii=False)

    def json(self):
        return self._payload


def _ok(content: dict) -> _Resp:
    return _Resp(200, {"choices": [{"message": {"content": json.dumps(content, ensure_ascii=False)}}]})


def _err(status, message, headers=None) -> _Resp:
    return _Resp(status, {"error": {"message": message}}, headers)


class _Session:
    def __init__(self, responses, url):
        self.responses = list(responses)
        self.bodies = []
        self.url = url

    def post(self, url, headers, json, timeout):
        assert url == self.url and headers["Authorization"] == "Bearer k"
        self.bodies.append(json)
        return self.responses.pop(0)


def _client(responses, sleeps=None, name="groq"):
    session = _Session(responses, alt_ai.PROVIDERS[name]["url"])
    sleeps = [] if sleeps is None else sleeps
    clock = iter(range(0, 10_000, 5))
    client = alt_ai.AltAIClient(name, "k", session=session, sleep=sleeps.append, clock=lambda: next(clock))
    return client, session


def _config():
    return types.GenerateContentConfig(system_instruction="指示", response_schema=_SCHEMA, temperature=0.2)


def test_generate_content_returns_text_and_sends_schema_in_system_prompt():
    good = {"subscores": {"trend": 10}, "reasoning": "理由"}
    client, session = _client([_ok(good)])
    resp = client.models.generate_content(model="llama", contents="銘柄", config=_config())
    assert json.loads(resp.text) == good
    body = session.bodies[0]
    assert body["model"] == "llama" and body["response_format"] == {"type": "json_object"}
    assert body["messages"][0]["content"].startswith("指示") and '"required"' in body["messages"][0]["content"]
    assert body["messages"][1] == {"role": "user", "content": "銘柄"}


def test_missing_required_field_is_an_error():
    client, _ = _client([_ok({"subscores": {}, "reasoning": "x"})])
    with pytest.raises(alt_ai.AltAIError, match="subscores.trend"):
        client.models.generate_content(model="m", contents="c", config=_config())


def test_daily_limit_is_reported_like_gemini_daily_quota():
    client, _ = _client([_err(429, "Rate limit reached on tokens per day (TPD): Limit 100000")])
    with pytest.raises(alt_ai.AltAIError) as info:
        client.models.generate_content(model="m", contents="c", config=_config())
    assert analyze._is_daily_quota_error(info.value)


def test_minute_limit_waits_and_retries():
    sleeps = []
    good = {"subscores": {"trend": 1}, "reasoning": "x"}
    client, session = _client(
        [_err(429, "Rate limit reached on tokens per minute (TPM)", {"retry-after": "7"}), _ok(good)], sleeps
    )
    client.models.generate_content(model="m", contents="c", config=_config())
    assert len(session.bodies) == 2 and 8 in sleeps


def test_missing_model_is_reported_like_gemini_404():
    client, _ = _client([_err(404, "The model `x` does not exist")])
    with pytest.raises(alt_ai.AltAIError) as info:
        client.models.generate_content(model="x", contents="c", config=_config())
    assert analyze._is_model_missing_error(info.value)


def test_calls_are_spaced_out():
    sleeps = []
    good = {"subscores": {"trend": 1}, "reasoning": "x"}
    client, _ = _client([_ok(good), _ok(good)], sleeps)
    client.models.generate_content(model="m", contents="c", config=_config())
    client.models.generate_content(model="m", contents="c", config=_config())
    assert sleeps and sleeps[0] == alt_ai.PROVIDERS["groq"]["min_interval_sec"] - 5


def test_openrouter_reads_json_wrapped_in_text_and_does_not_force_json_mode():
    good = {"subscores": {"trend": 1}, "reasoning": "x"}
    text = "分析結果です。\n```json\n" + json.dumps(good, ensure_ascii=False) + "\n```"
    client, session = _client([_Resp(200, {"choices": [{"message": {"content": text}}]})], name="openrouter")
    resp = client.models.generate_content(model="m:free", contents="c", config=_config())
    assert json.loads(resp.text) == good and "response_format" not in session.bodies[0]


def test_openrouter_daily_free_limit_is_daily_quota():
    client, _ = _client([_err(429, "Rate limit exceeded: free-models-per-day")], name="openrouter")
    with pytest.raises(alt_ai.AltAIError) as info:
        client.models.generate_content(model="m", contents="c", config=_config())
    assert analyze._is_daily_quota_error(info.value)


def test_openrouter_error_inside_200_is_an_error():
    client, _ = _client([_Resp(200, {"error": {"message": "upstream failed"}})], name="openrouter")
    with pytest.raises(alt_ai.AltAIError, match="upstream"):
        client.models.generate_content(model="m", contents="c", config=_config())


def test_pick_free_model():
    models = [{"id": "meta-llama/llama-3.3-70b-instruct"}, {"id": "qwen/qwen3-32b:free"},
              {"id": "meta-llama/llama-3.2-3b-instruct:free"}, {"id": "meta-llama/llama-4-scout:free"}]
    pref = alt_ai.PROVIDERS["openrouter"]["preferred_models"]
    assert alt_ai.pick_free_model(models, pref) == "meta-llama/llama-4-scout:free"
    models = [{"id": "qwen/qwen3-32b:free"}, {"id": "meta-llama/llama-3.2-3b-instruct:free"},
              {"id": "meta-llama/llama-3.1-8b-instruct:free"}]
    assert alt_ai.pick_free_model(models, pref) == "meta-llama/llama-3.1-8b-instruct:free"
    assert alt_ai.pick_free_model([{"id": "qwen/qwen3-32b:free"}], pref) == "qwen/qwen3-32b:free"
    assert alt_ai.pick_free_model([{"id": "x/paid"}], pref) is None


def test_display_name():
    assert alt_ai.display_name("meta-llama/llama-3.3-70b-instruct:free") == "Llama"
    assert alt_ai.display_name("llama-3.3-70b-versatile") == "Llama"
    assert alt_ai.display_name("acme/foo-1:free") == "foo-1"


def test_analyze_uses_alt_ai_when_provider_is_set(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setenv("OPENROUTER_MODEL", "meta-llama/llama-3.3-70b-instruct:free")
    client = analyze._get_client()
    assert isinstance(client, alt_ai.AltAIClient) and client.conf["label"] == "OpenRouter"
    assert analyze.model_for_group("candidate") == "meta-llama/llama-3.3-70b-instruct:free"
    assert analyze.model_for_group("watchlist") == "meta-llama/llama-3.3-70b-instruct:free"
    # 比較のため、Gemini の予備のモデルにも2本目のキーにも切り替えない
    assert analyze._fallback_model() == "meta-llama/llama-3.3-70b-instruct:free"
    monkeypatch.setattr(analyze, "_spare_client_cache", [])
    monkeypatch.setenv("GEMINI_API_KEY_2", "x")
    assert analyze._spare_client() is None


def test_model_falls_back_to_default_when_list_is_unreachable(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "openrouter")
    monkeypatch.delenv("OPENROUTER_MODEL", raising=False)
    monkeypatch.setattr(alt_ai, "_model_cache", {})

    def boom(*a, **k):
        raise OSError("blocked")

    monkeypatch.setattr(alt_ai.requests, "get", boom)
    assert alt_ai.model_name() == alt_ai.PROVIDERS["openrouter"]["default_model"]


def test_analyze_needs_key(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "openrouter")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="OPENROUTER_API_KEY"):
        analyze._get_client()


def test_gemini_is_default(monkeypatch):
    monkeypatch.delenv("AI_PROVIDER", raising=False)
    assert alt_ai.provider() is None
    assert analyze._fallback_model() == analyze.FALLBACK_MODEL
