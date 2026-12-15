"""アプリB: 別の会社のAI（OpenRouter の無料モデル。Meta の Llama を優先）にも同じ銘柄を判定させ、Gemini（アプリA）と成績を比べる（2026-12-09〜）。

毎朝のアプリA（main.py）の更新が終わったあとに動く（.github/workflows/daily-report-b.yml）。
- 対象: ウォッチリスト・買い候補・株主優待・高配当株のうち、日本株と米国株（暗号資産・ETFは指数と比べられないため除く）。
- 1日に分析するのは B_MAX_STOCKS 件（既定12件）まで。無料枠は1日に使える回数が少ない（OpenRouter は1日50回）ため、
  しばらく分析していない銘柄から順に回す（全部を一回りするのに数日かかる）。
- アプリAが「今日」判定した銘柄だけを選ぶ。同じ日に2つのAIが同じ銘柄へ出した判定を、
  30日後に同じ値段・同じ指数（日本株はTOPIX、米国株はS&P500）で答え合わせする。
- 結果は docs/b/index.html と data/b/ に書く。アプリAのページ・記録・メール通知には触らない。

2026-12-14〜 ユーザーの指定で、比べる対象を「保有銘柄の保有継続/売却検討」に切り替えた（config/app_b.yaml の target）。
保有銘柄（config/portfolio.yaml の日本株・米国株）を毎日すべて、アプリAと同じ保有銘柄用の指示文
（買値・含み損益・売却の方針・利確優先モード）で判定させる。採点は、保有継続は指数より上がれば的中、
売却検討は指数より下がれば的中。target: stocks にすると、前の「買い/売り」の比べ方に戻る。

AIへの入力は、アプリAと同じ指示文・同じ株価データ・財務データ・ニュースに、Bの前回の判断を添えたもの。
トークン数を節約するため、アプリAにだけある「過去の的中率」と「業種全体の状況」は渡していない。
"""

import datetime as dt
import json
import logging
import os
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from dotenv import load_dotenv
from jinja2 import Environment, FileSystemLoader, select_autoescape

import alt_ai
from history import build_key, load_history, save_history

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

_JST = ZoneInfo("Asia/Tokyo")
_ROOT = Path(__file__).resolve().parent.parent
_CONFIG_DIR = _ROOT / "config"
_TEMPLATES_DIR = _ROOT / "templates"
_A_HISTORY_PATH = _ROOT / "data" / "analysis_history.json"
_B_DIR = _ROOT / "data" / "b"
_B_HISTORY_PATH = _B_DIR / "analysis_history.json"
_COMPARE_PATH = _B_DIR / "compare.json"
_OUTPUT_PATH = _ROOT / "docs" / "b" / "index.html"

# (設定ファイル, 銘柄の一覧のキー, グループ名, 表示名)
_SOURCES = (
    ("watchlist.yaml", "tickers", "watchlist", "ウォッチリスト"),
    ("candidate_pool.yaml", "candidates", "candidate", "買い候補"),
    ("yutai.yaml", "stocks", "yutai", "株主優待"),
    ("high_dividend.yaml", "stocks", "dividend", "高配当株"),
)
HOLDING_GROUP = "holding"
GROUP_LABELS = {**{group: label for _, _, group, label in _SOURCES}, HOLDING_GROUP: "保有銘柄"}
TARGET_HOLDING, TARGET_STOCKS = "holding", "stocks"
_MARKETS = ("JP", "US")
DEFAULT_MAX_STOCKS = 12
RESOLVE_AFTER_DAYS = 30
# 指数との差がこの幅（%）以内なら、どちらとも言えないとして採点しない（アプリAと同じ）。
EVEN_BAND_PCT = 1.0
# 判定 -> 指数より上がると見たか（True）下がると見たか（False）。ここに無い判定（様子見）は採点しない。
_EXPECT_UP = {"買い候補": True, "売り候補": False, "保有継続": True, "売却検討": False}
AI_NAMES = {"a": "Gemini（アプリA）", "b": "別の会社のAI（アプリB）"}


def load_settings(path: Path | None = None) -> dict:
    """config/app_b.yaml（毎日必ず判定する銘柄と、1日の銘柄数）。無ければ空。"""
    path = path or _CONFIG_DIR / "app_b.yaml"
    try:
        return _load_yaml(path)
    except Exception:
        logger.exception("アプリBの設定（%s）を読めなかったため、使わずに続けます。", path)
        return {}


def daily_symbols(settings: dict) -> list[str]:
    return [str(d["symbol"]) for d in settings.get("daily") or [] if isinstance(d, dict) and d.get("symbol")]


def target(settings: dict | None = None) -> str:
    """比べる対象。holding=保有銘柄の保有継続/売却検討（既定、2026-12-14〜）、stocks=ウォッチリストなどの買い/売り。"""
    settings = load_settings() if settings is None else settings
    value = str(os.environ.get("B_TARGET") or settings.get("target") or TARGET_HOLDING)
    return value if value in (TARGET_HOLDING, TARGET_STOCKS) else TARGET_HOLDING


def entry_key(group: str, ticker: dict) -> str:
    """履歴のキー。保有銘柄は同じ銘柄を別の日に買い足すことがあるため、アプリAと同じく購入日も入れる。"""
    if group == HOLDING_GROUP:
        return build_key(group, ticker["symbol"], ticker.get("purchase_date"))
    return build_key(group, ticker["symbol"])


def _max_stocks(settings: dict | None = None) -> int:
    settings = load_settings() if settings is None else settings
    return int(os.environ.get("B_MAX_STOCKS") or settings.get("max_stocks") or DEFAULT_MAX_STOCKS)


def _today() -> dt.date:
    return dt.datetime.now(tz=_JST).date()


def _load_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_compare(path: Path) -> dict:
    if not path.exists():
        return {"entries": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        logger.exception("比較の記録を読めなかったため、記録なしとして続けます: %s", path)
        return {"entries": []}
    data.setdefault("entries", [])
    return data


def save_compare(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def load_pool(config_dir: Path) -> list[tuple[str, dict]]:
    """比べる対象の銘柄（グループ, 設定の1行）。同じ銘柄が複数のリストにあれば最初の1つだけ。"""
    pool, seen = [], set()
    for filename, key, group, _ in _SOURCES:
        for ticker in _load_yaml(config_dir / filename).get(key) or []:
            if ticker.get("market") not in _MARKETS or ticker["symbol"] in seen:
                continue
            seen.add(ticker["symbol"])
            pool.append((group, ticker))
    return pool


def load_holdings(config_dir: Path) -> list[tuple[str, dict]]:
    """比べる対象の保有銘柄（日本株・米国株。投資信託は指数と比べにくいため除く）。"""
    holdings = (_load_yaml(config_dir / "portfolio.yaml") or {}).get("holdings") or []
    return [(HOLDING_GROUP, h) for h in holdings if h.get("market") in _MARKETS]


def a_judgments_today(a_history: dict, pool: list[tuple[str, dict]], today: dt.date) -> dict[str, dict]:
    """アプリAが今日出した判定（買い候補への様子見の上書き前の、AI自身の判定）。銘柄 -> 履歴の1件。"""
    out = {}
    for group, ticker in pool:
        entry = a_history.get(entry_key(group, ticker))
        if entry and entry.get("date") == today.isoformat() and entry.get("recommendation"):
            out[ticker["symbol"]] = entry
    return out


def select_today(
    pool: list[tuple[str, dict]], a_today: dict[str, dict], b_history: dict, max_stocks: int,
    daily: list[str] | tuple[str, ...] = (),
) -> list[tuple[str, dict]]:
    """アプリAが今日判定した銘柄から max_stocks 件。

    毎日判定する銘柄（config/app_b.yaml の daily）を先に入れ、残りの枠は、Bがしばらく分析していないもの
    （初めての銘柄が先）から。
    """
    by_symbol = {t["symbol"]: (g, t) for g, t in pool if t["symbol"] in a_today}
    fixed = [by_symbol[s] for s in dict.fromkeys(daily) if s in by_symbol][:max_stocks]
    missing = [s for s in daily if s not in by_symbol]
    if missing:
        logger.warning("毎日判定する銘柄のうち、アプリAの今日の判定が無いため外した銘柄: %s", ", ".join(missing))
    fixed_symbols = {t["symbol"] for _, t in fixed}
    candidates = [(g, t) for g, t in by_symbol.values() if t["symbol"] not in fixed_symbols]

    def last_date(item):
        group, ticker = item
        return (b_history.get(entry_key(group, ticker)) or {}).get("date") or ""

    # sorted は安定なので、同じ日付どうしは設定ファイルの順のまま
    return fixed + sorted(candidates, key=last_date)[:max_stocks - len(fixed)]


def build_entries(results: list[dict], groups: dict[str, str], a_today: dict[str, dict], today: dt.date) -> list[dict]:
    """Bの分析結果と、同じ銘柄へのAの今日の判定を1件ずつ組にする（30日後に答え合わせする）。"""
    entries = []
    for r in results:
        stats = r.get("price_stats") or {}
        price = stats.get("latest_close")
        a = a_today.get(r["symbol"])
        if r.get("analysis_failed") or not a or not isinstance(price, (int, float)):
            continue
        entry = {
            "date": today.isoformat(),
            "group": groups[r["symbol"]],
            "symbol": r["symbol"],
            "name": r.get("name", r["symbol"]),
            "market": r.get("market", ""),
            "price": price,
            "benchmark_symbol": stats.get("benchmark_symbol"),
            "benchmark_price": stats.get("benchmark_price"),
            "resolve_after": (today + dt.timedelta(days=RESOLVE_AFTER_DAYS)).isoformat(),
            "a": {"recommendation": a["recommendation"], "score": a.get("score"), "reasoning": a.get("reasoning")},
            "b": {
                "recommendation": r["recommendation"],
                "score": r.get("score"),
                "horizon": r.get("horizon"),
                "reasoning": r.get("reasoning"),
                "model": r.get("model"),
            },
        }
        if entry["group"] == HOLDING_GROUP:
            entry["purchase_date"] = r.get("purchase_date")
        entries.append(entry)
    return entries


def judge(recommendation: str, excess_pct: float) -> str:
    """1つの判定の答え合わせ。hit=的中 / miss=外れ / even=差が小さく採点しない / none=様子見で採点しない。

    買い候補・保有継続は指数より上がれば的中、売り候補・売却検討は指数より下がれば的中。
    """
    if recommendation not in _EXPECT_UP:
        return "none"
    if abs(excess_pct) <= EVEN_BAND_PCT:
        return "even"
    return "hit" if (excess_pct > 0) == _EXPECT_UP[recommendation] else "miss"


# 30日の答え合わせを待たずに、14日たった時点の途中成績も記録する（2026-12-10〜、アプリAの途中成績と同じ考え方）
INTERIM_AFTER_DAYS = 14


def _score_now(e: dict, current_prices: dict[str, float], today: dt.date) -> dict | None:
    """今の値段で、判定した日からの値動きを指数と比べて採点する。今の値段が取れなければ None。"""
    now = current_prices.get(e["symbol"])
    bench_now = current_prices.get(e.get("benchmark_symbol"))
    bench_then = e.get("benchmark_price")
    if not isinstance(now, (int, float)) or not e.get("price"):
        return None
    change = (now / e["price"] - 1) * 100
    bench_change = (bench_now / bench_then - 1) * 100 if bench_now and bench_then else 0.0
    # 丸めてから採点する（+1.0000000001% のような計算の誤差で、採点しない幅の境目を越えないように）
    excess = round(change - bench_change, 2)
    return {
        "date": today.isoformat(),
        "change_pct": round(change, 2),
        "excess_pct": excess,
        "a": judge(e["a"]["recommendation"], excess),
        "b": judge(e["b"]["recommendation"], excess),
    }


def _interim_due(e: dict, today: dt.date) -> bool:
    return (not e.get("interim") and not e.get("result")
            and dt.date.fromisoformat(e["date"]) + dt.timedelta(days=INTERIM_AFTER_DAYS) <= today)


def _resolve_due(e: dict, today: dt.date) -> bool:
    return not e.get("result") and e["resolve_after"] <= today.isoformat()


def resolve_entries(entries: list[dict], current_prices: dict[str, float], today: dt.date) -> int:
    """30日たった組を答え合わせし、14日たった組には途中成績を付ける（in-place）。

    今の値段が取れないものは次の日にまわす。答え合わせ（30日）した件数を返す。
    """
    resolved = 0
    for e in entries:
        if _resolve_due(e, today):
            scored = _score_now(e, current_prices, today)
            if scored:
                e["result"] = scored
                resolved += 1
        elif _interim_due(e, today):
            scored = _score_now(e, current_prices, today)
            if scored:
                e["interim"] = scored
    return resolved


def _rate(hit: int, miss: int) -> int | None:
    return round(hit * 100 / (hit + miss)) if hit + miss else None


def summarize_interim(entries: list[dict]) -> dict:
    """14日たった時点の途中成績（AIごとの的中・外れ）。答え合わせ前の早めの目安。"""
    done = [e for e in entries if e.get("interim")]
    out = {"count": len(done)}
    for side in ("a", "b"):
        outcomes = [e["interim"][side] for e in done]
        hit, miss = outcomes.count("hit"), outcomes.count("miss")
        out[side] = {"hit": hit, "miss": miss, "rate": _rate(hit, miss)}
    return out


def summarize(entries: list[dict]) -> dict:
    """答え合わせ済みの組について、AIごとの的中率と、2つのAIの判定が分かれたときの勝ち負け。"""
    done = [e for e in entries if e.get("result")]
    per_ai = {}
    for side in ("a", "b"):
        outcomes = [e["result"][side] for e in done]
        hit, miss = outcomes.count("hit"), outcomes.count("miss")
        per_ai[side] = {
            "name": AI_NAMES[side],
            "hit": hit,
            "miss": miss,
            "rate": _rate(hit, miss),
            "scored": hit + miss,
            "skipped": len(outcomes) - hit - miss,
        }
    split = [e for e in done if e["a"]["recommendation"] != e["b"]["recommendation"]]
    a_wins = sum(1 for e in split if e["result"]["a"] == "hit" or e["result"]["b"] == "miss")
    b_wins = sum(1 for e in split if e["result"]["b"] == "hit" or e["result"]["a"] == "miss")
    agree = [e for e in done if e["a"]["recommendation"] == e["b"]["recommendation"]]
    agree_outcomes = [e["result"]["a"] for e in agree]
    return {
        "resolved": len(done),
        "pending": len(entries) - len(done),
        "per_ai": per_ai,
        "split": {"count": len(split), "a_wins": a_wins, "b_wins": b_wins},
        "agree": {
            "count": len(agree),
            "hit": agree_outcomes.count("hit"),
            "miss": agree_outcomes.count("miss"),
            "rate": _rate(agree_outcomes.count("hit"), agree_outcomes.count("miss")),
        },
    }


def update_b_history(history: dict, results: list[dict], groups: dict[str, str], today: dt.date) -> None:
    """Bの前回の判断（次の振り返りと、回す順番に使う）。今回分析しなかった銘柄の記録は消さない。"""
    for r in results:
        if r.get("analysis_failed"):
            continue
        history[entry_key(groups[r["symbol"]], r)] = {
            "date": today.isoformat(),
            "recommendation": r.get("recommendation"),
            "score": r.get("score"),
            "reasoning": r.get("reasoning"),
            "horizon": r.get("horizon"),
            "latest_close": (r.get("price_stats") or {}).get("latest_close"),
        }


def _fmt_pct(value) -> str:
    return f"{value:+.1f}%" if isinstance(value, (int, float)) else "—"


_OUTCOME_LABELS = {"hit": "◯", "miss": "✕", "even": "△", "none": "—"}


def _is_holding(e: dict) -> bool:
    return e.get("group") == HOLDING_GROUP


def build_view(compare: dict, today: dt.date, provider: str = alt_ai.DEFAULT_PROVIDER,
               settings: dict | None = None) -> dict:
    settings = load_settings() if settings is None else settings
    kind = target(settings)
    all_entries = compare["entries"]
    # 成績と「今日の判定」は、今の比べ方（保有銘柄 or 買い/売り）の組だけで数える。
    # 前の比べ方の組も答え合わせは続け、「最近の答え合わせ」の表には出す。
    entries = [e for e in all_entries if _is_holding(e) == (kind == TARGET_HOLDING)]
    # Bの呼び名は、いちばん新しい判定に使ったモデルから（まだ判定が無ければ「別の会社のAI」）
    model = next((e["b"].get("model") for e in reversed(entries) if e["b"].get("model")), None)
    b_short = alt_ai.display_name(model) if model else "別の会社のAI"
    # 表示用の項目を書き足すため、記録そのもの（compare.json に保存する）とは別の写しにする
    copies = [{**e, "result": dict(e["result"])} if e.get("result") else dict(e) for e in all_entries]
    # 今日の分析が無い日（キー未登録・上限など）は、いちばん新しい日の分を出す
    current_copies = [e for e in copies if _is_holding(e) == (kind == TARGET_HOLDING)]
    latest_date = max((e["date"] for e in current_copies), default=None)
    todays = [e for e in current_copies if e["date"] == latest_date]
    recent = sorted((e for e in copies if e.get("result")), key=lambda e: e["result"]["date"], reverse=True)[:30]
    for e in {id(e): e for e in todays + recent}.values():
        e["group_label"] = GROUP_LABELS.get(e["group"], e["group"])
        e["same"] = e["a"]["recommendation"] == e["b"]["recommendation"]
        if e.get("result"):
            e["result"]["excess_display"] = _fmt_pct(e["result"]["excess_pct"])
            e["result"]["change_display"] = _fmt_pct(e["result"]["change_pct"])
            e["result"]["a_mark"] = _OUTCOME_LABELS[e["result"]["a"]]
            e["result"]["b_mark"] = _OUTCOME_LABELS[e["result"]["b"]]
    # 途中でBのAIが変わったら（Nemotron → Meta の Llama など）、成績は今のAIの判定だけで数える。
    # 別のAIの成績が混ざると、どちらのAIがよく当たるのか分からなくなるため。
    current = [e for e in entries if alt_ai.display_name(e["b"].get("model") or "") == b_short] if model else entries
    summary = summarize(current)
    summary["other_ai"] = len(entries) - len(current)
    summary["other_target"] = len(all_entries) - len(entries)
    summary["interim"] = summarize_interim(current)
    names = {t["symbol"]: t["name"] for _, t in load_pool(_CONFIG_DIR)}
    daily_names = [names.get(s, s) for s in daily_symbols(settings)]
    summary["per_ai"]["b"]["name"] = f"{b_short}（アプリB）"
    return {
        "today": today.isoformat(),
        "list_date": todays[0]["date"] if todays else None,
        "todays": todays,
        "recent": recent,
        "summary": summary,
        "model": model,
        "b_short": b_short,
        "provider_label": alt_ai.PROVIDERS[provider]["label"],
        "key_env": alt_ai.PROVIDERS[provider]["key_env"],
        "resolve_days": RESOLVE_AFTER_DAYS,
        "interim_days": INTERIM_AFTER_DAYS,
        "even_band": EVEN_BAND_PCT,
        "generated_at": dt.datetime.now(tz=_JST).strftime("%Y-%m-%d %H:%M"),
        "ai_names": {**AI_NAMES, "b": f"{b_short}（アプリB）"},
        "max_stocks": _max_stocks(settings),
        "daily_names": daily_names,
        "target": kind,
        "holding_names": [h["name"] for _, h in load_holdings(_CONFIG_DIR)] if kind == TARGET_HOLDING else [],
    }


def render(view: dict, output_path: Path, templates_dir: Path = _TEMPLATES_DIR) -> None:
    """AIくらべの中身（compare.html）を書く。いつものページの「AIくらべ」の欄が開いたときに読み込む（2026-12-10〜）。

    output_path（docs/b/index.html）には、前のURLを開いた人をいつものページの欄へ送るページを書く。
    """
    env = Environment(loader=FileSystemLoader(str(templates_dir)), autoescape=select_autoescape(["html", "jinja"]))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    (output_path.parent / "compare.html").write_text(
        env.get_template("_compare_body.html.jinja").render(**view), encoding="utf-8"
    )
    output_path.write_text(env.get_template("report_b.html.jinja").render(), encoding="utf-8")
    # いつものページのカードに「2つのAIとも買い候補」などを出すための、いちばん新しい日の2つの判定
    holding = view.get("target") == TARGET_HOLDING
    agree = {
        "date": view.get("list_date"),
        # holding=true なら保有銘柄のカードだけに出す（同じ銘柄が買い候補などのカードにもあるため）
        "holding": holding,
        "directional": ["保有継続", "売却検討"] if holding else ["買い候補", "売り候補"],
        "b_name": view.get("b_short"),
        "stocks": {e["symbol"]: {"a": e["a"]["recommendation"], "b": e["b"]["recommendation"]}
                   for e in view.get("todays") or []},
    }
    (output_path.parent / "agree.json").write_text(json.dumps(agree, ensure_ascii=False), encoding="utf-8")


def _fetch_current_prices(entries: list[dict], today: dt.date) -> dict[str, float]:
    due = {e["symbol"] for e in entries if _resolve_due(e, today) or _interim_due(e, today)}
    prices = {}
    if not due:
        return prices
    from fetch_prices import fetch_benchmarks, fetch_price_stats

    for symbol in sorted(due):
        stats = fetch_price_stats(symbol)
        if stats and isinstance(stats.get("latest_close"), (int, float)):
            prices[symbol] = stats["latest_close"]
    for symbol, stats in fetch_benchmarks().items():
        if stats and isinstance(stats.get("latest_close"), (int, float)):
            prices[symbol] = stats["latest_close"]
    return prices


def main() -> None:
    load_dotenv(_ROOT / ".env")
    # 使うサービスは AI_PROVIDER で選べる。指定が無ければ、キーが登録されているサービス（Meta → OpenRouter → Groq）
    if not alt_ai.provider():
        os.environ["AI_PROVIDER"] = alt_ai.choose_provider()
    provider = alt_ai.provider()
    key_env = alt_ai.PROVIDERS[provider]["key_env"]
    today = _today()

    settings = load_settings()
    compare = load_compare(_COMPARE_PATH)
    b_history = load_history(_B_HISTORY_PATH)

    # 30日たった組の答え合わせは、キーが無い日や分析しない日にもする
    resolved = resolve_entries(compare["entries"], _fetch_current_prices(compare["entries"], today), today)
    if resolved:
        logger.info("2つのAIの判定%d組を答え合わせしました。", resolved)

    ran_today: list[dict] = []
    # 前回まで使っていたモデルを、一覧にあれば今回も使う（途中でAIが替わると成績を数え直すことになるため）
    last_model = next((e["b"].get("model") for e in reversed(compare["entries"]) if e["b"].get("model")), None)
    if last_model and not os.environ.get(alt_ai.STICKY_MODEL_ENV):
        os.environ[alt_ai.STICKY_MODEL_ENV] = last_model
    holding_mode = target(settings) == TARGET_HOLDING
    if any(e["date"] == today.isoformat() and _is_holding(e) == holding_mode for e in compare["entries"]):
        logger.info("今日はもう分析したため、分析はしません（答え合わせとページの更新だけします）。")
    elif not alt_ai.api_key(provider):
        logger.warning("%s が登録されていないため、分析はしません（README「アプリB」参照）。", key_env)
    else:
        ran_today = _analyze_today(today, b_history, settings)
        compare["entries"].extend(ran_today)

    render(build_view(compare, today, provider, settings), _OUTPUT_PATH)
    save_compare(_COMPARE_PATH, compare)
    save_history(_B_HISTORY_PATH, b_history)
    logger.info("完了しました: %s", _OUTPUT_PATH)


def _analyze_today(today: dt.date, b_history: dict, settings: dict) -> list[dict]:
    # 重いライブラリ（yfinance・google-genai）は分析する日だけ読み込む
    import functools

    from analyze import active_profit_taking, analyze_all, analyze_all_holdings
    from fetch_news import fetch_macro_news
    from fetch_prices import fetch_benchmarks
    from main import _analyze_group

    holding_mode = target(settings) == TARGET_HOLDING
    pool = load_holdings(_CONFIG_DIR) if holding_mode else load_pool(_CONFIG_DIR)
    a_today = a_judgments_today(load_history(_A_HISTORY_PATH), pool, today)
    if not a_today:
        logger.info("アプリAの今日の判定がまだ無いため、分析しません（アプリAの更新のあとに動かしてください）。")
        return []
    # 保有銘柄は全部を毎日（daily の指定は買い/売りの比べ方のときだけ使う）
    daily = [t["symbol"] for _, t in pool] if holding_mode else daily_symbols(settings)
    selected = select_today(pool, a_today, b_history, _max_stocks(settings), daily)
    logger.info("アプリAが今日判定した%d銘柄のうち、%d銘柄を%sで分析します。", len(a_today), len(selected), alt_ai.model_name())

    news_config = _load_yaml(_CONFIG_DIR / "news_sources.yaml")
    macro_news = fetch_macro_news(news_config.get("macro_queries", []), news_config.get("max_articles_per_query", 3))
    benchmarks = fetch_benchmarks()
    groups = {t["symbol"]: g for g, t in selected}
    results = []
    max_news = news_config.get("max_articles_per_ticker", 5)
    if holding_mode:
        # アプリAと同じく、売却の方針（config/sell_policy.yaml）の利確優先モードも指示文に入れる
        sell_policy = _load_yaml(_CONFIG_DIR / "sell_policy.yaml") or None
        profit_taking = active_profit_taking(sell_policy, today)
        results = _analyze_group(
            GROUP_LABELS[HOLDING_GROUP], [t for _, t in selected], max_news, macro_news, b_history, HOLDING_GROUP,
            None, benchmarks, analyze_fn=functools.partial(analyze_all_holdings, profit_taking=profit_taking),
        )
    else:
        for group, label in GROUP_LABELS.items():
            tickers = [t for g, t in selected if g == group]
            results += _analyze_group(
                label, tickers, max_news, macro_news, b_history, group, None, benchmarks, analyze_fn=analyze_all,
            )
    for r in results:
        stats = r.get("price_stats") or {}
        bench = benchmarks.get(stats.get("benchmark_symbol")) or {}
        if isinstance(bench.get("latest_close"), (int, float)):
            stats["benchmark_price"] = bench["latest_close"]
    failed = sum(1 for r in results if r.get("analysis_failed"))
    if failed:
        logger.warning("%d銘柄は分析できませんでした（無料枠の上限など）。", failed)
    if results and failed * 2 > len(results):
        # 半分より多く失敗した日は知らせる（2026-12-09 の初回は、選ばれたモデルが答えの形を守らず全部失敗した）
        from notify import send_plain_email

        send_plain_email(
            f"【投資ダッシュボード】AIくらべで{failed}銘柄を判定できませんでした",
            f"別の会社のAI（{alt_ai.model_name()}）で、{len(results)}銘柄のうち{failed}銘柄を判定できませんでした。\n"
            "無料枠の上限か、使っているモデルの不調・入れ替わりが考えられます。続くようならお知らせください。",
        )
    update_b_history(b_history, results, groups, today)
    return build_entries(results, groups, a_today, today)


if __name__ == "__main__":
    main()
