"""比較用の2つ目のAI（アプリB）で使う、Groq（無料枠）の呼び出し（2026-12-09〜）。

Groq は Meta の Llama などのモデルを無料枠つきで提供しているサービスで、OpenAI と同じ形の API を持つ。
analyze.py の Gemini 用の処理をそのまま使えるように、google-genai と同じ呼び方
（client.models.generate_content(model=..., contents=..., config=...) → 応答の .text）にそろえてある。

エラーも Gemini と同じ見分け方ができる文言にして投げる:
- 1日の上限（回数・トークン数）に達した → "429 ... PerDay"（analyze._is_daily_quota_error が拾う）
- モデルが無い（提供終了など） → "404 NOT_FOUND"（analyze._is_model_missing_error が拾う）
1分あたりの上限（429）は、Groq が返す待ち時間だけ待ってこの中でやり直す。

無料枠の上限は Groq の公式ページ（console.groq.com/docs/rate-limits）でしか確かめられず、
時期によって変わる。2026年の各種まとめでは llama-3.3-70b-versatile が 1分30回・1日1,000回・
1分12,000トークン・1日10万〜20万トークン程度とされていた（未確認）。1日のトークン数が一番厳しいため、
アプリBは1日に分析する銘柄数を絞っている（main_b.py の B_MAX_STOCKS）。
"""

import json
import logging
import os
import time

import requests

logger = logging.getLogger(__name__)

API_URL = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_MODEL = "llama-3.3-70b-versatile"
_TIMEOUT_SEC = 120
# 1分あたりのトークン数の上限（12,000程度）に対し、1回の問い合わせは5,000〜7,000トークン使う。
# 続けて呼ぶとすぐ上限に当たるため、問い合わせの間を空ける。
_MIN_INTERVAL_SEC = 35
_MAX_RATE_LIMIT_WAITS = 3
_MAX_OUTPUT_TOKENS = 1500


def model_name() -> str:
    return (os.environ.get("GROQ_MODEL") or "").strip() or DEFAULT_MODEL


class GroqError(Exception):
    pass


def schema_instruction(schema: dict) -> str:
    """Gemini では response_schema で形を指定できるが、Groq の Llama では JSON であることしか
    指定できないため、形の説明を指示文に書き足す。"""
    return (
        "\n\n出力は次のJSONスキーマに従うJSONオブジェクト1つだけにしてください。"
        "キー名は英語のまま、説明文の値は日本語で書いてください。\n"
        + json.dumps(schema, ensure_ascii=False)
    )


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
    def __init__(self, client: "GroqClient"):
        self._client = client

    def generate_content(self, model: str, contents: str, config) -> _Response:
        return self._client.generate(model, contents, config)


class GroqClient:
    def __init__(self, api_key: str, session=None, sleep=time.sleep, clock=time.monotonic):
        self._api_key = api_key
        self._session = session or requests.Session()
        self._sleep = sleep
        self._clock = clock
        self._last_call = None
        self.models = _Models(self)

    def _wait_interval(self) -> None:
        if self._last_call is None:
            return
        wait = _MIN_INTERVAL_SEC - (self._clock() - self._last_call)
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
            "response_format": {"type": "json_object"},
        }
        for _ in range(_MAX_RATE_LIMIT_WAITS + 1):
            self._wait_interval()
            self._last_call = self._clock()
            resp = self._session.post(
                API_URL,
                headers={"Authorization": f"Bearer {self._api_key}"},
                json=body,
                timeout=_TIMEOUT_SEC,
            )
            if resp.status_code == 429:
                message = _error_message(resp)
                if "per day" in message.lower():
                    raise GroqError(f"429 PerDay（Groqの1日の上限）: {message}")
                wait = _retry_after(resp)
                logger.info("Groqの1分あたりの上限に当たったため、%d秒待ってやり直します。", wait)
                self._sleep(wait)
                continue
            if resp.status_code == 404:
                raise GroqError(f"404 NOT_FOUND: {_error_message(resp)}")
            if resp.status_code >= 400:
                raise GroqError(f"{resp.status_code}: {_error_message(resp)}")
            text = resp.json()["choices"][0]["message"]["content"]
            missing = missing_required(json.loads(text), schema)
            if missing:
                raise GroqError(f"応答に必要な項目がありません: {', '.join(missing)}")
            return _Response(text)
        raise GroqError("429: Groqの1分あたりの上限に当たり続けたため、この銘柄はあきらめます。")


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
