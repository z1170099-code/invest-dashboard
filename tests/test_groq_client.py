import json

import pytest
from google.genai import types

import analyze
import groq_client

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
    def __init__(self, responses):
        self.responses = list(responses)
        self.bodies = []

    def post(self, url, headers, json, timeout):
        assert url == groq_client.API_URL and headers["Authorization"] == "Bearer k"
        self.bodies.append(json)
        return self.responses.pop(0)


def _client(responses, sleeps=None):
    session = _Session(responses)
    sleeps = [] if sleeps is None else sleeps
    clock = iter(range(0, 10_000, 5))
    client = groq_client.GroqClient("k", session=session, sleep=sleeps.append, clock=lambda: next(clock))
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
    with pytest.raises(groq_client.GroqError, match="subscores.trend"):
        client.models.generate_content(model="m", contents="c", config=_config())


def test_daily_limit_is_reported_like_gemini_daily_quota():
    client, _ = _client([_err(429, "Rate limit reached on tokens per day (TPD): Limit 100000")])
    with pytest.raises(groq_client.GroqError) as info:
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
    with pytest.raises(groq_client.GroqError) as info:
        client.models.generate_content(model="x", contents="c", config=_config())
    assert analyze._is_model_missing_error(info.value)


def test_calls_are_spaced_out():
    sleeps = []
    good = {"subscores": {"trend": 1}, "reasoning": "x"}
    client, _ = _client([_ok(good), _ok(good)], sleeps)
    client.models.generate_content(model="m", contents="c", config=_config())
    client.models.generate_content(model="m", contents="c", config=_config())
    assert sleeps and sleeps[0] == groq_client._MIN_INTERVAL_SEC - 5


def test_analyze_uses_groq_when_provider_is_groq(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "groq")
    monkeypatch.setenv("GROQ_API_KEY", "k")
    monkeypatch.delenv("GROQ_MODEL", raising=False)
    assert isinstance(analyze._get_client(), groq_client.GroqClient)
    assert analyze.model_for_group("candidate") == groq_client.DEFAULT_MODEL
    assert analyze.model_for_group("watchlist") == groq_client.DEFAULT_MODEL
    # 比較のため、Groq では Gemini の予備のモデルにも2本目のキーにも切り替えない
    assert analyze._fallback_model() == groq_client.DEFAULT_MODEL
    monkeypatch.setattr(analyze, "_spare_client_cache", [])
    monkeypatch.setenv("GEMINI_API_KEY_2", "x")
    assert analyze._spare_client() is None


def test_analyze_needs_groq_key(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "groq")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="GROQ_API_KEY"):
        analyze._get_client()


def test_gemini_is_default(monkeypatch):
    monkeypatch.delenv("AI_PROVIDER", raising=False)
    assert analyze._fallback_model() == analyze.FALLBACK_MODEL
