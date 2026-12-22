from history import apply_group_results, build_key, fill_failed_from_history, load_history, save_history


def test_build_key_holding_includes_purchase_date():
    assert build_key("holding", "AAPL", "2026-01-01") == "holding:AAPL:2026-01-01"


def test_build_key_non_holding_ignores_purchase_date():
    assert build_key("watchlist", "AAPL") == "watchlist:AAPL"
    assert build_key("candidate", "AAPL", "2026-01-01") == "candidate:AAPL"


def test_load_history_missing_file_returns_empty_dict(tmp_path):
    assert load_history(tmp_path / "does_not_exist.json") == {}


def test_load_history_corrupt_file_returns_empty_dict(tmp_path):
    path = tmp_path / "history.json"
    path.write_text("{not valid json", encoding="utf-8")
    assert load_history(path) == {}


def test_save_and_load_roundtrip(tmp_path):
    path = tmp_path / "history.json"
    data = {"watchlist:AAPL": {"recommendation": "買い候補", "score": 70}}
    save_history(path, data)
    assert load_history(path) == data


def test_apply_group_results_records_successful_analysis():
    history = {}
    results = [
        {
            "symbol": "AAPL",
            "recommendation": "買い候補",
            "score": 70,
            "reasoning": "好材料",
            "price_stats": {"latest_close": 200.0},
            "analysis_failed": False,
        }
    ]
    apply_group_results(history, "watchlist", results)
    assert history["watchlist:AAPL"]["recommendation"] == "買い候補"
    assert history["watchlist:AAPL"]["latest_close"] == 200.0


def test_apply_group_results_keeps_previous_entry_on_failure():
    history = {"watchlist:AAPL": {"recommendation": "買い候補", "score": 70}}
    results = [{"symbol": "AAPL", "analysis_failed": True}]
    apply_group_results(history, "watchlist", results)
    # 分析失敗時は前回のエントリをそのまま残す
    assert history["watchlist:AAPL"]["recommendation"] == "買い候補"


def test_apply_group_results_prunes_removed_tickers():
    history = {"watchlist:AAPL": {"recommendation": "買い候補"}, "watchlist:MSFT": {"recommendation": "様子見"}}
    # 今回の結果にAAPLしか含まれない -> MSFTのエントリは削除される
    results = [
        {
            "symbol": "AAPL",
            "recommendation": "買い候補",
            "score": 70,
            "reasoning": "",
            "price_stats": {},
            "analysis_failed": False,
        }
    ]
    apply_group_results(history, "watchlist", results)
    assert "watchlist:MSFT" not in history
    assert "watchlist:AAPL" in history


def test_fill_failed_from_history_uses_previous_judgement():
    history = {
        "watchlist:AAPL": {
            "date": "2026-10-27",
            "recommendation": "買い候補",
            "score": 32,
            "reasoning": "前回の理由",
            "horizon": "短期",
        }
    }
    results = [{"symbol": "AAPL", "analysis_failed": True, "recommendation": "分析失敗", "score": None}]
    assert fill_failed_from_history(history, "watchlist", results) == 1
    r = results[0]
    assert (r["recommendation"], r["score"], r["reasoning"], r["horizon"]) == ("買い候補", 32, "前回の理由", "短期")
    assert r["stale_date"] == "2026-10-27"
    # 的中率の記録・履歴の更新から外すため、失敗フラグは残す
    assert r["analysis_failed"] is True


def test_fill_failed_from_history_skips_success_and_missing_history():
    history = {"watchlist:AAPL": {"date": "2026-10-27", "recommendation": "様子見", "score": 0}}
    ok = {"symbol": "AAPL", "analysis_failed": False, "recommendation": "買い候補", "score": 40}
    new = {"symbol": "MSFT", "analysis_failed": True, "recommendation": "分析失敗", "score": None}
    assert fill_failed_from_history(history, "watchlist", [ok, new]) == 0
    assert ok["recommendation"] == "買い候補"
    assert new["recommendation"] == "分析失敗"


def test_fill_failed_from_history_holding_key_uses_purchase_date():
    history = {"holding:LMT:2026-10-27": {"date": "2026-10-27", "recommendation": "保有継続", "score": None}}
    results = [
        {"symbol": "LMT", "purchase_date": "2026-07-24", "analysis_failed": True, "recommendation": "分析失敗"},
        {"symbol": "LMT", "purchase_date": "2026-10-27", "analysis_failed": True, "recommendation": "分析失敗"},
    ]
    assert fill_failed_from_history(history, "holding", results) == 1
    assert [r["recommendation"] for r in results] == ["分析失敗", "保有継続"]


def test_apply_group_results_records_horizon():
    history = {}
    results = [{"symbol": "AAPL", "recommendation": "様子見", "score": 5, "horizon": "中長期", "analysis_failed": False}]
    apply_group_results(history, "watchlist", results)
    assert history["watchlist:AAPL"]["horizon"] == "中長期"


def test_apply_group_results_does_not_touch_other_groups():
    history = {"holding:AAPL:2026-01-01": {"recommendation": "保有継続"}}
    results = []  # watchlistグループの結果が0件でも、holdingグループのエントリは残す
    apply_group_results(history, "watchlist", results)
    assert "holding:AAPL:2026-01-01" in history


def test_next_streak_counts_days_of_the_same_action_call():
    """買い候補・売り候補・売却検討が何日連続か（2026-12-22〜）。様子見などは数えない。"""
    from history import next_streak

    prev = {"date": "2026-12-20", "streak": {"recommendation": "買い候補", "days": 3}}
    assert next_streak(prev, "買い候補", "2026-12-21") == 4
    assert next_streak(prev, "買い候補", "2026-12-20") == 3  # 同じ日にもう一度実行しても増やさない
    assert next_streak(prev, "買い候補", "2026-12-23") == 4  # 3日空いたところまでは連続とみなす
    assert next_streak(prev, "買い候補", "2026-12-24") == 1  # 4日以上空いたら数え直す
    assert next_streak(prev, "売り候補", "2026-12-21") == 1  # 判定が変わったら1日目
    assert next_streak(prev, "様子見", "2026-12-21") is None
    assert next_streak(prev, "保有継続", "2026-12-21") is None
    assert next_streak(None, "売却検討", "2026-12-21") == 1
    assert next_streak({"date": "2026-12-20"}, "買い候補", "2026-12-21") == 1  # この機能の前の記録


def test_apply_group_results_stores_the_streak_of_the_shown_call():
    """履歴には、ページに出す判定（様子見に下げたあと）の連続日数を残す。"""
    import history as h

    history = {"watchlist:A": {"date": "2000-01-01", "recommendation": "買い候補",
                               "streak": {"recommendation": "買い候補", "days": 2}}}
    today = h.today_str()
    history["watchlist:A"]["date"] = (h.dt.date.fromisoformat(today) - h.dt.timedelta(days=1)).isoformat()
    results = [
        {"symbol": "A", "recommendation": "買い候補", "score": 30},
        {"symbol": "B", "recommendation": "様子見", "score": 0, "guard": {"ai_recommendation": "買い候補", "reason": "volatile"}},
    ]
    h.apply_group_results(history, "watchlist", results)
    assert history["watchlist:A"]["streak"] == {"recommendation": "買い候補", "days": 3}
    assert "streak" not in history["watchlist:B"]  # 様子見に下げたので、AIは買い候補でもページの判定は様子見
    assert history["watchlist:B"]["recommendation"] == "買い候補"


def test_annotate_streaks_marks_results_and_keeps_the_previous_count_for_failures():
    import history as h

    today = h.today_str()
    yesterday = (h.dt.date.fromisoformat(today) - h.dt.timedelta(days=1)).isoformat()
    history = {
        "candidate:A": {"date": yesterday, "streak": {"recommendation": "買い候補", "days": 4}},
        "candidate:F": {"date": yesterday, "streak": {"recommendation": "売り候補", "days": 7}},
        "holding:H:2026-01-01": {"date": yesterday, "streak": {"recommendation": "売却検討", "days": 2}},
    }
    results = [
        {"symbol": "A", "recommendation": "買い候補"},
        {"symbol": "N", "recommendation": "売り候補"},
        {"symbol": "Q", "recommendation": "様子見"},
        # 分析に失敗して前回の判定を表示している銘柄は、前回の連続日数のまま（増やさない）
        {"symbol": "F", "recommendation": "売り候補", "analysis_failed": True},
    ]
    h.annotate_streaks(history, "candidate", results)
    assert [r["streak_days"] for r in results] == [5, 1, None, 7]
    holdings = [{"symbol": "H", "purchase_date": "2026-01-01", "recommendation": "売却検討"}]
    h.annotate_streaks(history, "holding", holdings)
    assert holdings[0]["streak_days"] == 3
