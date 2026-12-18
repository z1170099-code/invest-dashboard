import datetime as dt

import track_record as tr


def test_classify_bullish():
    assert tr._classify("買い候補", 5.0) == "correct"
    assert tr._classify("買い候補", -5.0) == "incorrect"
    assert tr._classify("買い候補", 0.5) == "neutral"


def test_classify_bearish():
    assert tr._classify("売り候補", -5.0) == "correct"
    assert tr._classify("売り候補", 5.0) == "incorrect"
    assert tr._classify("売却検討", -5.0) == "correct"
    assert tr._classify("売却検討", 0.5) == "neutral"


def test_load_track_record_missing_file_returns_empty_shape(tmp_path):
    record = tr.load_track_record(tmp_path / "missing.json")
    assert record == tr._empty_record()


def test_load_track_record_migrates_old_format_without_crashing(tmp_path):
    path = tmp_path / "track_record.json"
    path.write_text('{"pending": [], "summary": {}, "recent_resolved": []}', encoding="utf-8")
    record = tr.load_track_record(path)
    assert record["summary_by_theme"] == {}
    assert record["summary_by_confidence"] == {}


def test_record_predictions_only_tracks_directional_recommendations():
    record = tr._empty_record()
    results = [
        {"symbol": "AAA", "recommendation": "買い候補", "score": 70, "price_stats": {"latest_close": 100}},
        {"symbol": "BBB", "recommendation": "様子見", "score": 10, "price_stats": {"latest_close": 100}},
    ]
    tr.record_predictions(record, "watchlist", results)
    symbols = {p["symbol"] for p in record["pending"]}
    assert symbols == {"AAA"}


def test_record_predictions_skips_analysis_failed():
    record = tr._empty_record()
    results = [
        {
            "symbol": "AAA",
            "recommendation": "買い候補",
            "score": 70,
            "price_stats": {"latest_close": 100},
            "analysis_failed": True,
        }
    ]
    tr.record_predictions(record, "watchlist", results)
    assert record["pending"] == []


def test_record_predictions_skips_missing_price():
    record = tr._empty_record()
    results = [{"symbol": "AAA", "recommendation": "買い候補", "score": 70, "price_stats": {}}]
    tr.record_predictions(record, "watchlist", results)
    assert record["pending"] == []


def test_record_predictions_captures_theme_and_score():
    record = tr._empty_record()
    results = [
        {
            "symbol": "AAA",
            "recommendation": "買い候補",
            "score": 85,
            "theme": "半導体",
            "price_stats": {"latest_close": 100},
        }
    ]
    tr.record_predictions(record, "watchlist", results)
    entry = record["pending"][0]
    assert entry["theme"] == "半導体"
    assert entry["score"] == 85


def test_record_predictions_does_not_duplicate_same_day():
    record = tr._empty_record()
    results = [{"symbol": "AAA", "recommendation": "買い候補", "score": 70, "price_stats": {"latest_close": 100}}]
    tr.record_predictions(record, "watchlist", results)
    tr.record_predictions(record, "watchlist", results)
    assert len(record["pending"]) == 1


def test_resolve_predictions_stays_pending_before_resolve_date():
    record = tr._empty_record()
    record["pending"] = [
        {
            "id": "watchlist:AAA:2026-01-01",
            "group": "watchlist",
            "symbol": "AAA",
            "name": "AAA",
            "recommendation": "買い候補",
            "theme": None,
            "score": 70,
            "date": "2026-01-01",
            "price_at_prediction": 100,
            "resolve_after": (tr._today() + dt.timedelta(days=1)).isoformat(),
        }
    ]
    tr.resolve_predictions(record, {"AAA": 120})
    assert len(record["pending"]) == 1
    assert record["summary"] == {}


def test_resolve_predictions_stays_pending_without_current_price():
    record = tr._empty_record()
    record["pending"] = [
        {
            "id": "watchlist:AAA:2026-01-01",
            "group": "watchlist",
            "symbol": "AAA",
            "name": "AAA",
            "recommendation": "買い候補",
            "theme": None,
            "score": 70,
            "date": "2026-01-01",
            "price_at_prediction": 100,
            "resolve_after": tr._today().isoformat(),
        }
    ]
    tr.resolve_predictions(record, {})  # AAAの現在価格が取得できていない
    assert len(record["pending"]) == 1


def test_resolve_predictions_updates_summary_theme_and_confidence():
    record = tr._empty_record()
    record["pending"] = [
        {
            "id": "candidate:AAA:2026-01-01",
            "group": "candidate",
            "symbol": "AAA",
            "name": "AAA",
            "recommendation": "買い候補",
            "theme": "半導体",
            "score": 85,  # |score| >= HIGH_CONFIDENCE_ABS_SCORE(60) -> "high"
            "date": "2026-01-01",
            "price_at_prediction": 100,
            "resolve_after": tr._today().isoformat(),
        }
    ]
    tr.resolve_predictions(record, {"AAA": 110})  # +10% -> correct

    assert record["pending"] == []
    assert record["summary"]["買い候補"] == {"correct": 1, "incorrect": 0, "neutral": 0}
    assert record["summary_by_theme"]["半導体"] == {"correct": 1, "incorrect": 0, "neutral": 0}
    assert record["summary_by_confidence"]["high"] == {"correct": 1, "incorrect": 0, "neutral": 0}
    assert len(record["recent_resolved"]) == 1
    assert record["recent_resolved"][0]["outcome"] == "correct"


def test_resolve_predictions_normal_confidence_band():
    record = tr._empty_record()
    record["pending"] = [
        {
            "id": "candidate:AAA:2026-01-01",
            "group": "candidate",
            "symbol": "AAA",
            "name": "AAA",
            "recommendation": "買い候補",
            "theme": None,
            "score": 45,  # < HIGH_CONFIDENCE_ABS_SCORE(60) -> "normal"
            "date": "2026-01-01",
            "price_at_prediction": 100,
            "resolve_after": tr._today().isoformat(),
        }
    ]
    tr.resolve_predictions(record, {"AAA": 90})  # -10% -> incorrect for a bullish call
    assert record["summary_by_confidence"]["normal"] == {"correct": 0, "incorrect": 1, "neutral": 0}
    assert "high" not in record["summary_by_confidence"]


def test_resolve_predictions_skips_theme_bucket_when_theme_missing():
    record = tr._empty_record()
    record["pending"] = [
        {
            "id": "watchlist:AAA:2026-01-01",
            "group": "watchlist",
            "symbol": "AAA",
            "name": "AAA",
            "recommendation": "買い候補",
            "theme": None,
            "score": None,
            "date": "2026-01-01",
            "price_at_prediction": 100,
            "resolve_after": tr._today().isoformat(),
        }
    ]
    tr.resolve_predictions(record, {"AAA": 110})
    assert record["summary_by_theme"] == {}
    assert record["summary_by_confidence"] == {}


def test_recent_resolved_capped_at_limit():
    record = tr._empty_record()
    for i in range(tr._RECENT_RESOLVED_LIMIT + 5):
        record["pending"].append(
            {
                "id": f"watchlist:SYM{i}:2026-01-01",
                "group": "watchlist",
                "symbol": f"SYM{i}",
                "name": f"SYM{i}",
                "recommendation": "買い候補",
                "theme": None,
                "score": None,
                "date": "2026-01-01",
                "price_at_prediction": 100,
                "resolve_after": tr._today().isoformat(),
            }
        )
    current_prices = {f"SYM{i}": 110 for i in range(tr._RECENT_RESOLVED_LIMIT + 5)}
    tr.resolve_predictions(record, current_prices)
    assert len(record["recent_resolved"]) == tr._RECENT_RESOLVED_LIMIT


def test_build_accuracy_summary_aggregates_across_dimensions():
    record = tr._empty_record()
    record["summary"] = {"買い候補": {"correct": 8, "incorrect": 4, "neutral": 2}}
    record["summary_by_theme"] = {"半導体": {"correct": 2, "incorrect": 6, "neutral": 0}}
    record["summary_by_confidence"] = {"high": {"correct": 2, "incorrect": 5, "neutral": 0}}

    summary = tr.build_accuracy_summary(record)

    assert summary["overall_sample_size"] == 12
    assert round(summary["overall_accuracy_pct"]) == 67

    theme_row = summary["theme_breakdown"][0]
    assert theme_row["theme"] == "半導体"
    assert theme_row["sample_size"] == 8
    assert round(theme_row["accuracy_pct"]) == 25

    confidence_row = summary["confidence_breakdown"][0]
    assert confidence_row["confidence"] == "high"
    assert confidence_row["sample_size"] == 7


def test_build_accuracy_summary_handles_all_empty():
    summary = tr.build_accuracy_summary(tr._empty_record())
    assert summary["overall_accuracy_pct"] is None
    assert summary["overall_sample_size"] == 0
    assert summary["breakdown"] == []
    assert summary["theme_breakdown"] == []
    assert summary["confidence_breakdown"] == []
    assert summary["streaks"] == {}


def _pending_entry(symbol="AAA", group="candidate", date="2026-01-01", score=45, theme=None):
    return {
        "id": f"{group}:{symbol}:{date}",
        "group": group,
        "symbol": symbol,
        "name": symbol,
        "recommendation": "買い候補",
        "theme": theme,
        "score": score,
        "date": date,
        "price_at_prediction": 100,
        "resolve_after": tr._today().isoformat(),
    }


def test_update_streak_starts_at_one_on_first_outcome():
    record = tr._empty_record()
    tr._update_streak(record, "candidate:AAA", _pending_entry(), "incorrect")
    assert record["streak_by_position"]["candidate:AAA"]["count"] == 1
    assert record["streak_by_position"]["candidate:AAA"]["outcome"] == "incorrect"


def test_update_streak_extends_on_repeated_same_outcome():
    record = tr._empty_record()
    tr._update_streak(record, "candidate:AAA", _pending_entry(), "incorrect")
    tr._update_streak(record, "candidate:AAA", _pending_entry(), "incorrect")
    tr._update_streak(record, "candidate:AAA", _pending_entry(), "incorrect")
    assert record["streak_by_position"]["candidate:AAA"]["count"] == 3


def test_update_streak_resets_when_outcome_flips():
    record = tr._empty_record()
    tr._update_streak(record, "candidate:AAA", _pending_entry(), "incorrect")
    tr._update_streak(record, "candidate:AAA", _pending_entry(), "incorrect")
    tr._update_streak(record, "candidate:AAA", _pending_entry(), "correct")
    entry = record["streak_by_position"]["candidate:AAA"]
    assert entry["count"] == 1
    assert entry["outcome"] == "correct"


def test_update_streak_neutral_does_not_change_existing_streak():
    record = tr._empty_record()
    tr._update_streak(record, "candidate:AAA", _pending_entry(), "incorrect")
    tr._update_streak(record, "candidate:AAA", _pending_entry(), "incorrect")
    tr._update_streak(record, "candidate:AAA", _pending_entry(), "neutral")
    entry = record["streak_by_position"]["candidate:AAA"]
    assert entry["count"] == 2
    assert entry["outcome"] == "incorrect"


def test_resolve_predictions_builds_streak_over_multiple_runs():
    record = tr._empty_record()

    # 1日目: 買い候補判定 -> 不正解
    record["pending"] = [_pending_entry(date="2026-01-01")]
    tr.resolve_predictions(record, {"AAA": 90})  # -10% -> incorrect

    # 2日目: 別の予測が同じ銘柄に対して再び不正解
    record["pending"] = [_pending_entry(date="2026-01-02")]
    tr.resolve_predictions(record, {"AAA": 90})

    streak = record["streak_by_position"]["candidate:AAA"]
    assert streak["count"] == 2
    assert streak["outcome"] == "incorrect"


def test_get_streak_returns_none_when_missing():
    summary = {"streaks": {}}
    assert tr.get_streak(summary, "candidate", "AAA") is None
    assert tr.get_streak(None, "candidate", "AAA") is None


def test_get_streak_returns_entry_for_matching_position():
    summary = {"streaks": {"candidate:AAA": {"outcome": "incorrect", "count": 3}}}
    streak = tr.get_streak(summary, "candidate", "AAA")
    assert streak["count"] == 3


def test_get_streak_uses_purchase_date_for_holdings():
    summary = {"streaks": {"holding:AAA:2026-01-01": {"outcome": "incorrect", "count": 2}}}
    assert tr.get_streak(summary, "holding", "AAA", "2026-01-01")["count"] == 2
    assert tr.get_streak(summary, "holding", "AAA", "2026-02-01") is None


def test_holding_streak_survives_record_and_resolve_roundtrip():
    """record_predictions -> resolve_predictions -> build_accuracy_summary -> get_streak を
    実際のホールディング結果で通し、streakのキーがpurchase_date込みで一致することを確認する
    （record_predictionsがpurchase_dateを保存し忘れると、streak_by_positionのキーが
    "holding:SYMBOL:None"になり、get_streak側の実際のpurchase_date指定のキーと
    一致しなくなる回帰バグを防ぐ）。
    """
    record = tr._empty_record()
    holding_result = {
        "symbol": "PAYP",
        "name": "PayPay Corporation",
        "recommendation": "売却検討",
        "purchase_date": "2026-03-19",
        "theme": "フィンテック",
        "price_stats": {"latest_close": 20.0},
    }
    tr.record_predictions(record, "holding", [holding_result])
    # 期限を過ぎさせて確定させる
    record["pending"][0]["resolve_after"] = tr._today().isoformat()
    tr.resolve_predictions(record, {"PAYP": 18.0})  # 下落 -> 売却検討は的中

    summary = tr.build_accuracy_summary(record)
    streak = tr.get_streak(summary, "holding", "PAYP", "2026-03-19")
    assert streak is not None
    assert streak["count"] == 1
    assert streak["outcome"] == "correct"


def test_simulated_return_pct_bullish_matches_change_pct():
    assert tr._simulated_return_pct("買い候補", 8.0) == 8.0
    assert tr._simulated_return_pct("買い候補", -8.0) == -8.0


def test_simulated_return_pct_bearish_inverts_change_pct():
    assert tr._simulated_return_pct("売り候補", -8.0) == 8.0
    assert tr._simulated_return_pct("売却検討", 8.0) == -8.0


def test_resolve_predictions_accumulates_simulated_pl_for_bullish():
    record = tr._empty_record()
    record["pending"] = [_pending_entry(date="2026-01-01")]  # 買い候補
    tr.resolve_predictions(record, {"AAA": 110})  # +10%

    bucket = record["simulated_pl"]["買い候補"]
    assert bucket["trade_count"] == 1
    assert round(bucket["total_return_pct"], 2) == 10.0
    assert bucket["wins"] == 1
    assert bucket["losses"] == 0
    assert round(record["recent_resolved"][0]["sim_return_pct"], 2) == 10.0


def test_resolve_predictions_accumulates_simulated_pl_for_bearish():
    record = tr._empty_record()
    record["pending"] = [
        {
            **_pending_entry(date="2026-01-01"),
            "recommendation": "売却検討",
        }
    ]
    tr.resolve_predictions(record, {"AAA": 90})  # -10% -> 売却検討にとっては得

    bucket = record["simulated_pl"]["売却検討"]
    assert bucket["trade_count"] == 1
    assert round(bucket["total_return_pct"], 2) == 10.0
    assert bucket["wins"] == 1
    assert bucket["losses"] == 0


def test_resolve_predictions_simulated_pl_accumulates_across_multiple_trades():
    record = tr._empty_record()
    record["pending"] = [_pending_entry(symbol="AAA", date="2026-01-01")]
    tr.resolve_predictions(record, {"AAA": 110})  # +10%
    record["pending"] = [_pending_entry(symbol="BBB", date="2026-01-02")]
    tr.resolve_predictions(record, {"BBB": 95})  # -5%

    bucket = record["simulated_pl"]["買い候補"]
    assert bucket["trade_count"] == 2
    assert round(bucket["total_return_pct"], 2) == 5.0
    assert bucket["wins"] == 1
    assert bucket["losses"] == 1


def test_build_simulated_pl_summary_computes_average_and_overall():
    record = tr._empty_record()
    record["simulated_pl"] = {
        "買い候補": {"trade_count": 2, "total_return_pct": 10.0, "wins": 1, "losses": 1},
        "売却検討": {"trade_count": 1, "total_return_pct": 4.0, "wins": 1, "losses": 0},
    }
    summary = tr.build_accuracy_summary(record)
    sim = summary["simulated_pl"]

    assert sim["overall_trade_count"] == 3
    assert round(sim["overall_avg_return_pct"], 2) == round(14.0 / 3, 2)

    by_recommendation = {row["recommendation"]: row for row in sim["by_recommendation"]}
    assert round(by_recommendation["買い候補"]["avg_return_pct"], 2) == 5.0
    assert round(by_recommendation["売却検討"]["avg_return_pct"], 2) == 4.0


def test_build_simulated_pl_summary_handles_empty():
    summary = tr.build_accuracy_summary(tr._empty_record())
    sim = summary["simulated_pl"]
    assert sim["overall_trade_count"] == 0
    assert sim["overall_avg_return_pct"] is None
    assert sim["by_recommendation"] == []


def test_resolve_predictions_counts_since_improvement_when_recorded_after_cutoff():
    record = tr._empty_record()
    record["pending"] = [_pending_entry(date="2026-09-10")]  # cutoffは2026-09-08
    tr.resolve_predictions(record, {"AAA": 110})  # +10% -> correct

    assert record["summary_since_improvement"] == {"correct": 1}


def test_resolve_predictions_ignores_since_improvement_when_recorded_before_cutoff():
    record = tr._empty_record()
    record["pending"] = [_pending_entry(date="2026-01-01")]  # cutoffより前
    tr.resolve_predictions(record, {"AAA": 90})  # -10% -> incorrect

    assert record["summary_since_improvement"] == {}
    # 全期間の集計には引き続き反映される
    assert record["summary"]["買い候補"]["incorrect"] == 1


def test_build_accuracy_since_improvement_computes_accuracy_pct():
    record = tr._empty_record()
    record["pending"] = [_pending_entry(symbol="AAA", date="2026-09-10")]
    tr.resolve_predictions(record, {"AAA": 110})  # correct
    record["pending"] = [_pending_entry(symbol="BBB", date="2026-09-11")]
    tr.resolve_predictions(record, {"BBB": 90})  # incorrect
    record["pending"] = [_pending_entry(symbol="CCC", date="2026-09-12")]
    tr.resolve_predictions(record, {"CCC": 100.3})  # neutral

    summary = tr.build_accuracy_summary(record)
    since = summary["accuracy_since_improvement"]
    assert since["cohort_start"] == "2026-09-08"
    assert since["correct"] == 1
    assert since["incorrect"] == 1
    assert since["neutral"] == 1
    assert since["sample_size"] == 2
    assert round(since["accuracy_pct"], 2) == 50.0


def test_build_accuracy_since_improvement_handles_empty():
    summary = tr.build_accuracy_summary(tr._empty_record())
    since = summary["accuracy_since_improvement"]
    assert since["sample_size"] == 0
    assert since["accuracy_pct"] is None
    assert since["correct"] == 0
    assert since["incorrect"] == 0
    assert since["neutral"] == 0


def _record_one(horizon):
    record = tr._empty_record()
    result = {"symbol": "AAA", "recommendation": "買い候補", "score": 30, "price_stats": {"latest_close": 100}}
    if horizon is not None:
        result["horizon"] = horizon
    tr.record_predictions(record, "candidate", [result])
    return record["pending"][0]


def _days_until_resolve(entry):
    return (dt.date.fromisoformat(entry["resolve_after"]) - tr._today()).days


def test_record_predictions_long_horizon_resolves_after_180_days():
    entry = _record_one("中長期")
    assert entry["horizon"] == "中長期"
    assert _days_until_resolve(entry) == 180


def test_record_predictions_short_horizon_resolves_after_30_days():
    entry = _record_one("短期")
    assert entry["horizon"] == "短期"
    assert _days_until_resolve(entry) == 30


def test_record_predictions_missing_or_unknown_horizon_uses_default_window():
    assert _days_until_resolve(_record_one(None)) == 30
    unknown = _record_one("超長期")
    assert unknown["horizon"] is None
    assert _days_until_resolve(unknown) == 30


def test_resolve_predictions_tracks_accuracy_by_horizon():
    record = tr._empty_record()
    record["pending"] = [
        {**_pending_entry(symbol="AAA"), "horizon": "中長期"},
        {**_pending_entry(symbol="BBB"), "horizon": "短期"},
        _pending_entry(symbol="CCC"),  # horizon無し（導入前の記録）は期間別の集計に入れない
    ]
    tr.resolve_predictions(record, {"AAA": 110, "BBB": 90, "CCC": 110})

    assert record["summary_by_horizon"]["中長期"] == {"correct": 1, "incorrect": 0, "neutral": 0}
    assert record["summary_by_horizon"]["短期"] == {"correct": 0, "incorrect": 1, "neutral": 0}
    assert len(record["summary_by_horizon"]) == 2

    rows = {r["horizon"]: r for r in tr.build_accuracy_summary(record)["horizon_breakdown"]}
    assert rows["中長期"]["accuracy_pct"] == 100.0
    assert rows["短期"]["accuracy_pct"] == 0.0


def test_load_track_record_adds_horizon_bucket_to_old_files(tmp_path):
    path = tmp_path / "track_record.json"
    path.write_text('{"pending": [], "summary": {}, "recent_resolved": []}', encoding="utf-8")
    record = tr.load_track_record(path)
    assert record["summary_by_horizon"] == {}
    assert tr.build_accuracy_summary(record)["horizon_breakdown"] == []


def test_record_predictions_stores_benchmark_and_subscores():
    record = tr._empty_record()
    results = [{
        "symbol": "AAA", "name": "AAA", "recommendation": "買い候補", "score": 30,
        "subscores": {"trend": 40, "news": 20, "macro": 25},
        "price_stats": {"latest_close": 100.0, "benchmark_symbol": "^N225"},
    }]
    tr.record_predictions(record, "candidate", results, {"^N225": 50000.0})
    entry = record["pending"][0]
    assert entry["benchmark_symbol"] == "^N225"
    assert entry["benchmark_price_at_prediction"] == 50000.0
    assert entry["subscores"] == {"trend": 40, "news": 20, "macro": 25}


def test_resolve_predictions_scores_against_benchmark_and_subscores():
    record = tr._empty_record()
    entry = _pending_entry(theme="半導体")
    entry.update(benchmark_symbol="^N225", benchmark_price_at_prediction=100.0,
                 subscores={"trend": 40, "news": -30, "macro": 5})
    record["pending"] = [entry]
    # 銘柄は+5%だが、市場平均は+10% → 値上がりでは的中、市場平均比では-5%で不的中
    tr.resolve_predictions(record, {"AAA": 105.0, "^N225": 110.0})
    assert record["summary"]["買い候補"]["correct"] == 1
    assert record["summary_relative"]["買い候補"]["incorrect"] == 1
    assert record["summary_relative_by_theme"]["半導体"]["incorrect"] == 1
    # 値動き(+40)は上昇を見込んで外れ、ニュース(-30)は下落を見込んで的中、マクロ(+5)は材料なしで数えない
    assert record["summary_by_subscore"]["trend"]["incorrect"] == 1
    assert record["summary_by_subscore"]["news"]["correct"] == 1
    assert "macro" not in record["summary_by_subscore"]
    resolved = record["recent_resolved"][0]
    assert round(resolved["excess_pct"], 6) == -5.0
    assert resolved["outcome_relative"] == "incorrect"


def test_resolve_predictions_without_benchmark_keeps_absolute_only():
    record = tr._empty_record()
    record["pending"] = [_pending_entry()]
    tr.resolve_predictions(record, {"AAA": 105.0})
    assert record["summary"]["買い候補"]["correct"] == 1
    assert record["summary_relative"] == {}
    assert record["recent_resolved"][0]["excess_pct"] is None


def test_low_reliability_themes_need_both_overall_and_recent_low(monkeypatch):
    monkeypatch.setattr(tr, "_today", lambda: dt.date(2026, 12, 2))
    record = tr._empty_record()
    record["summary_relative_by_theme"] = {
        "暗号資産": {"correct": 5, "incorrect": 20, "neutral": 0},   # 全期間 20%
        "半導体": {"correct": 30, "incorrect": 35, "neutral": 0},    # 全期間 46% → 直近が低くても下げない
        "国内グロース": {"correct": 4, "incorrect": 16, "neutral": 0},  # 全期間 20% だが直近は回復
    }
    record["summary_by_theme"] = {"食品": {"correct": 1, "incorrect": 2, "neutral": 0}}  # 全期間の件数不足
    record["recent_by_theme"] = {
        "2026-09-20": {"国内グロース": {"correct": 0, "incorrect": 30, "neutral": 0}},  # 60日より前 → 数えない
        "2026-10-10": {"暗号資産": {"correct": 3, "incorrect": 13, "neutral": 1},   # 直近 19%
                       "半導体": {"correct": 4, "incorrect": 16, "neutral": 0},    # 直近 20%
                       "国内グロース": {"correct": 10, "incorrect": 8, "neutral": 0},  # 直近 56%
                       "食品": {"correct": 1, "incorrect": 15, "neutral": 0}},     # 直近 6%
    }
    themes = tr.low_reliability_themes(record)
    assert set(themes) == {"暗号資産"}
    info = themes["暗号資産"]
    assert info["basis"] == "直近60日の判定" and info["sample_size"] == 16 and round(info["accuracy_pct"]) == 19
    assert info["overall_sample_size"] == 25 and info["overall_pct"] == 20.0


def test_check_interim_records_once_after_14_days(monkeypatch):
    monkeypatch.setattr(tr, "_today", lambda: dt.date(2026, 12, 2))
    record = tr._empty_record()
    old = _pending_entry(symbol="AAA", date="2026-11-17", theme="銀行")  # 15日前
    old.update(benchmark_symbol="1306.T", benchmark_price_at_prediction=400.0)
    young = _pending_entry(symbol="BBB", date="2026-11-25")  # 7日前 → まだ
    sell = _pending_entry(symbol="CCC", date="2026-11-10", theme="半導体")
    sell.update(recommendation="売り候補", score=-30)  # 指数の値が無い → 値上がり・値下がりで採点
    noprice = _pending_entry(symbol="DDD", date="2026-11-10")
    record["pending"] = [old, young, sell, noprice]
    prices = {"AAA": 102.0, "BBB": 50.0, "CCC": 110.0, "1306.T": 440.0}
    assert tr.check_interim(record, prices) == 2
    assert old["interim"] == {"date": "2026-12-02", "change_pct": 2.0, "excess_pct": -8.0, "outcome": "incorrect"}
    assert "interim" not in young and "interim" not in noprice
    assert sell["interim"]["outcome"] == "incorrect" and sell["interim"]["excess_pct"] is None
    # 2回目は書き換えない
    assert tr.check_interim(record, {**prices, "AAA": 200.0}) == 0
    assert old["interim"]["change_pct"] == 2.0

    rows = {b["recommendation"]: b for b in tr.interim_breakdown(record)}
    assert rows["買い候補"]["sample_size"] == 1 and rows["買い候補"]["avg_excess_pct"] == -8.0
    assert rows["売り候補"]["incorrect"] == 1 and rows["売り候補"]["avg_excess_pct"] is None
    # 30日より前に出した判定と、様子見に下げた判定は途中経過に入れない
    sell["date"] = "2026-10-30"
    old["guarded"] = "hot"
    assert tr.interim_breakdown(record) == []


def test_recent_theme_breakdown_mixes_resolved_and_interim(monkeypatch):
    monkeypatch.setattr(tr, "_today", lambda: dt.date(2026, 12, 2))
    record = tr._empty_record()
    record["recent_by_theme"] = {"2026-10-15": {"半導体": {"correct": 1, "incorrect": 3, "neutral": 0}}}
    p = _pending_entry(symbol="AAA", date="2026-11-17", theme="半導体")
    p["interim"] = {"date": "2026-12-01", "change_pct": 8.0, "excess_pct": 3.0, "outcome": "correct"}
    record["pending"] = [p]
    (row,) = tr.recent_theme_breakdown(record)
    assert (row["theme"], row["correct"], row["incorrect"]) == ("半導体", 2, 3)
    summary = tr.build_accuracy_summary(record)
    assert summary["recent_window_days"] == 60 and summary["recent_theme_breakdown"][0]["sample_size"] == 5
    assert summary["interim_after_days"] == 14 and summary["interim_window_days"] == 30


def test_resolve_predictions_logs_recent_theme_and_prunes_old(monkeypatch):
    monkeypatch.setattr(tr, "_today", lambda: dt.date(2026, 12, 2))
    record = tr._empty_record()
    record["recent_by_theme"] = {"2026-09-01": {"銀行": {"correct": 5, "incorrect": 0, "neutral": 0}}}
    a = _pending_entry(symbol="AAA", date="2026-11-01", theme="銀行")
    a.update(resolve_after="2026-12-01", benchmark_symbol="1306.T", benchmark_price_at_prediction=400.0)
    record["pending"] = [a]
    # 株 +5%、TOPIX +10% → 指数比で外れ
    tr.resolve_predictions(record, {"AAA": 105.0, "1306.T": 440.0})
    assert record["recent_by_theme"] == {"2026-11-01": {"銀行": {"correct": 0, "incorrect": 1, "neutral": 0}}}


def test_build_accuracy_summary_includes_relative_and_subscores():
    record = tr._empty_record()
    record["summary_relative"] = {"買い候補": {"correct": 3, "incorrect": 1, "neutral": 0}}
    record["summary_by_subscore"] = {"news": {"correct": 2, "incorrect": 2, "neutral": 0}}
    summary = tr.build_accuracy_summary(record)
    assert summary["relative_accuracy_pct"] == 75.0
    assert summary["relative_sample_size"] == 4
    assert summary["subscore_breakdown"][0]["label"] == "ニュース"
    assert summary["low_reliability_themes"] == {}


def test_resolve_predictions_counts_outcomes_by_model():
    record = tr._empty_record()
    a = _pending_entry(symbol="AAA")
    a.update(model="gemini-flash-latest", benchmark_symbol="^N225", benchmark_price_at_prediction=100.0)
    b = _pending_entry(symbol="BBB")
    b.update(model="gemini-flash-lite-latest")
    record["pending"] = [a, b]
    # AAAは+5%でも市場平均+10%に負けて不的中、BBBは市場平均比が無いので値上がりで的中
    tr.resolve_predictions(record, {"AAA": 105.0, "BBB": 105.0, "^N225": 110.0})
    assert record["summary_by_model"]["gemini-flash-latest"]["incorrect"] == 1
    assert record["summary_by_model"]["gemini-flash-lite-latest"]["correct"] == 1
    models = {b["model"] for b in tr.build_accuracy_summary(record)["model_breakdown"]}
    assert models == {"gemini-flash-latest", "gemini-flash-lite-latest"}


def test_dump_track_record_keeps_content_and_puts_one_pending_per_line():
    import json

    import track_record

    record = track_record._empty_record()
    record["pending"] = [{"id": "a", "symbol": "7203.T", "name": "トヨタ"}, {"id": "b", "symbol": "AAPL"}]
    record["summary"] = {"買い候補": {"hit": 1, "miss": 2}}
    text = track_record.dump_track_record(record)
    assert json.loads(text) == record
    assert '    {"id":"a","symbol":"7203.T","name":"トヨタ"},' in text.splitlines()
    empty = track_record._empty_record()
    assert json.loads(track_record.dump_track_record(empty)) == empty


def test_score_band_breakdown_splits_buys_at_25_and_keeps_guarded(monkeypatch):
    """買い候補をスコア25以上と未満に分けた途中成績（2026-12-18〜）。様子見に下げた判定も、AIの点として数える。"""
    monkeypatch.setattr(tr, "_today", lambda: dt.date(2026, 12, 18))

    def entry(symbol, score, excess, date="2026-12-01", **extra):
        p = _pending_entry(symbol=symbol, date=date, score=score)
        outcome = "correct" if excess > 1 else "incorrect" if excess < -1 else "neutral"
        p["interim"] = {"date": "2026-12-15", "change_pct": excess, "excess_pct": excess, "outcome": outcome}
        p.update(extra)
        return p

    record = tr._empty_record()
    record["pending"] = [
        entry("A", 30, -5.0),
        entry("B", 25, -3.0, guarded="volatile"),  # 様子見に下げた判定も数える
        entry("C", 40, 4.0),
        entry("D", 15, 3.0),
        entry("E", 24, 2.0),
        entry("F", 20, -2.0),
        entry("G", 50, 9.0, date="2026-11-10"),  # 30日より前 → 数えない
        {**entry("H", 35, -9.0), "recommendation": "売り候補"},  # 買い候補だけ
    ]
    no_index = entry("I", 30, 5.0)
    no_index["interim"]["excess_pct"] = None  # 指数と比べていない（つみたて枠など）→ 数えない
    record["pending"].append(no_index)

    rows = tr.score_band_breakdown(record)
    assert [r["band"] for r in rows] == ["スコア25以上", "スコア25未満"]
    high, low = rows
    assert high["high"] and high["sample_size"] == 3 and high["correct"] == 1 and round(high["avg_excess_pct"], 2) == -1.33
    assert not low["high"] and low["sample_size"] == 3 and low["correct"] == 2
    summary = tr.build_accuracy_summary(record)
    assert summary["score_band_high"] == 25 and len(summary["score_band_breakdown"]) == 2


def test_all_calls_vs_market_compares_buying_every_call_with_the_index(monkeypatch):
    """買い候補・売り候補・厳選を全部同じ金額ずつ買った（売った）場合と、同じ日に市場平均を買った場合（2026-12-18〜）。"""
    monkeypatch.setattr(tr, "_today", lambda: dt.date(2026, 12, 18))

    def entry(symbol, change, excess, rec="買い候補", date="2026-12-01", **extra):
        p = _pending_entry(symbol=symbol, date=date)
        p["recommendation"] = rec
        p["interim"] = {"date": "2026-12-15", "change_pct": change, "excess_pct": excess, "outcome": "neutral"}
        p.update(extra)
        return p

    record = tr._empty_record()
    assert tr.all_calls_vs_market(record) == {"buy": None, "sell": None, "pick": None}
    record["pending"] = [
        entry("A", 5.0, 3.0),  # 市場平均 +2.0
        entry("B", -1.0, -4.0),  # 市場平均 +3.0
        entry("C", 9.0, 9.0, guarded="volatile"),  # 様子見に下げた → 数えない
        entry("D", 9.0, 9.0, date="2026-11-10"),  # 30日より前 → 数えない
        entry("E", -3.0, -5.0, rec="売り候補"),  # 市場平均 +2.0
        entry("F", 2.0, 1.0, rec="売却検討"),  # 売却検討は数えない
        entry("G", 4.0, 1.0, pick=True, date="2026-11-01"),  # 厳選は期間で区切らない
        entry("H", 7.0, None),  # 指数と比べていない（つみたて枠など）→ 数えない
        _pending_entry(symbol="I", date="2026-12-10"),  # 途中経過がまだ
    ]

    result = tr.all_calls_vs_market(record)
    assert result["buy"] == {"sample_size": 2, "avg_change_pct": 2.0, "market_change_pct": 2.5, "gap_pct": -0.5}
    assert result["sell"] == {"sample_size": 1, "avg_change_pct": -3.0, "market_change_pct": 2.0, "gap_pct": -5.0}
    assert result["pick"] == {"sample_size": 1, "avg_change_pct": 4.0, "market_change_pct": 3.0, "gap_pct": 1.0}
    assert tr.build_accuracy_summary(record)["vs_market"] == result
