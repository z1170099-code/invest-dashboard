"""「同じ日に全銘柄を買った場合」の途中成績（2026-12-18〜、ユーザーの「ページに全銘柄を買った場合の比較も出して」）。

AIの買い候補の的中率（指数より1%以上上がった割合）だけでは、それが良いのか悪いのか分からない。相場によっては、
どの銘柄を買っても指数に勝ちやすい時期・負けやすい時期があるため。そこで、AIが判定したのと同じ日に、同じ市場の
全銘柄（このダッシュボードで毎日見ている日本株・米国株。業種別ETF・つみたて投資枠・暗号資産・投資信託は除く）を
買っていたら、判定から14日後（約10営業日）に何割が指数を1%以上上回ったかを数え、AIの買い候補と並べる。
2026-12-18 に 8/12〜12/4 の判定で調べたときは、AIの買い候補が39.3%、同じ日に全銘柄を買った場合が46.0%だった。

仕組み:
1. 毎朝、全銘柄の値段（判定に使った latest_close）と指数の値段を控える（record_snapshot）。
   track_record.record_predictions が判定に書く price_at_prediction・benchmark_price_at_prediction と同じ値。
2. 14日たったら、その日の値段と比べて採点し、市場ごとの件数と指数との差の平均を残す（check_baseline）。
   track_record.check_interim と同じ日に同じ current_prices で採点するので、AIの途中成績とそろう。
   採点した日の控えは消す（ファイルが大きくならないように）。
3. ページでは、途中成績のあるAIの買い候補1件ごとに、その判定日・市場の「全銘柄」の当たりを並べて平均する
   （compare_buys）。AIの側も、全銘柄の成績がある判定だけで数える。
4. 売り候補も同じように「同じ日に全銘柄を売った場合」と比べる（2026-12-18〜、ユーザーの「売り候補も全銘柄を売った
   場合と比べて出して」）。全銘柄のうち指数より1%以上下がった割合で、買った場合の当たりの裏返し
   （±1%以内を除くので 100 − 買った場合の当たり）。同じ調べでは、AIの売り候補・売却検討が50.0%、全銘柄が40.3%だった。
"""

import datetime as dt
import json
from pathlib import Path

from benchmarks import BENCHMARK_BY_MARKET
from track_record import INTERIM_AFTER_DAYS, INTERIM_WINDOW_DAYS

# 採点できないまま（値段が取れないなど）この日数を過ぎた控えは捨てる
SNAPSHOT_KEEP_DAYS = INTERIM_AFTER_DAYS + 14
# 採点した結果は「厳選」の途中経過（180日間 pending に残る）にも使うので長めに残す
BASELINE_KEEP_DAYS = 200
# 指数との差がこの幅より大きければ当たり・外れ（track_record と同じ ±1%）
_NEUTRAL_BAND_PCT = 1.0
_MARKET_BY_BENCHMARK = {symbol: market for market, symbol in BENCHMARK_BY_MARKET.items()}


def load(path: Path) -> dict:
    if not path.exists():
        return {"snapshots": {}, "baseline": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    data.setdefault("snapshots", {})
    data.setdefault("baseline", {})
    return data


def save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True), encoding="utf-8")


def record_snapshot(data: dict, date_str: str, results: list[dict], benchmark_prices: dict[str, float]) -> int:
    """その日の全銘柄の値段を控える。同じ日の2回目の実行では書き換えない（判定の記録も1日目の値段のまま）。

    results は日本株・米国株（market が JP か US）の分析結果。同じ銘柄が2つのリストにあれば1つにする。
    控えた銘柄の数を返す（控えなかったときは0）。
    """
    if date_str in data["snapshots"] or date_str in data["baseline"]:
        return 0
    snapshot = {}
    for r in results:
        market = r.get("market")
        bench_symbol = BENCHMARK_BY_MARKET.get(market or "")
        price = (r.get("price_stats") or {}).get("latest_close")
        bench_price = benchmark_prices.get(bench_symbol) if bench_symbol else None
        if not isinstance(price, (int, float)) or not price or not isinstance(bench_price, (int, float)):
            continue
        entry = snapshot.setdefault(market, {"benchmark": bench_symbol, "benchmark_price": bench_price, "prices": {}})
        entry["prices"][r["symbol"]] = round(float(price), 4)
    if not snapshot:
        return 0
    data["snapshots"][date_str] = snapshot
    return sum(len(m["prices"]) for m in snapshot.values())


def check_baseline(data: dict, current_prices: dict[str, float], today: dt.date) -> int:
    """控えてから INTERIM_AFTER_DAYS 日たった日を採点する。採点した日の数を返す。古い控え・結果は消す。"""
    done = 0
    for date_str in sorted(data["snapshots"]):
        age = (today - dt.date.fromisoformat(date_str)).days
        if age < INTERIM_AFTER_DAYS:
            continue
        result = {}
        for market, entry in data["snapshots"][date_str].items():
            bench_now = current_prices.get(entry["benchmark"])
            if not isinstance(bench_now, (int, float)) or not entry["benchmark_price"]:
                continue
            bench_change = (bench_now / entry["benchmark_price"] - 1) * 100
            counts = {"correct": 0, "incorrect": 0, "neutral": 0}
            excess = []
            for symbol, then in entry["prices"].items():
                now = current_prices.get(symbol)
                if not isinstance(now, (int, float)) or not then:
                    continue
                diff = (now / then - 1) * 100 - bench_change
                excess.append(diff)
                counts["correct" if diff > _NEUTRAL_BAND_PCT else "incorrect" if diff < -_NEUTRAL_BAND_PCT else "neutral"] += 1
            scored = counts["correct"] + counts["incorrect"]
            if not scored:
                continue
            result[market] = {
                **counts,
                "stocks": len(excess),
                "accuracy_pct": round(counts["correct"] / scored * 100, 2),
                "avg_excess_pct": round(sum(excess) / len(excess), 3),
                "scored_on": today.isoformat(),
            }
        if result:
            data["baseline"][date_str] = result
            del data["snapshots"][date_str]
            done += 1
        elif age > SNAPSHOT_KEEP_DAYS:
            del data["snapshots"][date_str]
    cutoff = (today - dt.timedelta(days=BASELINE_KEEP_DAYS)).isoformat()
    for date_str in [d for d in data["baseline"] if d < cutoff]:
        del data["baseline"][date_str]
    return done


def compare_buys(record: dict, data: dict, today: dt.date, pick_only: bool = False) -> dict | None:
    """途中成績のあるAIの買い候補と、同じ日・同じ市場の全銘柄を買った場合の当たりを並べる（compare_calls）。"""
    return compare_calls(record, data, today, "買い候補", pick_only)


def compare_sells(record: dict, data: dict, today: dt.date) -> dict | None:
    """途中成績のあるAIの売り候補と、同じ日・同じ市場の全銘柄を売った場合の当たりを並べる（compare_calls）。"""
    return compare_calls(record, data, today, "売り候補")


def compare_calls(record: dict, data: dict, today: dt.date, recommendation: str, pick_only: bool = False) -> dict | None:
    """途中成績のあるAIの判定と、同じ日・同じ市場の全銘柄を買った（売った）場合の当たりを並べる。

    買い候補: 全銘柄のうち指数より1%以上上がった割合と比べる。売り候補: 1%以上下がった割合（100 − 買った場合）と比べる。
    pick_only=False: 直近 INTERIM_WINDOW_DAYS 日の判定（様子見に下げたものは除く。interim_breakdown と同じ）。
    pick_only=True : 「厳選」の印の付いた買い候補（期間で区切らない。pick_breakdown と同じ）。
    全銘柄の成績がある判定が1件も無ければ None。
    """
    sell = recommendation != "買い候補"
    cutoff = (today - dt.timedelta(days=INTERIM_WINDOW_DAYS)).isoformat()
    ai = {"correct": 0, "incorrect": 0, "neutral": 0}
    ai_excess, all_acc, all_excess, dates, stocks = [], [], [], set(), []
    for p in record["pending"]:
        interim = p.get("interim") or {}
        if p.get("recommendation") != recommendation or interim.get("excess_pct") is None:
            continue
        if pick_only:
            if not p.get("pick"):
                continue
        elif p.get("guarded") or p["date"] < cutoff:
            continue
        market = _MARKET_BY_BENCHMARK.get(p.get("benchmark_symbol"))
        base = (data["baseline"].get(p["date"]) or {}).get(market) if market else None
        if not base:
            continue
        ai[interim["outcome"]] += 1
        ai_excess.append(interim["excess_pct"])
        all_acc.append(100 - base["accuracy_pct"] if sell else base["accuracy_pct"])
        all_excess.append(base["avg_excess_pct"])
        stocks.append(base["stocks"])
        dates.add(p["date"])
    scored = ai["correct"] + ai["incorrect"]
    if not ai_excess:
        return None
    return {
        "sample_size": len(ai_excess),
        "ai_accuracy_pct": ai["correct"] / scored * 100 if scored else None,
        "ai_avg_excess_pct": sum(ai_excess) / len(ai_excess),
        "all_accuracy_pct": sum(all_acc) / len(all_acc),
        "all_avg_excess_pct": sum(all_excess) / len(all_excess),
        "days": len(dates),
        "stocks": round(sum(stocks) / len(stocks)),
    }


def universe_results(*groups: list[dict]) -> list[dict]:
    """「全銘柄」に入れる分析結果（日本株・米国株だけ、同じ銘柄は1つ）。業種別ETF・つみたて枠は渡さないこと。"""
    seen, out = set(), []
    for results in groups:
        for r in results:
            if r.get("market") not in BENCHMARK_BY_MARKET or r["symbol"] in seen:
                continue
            seen.add(r["symbol"])
            out.append(r)
    return out
