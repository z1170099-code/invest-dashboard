"""分析結果からJinja2テンプレートを使って docs/index.html を生成する。"""

import datetime as dt
import hashlib
import json
import re
import logging
from pathlib import Path
from zoneinfo import ZoneInfo

from jinja2 import Environment, FileSystemLoader

from analyze import holding_account, profit_taking_applies
from buy_guard import PICK_MAX_SCORE, PICK_MAX_VOLATILITY_PCT
from buy_guard import REASON_LABELS as GUARD_REASON_LABELS
from sell_once import describe as describe_sell_once
from trade_rules import describe as describe_trade_rules

logger = logging.getLogger(__name__)

_JST = ZoneInfo("Asia/Tokyo")

_STATUS_MAP = {
    "買い候補": {"key": "good", "icon": "▲"},
    "様子見": {"key": "warning", "icon": "●"},
    "売り候補": {"key": "critical", "icon": "▼"},
    "分析失敗": {"key": "muted", "icon": "×"},
}

_HOLDING_STATUS_MAP = {
    "保有継続": {"key": "good", "icon": "●"},
    "売却検討": {"key": "critical", "icon": "▼"},
    "分析失敗": {"key": "muted", "icon": "×"},
}

# NISA成長投資枠の上限（2024年からの新NISA制度）。
_NISA_ANNUAL_GROWTH_LIMIT = 2_400_000
_NISA_LIFETIME_GROWTH_LIMIT = 12_000_000

# NISAつみたて投資枠の年間上限、および成長投資枠と合算した生涯の総枠上限。
_NISA_ANNUAL_TSUMITATE_LIMIT = 1_200_000
_NISA_LIFETIME_TOTAL_LIMIT = 18_000_000


_CHART_WIDTH = 600
_CHART_HEIGHT = 140


def _fmt_price(value: float) -> str:
    return f"{value:,.0f}" if value >= 1000 else f"{value:,.2f}"


def _fmt_price_or_dash(value) -> str:
    return _fmt_price(value) if isinstance(value, (int, float)) else "—"


def _build_price_chart(
    price_stats: dict | None, purchase_price=None, purchase_date: str | None = None
) -> dict | None:
    """1年の株価推移チャート（SVG折れ線）の描画用データを作る。データ不足ならNone。

    保有銘柄では取得単価の水平線と購入日の縦線も描くため、取得単価が範囲外でも
    見えるように縦軸の範囲に含める。
    """
    history = (price_stats or {}).get("history_1y") or []
    if len(history) < 2:
        return None

    closes = [c for _, c in history]
    has_purchase = isinstance(purchase_price, (int, float)) and purchase_price > 0
    values = closes + ([purchase_price] if has_purchase else [])
    lo, hi = min(values), max(values)
    pad = (hi - lo) * 0.08 or abs(hi) * 0.05 or 1.0
    lo, hi = lo - pad, hi + pad

    def y(v: float) -> float:
        return round(_CHART_HEIGHT - (v - lo) / (hi - lo) * _CHART_HEIGHT, 2)

    last = len(history) - 1
    points = [[d, c, y(c)] for d, c in history]
    path = "M" + " L".join(f"{round(i / last * _CHART_WIDTH, 2)},{p[2]}" for i, p in enumerate(points))

    purchase_x_pct = None
    if purchase_date and history[0][0] <= str(purchase_date) <= history[-1][0]:
        index = next(i for i, (d, _) in enumerate(history) if d >= str(purchase_date))
        purchase_x_pct = round(index / last * 100, 2)

    return {
        "width": _CHART_WIDTH,
        "height": _CHART_HEIGHT,
        "path": path,
        "points_json": json.dumps(points, ensure_ascii=False),
        "start_date": history[0][0],
        "end_date": history[-1][0],
        "max_display": _fmt_price(max(closes)),
        "min_display": _fmt_price(min(closes)),
        "latest_display": _fmt_price(closes[-1]),
        "purchase_y": y(purchase_price) if has_purchase else None,
        "purchase_y_pct": round(y(purchase_price) / _CHART_HEIGHT * 100, 2) if has_purchase else None,
        "purchase_display": _fmt_price(purchase_price) if has_purchase else None,
        "purchase_x_pct": purchase_x_pct,
    }


def _fmt_pct(value) -> str:
    if not isinstance(value, (int, float)):
        return "—"
    arrow = "▲" if value > 0 else ("▼" if value < 0 else "―")
    return f"{arrow} {value:+.2f}%"


_SUBSCORE_LABELS = (("trend", "値動き"), ("news", "ニュース"), ("macro", "マクロ"))


def _build_subscores_display(subscores: dict | None) -> list[dict]:
    """最終スコアの内訳（値動き・ニュース・マクロ）を表示用に整える。無ければ空リスト。"""
    if not isinstance(subscores, dict):
        return []
    return [
        {"label": label, "display": f"{subscores[key]:+d}", "sign": "up" if subscores[key] > 0 else ("down" if subscores[key] < 0 else "")}
        for key, label in _SUBSCORE_LABELS
        if isinstance(subscores.get(key), int)
    ]


def _stale_note(result: dict) -> str | None:
    """今回の分析に失敗し、前回の判定を表示している銘柄の注記（例: 「10/27の判定」）。"""
    stale_date = result.get("stale_date")
    if not stale_date:
        return None
    try:
        d = dt.date.fromisoformat(stale_date)
    except ValueError:
        return "前回の判定"
    return f"{d.month}/{d.day}の判定"


def _build_key_metrics(price_stats: dict | None) -> list[dict]:
    """カードに出す主な指標（PER・PBR・配当利回り・次回決算）。証券アプリの銘柄詳細を参考にした。

    提供元（yfinance）の値には分割直後の予想PERなどの誤りが混じるため、ありえない値は出さない。
    """
    f = (price_stats or {}).get("fundamentals") or {}
    metrics = []

    def ok(value, lo, hi):
        return isinstance(value, (int, float)) and lo < value < hi

    per_key = "forwardPE" if ok(f.get("forwardPE"), 0, 1000) else "trailingPE"
    if ok(f.get(per_key), 0, 1000):
        label = "PER（予想）" if per_key == "forwardPE" else "PER（実績）"
        metrics.append({"label": label, "value": f"{f[per_key]:.1f}倍", "term": "term-per"})
    if ok(f.get("priceToBook"), 0, 100):
        metrics.append({"label": "PBR", "value": f"{f['priceToBook']:.2f}倍", "term": "term-pbr"})
    dividend = f.get("trailingAnnualDividendYield")
    if isinstance(dividend, (int, float)) and 0 <= dividend < 0.2:
        metrics.append({"label": "配当利回り", "value": f"{dividend * 100:.2f}%", "term": "term-haito"})
    payout = f.get("payoutRatio")
    if isinstance(payout, (int, float)) and 0 < payout < 3:
        metrics.append({"label": "配当性向", "value": f"{payout * 100:.0f}%", "term": "term-payout"})
    earnings = f.get("next_earnings_date")
    if earnings:
        try:
            day = dt.date.fromisoformat(str(earnings)[:10])
            metrics.append({"label": "次の決算", "value": f"{day.year}/{day.month}/{day.day}", "term": None})
        except ValueError:
            pass
    return metrics


def _streak_label(result: dict) -> str | None:
    """銘柄名の横に出す連続日数。買い候補・売り候補・売却検討が何日続いているか（2026-12-22〜）。初日は「初日」。"""
    days = result.get("streak_days")
    if not isinstance(days, int) or days < 1:
        return None
    return "初日" if days == 1 else f"{days}日連続"


def theme_tags_by_symbol(config: dict | None) -> dict[str, list[str]]:
    """theme_tags.yaml（テーマ → 銘柄）を、カードの表示で使う「銘柄 → テーマの一覧」に組み替える。"""
    tags: dict[str, list[str]] = {}
    for theme, symbols in ((config or {}).get("themes") or {}).items():
        for symbol in symbols or []:
            if theme not in tags.setdefault(symbol, []):
                tags[symbol].append(theme)
    return tags


def _build_view_model(result: dict, group: str = "") -> dict:
    price_stats = result.get("price_stats") or {}
    status = _STATUS_MAP.get(result.get("recommendation"), _STATUS_MAP["分析失敗"])
    score = result.get("score")
    nisa_eligible = result.get("nisa_growth_eligible")

    return {
        "symbol": result["symbol"],
        "anchor_id": f"ticker-{result['symbol']}",
        "name": result["name"],
        "market": result.get("market", ""),
        "theme": result.get("theme", ""),
        "group": group,
        "recommendation": result.get("recommendation", "分析失敗"),
        "streak_label": _streak_label(result),
        "horizon": result.get("horizon"),
        "status_key": status["key"],
        "status_icon": status["icon"],
        "score": score,
        "score_display": "—" if score is None else f"{score:+d}",
        "score_bar_pct": 0 if score is None else min(100, abs(score)),
        "subscores": _build_subscores_display(result.get("subscores")),
        "reasoning": result.get("reasoning", ""),
        "key_factors": result.get("key_factors") or [],
        "risks": result.get("risks", ""),
        "reflection": result.get("reflection", ""),
        "analysis_failed": result.get("analysis_failed", False),
        "stale_note": _stale_note(result),
        "reliability_note": result.get("reliability_note"),
        "guard_note": result.get("guard_note"),
        "guard_label": GUARD_REASON_LABELS.get((result.get("guard") or {}).get("reason")),
        "guarded_buy": (result.get("guard") or {}).get("ai_recommendation") == "買い候補",
        # 「厳選」の印（buy_guard.mark_picks、2026-12-17〜）。的中率の低い分野で様子見にした表示では付けない
        "is_pick": bool(result.get("pick")) and result.get("recommendation") == "買い候補",
        "volatility_60d": price_stats.get("volatility_60d_annual_pct"),
        "model": result.get("model"),
        "latest_close": price_stats.get("latest_close"),
        "latest_close_display": _fmt_price_or_dash(price_stats.get("latest_close")),
        "change_1d": _fmt_pct(price_stats.get("change_1d_pct")),
        "change_1w": _fmt_pct(price_stats.get("change_1w_pct")),
        "change_1m": _fmt_pct(price_stats.get("change_1m_pct")),
        "change_3m": _fmt_pct(price_stats.get("change_3m_pct")),
        "change_6m": _fmt_pct(price_stats.get("change_6m_pct")),
        "change_1y": _fmt_pct(price_stats.get("change_1y_pct")),
        "price_available": bool(price_stats),
        "chart": _build_price_chart(price_stats),
        "metrics": _build_key_metrics(price_stats),
        "news": result.get("news") or [],
        "nisa_tag": (
            "NISA成長投資枠 対象目安"
            if nisa_eligible
            else ("NISA成長投資枠 対象外の可能性" if nisa_eligible is False else None)
        ),
    }


def _next_record_month(months: list[int], today: dt.date) -> dt.date | None:
    """次に来る権利確定月の1日を返す（今月が権利確定月なら今月）。"""
    if not months:
        return None
    upcoming = sorted(m for m in months if m >= today.month)
    if upcoming:
        return dt.date(today.year, upcoming[0], 1)
    return dt.date(today.year + 1, min(months), 1)


# 「今後の予定」に出す期間（日）と件数
UPCOMING_WINDOW_DAYS = 60
UPCOMING_MAX_ITEMS = 10
_WEEKDAYS_JA = "月火水木金土日"


def _tse_closed(day: dt.date) -> bool:
    """東証の休場日の目安。土日・年末年始（12/31〜1/3）と、月末の権利日に関わる祝日（4/29、日曜なら振替の4/30）だけを見る。

    権利付き最終日は月末から数営業日さかのぼるだけなので、月末近くにある休場日だけ分かれば足りる。
    """
    if day.weekday() >= 5:
        return True
    if (day.month, day.day) in {(12, 31), (1, 1), (1, 2), (1, 3), (4, 29)}:
        return True
    return day.month == 4 and day.day == 30 and dt.date(day.year, 4, 29).weekday() == 6


def _prev_business_day(day: dt.date) -> dt.date:
    day -= dt.timedelta(days=1)
    while _tse_closed(day):
        day -= dt.timedelta(days=1)
    return day


def _record_dates(year: int, month: int) -> tuple[dt.date, dt.date]:
    """その月の権利確定日（月の最終営業日）と、権利付き最終日（その2営業日前）を返す。"""
    first_next = dt.date(year + (month == 12), month % 12 + 1, 1)
    record = _prev_business_day(first_next)
    last_day = _prev_business_day(_prev_business_day(record))
    return record, last_day


def _fmt_md(day: dt.date) -> str:
    return f"{day.month}/{day.day}({_WEEKDAYS_JA[day.weekday()]})"


def _build_upcoming_events(
    yutai_results: list[dict], portfolio_results: list[dict], today: dt.date
) -> list[dict]:
    """ホームの「今後の予定」。優待の権利付き最終日、保有銘柄の決算発表日と売却期限を日付順に並べる（証券アプリの権利・決算カレンダーを参考）。"""
    end = today + dt.timedelta(days=UPCOMING_WINDOW_DAYS)
    events = []
    for r in yutai_results:
        months = (r.get("yutai") or {}).get("months") or []
        for year in (today.year, today.year + 1):
            for month in months:
                record, last_day = _record_dates(year, month)
                if today <= last_day <= end:
                    events.append({
                        "date": last_day,
                        "kind": "優待",
                        "title": f"{r['name']}の権利付き最終日",
                        "note": f"この日の取引終了までに100株以上を買うと、{month}月末（{record.month}/{record.day}）の優待の対象",
                        "symbol": r["symbol"],
                        "anchor": f"ticker-{r['symbol']}",
                    })
    # 決算発表日は yfinance の予定日（fetch_prices.fetch_fundamentals）。同じ銘柄を何回かに分けて買っていても1件にする
    seen_earnings = set()
    for r in portfolio_results:
        raw = ((r.get("price_stats") or {}).get("fundamentals") or {}).get("next_earnings_date")
        if not raw or r["symbol"] in seen_earnings:
            continue
        try:
            day = dt.date.fromisoformat(str(raw)[:10])
        except ValueError:
            continue
        if today <= day <= end:
            seen_earnings.add(r["symbol"])
            events.append({
                "date": day,
                "kind": "決算",
                "title": f"{r['name']}の決算発表（予定）",
                "note": "決算の前後は株価が大きく動きやすい日です。日付は予定で、変わることがあります",
                "symbol": r["symbol"],
                "anchor": f"holding-{r['symbol']}-{r.get('purchase_date')}",
            })
    for r in portfolio_results:
        state = r.get("sell_once_state") or {}
        if state.get("status") == "signaled" or not state.get("deadline"):
            continue
        deadline = dt.date.fromisoformat(state["deadline"])
        if today <= deadline <= end:
            events.append({
                "date": deadline,
                "kind": "売却期限",
                "title": f"{r['name']}の売却期限",
                "note": "この日までの値上がりの見込みで「売却の合図」を判定しています",
                "symbol": r["symbol"],
                "anchor": None,
            })
    events.sort(key=lambda e: (e["date"], e["title"]))
    for e in events:
        days = (e["date"] - today).days
        e["date_display"] = _fmt_md(e["date"])
        e["days_left_display"] = "今日" if days == 0 else f"あと{days}日"
        e["soon"] = days <= 7
        e["date"] = e["date"].isoformat()
    return events[:UPCOMING_MAX_ITEMS]


_MARKET_BUY_TIPS = {
    "up": "相場全体は上昇基調です。上がっている時期でも、買う日を2〜3回に分けると、高値でまとめて買うことを避けられます。",
    "down": "相場全体が下落基調です。スコアの高い銘柄もつられて下がりやすいので、急いで買わず、1回の金額を小さくして回数を分けましょう。",
    "mixed": "相場全体の方向がはっきりしない時期です。値動きが荒くなりやすいので、一度に買わず、何回かに分けるのが無難です。",
}


def _build_buy_guide(trade_rules: dict | None, market_state: dict | None, buy_count: int) -> dict:
    """「買い方ガイド」に差し込む、その日の相場と自分の売買の決まりに合わせた値。"""
    tip = _MARKET_BUY_TIPS.get((market_state or {}).get("overall"))
    rules = None
    if trade_rules:
        fraction = trade_rules.get("take_profit_fraction") or 1.0
        trail = trade_rules.get("take_profit_trail_pct") or 0
        take_profit = f"+{trade_rules['take_profit_pct']:g}%" + (
            f"を超えたあと、買ってからの最高値から−{trail:g}%下がったら" if trail else "上がったら"
        )
        rules = {
            "stop_loss": f"−{trade_rules['stop_loss_pct']:g}%",
            "take_profit": take_profit,
            "fraction": "全部" if fraction >= 1 else f"{fraction * 100:g}%",
        }
    return {"market_tip": tip, "rules": rules, "buy_count": buy_count}


def _build_yutai_info(result: dict, budget_jpy: float | None, today: dt.date) -> dict:
    """株主優待銘柄のカードに出す情報（最低投資金額・優待利回り・1年の値幅での位置など）を作る。"""
    yutai = result.get("yutai") or {}
    price_stats = result.get("price_stats") or {}
    latest = price_stats.get("latest_close")
    shares = yutai.get("shares") or 100

    min_investment = latest * shares if isinstance(latest, (int, float)) else None
    annual_value = yutai.get("annual_value_jpy")
    yield_pct = (
        round(annual_value / min_investment * 100, 2)
        if isinstance(annual_value, (int, float)) and min_investment
        else None
    )

    # 1年の値幅（最安値=0%、最高値=100%）の中で、現在の株価がどのあたりにあるか
    closes = [c for _, c in price_stats.get("history_1y") or []]
    range_position_pct = None
    if len(closes) >= 2 and isinstance(latest, (int, float)) and max(closes) > min(closes):
        lo, hi = min(closes), max(closes)
        range_position_pct = round(min(100.0, max(0.0, (latest - lo) / (hi - lo) * 100)), 1)
    if range_position_pct is None:
        range_label = None
    elif range_position_pct <= 33:
        range_label = "安値圏"
    elif range_position_pct >= 67:
        range_label = "高値圏"
    else:
        range_label = "中間"

    next_record = _next_record_month(yutai.get("months") or [], today)
    return {
        "content": yutai.get("content", ""),
        "shares": shares,
        "months_display": "・".join(f"{m}月" for m in yutai.get("months") or []),
        "next_record_display": f"{next_record.year}年{next_record.month}月末" if next_record else None,
        "next_record_is_this_month": bool(next_record and next_record.month == today.month and next_record.year == today.year),
        "min_investment": min_investment,
        "min_investment_display": f"約{min_investment:,.0f}円" if min_investment else "—",
        "within_budget": None if min_investment is None or not budget_jpy else min_investment <= budget_jpy,
        "yield_display": f"{yield_pct:.2f}%" if yield_pct is not None else None,
        "range_position_pct": range_position_pct,
        "range_label": range_label,
        "link": yutai.get("link"),
        "source": yutai.get("source"),
    }


def _build_yutai_view(results: list[dict], budget_jpy: float | None, today: dt.date) -> list[dict]:
    views = []
    for r in _sort_by_score(results):
        view = _build_view_model(r, group="株主優待")
        view["yutai"] = _build_yutai_info(r, budget_jpy, today)
        views.append(view)
    return views


def _dividend_yield(result: dict) -> float | None:
    value = (((result.get("price_stats") or {}).get("fundamentals") or {}).get("trailingAnnualDividendYield"))
    return value if isinstance(value, (int, float)) and 0 <= value < 0.2 else None


def _build_dividend_view(results: list[dict]) -> list[dict]:
    """高配当株のカード。配当利回りの高い順に並べ（無い銘柄は最後）、配当の方針を添える。"""
    views = []
    for r in sorted(results, key=lambda r: -(_dividend_yield(r) if _dividend_yield(r) is not None else -1)):
        view = _build_view_model(r, group="高配当株")
        dividend = r.get("dividend") or {}
        y = _dividend_yield(r)
        view["dividend"] = {
            "policy": dividend.get("policy"),
            "source": dividend.get("source"),
            "yield_display": f"利回り{y * 100:.2f}%" if y is not None else None,
        }
        views.append(view)
    return views


def _build_sector_view(sector_results: list[dict], member_results: list[dict]) -> list[dict]:
    """業種別ETFのカードに、その業種の代表銘柄の判定（スコア順）と、業種内の注目銘柄を添える。

    注目銘柄は「買い候補」のうちスコアが最も高い銘柄。買い候補が無い業種では付けない。
    """
    lookup = {r["symbol"]: r for r in member_results}
    views = []
    for r in _sort_by_score(sector_results):
        view = _build_view_model(r, group="業種別ETF")
        members = [lookup[m["symbol"]] for m in r.get("members") or [] if m.get("symbol") in lookup]
        view["members"] = [_build_view_model(m, group="業種内の代表銘柄") for m in _sort_by_score(members)]
        top = view["members"][0] if view["members"] else None
        view["top_member"] = top if top and top["recommendation"] == "買い候補" else None
        views.append(view)
    return views


def _apply_low_reliability(results: list[dict], low_themes: dict[str, dict]) -> list[dict]:
    """的中率が低い分野の買い候補・売り候補を、表示上だけ様子見に置き換えたコピーを返す。

    外れやすい判定を売買サマリーなどに載せないため。元の結果（的中率の記録・履歴に使う）は変えない。
    """
    adjusted = []
    for r in results:
        info = low_themes.get(r.get("theme"))
        if info and r.get("recommendation") in ("買い候補", "売り候補"):
            score = r.get("score")
            r = {
                **r,
                "recommendation": "様子見",
                "reliability_note": (
                    f"「{r['theme']}」はAIの的中率が{info['accuracy_pct']:.0f}%（{info['sample_size']}件）と低いため、"
                    f"様子見として表示しています（AIの判定: {r['recommendation']}"
                    + (f" {score:+d}" if isinstance(score, int) else "")
                    + "）"
                ),
            }
        adjusted.append(r)
    return adjusted


def _build_tsumitate_fund_view(results: list[dict]) -> list[dict]:
    """つみたて投資枠の指数（値動きはETFで代用。nav_fund のものは投資信託の基準価額）をスコア順に並べ、連動指数・ファンド例を添える。

    frame は買えるNISAの枠。金のように成長投資枠でしか買えないものは、カードにその旨を出す。
    """
    views = []
    for r in _sort_by_score(results):
        view = _build_view_model(r, group="つみたて投資枠")
        info = r.get("tsumitate") or {}
        view["tsumitate"] = {
            "index": info.get("index", ""),
            "proxy": info.get("proxy", ""),
            "nav_fund": info.get("nav_fund", ""),
            "example_funds": info.get("example_funds") or [],
            "frame": info.get("nisa_frame") or "つみたて投資枠",
        }
        views.append(view)
    return views


def _build_summary_sources(
    watchlist_view: list[dict],
    candidate_view: list[dict],
    yutai_view: list[dict],
    sector_member_results: list[dict],
    dividend_view: list[dict] | None = None,
) -> list[dict]:
    """売買サマリーに載せる銘柄。業種別ETFは業種の物差しなので載せない。

    業種内の代表銘柄のうち、ほかのリストに無く追加で分析した銘柄は、業種カードの中の
    カード（id="member-…"）へ飛ぶようにする。同じ銘柄が重複しないよう最初の1件だけ残す。
    """
    members = [
        {**_build_view_model(r, group=f"業種代表（{r.get('theme') or '業種'}）"), "anchor_id": f"member-{r['symbol']}"}
        for r in sector_member_results
    ]
    seen, combined = set(), []
    for v in watchlist_view + candidate_view + yutai_view + (dividend_view or []) + members:
        # 暗号資産は、スコアに関係なく大きく下がっていて判定が役に立っていなかったため載せない（2026-11-16）。
        if v["symbol"] in seen or v["market"] == "暗号資産":
            continue
        seen.add(v["symbol"])
        combined.append(v)
    return combined


def _build_holding_view_model(result: dict) -> dict:
    price_stats = result.get("price_stats") or {}
    status = _HOLDING_STATUS_MAP.get(result.get("recommendation"), _HOLDING_STATUS_MAP["分析失敗"])
    gain_loss_pct = result.get("gain_loss_pct")
    latest_close = price_stats.get("latest_close") or result.get("latest_close")

    return {
        "symbol": result["symbol"],
        "name": result["name"],
        "market": result.get("market", ""),
        "account": holding_account(result),
        "account_type": result.get("account_type") or "NISA",
        "recommendation": result.get("recommendation", "分析失敗"),
        "streak_label": _streak_label(result),
        "status_key": status["key"],
        "status_icon": status["icon"],
        "reasoning": result.get("reasoning", ""),
        "key_factors": result.get("key_factors") or [],
        "risks": result.get("risks", ""),
        "reflection": result.get("reflection", ""),
        "analysis_failed": result.get("analysis_failed", False),
        "stale_note": _stale_note(result),
        "model": result.get("model"),
        "purchase_date": result.get("purchase_date"),
        "purchase_price": result.get("purchase_price"),
        "purchase_price_display": _fmt_price_or_dash(result.get("purchase_price")),
        "latest_close": latest_close,
        "latest_close_display": _fmt_price_or_dash(latest_close),
        "holding_days": result.get("holding_days"),
        # 投資信託は価格が「1万口あたりの基準価額」なので、ラベルを変えて評価額も出す
        "is_fund": bool(result.get("units")),
        "units_display": f"{result['units']:,}口" if result.get("units") else None,
        "market_value_display": (
            f"{result['market_value_jpy']:,.0f}円"
            if isinstance(result.get("market_value_jpy"), (int, float)) else None
        ),
        "sell_once": describe_sell_once(result.get("sell_once_state")),
        "trade_rules": describe_trade_rules(result.get("trade_rule_state"), result["symbol"]),
        "gain_loss_pct": gain_loss_pct,
        "gain_loss_display": _fmt_pct(gain_loss_pct),
        "gain_class": (
            "gain-up" if (gain_loss_pct or 0) > 0 else ("gain-down" if (gain_loss_pct or 0) < 0 else "")
        ),
        "change_1d": _fmt_pct(price_stats.get("change_1d_pct")),
        "change_1w": _fmt_pct(price_stats.get("change_1w_pct")),
        "change_1m": _fmt_pct(price_stats.get("change_1m_pct")),
        "change_3m": _fmt_pct(price_stats.get("change_3m_pct")),
        "change_6m": _fmt_pct(price_stats.get("change_6m_pct")),
        "change_1y": _fmt_pct(price_stats.get("change_1y_pct")),
        "price_available": bool(price_stats),
        "chart": _build_price_chart(price_stats, result.get("purchase_price"), result.get("purchase_date")),
        "metrics": _build_key_metrics(price_stats),
        "news": result.get("news") or [],
    }


def _group_holdings_by_account(
    holding_view: list[dict], portfolio_results: list[dict], profit_taking: dict | None
) -> list[dict]:
    """保有銘柄を口座（証券会社）ごとの枠に分ける。枠の順番は portfolio.yaml に最初に出てくる順。"""
    order = []
    for r in portfolio_results:
        account = holding_account(r)
        if account not in order:
            order.append(account)
    groups = []
    for account in order:
        items = [h for h in holding_view if h["account"] == account]
        groups.append({
            "account": account,
            "holdings": items,
            "sell_count": sum(1 for h in items if h["recommendation"] == "売却検討"),
            "profit_taking": profit_taking if profit_taking_applies(profit_taking, {"account": account}) else None,
        })
    return groups


def _sort_holdings(results: list[dict]) -> list[dict]:
    # 「売却検討」と、1回だけの売却合図・売買の決まりの合図が出た銘柄を優先的に上位表示し、
    # 同じ推奨内では含み損が大きい順に並べる
    def key(r):
        signaled = (r.get("sell_once_state") or {}).get("status") == "signaled" or bool(
            (r.get("trade_rule_state") or {}).get("signals")
        )
        needs_action = not signaled and r["recommendation"] != "売却検討"
        gain = r["gain_loss_pct"] if r["gain_loss_pct"] is not None else 0
        return (needs_action, gain)

    return sorted(results, key=key)


def _sort_by_score(results: list[dict]) -> list[dict]:
    # スコアが高い順（分析失敗はNoneなので最後に回す）にソート
    return sorted(
        results,
        key=lambda r: (r.get("score") is None, -(r.get("score") or 0)),
    )


def _build_theme_allocation(portfolio_results: list[dict]) -> tuple[list[dict], int]:
    """保有銘柄をテーマ別に集計する。amount_invested_jpyが未入力の銘柄は集計から除外する。"""
    totals: dict[str, float] = {}
    excluded_count = 0
    for r in portfolio_results:
        amount = r.get("amount_invested_jpy")
        if not isinstance(amount, (int, float)):
            excluded_count += 1
            continue
        theme = r.get("theme") or "未分類"
        totals[theme] = totals.get(theme, 0) + amount

    grand_total = sum(totals.values())
    if grand_total <= 0:
        return [], excluded_count

    allocation = [
        {"theme": theme, "amount": amount, "pct": amount / grand_total * 100}
        for theme, amount in totals.items()
    ]
    allocation.sort(key=lambda a: -a["amount"])
    return allocation, excluded_count


THEME_SPLIT_MIN_SAMPLE = 10
THEME_SPLIT_MAX_ROWS = 12


def _build_theme_split(accuracy_summary: dict | None) -> list[dict]:
    """的中率の欄の「分野ごとの成績を、業種全体の動きと銘柄選びに分けたもの」の行（2026-12-02〜）。

    分野と判定の種類の組ごとに、業種全体の物差しと比べられた判定が THEME_SPLIT_MIN_SAMPLE 件以上あるものを、
    件数の多い順に並べる（track_record._sector_rows）。
    """
    rows = []
    for theme_row in (accuracy_summary or {}).get("recent_theme_breakdown") or []:
        for r in theme_row.get("sector_by_recommendation") or []:
            if r["sample_size"] >= THEME_SPLIT_MIN_SAMPLE and r.get("avg_excess_pct") is not None:
                rows.append({**r, "theme": theme_row["theme"]})
    rows.sort(key=lambda r: -r["sample_size"])
    return rows[:THEME_SPLIT_MAX_ROWS]


def _build_portfolio_total(portfolio_results: list[dict]) -> dict | None:
    """ページの一番上に出す、保有銘柄全体の評価額の目安と含み損益。

    投資額（amount_invested_jpy）と含み損益率の両方がある銘柄だけを足す。評価額は、投資信託は
    口数×基準価額、個別株は投資額×(1+含み損益率)。米国株の含み損益率はドル建てなので、
    為替の変化は入らない目安になる。足せる銘柄が1つも無ければNone。
    """
    invested = value = 0.0
    count = excluded = 0
    has_us = False
    for r in portfolio_results:
        amount = r.get("amount_invested_jpy")
        gain_pct = r.get("gain_loss_pct")
        if not isinstance(amount, (int, float)) or not isinstance(gain_pct, (int, float)):
            excluded += 1
            continue
        market_value = r.get("market_value_jpy")
        value += market_value if isinstance(market_value, (int, float)) else amount * (1 + gain_pct / 100)
        invested += amount
        count += 1
        has_us = has_us or (r.get("market") == "US" and not isinstance(market_value, (int, float)))
    if not count or invested <= 0:
        return None
    gain = value - invested
    return {
        "value_display": f"{value:,.0f}",
        "invested_display": f"{invested:,.0f}",
        "gain_display": f"{gain:+,.0f}",
        "gain_pct_display": f"{gain / invested * 100:+.2f}%",
        "sign": "up" if round(gain) > 0 else ("down" if round(gain) < 0 else "flat"),
        "count": count,
        "excluded": excluded,
        "has_us": has_us,
    }


def _is_nisa_holding(result: dict) -> bool:
    """account_type が未入力または "NISA" の保有銘柄をNISA口座での購入とみなす。"""
    return (result.get("account_type") or "NISA") == "NISA"


def _build_nisa_usage(portfolio_results: list[dict]) -> dict | None:
    """NISA成長投資枠の使用状況を集計する。

    このアプリに登録された購入（account_typeが未入力またはNISAの銘柄はNISA成長投資枠で
    購入している前提）のみを対象とした概算であり、証券会社側の正式な消化額とは異なる場合がある。
    特定口座などNISA以外の口座の銘柄は数えない。amount_invested_jpyが未入力の銘柄は集計から除外する。
    """
    current_year = dt.datetime.now(tz=_JST).year
    annual_used = 0.0
    lifetime_used = 0.0
    excluded_count = 0

    for r in portfolio_results:
        if not _is_nisa_holding(r):
            continue
        amount = r.get("amount_invested_jpy")
        if not isinstance(amount, (int, float)):
            excluded_count += 1
            continue
        lifetime_used += amount
        purchase_date = r.get("purchase_date")
        if isinstance(purchase_date, str) and purchase_date[:4] == str(current_year):
            annual_used += amount

    if lifetime_used <= 0:
        return None

    return {
        "current_year": current_year,
        "annual_used": annual_used,
        "annual_limit": _NISA_ANNUAL_GROWTH_LIMIT,
        "annual_pct": min(100, annual_used / _NISA_ANNUAL_GROWTH_LIMIT * 100),
        "lifetime_used": lifetime_used,
        "lifetime_limit": _NISA_LIFETIME_GROWTH_LIMIT,
        "lifetime_pct": min(100, lifetime_used / _NISA_LIFETIME_GROWTH_LIMIT * 100),
        "excluded_count": excluded_count,
    }


def _parse_date(value) -> dt.date | None:
    if not value:
        return None
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError:
        return None


def _months_overlap(range_start: dt.date, range_end: dt.date, entry_start: dt.date, entry_end: dt.date) -> int:
    """[range_start, range_end]と[entry_start, entry_end]が重なる月数（両端の月を含む）を数える。"""
    lo = max(range_start, entry_start)
    hi = min(range_end, entry_end)
    if lo > hi:
        return 0
    return (hi.year - lo.year) * 12 + (hi.month - lo.month) + 1


def _build_tsumitate_usage(entries: list[dict], growth_lifetime_used: float) -> dict:
    """つみたて投資枠の使用状況（年間・生涯）と、年内に年間枠を使い切るための月額目安を計算する。

    config/nisa_tsumitate.yamlの積立設定（開始日・月額）から概算する。証券会社側の
    正式な消化額とは異なる場合がある。まだ積立を始めていない場合（entriesが空）でも、
    月額目安は「0円から始めた場合の目安」として意味があるため、Noneは返さず常に計算する。
    """
    today = dt.datetime.now(tz=_JST).date()
    year_start = dt.date(today.year, 1, 1)

    annual_used = 0.0
    lifetime_used = 0.0
    excluded_count = 0

    for e in entries:
        amount = e.get("monthly_amount_jpy")
        start = _parse_date(e.get("start_date"))
        if not isinstance(amount, (int, float)) or start is None:
            excluded_count += 1
            continue
        end = _parse_date(e.get("end_date")) or today

        lifetime_used += _months_overlap(start, today, start, end) * amount
        annual_used += _months_overlap(year_start, today, start, end) * amount

    remaining_annual = max(0.0, _NISA_ANNUAL_TSUMITATE_LIMIT - annual_used)
    months_remaining = 12 - today.month + 1  # 今月を含めた年末までの残り月数
    suggested_monthly = (remaining_annual / months_remaining) if months_remaining > 0 else None

    combined_lifetime_used = lifetime_used + growth_lifetime_used

    return {
        "current_year": today.year,
        "annual_used": annual_used,
        "annual_limit": _NISA_ANNUAL_TSUMITATE_LIMIT,
        "annual_pct": min(100, annual_used / _NISA_ANNUAL_TSUMITATE_LIMIT * 100),
        "lifetime_used": lifetime_used,
        "combined_lifetime_used": combined_lifetime_used,
        "combined_lifetime_limit": _NISA_LIFETIME_TOTAL_LIMIT,
        "combined_lifetime_pct": min(100, combined_lifetime_used / _NISA_LIFETIME_TOTAL_LIMIT * 100),
        "months_remaining_this_year": max(0, months_remaining),
        "remaining_annual": remaining_annual,
        "suggested_monthly_to_fill_annual": suggested_monthly,
        "has_entries": bool(entries),
        "excluded_count": excluded_count,
    }


# 売買サマリーには、スコアの絶対値がこの値以上の銘柄を、期間・売買ごとに上位この件数までだけ載せる。
# 全銘柄を載せると数十件になり、どれが有力か分からなくなるため。ほかの銘柄は各セクションで見られる。
# 3観点の加重平均でスコアを出すようになり（2026-10-27〜）、値の幅が±40程度に収まるため20にしている。
SUMMARY_MIN_ABS_SCORE = 20
# 2026-11-16 に判定する銘柄を約3倍にしたため、買いの上限を10から20にした（高スコアの銘柄をサマリーで多く見たいため）。
SUMMARY_MAX_BUY_ITEMS = 20
SUMMARY_MAX_SELL_ITEMS = 5
# 同じ業種（テーマ）から載せる上限（2026-12-02〜）。11/16 以降、買い候補が値動きの穏やかな業種に固まり、
# 11月半ばの急落からの戻りでそろって指数に負けたため、サマリーが1つの業種に偏らないようにする。
SUMMARY_MAX_PER_THEME = 3


def _take_spread(items: list[dict], limit: int) -> list[dict]:
    """スコア順の items から、同じテーマは SUMMARY_MAX_PER_THEME 件までにして limit 件を選ぶ。テーマの無い銘柄は数えない。"""
    taken, per_theme = [], {}
    for t in items:
        theme = t.get("theme")
        if theme and per_theme.get(theme, 0) >= SUMMARY_MAX_PER_THEME:
            continue
        if theme:
            per_theme[theme] = per_theme.get(theme, 0) + 1
        taken.append(t)
        if len(taken) >= limit:
            break
    return taken


def _build_summary(combined: list[dict]) -> tuple[list[dict], list[dict]]:
    buy_list = sorted(
        (t for t in combined if t["recommendation"] == "買い候補" and (t["score"] or 0) >= SUMMARY_MIN_ABS_SCORE),
        key=lambda t: -(t["score"] or 0),
    )
    sell_list = sorted(
        (t for t in combined if t["recommendation"] == "売り候補" and (t["score"] or 0) <= -SUMMARY_MIN_ABS_SCORE),
        key=lambda t: (t["score"] or 0),
    )
    return _take_spread(buy_list, SUMMARY_MAX_BUY_ITEMS), _take_spread(sell_list, SUMMARY_MAX_SELL_ITEMS)


# 「値動きが荒いため様子見にした銘柄」の欄（2026-12-15〜、ユーザーの指定）。AIの判定は買い候補でスコアが
# この値以上なのに、直近3か月の値動きの荒さ（年率）が buy_guard の基準以上で様子見に下げた銘柄。
# 様子見に下げた理由が「業種の代表銘柄」など別のものでも、値動きが荒ければ載せる。
VOLATILE_WAIT_MIN_SCORE = 25
VOLATILE_WAIT_MAX_ITEMS = 30


def _build_volatile_wait(combined: list[dict]) -> list[dict]:
    from buy_guard import VOLATILE_60D_ANNUAL_PCT

    items = [
        t for t in combined
        if t.get("guarded_buy") and t["recommendation"] == "様子見"
        and isinstance(t.get("score"), int) and t["score"] >= VOLATILE_WAIT_MIN_SCORE
        and isinstance(t.get("volatility_60d"), (int, float)) and t["volatility_60d"] >= VOLATILE_60D_ANNUAL_PCT
    ]
    return sorted(items, key=lambda t: -t["score"])[:VOLATILE_WAIT_MAX_ITEMS]


SCORE_TOP_COUNT = 10


def _build_score_top(combined: list[dict]) -> list[dict]:
    """判定（買い候補・様子見など）や期間に関係なく、スコアの高い順に並べた上位（combined は銘柄の重複なし）。"""
    scored = [t for t in combined if isinstance(t.get("score"), int)]
    return sorted(scored, key=lambda t: -t["score"])[:SCORE_TOP_COUNT]


def _build_picks(combined: list[dict]) -> list[dict]:
    """「厳選」の印の付いた買い候補（2026-12-17〜）を、スコアの高い順に並べる（combined は銘柄の重複なし）。"""
    return sorted((t for t in combined if t.get("is_pick")), key=lambda t: -(t.get("score") or 0))


def _build_summary_by_horizon(combined: list[dict]) -> list[dict]:
    """売買サマリーを中長期・短期に分ける。

    horizonが無い判定（導入前の記録や分析失敗）は、それまでのプロンプトが
    中長期トレンドを主軸にしていたため中長期側に入れる。
    """
    short = [t for t in combined if t.get("horizon") == "短期"]
    long = [t for t in combined if t.get("horizon") != "短期"]
    sections = []
    for key, label, note, items in (
        ("long", "中長期（半年〜1年以上）", "時間をかけて効いてくる業績・テーマ・中長期トレンドに基づく判定", long),
        ("short", "短期（1〜3ヶ月）", "決算・イベント・直近のニュースや値動きに基づく判定。値動きが大きくなりやすい点に注意", short),
    ):
        buy, sell = _build_summary(items)
        sections.append({"key": key, "label": label, "note": note, "buy": buy, "sell": sell})
    return sections


# ページを軽くする（2026-12-10〜）。ページ全体（約5MB）のうち約3.8MBが、業種別の欄の中の代表銘柄（約300件）の
# カードだった。カードの見出し（名前・値段・判定・理由の1文）はページに残し、開いたときに見る中身（チャート・
# ニュース・判定の詳しい理由など）だけを別のファイルに分け、カードを開いたときに読み込む（report.html.jinja の JS）。
LAZY_BODIES_FILE = "member-bodies.json"
_LAZY_CARD = re.compile(r'<details class="card[^"]*" id="(member-[^"]+)"')
_BODY_OPEN = '<div class="card-body">'
_DIV_TAG = re.compile(r"<(/?)div\b")


def split_lazy_bodies(html: str) -> tuple[str, dict[str, str]]:
    """業種の代表銘柄のカード（id が member- で始まる）の中身を取り出し、空の入れ物に置きかえる。"""
    bodies: dict[str, str] = {}
    out, pos = [], 0
    for m in _LAZY_CARD.finditer(html):
        if m.start() < pos:
            continue
        start = html.find(_BODY_OPEN, html.find("</summary>", m.end()))
        if start == -1:
            continue
        depth, end = 0, None
        for tag in _DIV_TAG.finditer(html, start):
            depth += -1 if tag.group(1) else 1
            if depth == 0:
                end = html.index(">", tag.end()) + 1
                break
        if end is None:
            continue
        bodies[m.group(1)] = html[start + len(_BODY_OPEN):end - len("</div>")]
        out.append(html[pos:start])
        out.append('<div class="card-body" data-lazy-body><p class="lazy-note">開くと詳しい内容を読み込みます…</p></div>')
        pos = end
    out.append(html[pos:])
    return "".join(out), bodies


def generate_report(
    watchlist_results: list[dict],
    candidate_results: list[dict],
    portfolio_results: list[dict],
    macro_news: list[dict],
    accuracy_summary: dict,
    templates_dir: Path,
    output_path: Path,
    tsumitate_entries: list[dict] | None = None,
    profit_taking: dict | None = None,
    yutai_results: list[dict] | None = None,
    yutai_config: dict | None = None,
    sector_results: list[dict] | None = None,
    sector_member_results: list[dict] | None = None,
    tsumitate_fund_results: list[dict] | None = None,
    market_state: dict | None = None,
    group_performance: list[dict] | None = None,
    nikkei: dict | None = None,
    trade_rules: dict | None = None,
    dividend_results: list[dict] | None = None,
    dividend_config: dict | None = None,
    theme_tags: dict[str, list[str]] | None = None,
) -> None:
    low_themes = (accuracy_summary or {}).get("low_reliability_themes") or {}
    watchlist_results = _apply_low_reliability(watchlist_results, low_themes)
    candidate_results = _apply_low_reliability(candidate_results, low_themes)
    yutai_results = _apply_low_reliability(yutai_results or [], low_themes)
    sector_results = _apply_low_reliability(sector_results or [], low_themes)
    sector_member_results = _apply_low_reliability(sector_member_results or [], low_themes)
    tsumitate_fund_results = _apply_low_reliability(tsumitate_fund_results or [], low_themes)
    dividend_results = _apply_low_reliability(dividend_results or [], low_themes)
    dividend_view = _build_dividend_view(dividend_results)
    watchlist_view = [
        _build_view_model(r, group="ウォッチリスト") for r in _sort_by_score(watchlist_results)
    ]
    candidate_view = [
        _build_view_model(r, group="ハイリスク候補") for r in _sort_by_score(candidate_results)
    ]
    holding_view = [
        _build_holding_view_model(r) for r in _sort_holdings(portfolio_results)
    ]
    holding_groups = _group_holdings_by_account(holding_view, portfolio_results, profit_taking)
    now = dt.datetime.now(tz=_JST)
    generated_at = now.strftime("%Y年%m月%d日 %H:%M (JST)")
    yutai_config = yutai_config or {}
    yutai_budget = yutai_config.get("max_min_investment_jpy")
    yutai_view = _build_yutai_view(yutai_results or [], yutai_budget, now.date())
    summary_sources = _build_summary_sources(
        watchlist_view, candidate_view, yutai_view, sector_member_results or [], dividend_view
    )
    summary_sections = _build_summary_by_horizon(summary_sources)
    volatile_wait = _build_volatile_wait(summary_sources)
    picks = _build_picks(summary_sources)
    score_top = _build_score_top(summary_sources)
    theme_allocation, theme_allocation_excluded_count = _build_theme_allocation(portfolio_results)
    nisa_usage = _build_nisa_usage(portfolio_results)
    tsumitate_usage = _build_tsumitate_usage(
        tsumitate_entries or [], nisa_usage["lifetime_used"] if nisa_usage else 0.0
    )

    # 暗号資産（現物）は株式と資産クラスが異なるため、専用セクションに分けて表示する。
    crypto_view = [v for v in candidate_view if v["market"] == "暗号資産"]
    candidate_view = [v for v in candidate_view if v["market"] != "暗号資産"]

    env = Environment(loader=FileSystemLoader(str(templates_dir)), autoescape=True)
    template = env.get_template("report.html.jinja")

    # 代表銘柄の判定は、ほかのリスト（保有銘柄を除く）の判定を使い回し、無い銘柄は追加分析の結果を使う
    sector_view = _build_sector_view(
        sector_results or [],
        watchlist_results + candidate_results + (yutai_results or []) + dividend_results + (sector_member_results or []),
    )

    html = template.render(
        tickers=watchlist_view,
        candidates=candidate_view,
        crypto=crypto_view,
        holdings=holding_view,
        holding_groups=holding_groups,
        # 2026-12-05: ユーザーの希望で、ホームの「保有資産の評価額（目安）」を一旦出さない。
        # 戻すときは _build_portfolio_total(portfolio_results) を渡す。
        portfolio_total=None,
        sell_once_holdings=[h for h in holding_view if h["sell_once"]],
        sell_once_any_signal=any(h["sell_once"]["signaled"] for h in holding_view if h["sell_once"]),
        trade_rule_holdings=[h for h in holding_view if h["trade_rules"]],
        trade_rule_signaled=[h for h in holding_view if h["trade_rules"] and h["trade_rules"]["signaled"]],
        macro_news=macro_news,
        summary_sections=summary_sections,
        volatile_wait=volatile_wait,
        volatile_wait_min_score=VOLATILE_WAIT_MIN_SCORE,
        picks=picks,
        score_top=score_top,
        pick_max_volatility=PICK_MAX_VOLATILITY_PCT,
        pick_max_score=PICK_MAX_SCORE,
        market_state=market_state,
        group_performance=group_performance or [],
        summary_min_abs_score=SUMMARY_MIN_ABS_SCORE,
        summary_max_buy_items=SUMMARY_MAX_BUY_ITEMS,
        summary_max_sell_items=SUMMARY_MAX_SELL_ITEMS,
        summary_max_per_theme=SUMMARY_MAX_PER_THEME,
        theme_allocation=theme_allocation,
        theme_tags=theme_tags or {},
        theme_allocation_excluded_count=theme_allocation_excluded_count,
        nisa_usage=nisa_usage,
        tsumitate_usage=tsumitate_usage,
        profit_taking=profit_taking,
        yutai=yutai_view,
        dividend=dividend_view,
        dividend_checked_on=(dividend_config or {}).get("checked_on"),
        sectors=sector_view,
        tsumitate_funds=_build_tsumitate_fund_view(tsumitate_fund_results or []),
        yutai_budget_display=f"{yutai_budget:,.0f}円" if yutai_budget else None,
        yutai_checked_on=yutai_config.get("checked_on"),
        accuracy=accuracy_summary,
        theme_split=_build_theme_split(accuracy_summary),
        nikkei=nikkei,
        buy_guide=_build_buy_guide(
            trade_rules, market_state,
            sum(len(sec["buy"]) for sec in summary_sections),
        ),
        upcoming_events=_build_upcoming_events(yutai_results or [], portfolio_results, now.date()),
        upcoming_window_days=UPCOMING_WINDOW_DAYS,
        generated_at=generated_at,
        report_date=now.date().isoformat(),
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    html, bodies = split_lazy_bodies(html)
    bodies_json = json.dumps(bodies, ensure_ascii=False, separators=(",", ":"))
    version = hashlib.sha1(bodies_json.encode("utf-8")).hexdigest()[:12]
    html = html.replace("__LAZY_BODIES_VERSION__", version)
    (output_path.parent / LAZY_BODIES_FILE).write_text(bodies_json, encoding="utf-8")
    output_path.write_text(html, encoding="utf-8")
    logger.info("レポートを生成しました: %s（業種の代表銘柄%d件の詳細は %s に分けた）", output_path, len(bodies), LAZY_BODIES_FILE)
