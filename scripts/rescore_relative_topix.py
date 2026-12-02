"""答え合わせ済みの判定を、日本株は TOPIX（1306.T）と比べて採点し直す（2026-12-02、1回だけ使う）。

日本株の判定はそれまで日経平均と比べていた（benchmarks.py の説明）。指数比で数えている集計を、
git の履歴から答え合わせ済みの判定を全部集め直して作り直す。足し算ではなく作り直しなので、2回かけても同じになる。

作り直すもの: summary_relative / summary_relative_by_theme / summary_guarded_relative / summary_by_model /
summary_by_subscore と、直近60日の分野の成績に使う recent_by_theme。
値上がり・値下がりだけで数える集計（summary など）は指数を使わないので変えない。

- どの判定がいつ答え合わせされたかは backfill_relative_accuracy.resolved_predictions（git の履歴で pending から消えた日）
- 答え合わせのときの銘柄と指数の値は、その日より前の最後の終値（朝の実行なので前の営業日の終値）。yfinance の
  調整しない終値（ETFの分配金で過去の値を変えないため）
- 判定時の指数の値も同じく、判定日より前の最後の終値

使い方: python scripts/rescore_relative_topix.py
"""

import datetime as dt
import json
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf

sys.path.insert(0, str(Path(__file__).resolve().parent))
from backfill_relative_accuracy import close_before, config_markets, resolved_predictions  # noqa: E402
from benchmarks import BENCHMARK_BY_MARKET, benchmark_name  # noqa: E402
from track_record import (  # noqa: E402
    _TRACKED,
    RECENT_WINDOW_DAYS,
    SUBSCORE_MIN_ABS,
    _add_outcome,
    _classify,
    benchmark_for,
    load_track_record,
    save_track_record,
)

ROOT = Path(__file__).resolve().parent.parent
RECORD_PATH = ROOT / "data" / "track_record.json"
JST = ZoneInfo("Asia/Tokyo")
REBUILT_KEYS = (
    "summary_relative", "summary_relative_by_theme", "summary_guarded_relative",
    "summary_by_model", "summary_by_subscore", "recent_by_theme",
)


def rebuild(items: list[tuple[dict, str]], price_at, markets: dict[str, str], today: dt.date) -> tuple[dict, int, int]:
    """答え合わせ済みの判定 (判定, 答え合わせの日) から、指数比の集計を作り直す。

    price_at(symbol, date_str) は date_str より前の最後の終値（無ければ None）。
    戻り値は (集計, 数えた件数, 株価が取れず飛ばした件数)。
    """
    out = {key: {} for key in REBUILT_KEYS}
    cutoff = (today - dt.timedelta(days=RECENT_WINDOW_DAYS)).isoformat()
    counted = skipped = 0
    for p, day in items:
        rec = p.get("recommendation")
        if rec not in _TRACKED:
            continue
        price_then, price_now = p.get("price_at_prediction"), price_at(p["symbol"], day)
        if not price_then or not price_now:
            skipped += 1
            continue
        change = (price_now / price_then - 1) * 100
        excess = None
        index = benchmark_for(p["symbol"], p.get("group", ""), markets)
        if index:
            index_then, index_now = price_at(index, p["date"]), price_at(index, day)
            if index_then and index_now:
                excess = change - (index_now / index_then - 1) * 100
        relative = _classify(rec, excess) if excess is not None else None
        counted += 1
        if p.get("guarded"):
            if relative:
                _add_outcome(out["summary_guarded_relative"], p["guarded"], relative)
            continue
        if relative:
            _add_outcome(out["summary_relative"], rec, relative)
            if p.get("theme"):
                _add_outcome(out["summary_relative_by_theme"], p["theme"], relative)
        if p.get("theme") and p["date"] >= cutoff:
            _add_outcome(out["recent_by_theme"].setdefault(p["date"], {}), p["theme"], relative or _classify(rec, change))
        if p.get("model"):
            _add_outcome(out["summary_by_model"], p["model"], relative or _classify(rec, change))
        basis = excess if excess is not None else change
        for key, value in (p.get("subscores") or {}).items():
            if isinstance(value, int) and abs(value) >= SUBSCORE_MIN_ABS:
                _add_outcome(out["summary_by_subscore"], key, _classify("買い候補" if value > 0 else "売り候補", basis))
    return out, counted, skipped


def main() -> None:
    record = load_track_record(RECORD_PATH)
    markets = config_markets()
    items = [(p, day) for p, day in resolved_predictions() if p.get("recommendation") in _TRACKED]
    symbols = sorted({p["symbol"] for p, _ in items} | set(BENCHMARK_BY_MARKET.values()))
    parts = [
        yf.download(symbols[i:i + 80], start="2026-05-01", auto_adjust=False, progress=False)["Close"]
        for i in range(0, len(symbols), 80)
    ]
    close = pd.concat(parts, axis=1, sort=True)
    close.index = pd.to_datetime(close.index).tz_localize(None)
    series = {s: close[s].dropna() for s in close.columns}

    def price_at(symbol: str, date_str: str):
        s = series.get(symbol)
        return close_before(s, date_str) if s is not None and len(s) else None

    today = dt.datetime.now(tz=JST).date()
    out, counted, skipped = rebuild(items, price_at, markets, today)
    before = json.dumps(record.get("summary_relative"), ensure_ascii=False)
    for key, value in out.items():
        record[key] = value
    record["relative_rescore"] = {
        "date": today.isoformat(),
        "benchmark_jp": f"{benchmark_name(BENCHMARK_BY_MARKET['JP'])}（{BENCHMARK_BY_MARKET['JP']}）",
        "count": counted,
        "skipped": skipped,
        "note": "日本株を日経平均から TOPIX に変え、答え合わせ済みの判定を採点し直した（scripts/rescore_relative_topix.py）",
    }
    save_track_record(RECORD_PATH, record)
    print(f"採点し直した判定 {counted} 件（株価が取れず飛ばした {skipped} 件）")
    print("前:", before)
    print("後:", json.dumps(record["summary_relative"], ensure_ascii=False))


if __name__ == "__main__":
    main()
