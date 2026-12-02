"""ホームに出す日経平均株価（2026-12-03〜）。

ユーザーの「はじめのホームにその日の日経平均株価をみれるようにして」による。
朝9:30の更新（main.py）は取引が始まったあとに動くので、そのときの日経平均は取引中の値になる。
取引が終わったあと（15:45ごろ）に日経平均だけを取り直す軽い自動実行（update_market_quote.py、
.github/workflows/market-quote.yml。Gemini は使わない）も docs/market.json を書き、ページは開いたときに
market.json を読んで、埋め込んだ値より新しければ差し替える。その日の終値が夕方には見られるようにするため。
"""

import datetime as dt
import json
from pathlib import Path
from zoneinfo import ZoneInfo

JST = ZoneInfo("Asia/Tokyo")
NIKKEI = "^N225"
# 東証の取引が終わる時刻（2024-11-05 から15:30）。これより前で当日の値があれば取引中とする。
MARKET_CLOSE_JST = dt.time(15, 30)
# 小さなチャートに使う日数（約1か月の営業日）
SPARK_DAYS = 22
# 最新の値を見るためのリンク（Yahoo!ファイナンスの日経平均のページ）
QUOTE_URL = "https://finance.yahoo.co.jp/quote/998407.O"


def nikkei_quote(daily_closes: dict[str, float] | None, now: dt.datetime) -> dict | None:
    """日々の終値（日付 → 値。取引中は当日の途中の値が最後に入る）から、ホームに出す値を作る。2日分無ければ None。

    now は値を取り込んだ時刻。当日の値があって取引終了前なら「取引中」、それ以外は「終値」とする。
    """
    if not daily_closes or len(daily_closes) < 2:
        return None
    items = sorted(daily_closes.items())
    (date, value), (_, prev) = items[-1], items[-2]
    now = now.astimezone(JST)
    intraday = date == now.date().isoformat() and now.time() < MARKET_CLOSE_JST
    return {
        "symbol": NIKKEI,
        "date": date,
        "value": round(value, 2),
        "prev_close": round(prev, 2),
        "change": round(value - prev, 2),
        "change_pct": round((value / prev - 1) * 100, 2) if prev else None,
        "status": "intraday" if intraday else "close",
        "as_of": now.isoformat(timespec="minutes"),
        "closes": [[d, round(v, 2)] for d, v in items[-SPARK_DAYS:]],
    }


def spark_path(closes: list, width: float = 100, height: float = 32) -> str:
    """終値の並びを、幅 width・高さ height の SVG の線（path の d）にする。上下に1ずつ余白をとる。"""
    values = [v for _, v in closes]
    if len(values) < 2:
        return ""
    low, high = min(values), max(values)
    step = width / (len(values) - 1)

    def y(v: float) -> float:
        # 値が全部同じなら、真ん中に水平の線を引く
        return height / 2 if high == low else 1 + (height - 2) * (1 - (v - low) / (high - low))

    points = [f"{i * step:.2f},{y(v):.2f}" for i, v in enumerate(values)]
    return "M" + " L".join(points)


def quote_view(quote: dict | None) -> dict | None:
    """ページに埋め込む表示用の値（ページを開いたあとに market.json で差し替えるときも、同じ形で出す）。"""
    if not quote:
        return None
    change = quote["change"]
    sign = "up" if change > 0 else "down" if change < 0 else "flat"
    month_first = quote["closes"][0][1] if quote.get("closes") else None
    as_of = dt.datetime.fromisoformat(quote["as_of"])
    day = f"{int(quote['date'][5:7])}/{int(quote['date'][8:10])}"
    label = f"{day} {as_of:%H:%M}時点（取引中）" if quote["status"] == "intraday" else f"{day} 終値"
    return {
        **quote,
        "value_display": f"{quote['value']:,.2f}",
        "change_display": f"{change:+,.2f}",
        "pct_display": f"{quote['change_pct']:+.2f}%" if quote.get("change_pct") is not None else "",
        "sign": sign,
        "label": label,
        "spark": spark_path(quote.get("closes") or []),
        "trend": "up" if month_first and quote["value"] >= month_first else "down",
        "url": QUOTE_URL,
    }


def write_market_json(path: Path, quote: dict | None) -> None:
    """ページが開いたときに読む docs/market.json を書く。値が無ければ書かない（前の値を残す）。"""
    if not quote:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"nikkei": quote}, ensure_ascii=False, indent=1), encoding="utf-8")
