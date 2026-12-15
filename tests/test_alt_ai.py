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


def test_rank_free_models():
    conf = alt_ai.PROVIDERS["openrouter"]
    pref, fam = conf["preferred_models"], conf["preferred_families"]
    models = [{"id": "meta-llama/llama-3.3-70b-instruct"}, {"id": "qwen/qwen3-32b:free"},
              {"id": "meta-llama/llama-3.2-3b-instruct:free"}, {"id": "meta-llama/llama-4-scout:free"}]
    assert alt_ai.pick_free_model(models, pref, fam) == "meta-llama/llama-4-scout:free"
    # 2026-12-09 の一覧のように Llama が無く、名前の分からないモデルが先頭にある場合
    models = [{"id": "meta/muse-ember-1.1:free"}, {"id": "google/gemma-3-27b-it:free"},
              {"id": "qwen/qwen3-coder:free"}, {"id": "mistralai/mistral-small-3.2-24b-instruct:free"},
              {"id": "qwen/qwen3-235b-a22b:free"}, {"id": "deepseek/deepseek-chat-v3.1:free"}]
    assert alt_ai.rank_free_models(models, pref, fam) == [
        "deepseek/deepseek-chat-v3.1:free", "qwen/qwen3-235b-a22b:free",
        "mistralai/mistral-small-3.2-24b-instruct:free", "meta/muse-ember-1.1:free",
    ]
    assert alt_ai.pick_free_model([{"id": "x/paid"}], pref, fam) is None


def test_candidates_and_fallback(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "openrouter")
    monkeypatch.delenv("OPENROUTER_MODEL", raising=False)
    monkeypatch.setattr(alt_ai, "_model_cache", {})

    class _ListResp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": [{"id": "meta/muse-ember-1.1:free"}, {"id": "qwen/qwen3-235b-a22b:free"},
                             {"id": "deepseek/deepseek-chat-v3.1:free"}]}

    monkeypatch.setattr(alt_ai.requests, "get", lambda *a, **k: _ListResp())
    assert alt_ai.model_name() == "deepseek/deepseek-chat-v3.1:free"
    assert analyze._fallback_model() == "qwen/qwen3-235b-a22b:free"


def test_model_that_keeps_returning_no_json_is_dropped():
    empty = _Resp(200, {"choices": [{"message": {"content": ""}, "finish_reason": "length"}]})
    client, _ = _client([empty, empty, empty], name="openrouter")
    for _ in range(2):
        with pytest.raises(alt_ai.AltAIError, match="finish_reason=length") as info:
            client.models.generate_content(model="m", contents="c", config=_config())
        assert not analyze._is_model_missing_error(info.value)
    with pytest.raises(alt_ai.AltAIError) as info:
        client.models.generate_content(model="m", contents="c", config=_config())
    assert analyze._is_model_missing_error(info.value)


def test_answer_in_reasoning_field_is_used():
    good = {"subscores": {"trend": 1}, "reasoning": "x"}
    payload = {"choices": [{"message": {"content": None, "reasoning": "考え中… " + json.dumps(good)}}]}
    client, session = _client([_Resp(200, payload)], name="openrouter")
    assert json.loads(client.models.generate_content(model="m", contents="c", config=_config()).text) == good
    assert session.bodies[0]["reasoning"] == {"effort": "low"}


def test_display_name():
    assert alt_ai.display_name("meta-llama/llama-3.3-70b-instruct:free") == "Llama"
    assert alt_ai.display_name("llama-3.3-70b-versatile") == "Llama"
    assert alt_ai.display_name("acme/foo-1:free") == "foo-1"
    assert alt_ai.display_name("nvidia/nemotron-3-ultra-550b-a55b:free") == "Nemotron"


def test_analyze_uses_alt_ai_when_provider_is_set(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setenv("OPENROUTER_MODEL", "meta-llama/llama-3.3-70b-instruct:free")
    client = analyze._get_client()
    assert isinstance(client, alt_ai.AltAIClient) and client.conf["label"] == "OpenRouter"
    assert analyze.model_for_group("candidate") == "meta-llama/llama-3.3-70b-instruct:free"
    assert analyze.model_for_group("watchlist") == "meta-llama/llama-3.3-70b-instruct:free"
    # Gemini の予備のモデルにも2本目のキーにも切り替えない（モデルを固定したときは予備も同じ）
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


def test_meta_is_used_when_its_key_is_registered(monkeypatch):
    monkeypatch.delenv("AI_PROVIDER", raising=False)
    for name in alt_ai.PROVIDERS:
        monkeypatch.delenv(alt_ai.PROVIDERS[name]["key_env"], raising=False)
    assert alt_ai.choose_provider() == "openrouter"
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    assert alt_ai.choose_provider() == "openrouter"
    monkeypatch.setenv("LLAMA_API_KEY", "k")
    assert alt_ai.choose_provider() == "meta"
    monkeypatch.setenv("AI_PROVIDER", "openrouter")
    assert alt_ai.choose_provider() == "openrouter"


def test_meta_model_list_needs_key_and_is_not_limited_to_free(monkeypatch):
    monkeypatch.setenv("AI_PROVIDER", "meta")
    monkeypatch.setenv("LLAMA_API_KEY", "secret")
    monkeypatch.delenv("LLAMA_MODEL", raising=False)
    monkeypatch.setattr(alt_ai, "_model_cache", {})
    seen = {}

    class _ListResp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": [{"id": "Llama-3.3-8B-Instruct"}, {"id": "Llama-4-Maverick-17B-128E-Instruct-FP8"},
                             {"id": "Llama-3.3-70B-Instruct"}]}

    def fake_get(url, headers, timeout):
        seen.update(url=url, headers=headers)
        return _ListResp()

    monkeypatch.setattr(alt_ai.requests, "get", fake_get)
    assert alt_ai.candidate_models()[:2] == ["Llama-4-Maverick-17B-128E-Instruct-FP8", "Llama-3.3-70B-Instruct"]
    assert seen["headers"] == {"Authorization": "Bearer secret"} and "api.llama.com" in seen["url"]


def test_meta_request_does_not_send_openrouter_only_options():
    good = {"subscores": {"trend": 1}, "reasoning": "x"}
    client, session = _client([_ok(good)], name="meta")
    client.models.generate_content(model="Llama-3.3-70B-Instruct", contents="c", config=_config())
    assert "reasoning" not in session.bodies[0] and "response_format" not in session.bodies[0]



def _openrouter_list(monkeypatch, ids, sticky=None):
    monkeypatch.setenv("AI_PROVIDER", "openrouter")
    monkeypatch.delenv("OPENROUTER_MODEL", raising=False)
    if sticky:
        monkeypatch.setenv(alt_ai.STICKY_MODEL_ENV, sticky)
    else:
        monkeypatch.delenv(alt_ai.STICKY_MODEL_ENV, raising=False)
    monkeypatch.setattr(alt_ai, "_model_cache", {})
    monkeypatch.setattr(alt_ai, "_dead_models", set())

    class _ListResp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": [{"id": i} for i in ids]}

    monkeypatch.setattr(alt_ai.requests, "get", lambda *a, **k: _ListResp())


_DEC15 = ["google/gemma-4-31b-it:free", "meta/muse-ember-1.1:free", "nvidia/nemotron-3-ultra-550b-a55b:free",
          "nvidia/nemotron-3.5-lightning:free", "z-ai/glm-5.3:free", "~z-ai/glm-latest:free", "~recursive/flint-latest:free"]


def test_skips_moving_alias_models_and_prefers_nemotron_over_glm(monkeypatch):
    # 2026-12-15: 「~z-ai/glm-latest:free」を本命に選び、全部の銘柄で混んでいて断られた
    _openrouter_list(monkeypatch, _DEC15)
    models = alt_ai.candidate_models()
    assert not any(m.startswith("~") for m in models)
    assert models[0] == "nvidia/nemotron-3-ultra-550b-a55b:free"
    assert models.index("nvidia/nemotron-3.5-lightning:free") < models.index("z-ai/glm-5.3:free")


def test_sticky_model_comes_first_when_listed(monkeypatch):
    _openrouter_list(monkeypatch, _DEC15, sticky="z-ai/glm-5.3:free")
    assert alt_ai.model_name() == "z-ai/glm-5.3:free"
    _openrouter_list(monkeypatch, _DEC15, sticky="meta-llama/llama-3.3-70b-instruct:free")  # 一覧に無い
    assert alt_ai.model_name() == "nvidia/nemotron-3-ultra-550b-a55b:free"


def test_dead_model_moves_to_next_candidate(monkeypatch):
    _openrouter_list(monkeypatch, _DEC15)
    first, second, third = alt_ai.candidate_models()[:3]
    assert (alt_ai.model_name(), alt_ai.fallback_model()) == (first, second)
    alt_ai.mark_dead(first)
    assert (alt_ai.model_name(), alt_ai.fallback_model()) == (second, third)


def test_persistent_rate_limit_marks_model_dead(monkeypatch):
    _openrouter_list(monkeypatch, _DEC15)
    model = alt_ai.model_name()

    class _Resp:
        status_code = 429
        headers = {}

        def json(self):
            return {"error": {"message": "Rate limit exceeded: limit_rpm/z-ai/glm"}}

        text = ""

    class _Session:
        def post(self, *a, **k):
            return _Resp()

    client = alt_ai.AltAIClient("openrouter", "k", session=_Session(), sleep=lambda s: None, clock=lambda: 0.0)
    cfg = type("C", (), {"response_schema": {}, "system_instruction": "", "temperature": 0.2})()
    try:
        client.generate(model, "x", cfg)
        raise AssertionError("should fail")
    except alt_ai.AltAIError as exc:
        assert "404" in str(exc) and "NOT_FOUND" in str(exc)
    assert alt_ai.model_name() != model
