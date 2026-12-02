import datetime as dt

import rescore_relative_topix as rs


def test_rebuild_scores_japanese_stocks_against_topix():
    closes = {
        # 判定日 11/02 の前の終値と、答え合わせの日 12/02 の前の終値
        ("7203.T", "2026-12-02"): 104.0,
        ("1306.T", "2026-11-02"): 400.0, ("1306.T", "2026-12-02"): 404.0,   # TOPIX +1%
        ("^N225", "2026-11-02"): 50000.0, ("^N225", "2026-12-02"): 55000.0,  # 日経平均 +10%（使わない）
        ("AAPL", "2026-12-02"): 95.0,
        ("^GSPC", "2026-11-02"): 6000.0, ("^GSPC", "2026-12-02"): 6000.0,
        ("6857.T", "2026-12-02"): 90.0,
    }
    price_at = lambda symbol, date: closes.get((symbol, date))  # noqa: E731
    base = {"date": "2026-11-02", "price_at_prediction": 100.0, "group": "watchlist"}
    items = [
        ({**base, "symbol": "7203.T", "recommendation": "買い候補", "theme": "自動車", "model": "m",
          "subscores": {"trend": 30, "news": 5}}, "2026-12-02"),
        ({**base, "symbol": "AAPL", "recommendation": "売り候補", "theme": "米国"}, "2026-12-02"),
        ({**base, "symbol": "6857.T", "recommendation": "買い候補", "guarded": "falling"}, "2026-12-02"),
        ({**base, "symbol": "GONE", "recommendation": "買い候補"}, "2026-12-02"),  # 株価が取れない
        ({**base, "symbol": "7203.T", "recommendation": "様子見"}, "2026-12-02"),  # 数えない
    ]
    markets = {"7203.T": "JP", "AAPL": "US", "6857.T": "JP"}
    out, counted, skipped = rs.rebuild(items, price_at, markets, dt.date(2026, 12, 2))
    assert (counted, skipped) == (3, 1)
    # トヨタ +4% は TOPIX +1% を上回るので的中（日経平均 +10% と比べていたら外れ）
    assert out["summary_relative"]["買い候補"] == {"correct": 1, "incorrect": 0, "neutral": 0}
    assert out["summary_relative"]["売り候補"] == {"correct": 1, "incorrect": 0, "neutral": 0}
    assert out["summary_relative_by_theme"]["自動車"]["correct"] == 1
    assert out["summary_guarded_relative"] == {"falling": {"correct": 0, "incorrect": 1, "neutral": 0}}
    assert out["summary_by_model"] == {"m": {"correct": 1, "incorrect": 0, "neutral": 0}}
    assert out["summary_by_subscore"] == {"trend": {"correct": 1, "incorrect": 0, "neutral": 0}}  # 5点は材料なし
    assert out["recent_by_theme"]["2026-11-02"]["米国"]["correct"] == 1
