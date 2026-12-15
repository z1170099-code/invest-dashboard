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
        # 無料モデルの顔ぶれはよく入れ替わるため、実行のたびに一覧から選ぶ（rank_free_models）。
        # 2026-12-09 の初回は Llama の無料モデルが一覧に無く、名前で選べなかった meta/muse-ember-1.1:free が
        # 12銘柄すべてで JSON を返さなかった。そこで、文章の指示に従うのが得意な有名どころの系統を名前で優先する。
        "preferred_models": (
            "meta-llama/llama-3.3-70b-instruct:free",
            "meta-llama/llama-4-maverick:free",
            "meta-llama/llama-4-scout:free",
        ),
        # この順に探す（Google の Gemma は Gemini と同じ会社なので使わない）
        # nemotron は 2026-12-10〜14 に12銘柄とも答えを返した実績がある。GLM の無料版は 12/15 に毎回
        # 「混んでいる（429）」で断られたため最後にした。
        "preferred_families": ("llama", "deepseek", "qwen", "mistral", "gpt-oss", "kimi", "nemotron", "glm"),
        "default_model": "meta-llama/llama-3.3-70b-instruct:free",
        # 1分20回までなので、10秒あければ十分
        "min_interval_sec": 10,
        # JSON だけを返す指定（response_format）に対応していないモデルもあるため送らず、応答から JSON を取り出す
        "json_mode": False,
        "free_only": True,
        "reasoning_param": True,
    },
    # Meta 自身の Llama API（llama.developer.meta.com、2026-12-10〜）。OpenAI と同じ形の入り口（/compat/v1）を使う。
    # モデル名は Meta の呼び方（Llama-4-Maverick-17B-128E-Instruct-FP8 など）で、一覧はキーを付けて取る。
    # 料金・回数の上限は公式の説明で確かめられていない（無料で使えるかは Meta の画面で確かめること）。
    "meta": {
        "label": "Meta Llama API",
        "url": "https://api.llama.com/compat/v1/chat/completions",
        "models_url": "https://api.llama.com/compat/v1/models",
        "models_need_key": True,
        "key_env": "LLAMA_API_KEY",
        "model_env": "LLAMA_MODEL",
        "preferred_models": (
            "Llama-4-Maverick-17B-128E-Instruct-FP8",
            "Llama-3.3-70B-Instruct",
            "Llama-4-Scout-17B-16E-Instruct-FP8",
        ),
        "preferred_families": ("maverick", "llama-3.3-70b", "scout", "llama"),
        "default_model": "Llama-4-Maverick-17B-128E-Instruct-FP8",
        "min_interval_sec": 10,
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
# AI_PROVIDER を指定しないときは、キーが登録されているサービスをこの順に使う（Meta 自身の Llama を最優先）
PROVIDER_ORDER = ("meta", "openrouter", "groq")
_TIMEOUT_SEC = 120
_MAX_RATE_LIMIT_WAITS = 3
# 考える過程（reasoning）を出すモデルは、その分も出力の量に数えられる。少ないと答えの JSON まで届かない
_MAX_OUTPUT_TOKENS = 4000
# 続けてこの回数 JSON を返さなかったモデルは「使えないモデル」として、予備のモデルに切り替える
_MAX_BAD_ANSWERS = 3
# 候補として順番に試すモデルの数（本命＋予備）。使えないモデルを1つずつ飛ばして次に進む
_MAX_CANDIDATES = 4
# 前の日まで使っていたモデル（main_b.py が入れる）。一覧にあれば本命にする。途中でモデルが変わると、
# 成績を「今のAI」の判定だけで数え直すことになるため、同じモデルを使い続ける（2026-12-15〜）。
STICKY_MODEL_ENV = "ALT_AI_STICKY_MODEL"
_model_cache: dict[str, list[str]] = {}
# この実行の中で使えないと分かったモデル（答えを返さない・混んでいて断られ続ける）
_dead_models: set[str] = set()


def provider() -> str | None:
    """環境変数 AI_PROVIDER が別の会社のAIを指していれば、その名前。Gemini なら None。"""
    name = (os.environ.get("AI_PROVIDER") or "").strip().lower()
    return name if name in PROVIDERS else None


def choose_provider() -> str:
    """AI_PROVIDER の指定があればそれ、なければキーが登録されている最初のサービス（PROVIDER_ORDER）。"""
    return provider() or next((n for n in PROVIDER_ORDER if api_key(n)), DEFAULT_PROVIDER)


def api_key(name: str) -> str:
    return (os.environ.get(PROVIDERS[name]["key_env"]) or "").strip()


_SKIP_WORDS = ("gemma", "gemini", "vision", "-vl", "coder", "embed", "guard", "audio", "image")


def rank_free_models(
    models: list[dict], preferred: tuple[str, ...], families: tuple[str, ...], free_only: bool = True
) -> list[str]:
    """モデル一覧から、使う順に並べたモデル。free_only なら無料モデル（名前が :free で終わるもの、OpenRouter）だけ。

    名前を挙げたモデル → 系統（families）の順に、同じ系統の中では大きいもの（70b など）から。
    文章以外向け（画像・プログラム専用など）と、Gemini と同じ Google のモデルは除く。どの系統でもないものは最後。
    """
    free = [str(m["id"]) for m in models if m.get("id") and (not free_only or str(m["id"]).endswith(":free"))]
    # 「~」で始まるもの（~z-ai/glm-latest:free など）は、中身がその時々で別のモデルに替わる呼び名なので使わない
    usable = [m for m in free if not m.startswith("~") and not any(w in m.lower() for w in _SKIP_WORDS)]

    def size(model_id: str) -> int:
        found = re.findall(r"(\d+)b", model_id.lower())
        return max((int(x) for x in found), default=0)

    def family(model_id: str) -> int:
        lowered = model_id.lower()
        return next((i for i, f in enumerate(families) if f in lowered), len(families))

    named = [m for m in preferred if m in usable]
    rest = sorted((m for m in usable if m not in named), key=lambda m: (family(m), -size(m)))
    return named + rest


def pick_free_model(models: list[dict], preferred: tuple[str, ...], families: tuple[str, ...] = ()) -> str | None:
    ranked = rank_free_models(models, preferred, families)
    return ranked[0] if ranked else None


def candidate_models() -> list[str]:
    """使うモデルの候補（先頭が本命、2番目が予備）。"""
    name = provider() or DEFAULT_PROVIDER
    conf = PROVIDERS[name]
    override = (os.environ.get(conf["model_env"]) or "").strip()
    if override:
        return [override]
    if name not in _model_cache:
        ranked = []
        if conf.get("models_url"):
            try:
                headers = {"Authorization": f"Bearer {api_key(name)}"} if conf.get("models_need_key") else {}
                resp = requests.get(conf["models_url"], headers=headers, timeout=30)
                resp.raise_for_status()
                data = resp.json().get("data") or []
                free_only = conf.get("free_only", False)
                listed = sorted(str(m["id"]) for m in data if m.get("id") and (not free_only or str(m["id"]).endswith(":free")))
                logger.info("%s の使えるモデル（%d件）: %s", conf["label"], len(listed), ", ".join(listed))
                ranked = rank_free_models(data, conf["preferred_models"], conf.get("preferred_families", ()), free_only)
            except Exception:
                logger.exception("%s のモデル一覧を取れなかったため、既定のモデルを使います。", conf["label"])
        sticky = (os.environ.get(STICKY_MODEL_ENV) or "").strip()
        if sticky and sticky in ranked:
            ranked = [sticky] + [m for m in ranked if m != sticky]
        elif sticky and ranked:
            logger.warning("前回まで使っていた %s が一覧に無いため、別のモデルに替わります。", sticky)
        _model_cache[name] = ranked[:_MAX_CANDIDATES] or [conf["default_model"]]
        logger.info("アプリBのAIは %s の %s を使います（予備: %s）。", conf["label"], _model_cache[name][0],
                    ", ".join(_model_cache[name][1:]) or "なし")
    return _model_cache[name]


def _alive() -> list[str]:
    models = candidate_models()
    return [m for m in models if m not in _dead_models] or models[-1:]


def mark_dead(model: str) -> None:
    """この実行の残りでは使わない（次の候補に進む）。"""
    if model not in _dead_models:
        _dead_models.add(model)
        logger.warning("%s はこの実行では使いません。", model)


def model_name() -> str:
    return _alive()[0]


def fallback_model() -> str:
    """本命のモデルが使えない（JSONを返さない・提供終了など）ときに切り替えるモデル。"""
    alive = _alive()
    return alive[1] if len(alive) > 1 else alive[0]


def display_name(model: str) -> str:
    """ページに出すAIの呼び名（Llama など）。"""
    lowered = model.lower()
    for key, label in (("llama", "Llama"), ("mistral", "Mistral"), ("qwen", "Qwen"), ("deepseek", "DeepSeek"),
                       ("nemotron", "Nemotron"), ("gemma", "Gemma"), ("gpt", "GPT"), ("kimi", "Kimi"), ("glm", "GLM")):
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
        self._bad_answers: dict[str, int] = {}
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
        elif self.conf.get("reasoning_param"):
            # 考える過程を出すモデルでも、考える量を少なめにして答えまで出させる（対応しないモデルは無視する）
            body["reasoning"] = {"effort": "low"}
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
            try:
                data = self._answer(payload, schema)
            except AltAIError:
                self._bad_answers[model] = self._bad_answers.get(model, 0) + 1
                if self._bad_answers[model] >= _MAX_BAD_ANSWERS:
                    # analyze._is_model_missing_error が拾い、以降はこのモデルを呼ばずに予備へ切り替える
                    mark_dead(model)
                    raise AltAIError(f"404 NOT_FOUND: {model} は続けて{_MAX_BAD_ANSWERS}回、使える答えを返さなかったため使いません")
                raise
            self._bad_answers[model] = 0
            return _Response(json.dumps(data, ensure_ascii=False))
        # こちらは10秒おきにしか送っていない（1分20回の上限の半分）ので、断られ続けるのはそのモデルの提供元が
        # 混んでいるため（2026-12-15 の GLM は全部の銘柄で断られた）。このモデルはやめて次の候補に進む。
        mark_dead(model)
        raise AltAIError(f"404 NOT_FOUND: {model} は{label}で混んでいて断られ続けたため、この実行では使いません")


    @staticmethod
    def _answer(payload: dict, schema: dict) -> dict:
        choice = (payload.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        content = message.get("content") or ""
        try:
            data = extract_json(content)
        except AltAIError:
            # 答えが本文ではなく、考える過程の欄に入ってしまうモデルがある
            reasoning = message.get("reasoning") or ""
            try:
                data = extract_json(reasoning)
            except AltAIError:
                raise AltAIError(
                    f"応答にJSONがありません（finish_reason={choice.get('finish_reason')}, "
                    f"本文{len(content)}文字: {content[:200]!r}, 考える過程{len(reasoning)}文字）"
                ) from None
        missing = missing_required(data, schema)
        if missing:
            raise AltAIError(f"応答に必要な項目がありません: {', '.join(missing)}")
        return data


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
