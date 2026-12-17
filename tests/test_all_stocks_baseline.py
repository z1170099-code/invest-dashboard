import datetime as dt

import all_stocks_baseline as asb


def _result(symbol, market, price):
    return {"symbol": symbol, "market": market, "price_stats": {"latest_close": price}}


def test_snapshot_then_score_after_14_days():
    data = {"snapshots": {}, "baseline": {}}
    results = asb.universe_results(
        [_result("A.T", "JP", 100.0), _result("B.T", "JP", 100.0), _result("1655.T", "ETF", 50.0)],
        [_result("A.T", "JP", 999.0), _result("X", "US", 10.0), _result("Y", "US", 20.0)],
    )
    assert [r["symbol"] for r in results] == ["A.T", "B.T", "X", "Y"]  # ETF は入れない・同じ銘柄は1つ
    bench = {"1306.T": 400.0, "^GSPC": 6000.0}
    assert asb.record_snapshot(data, "2026-12-01", results, bench) == 4
    assert data["snapshots"]["2026-12-01"]["JP"]["prices"] == {"A.T": 100.0, "B.T": 100.0}
    # 同じ日の2回目の実行では書き換えない
    assert asb.record_snapshot(data, "2026-12-01", [_result("A.T", "JP", 1.0)], bench) == 0

    prices = {"A.T": 112.0, "B.T": 101.0, "X": 9.0, "Y": 21.0, "1306.T": 420.0, "^GSPC": 6000.0}
    assert asb.check_baseline(data, prices, dt.date(2026, 12, 14)) == 0  # まだ13日
    assert asb.check_baseline(data, prices, dt.date(2026, 12, 15)) == 1
    jp, us = data["baseline"]["2026-12-01"]["JP"], data["baseline"]["2026-12-01"]["US"]
    # TOPIX +5%: A.T +12%（当たり）、B.T +1%（外れ）
    assert (jp["correct"], jp["incorrect"], jp["stocks"], jp["accuracy_pct"]) == (1, 1, 2, 50.0)
    assert jp["avg_excess_pct"] == 1.5
    # S&P500 ±0%: X −10%（外れ）、Y +5%（当たり）
    assert (us["correct"], us["incorrect"]) == (1, 1)
    assert "2026-12-01" not in data["snapshots"]  # 採点した控えは消す


def test_old_snapshots_without_prices_are_dropped_and_old_results_pruned():
    data = {"snapshots": {"2026-11-01": {"JP": {"benchmark": "1306.T", "benchmark_price": 400.0, "prices": {"A.T": 1.0}}}},
            "baseline": {"2026-05-01": {"JP": {}}, "2026-12-01": {"JP": {}}}}
    assert asb.check_baseline(data, {}, dt.date(2026, 12, 10)) == 0
    assert data["snapshots"] == {}  # 値段が取れないまま28日を過ぎた
    assert list(data["baseline"]) == ["2026-12-01"]


def _call(date, excess, market="JP", **extra):
    outcome = "correct" if excess > 1 else "incorrect" if excess < -1 else "neutral"
    p = {"recommendation": "買い候補", "date": date, "benchmark_symbol": "1306.T" if market == "JP" else "^GSPC",
         "interim": {"excess_pct": excess, "outcome": outcome}}
    p.update(extra)
    return p


def test_compare_buys_matches_each_call_with_the_same_day_and_market():
    data = {"snapshots": {}, "baseline": {
        "2026-12-01": {"JP": {"accuracy_pct": 40.0, "avg_excess_pct": -0.5, "stocks": 400},
                       "US": {"accuracy_pct": 60.0, "avg_excess_pct": 1.0, "stocks": 170}},
        "2026-12-02": {"JP": {"accuracy_pct": 50.0, "avg_excess_pct": 0.0, "stocks": 410}},
        "2026-10-01": {"JP": {"accuracy_pct": 30.0, "avg_excess_pct": -1.0, "stocks": 390}},
    }}
    record = {"pending": [
        _call("2026-12-01", 3.0),
        _call("2026-12-01", -2.0, market="US"),
        _call("2026-12-02", 2.0, pick=True),
        _call("2026-12-02", -5.0, guarded="volatile"),  # 様子見に下げた判定は数えない
        _call("2026-12-03", 4.0),  # 全銘柄の成績がまだ無い日
        _call("2026-10-01", 4.0, pick=True),  # 30日より前（厳選は期間で区切らない）
        {**_call("2026-12-01", -9.0), "recommendation": "売り候補"},
        {**_call("2026-12-01", 2.0), "interim": {"excess_pct": None, "outcome": "correct"}},  # 指数と比べていない
    ]}
    c = asb.compare_buys(record, data, dt.date(2026, 12, 18))
    assert c["sample_size"] == 3 and c["days"] == 2
    assert round(c["ai_accuracy_pct"], 1) == 66.7  # 3件中2件
    assert c["all_accuracy_pct"] == 50.0  # (40 + 60 + 50) / 3
    assert c["ai_avg_excess_pct"] == 1.0 and c["stocks"] == 327
    pick = asb.compare_buys(record, data, dt.date(2026, 12, 18), pick_only=True)
    assert pick["sample_size"] == 2 and pick["all_accuracy_pct"] == 40.0
    assert asb.compare_buys({"pending": []}, data, dt.date(2026, 12, 18)) is None


def test_save_and_load_round_trip(tmp_path):
    path = tmp_path / "all.json"
    assert asb.load(path) == {"snapshots": {}, "baseline": {}}
    data = {"snapshots": {"2026-12-17": {"JP": {"benchmark": "1306.T", "benchmark_price": 396.9, "prices": {"A.T": 1.5}}}},
            "baseline": {}}
    asb.save(path, data)
    assert asb.load(path) == data


def test_compare_sells_uses_the_share_of_stocks_that_fell():
    """売り候補は「同じ日に全銘柄を売った場合」（指数より1%以上下がった割合 = 100 − 買った場合）と比べる。"""
    data = {"snapshots": {}, "baseline": {
        "2026-12-01": {"JP": {"accuracy_pct": 40.0, "avg_excess_pct": -0.5, "stocks": 400}},
        "2026-12-02": {"US": {"accuracy_pct": 70.0, "avg_excess_pct": 1.2, "stocks": 170}},
    }}
    sell = {"recommendation": "売り候補"}
    record = {"pending": [
        {**_call("2026-12-01", -3.0), **sell},  # 当たり
        {**_call("2026-12-02", 2.0, market="US"), **sell},  # 外れ
        {**_call("2026-12-01", -4.0, guarded="near_high_sell"), **sell},  # 様子見に下げた判定は数えない
        _call("2026-12-01", 5.0),  # 買い候補は入れない
    ]}
    c = asb.compare_sells(record, data, dt.date(2026, 12, 18))
    assert c["sample_size"] == 2 and c["ai_accuracy_pct"] == 50.0
    assert c["all_accuracy_pct"] == 45.0  # (60 + 30) / 2
    assert c["ai_avg_excess_pct"] == -0.5 and round(c["all_avg_excess_pct"], 2) == 0.35
    assert asb.compare_buys(record, data, dt.date(2026, 12, 18))["sample_size"] == 1
