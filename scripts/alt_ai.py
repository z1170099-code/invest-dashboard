"""比較用の2つ目のAI（アプリB）の呼び出し（2026-12-09〜）。

Gemini とは別の会社のAI（Meta の Llama など）を、無料で使えるサービス経由で呼ぶ。
どちらのサービスも OpenAI と同じ形の API なので、1つの処理で両方に対応する。
- openrouter（既定）: openrouter.ai。いろいろな会社のAIの「無料モデル」（名前が :free で終わる）を使える。
  公式の説明では、お金を払っていないアカウントは無料モデルを1日50回・1分20回まで。
- groq: console.groq.com。2026-12-09 に登録しようとしたら signup_blocked で登録できなかったため、既定にはしない。

analyze.py の Gemini 用の処理をそのまま使えるように、google-genai と同じ呼び方
（client.models.generate_content(model=..., contents=..., config=...) → 応答の .text）にそろえてある。
エラーも Gemini と同じ見分け方ができる文言にして投げる:
- 1日の上限に達した → "429 ... PerDay"（analyze._is_daily_quota_error が拾う）
- モデルが無い（提供終了など） → "404 NOT_FOUND"（analyze._is_model_missing_error が拾う）
1分あたりの上限（429）は、返ってきた待ち時間だけ待ってこの中でやり直す。
"""

import json
import logging
import os
import re
import time

import requests

logger = logging.getLogger(__name__)

PROVIDERS = {
    "openrouter": {
        "label": "OpenRouter",
        "url": "https://openrouter.ai/api/v1/chat/completions",
        "models_url": "https://openrouter.ai/api/v1/models",
        "key_env": "OPENROUTER_API_KEY",
        "model_env": "OPENROUTER_MODEL",
        # 無料モデルの顔ぶれはよく入れ替わるため、実行のたびに一覧から選ぶ（pick_free_model）。
        # この順に探し、どれも無ければ Llama の無料モデルのうち一番大きいもの。
        "preferred_models": (
            "meta-llama/llama-3.3-70b-instruct:free",
            "meta-llama/llama-4-maverick:free",
            "meta-llama/llama-4-scout:free",
        ),
        "default_model": "meta-llama/llama-3.3-70b-instruct:free",
        # 1分20回までなので、10秒あければ十分
        "min_interval_sec": 10,
        # JSON だけを返す指定（response_format）に対応していないモデルもあるため送らず、応答から JSON を取り出す
        "json_mode": False,
    },
    "groq": {
        "label": "Groq",
        "url": "https://api.groq.com/openai/v1/chat/completions",
        "key_env": "GROQ_API_KEY",
        "model_env": "GROQ_MODEL",
        "default_model": "llama-3.3-70b-versatile",
        # 1分あたりのトークン数の上限（12,000程度）に対し、1回で5,000〜7,000トークン使うため間をあける
        "min_interval_sec": 35,
        "json_mode": True,
    },
}
DEFAULT_PROVIDER = "openrouter"
_TIMEOUT_SEC = 120
_MAX_RATE_LIMIT_WAITS = 3
_MAX_OUTPUT_TOKENS = 1500
_model_cache: dict[str, str] = {}


def provider() -> str | None:
    """環境変数 AI_PROVIDER が別の会社のAIを指していれば、その名前。Gemini なら None。"""
    name = (os.environ.get("AI_PROVIDER") or "").strip().lower()
    return name if name in PROVIDERS else None


def api_key(name: str) -> str:
    return (os.environ.get(PROVIDERS[name]["key_env"]) or "").strip()


def pick_free_model(models: list[dict], preferred: tuple[str, ...]) -> str | None:
    """OpenRouter のモデル一覧から、使う無料モデルを選ぶ。"""
    free = [m["id"] for m in models if str(m.get("id", "")).endswith(":free")]
    for model_id in preferred:
        if model_id in free:
            return model_id
    llamas = [m for m in free if "llama" in m.lower()]

    def size(model_id: str) -> int:
        found = re.findall(r"(\d+)b", model_id.lower())
        return max((int(x) for x in found), default=0)

    return max(llamas, key=size) if llamas else (free[0] if free else None)


def model_name() -> str:
    name = provider() or DEFAULT_PROVIDER
    conf = PROVIDERS[name]
    override = (os.environ.get(conf["model_env"]) or "").strip()
    if override:
        return override
    if name not in _model_cache:
        model = None
        if conf.get("models_url"):
            try:
                resp = requests.get(conf["models_url"], timeout=30)
                resp.raise_for_status()
                model = pick_free_model(resp.json().get("data") or [], conf["preferred_models"])
            except Exception:
                logger.exception("%s のモデル一覧を取れなかったため、既定のモデルを使います。", conf["label"])
        _model_cache[name] = model or conf["default_model"]
        logger.info("アプリBのAIは %s の %s を使います。", conf["label"], _model_cache[name])
    return _model_cache[name]


def display_name(model: str) -> str:
    """ページに出すAIの呼び名（Llama など）。"""
    lowered = model.lower()
    for key, label in (("llama", "Llama"), ("mistral", "Mistral"), ("qwen", "Qwen"), ("deepseek", "DeepSeek"),
                       ("gemma", "Gemma"), ("gpt", "GPT")):
        if key in lowered:
            return label
    return model.split("/")[-1].split(":")[0]


class AltAIError(Exception):
    pass


def schema_instruction(schema: dict) -> str:
    """Gemini では response_schema で形を指定できるが、ほかのAIでは指定できないことが多いため、指示文に書き足す。"""
    return (
        "\n\n出力は次のJSONスキーマに従うJSONオブジェクト1つだけにしてください（前後に文章やコードブロック記号を付けない）。"
        "キー名は英語のまま、説明文の値は日本語で書いてください。\n"
        + json.dumps(schema, ensure_ascii=False)
    )


def extract_json(text: str):
    """応答から JSON オブジェクトを取り出す。```json ... ``` で囲まれていたり、前後に文があったりしても読む。"""
    text = (text or "").strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise AltAIError("応答にJSONがありません")
    try:
        return json.loads(text[start:end + 1])
    except ValueError as exc:
        raise AltAIError(f"応答のJSONを読めません: {exc}") from exc


def missing_required(data, schema: dict) -> list[str]:
    """スキーマの必須項目のうち、応答に無いもの（入れ子の object も見る）。"""
    if not isinstance(data, dict):
        return ["(JSONオブジェクトではありません)"]
    missing = []
    for key in schema.get("required") or []:
        if key not in data:
            missing.append(key)
            continue
        sub = (schema.get("properties") or {}).get(key) or {}
        if sub.get("type") == "object":
            missing += [f"{key}.{k}" for k in missing_required(data[key], sub)]
    return missing


class _Response:
    def __init__(self, text: str):
        self.text = text


class _Models:
    def __init__(self, client: "AltAIClient"):
        self._client = client

    def generate_content(self, model: str, contents: str, config) -> _Response:
        return self._client.generate(model, contents, config)


class AltAIClient:
    def __init__(self, name: str, key: str, session=None, sleep=time.sleep, clock=time.monotonic):
        self.conf = PROVIDERS[name]
        self._key = key
        self._session = session or requests.Session()
        self._sleep = sleep
        self._clock = clock
        self._last_call = None
        self.models = _Models(self)

    def _wait_interval(self) -> None:
        if self._last_call is None:
            return
        wait = self.conf["min_interval_sec"] - (self._clock() - self._last_call)
        if wait > 0:
            self._sleep(wait)

    def generate(self, model: str, contents: str, config) -> _Response:
        schema = getattr(config, "response_schema", None) or {}
        system = (getattr(config, "system_instruction", None) or "") + schema_instruction(schema)
        body = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": contents},
            ],
            "temperature": getattr(config, "temperature", None) or 0.2,
            "max_tokens": _MAX_OUTPUT_TOKENS,
        }
        if self.conf["json_mode"]:
            body["response_format"] = {"type": "json_object"}
        label = self.conf["label"]
        for _ in range(_MAX_RATE_LIMIT_WAITS + 1):
            self._wait_interval()
            self._last_call = self._clock()
            resp = self._session.post(
                self.conf["url"],
                headers={"Authorization": f"Bearer {self._key}"},
                json=body,
                timeout=_TIMEOUT_SEC,
            )
            if resp.status_code == 429:
                message = _error_message(resp)
                lowered = message.lower()
                if "per day" in lowered or "per-day" in lowered or "daily" in lowered:
                    raise AltAIError(f"429 PerDay（{label}の1日の上限）: {message}")
                wait = _retry_after(resp)
                logger.info("%sの1分あたりの上限に当たったため、%d秒待ってやり直します。", label, wait)
                self._sleep(wait)
                continue
            if resp.status_code == 404:
                raise AltAIError(f"404 NOT_FOUND: {_error_message(resp)}")
            if resp.status_code >= 400:
                raise AltAIError(f"{resp.status_code}: {_error_message(resp)}")
            payload = resp.json()
            if payload.get("error"):
                # OpenRouter は、先のサービスで失敗したときに 200 のまま error を返すことがある
                raise AltAIError(f"{label}: {payload['error']}")
            data = extract_json(payload["choices"][0]["message"]["content"])
            missing = missing_required(data, schema)
            if missing:
                raise AltAIError(f"応答に必要な項目がありません: {', '.join(missing)}")
            return _Response(json.dumps(data, ensure_ascii=False))
        raise AltAIError(f"429: {label}の1分あたりの上限に当たり続けたため、この銘柄はあきらめます。")


def _error_message(resp) -> str:
    try:
        return str(resp.json().get("error", {}).get("message") or resp.text)
    except Exception:
        return resp.text


def _retry_after(resp) -> int:
    try:
        return max(1, min(90, int(float(resp.headers.get("retry-after", "")) + 1)))
    except ValueError:
        return 30
