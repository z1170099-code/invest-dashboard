"""週・月トレ（スイング）の別枠。AIの判定は使わず、株価だけから値動きの大きさ・同時に動く度合いを出す。

この結果は的中率の記録（track_record）にも、サマリー・厳選・買い候補の成績にも入れない。
main.py は build_swing の結果をレポートに渡すだけで、record_predictions / apply_group_results には渡さない。
予測はしない。「1回でいくらまで失ってよいか」から買う金額を決める（損失上限）ための数字だけを出す。
"""
from __future__ import annotations

import json
import logging
import math
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

from fetch_prices import drop_untraded_last_bar, fetch_in_parallel, tokyo_session_bar

logger = logging.getLogger(__name__)

MIN_DAYS = 260  # 1年分（約250営業日）に少し足した、これ未満の銘柄は出さない


def drop_glitches(close: pd.Series, threshold: float = 0.3) -> pd.Series:
    """1日だけ大きく飛んで翌日に元へ戻る日（yfinance の壊れた値）を除く。"""
    r = close.pct_change()
    bad = (r.abs() > threshold) & (((1 + r) * (1 + r.shift(-1)) - 1).abs() < 0.1)
    return close[~bad]


def atr_pct(close: pd.Series, n: int = 14) -> float:
    """終値ベースの簡易ATR（直近n日の日次変化の絶対値の平均 ÷ 株価）。高値・安値は使わないので実際のATRよりやや小さい。"""
    return float(close.pct_change().abs().rolling(n).mean().iloc[-1])


def _fetch_close(stock: dict) -> pd.Series | None:
    symbol = stock["symbol"]
    try:
        history = yf.Ticker(symbol).history(period="2y", interval="1d")
    except Exception:
        logger.exception("週・月トレ用の価格取得に失敗しました: %s", symbol)
        return None
    if history is None or history.empty:
        return None
    history = tokyo_session_bar(symbol, drop_untraded_last_bar(history))
    close = history["Close"].dropna()
    close.index = pd.DatetimeIndex(close.index).tz_localize(None).normalize()
    return drop_glitches(close[~close.index.duplicated(keep="last")])


def analyze(stocks: list[dict], closes: dict[str, pd.Series]) -> dict | None:
    """closes（銘柄→終値）から、銘柄ごとの値動きと、全体の同時下落を計算する。取り込める銘柄が3つ未満なら None。"""
    rows, used = [], {}
    for s in stocks:
        c = closes.get(s["symbol"])
        if c is None or len(c) < MIN_DAYS:
            continue
        r = c.pct_change().dropna()
        w5 = (c / c.shift(5) - 1).dropna()
        m20 = (c / c.shift(20) - 1).dropna()
        last250 = c.iloc[-250:]
        ma50 = c.iloc[-50:].mean()
        rows.append({
            "symbol": s["symbol"], "name": s.get("name") or s["symbol"], "market": s.get("market", ""),
            "price": float(c.iloc[-1]), "atr_pct": atr_pct(c),
            "vol_ann": float(r.iloc[-60:].std() * math.sqrt(245)),
            "week_p90": float(w5.abs().quantile(0.9)), "month_p90": float(m20.abs().quantile(0.9)),
            "worst_month": float(m20.min()),
            "dd_1y": float((last250 / last250.cummax() - 1).min()),
            "ret_20d": float(c.iloc[-1] / c.iloc[-21] - 1),
            "above_ma50": bool(c.iloc[-1] >= ma50),
        })
        used[s["symbol"]] = c
    if len(rows) < 3:
        return None
    px = pd.DataFrame(used).sort_index()
    # 日米は取引日がずれるので、週次（約2年）の変化で見る
    weekly = px.resample("W-FRI").last().pct_change().iloc[-104:]
    corr = weekly.corr()
    n = len(corr)
    avg_corr = float((corr.values.sum() - n) / (n * (n - 1))) if n > 1 else None
    basket = px.ffill().pct_change().mean(axis=1)  # 等金額で全部持ったときの日次
    bm = (1 + basket.fillna(0)).cumprod()
    m20b = (bm / bm.shift(20) - 1).dropna()
    return {
        "universe_n": len(rows),
        "rows": sorted(rows, key=lambda x: -x["vol_ann"]),
        "avg_corr": avg_corr,
        "basket_worst_month": float(m20b.min()),
        "basket_dd": float((bm / bm.cummax() - 1).min()),
        "period": [px.index[0].strftime("%Y-%m-%d"), px.index[-1].strftime("%Y-%m-%d")],
    }


def build_swing(config: dict | None, backtest_path: Path | None = None) -> dict | None:
    """設定（config/swing.yaml）から別枠のデータを作る。失敗しても例外は投げず None を返す（レポートはそのまま作る）。"""
    stocks = (config or {}).get("stocks") or []
    if not stocks:
        return None
    try:
        fetched = fetch_in_parallel(_fetch_close, stocks)
        result = analyze(stocks, {s["symbol"]: c for s, c in zip(stocks, fetched) if c is not None})
    except Exception:
        logger.exception("週・月トレの計算に失敗しました（レポートはそのまま作ります）。")
        return None
    if result is None:
        logger.warning("週・月トレ: 値が取れた銘柄が3つ未満のため、別枠は出しません。")
        return None
    result["max_share"] = float((config or {}).get("max_share") or 0.2)
    result["backtest"] = None
    if backtest_path and backtest_path.exists():
        try:
            result["backtest"] = json.loads(backtest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            logger.warning("週・月トレの検証結果（%s）を読めませんでした。", backtest_path)
    return result


def swing_json(swing: dict) -> str:
    """計算機（ページ内のJS）に渡す JSON。<script> の中に置くので、タグの閉じと区切り文字をエスケープする。"""
    text = json.dumps(
        {"rows": swing["rows"], "max_share": swing["max_share"]}, ensure_ascii=False, separators=(",", ":")
    )
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
