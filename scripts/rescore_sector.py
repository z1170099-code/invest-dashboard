"""直近60日に出して答え合わせ済みの判定を、業種全体の物差しとも比べて採点し直す（2026-12-02、1回だけ使う）。

業種全体の物差し（業種別ETF・半導体株指数など、benchmarks.sector_benchmark_map）と比べた採点は、
2026-12-03 の実行から記録を始める。AIに伝える分野の成績は直近60日に出した判定で数えるため、
それより前に答え合わせ済みの判定も、git の履歴から集め直して recent_sector_by_theme を作る。
足し算ではなく作り直しなので、2回かけても同じになる。答え合わせ前の判定は、毎日の実行の途中成績
（track_record.check_interim）で業種と比べる。

- どの判定がいつ答え合わせされたかは backfill_relative_accuracy.resolved_predictions（git の履歴で pending から消えた日）
- 銘柄・指数・業種の物差しの値は、判定日・答え合わせの日より前の最後の終値（朝の実行なので前の営業日の終値）。
  yfinance の調整しない終値（rescore_relative_topix.py と同じ）

使い方: python scripts/rescore_sector.py
"""

import datetime as dt
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import yaml
import yfinance as yf

sys.path.insert(0, str(Path(__file__).resolve().parent))
from backfill_relative_accuracy import close_before, config_markets, resolved_predictions  # noqa: E402
from benchmarks import BENCHMARK_BY_MARKET, sector_benchmark_map  # noqa: E402
from track_record import (  # noqa: E402
    _TRACKED,
    RECENT_WINDOW_DAYS,
    _add_sector_outcome,
    _classify,
    benchmark_for,
    load_track_record,
    save_track_record,
    sector_symbol_for,
)

ROOT = Path(__file__).resolve().parent.parent
RECORD_PATH = ROOT / "data" / "track_record.json"
SECTORS_PATH = ROOT / "config" / "sectors.yaml"
JST = ZoneInfo("Asia/Tokyo")


def rebuild_sector(
    items: list[tuple[dict, str]], price_at, markets: dict[str, str], sector_map: dict, today: dt.date
) -> tuple[dict, int, int]:
    """答え合わせ済みの判定 (判定, 答え合わせの日) から、直近の業種と比べた採点（recent_sector_by_theme）を作り直す。

    price_at(symbol, date_str) は date_str より前の最後の終値（無ければ None）。sector_map は {(テーマ, 市場): 記号}。
    戻り値は (集計, 数えた件数, 値が取れず飛ばした件数)。
    """
    cutoff = (today - dt.timedelta(days=RECENT_WINDOW_DAYS)).isoformat()
    sectors = {"map": sector_map, "markets": markets}
    out: dict = {}
    counted = skipped = 0
    for p, day in items:
        rec = p.get("recommendation")
        if rec not in _TRACKED or p.get("guarded") or not p.get("theme") or p["date"] < cutoff:
            continue
        sector = sector_symbol_for(p, sectors)
        if not sector:
            continue
        price_then, price_now = p.get("price_at_prediction"), price_at(p["symbol"], day)
        sector_then, sector_now = price_at(sector, p["date"]), price_at(sector, day)
        if not price_then or not price_now or not sector_then or not sector_now:
            skipped += 1
            continue
        change = (price_now / price_then - 1) * 100
        vs_sector = change - (sector_now / sector_then - 1) * 100
        excess = None
        index = benchmark_for(p["symbol"], p.get("group", ""), markets)
        if index:
            index_then, index_now = price_at(index, p["date"]), price_at(index, day)
            if index_then and index_now:
                excess = change - (index_now / index_then - 1) * 100
        comparison = {"vs_sector_pct": round(vs_sector, 2), "sector_outcome": _classify(rec, vs_sector)}
        _add_sector_outcome(out.setdefault(p["date"], {}), p["theme"], rec, comparison, excess)
        counted += 1
    return out, counted, skipped


def main() -> None:
    record = load_track_record(RECORD_PATH)
    markets = config_markets()
    sectors_config = yaml.safe_load(SECTORS_PATH.read_text(encoding="utf-8")) or {}
    sector_map = {key: entry["symbol"] for key, entry in sector_benchmark_map(sectors_config).items()}
    today = dt.datetime.now(tz=JST).date()
    cutoff = (today - dt.timedelta(days=RECENT_WINDOW_DAYS)).isoformat()
    items = [
        (p, day) for p, day in resolved_predictions()
        if p.get("recommendation") in _TRACKED and p["date"] >= cutoff
    ]
    symbols = sorted(
        {p["symbol"] for p, _ in items} | set(BENCHMARK_BY_MARKET.values()) | set(sector_map.values())
    )
    parts = [
        yf.download(symbols[i:i + 80], start="2026-08-01", auto_adjust=False, progress=False)["Close"]
        for i in range(0, len(symbols), 80)
    ]
    close = pd.concat(parts, axis=1, sort=True)
    close.index = pd.to_datetime(close.index).tz_localize(None)
    series = {s: close[s].dropna() for s in close.columns}

    def price_at(symbol: str, date_str: str):
        s = series.get(symbol)
        return close_before(s, date_str) if s is not None and len(s) else None

    out, counted, skipped = rebuild_sector(items, price_at, markets, sector_map, today)
    record["recent_sector_by_theme"] = out
    record["sector_rescore"] = {
        "date": today.isoformat(),
        "count": counted,
        "skipped": skipped,
        "note": "直近60日に出して答え合わせ済みの判定を、業種全体の物差しとも比べて採点し直した（scripts/rescore_sector.py）",
    }
    save_track_record(RECORD_PATH, record)
    print(f"業種と比べて採点した判定 {counted} 件（値が取れず飛ばした {skipped} 件）")


if __name__ == "__main__":
    main()
