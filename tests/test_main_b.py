import datetime as dt
import json

import pytest

import main_b

TODAY = dt.date(2026, 12, 9)


@pytest.fixture(autouse=True)
def _stocks_mode(monkeypatch):
    """ここより前のテストは前の比べ方（買い/売り）用。保有銘柄のテストは B_TARGET=holding にする。"""
    monkeypatch.setenv("B_TARGET", "stocks")


def _pool():
    return [
        ("watchlist", {"symbol": "AAA", "name": "A社", "market": "US"}),
        ("candidate", {"symbol": "BBB.T", "name": "B社", "market": "JP"}),
        ("candidate", {"symbol": "CCC.T", "name": "C社", "market": "JP"}),
        ("yutai", {"symbol": "DDD.T", "name": "D社", "market": "JP"}),
    ]


def test_load_pool_skips_crypto_etf_and_duplicates(tmp_path):
    (tmp_path / "watchlist.yaml").write_text(
        "tickers:\n- {symbol: AAA, name: A, market: US}\n- {symbol: ETF1, name: E, market: ETF}\n", encoding="utf-8"
    )
    (tmp_path / "candidate_pool.yaml").write_text(
        "candidates:\n- {symbol: AAA, name: A, market: US}\n- {symbol: BTC-USD, name: B, market: 暗号資産}\n"
        "- {symbol: BBB.T, name: B, market: JP}\n",
        encoding="utf-8",
    )
    pool = main_b.load_pool(tmp_path)
    assert [(g, t["symbol"]) for g, t in pool] == [("watchlist", "AAA"), ("candidate", "BBB.T")]


def test_only_stocks_judged_by_app_a_today_are_selected_oldest_first():
    a_history = {
        "watchlist:AAA": {"date": "2026-12-09", "recommendation": "買い候補", "score": 30},
        "candidate:BBB.T": {"date": "2026-12-08", "recommendation": "売り候補"},  # 今日ではない
        "candidate:CCC.T": {"date": "2026-12-09", "recommendation": "様子見"},
        "yutai:DDD.T": {"date": "2026-12-09", "recommendation": "買い候補"},
    }
    a_today = main_b.a_judgments_today(a_history, _pool(), TODAY)
    assert set(a_today) == {"AAA", "CCC.T", "DDD.T"}
    b_history = {"watchlist:AAA": {"date": "2026-12-08"}, "yutai:DDD.T": {"date": "2026-12-05"}}
    selected = main_b.select_today(_pool(), a_today, b_history, 2)
    # Bがまだ分析していない CCC.T → いちばん前に分析した DDD.T
    assert [t["symbol"] for _, t in selected] == ["CCC.T", "DDD.T"]


def test_daily_stocks_come_first_and_rest_rotates():
    a_today = {s: {"recommendation": "様子見"} for s in ("AAA", "BBB.T", "CCC.T", "DDD.T")}
    b_history = {"watchlist:AAA": {"date": "2026-12-08"}, "candidate:CCC.T": {"date": "2026-12-01"}}
    selected = main_b.select_today(_pool(), a_today, b_history, 3, ["DDD.T", "ZZZ.T", "DDD.T"])
    # 毎日の DDD.T → まだ判定していない BBB.T → いちばん前に判定した CCC.T（ZZZ.T はAの判定が無いので外す）
    assert [t["symbol"] for _, t in selected] == ["DDD.T", "BBB.T", "CCC.T"]
    assert [t["symbol"] for _, t in main_b.select_today(_pool(), a_today, {}, 1, ["DDD.T", "AAA"])] == ["DDD.T"]


def test_settings_file(tmp_path):
    path = tmp_path / "app_b.yaml"
    path.write_text("max_stocks: 8\ndaily:\n  - symbol: 7203.T\n  - symbol: 4502.T\n", encoding="utf-8")
    settings = main_b.load_settings(path)
    assert main_b.daily_symbols(settings) == ["7203.T", "4502.T"]
    assert main_b._max_stocks(settings) == 8
    assert main_b.load_settings(tmp_path / "none.yaml") == {}


def test_repository_settings_daily_stocks_are_in_the_pool():
    pool = {t["symbol"] for _, t in main_b.load_pool(main_b._CONFIG_DIR)}
    daily = main_b.daily_symbols(main_b.load_settings())
    assert set(daily) == {"285A.T", "6857.T", "7203.T", "4502.T", "9432.T", "9434.T"}
    assert set(daily) <= pool


def _result(symbol, rec, price=100.0, failed=False):
    return {
        "symbol": symbol, "name": symbol, "market": "JP", "recommendation": rec, "score": 20,
        "analysis_failed": failed, "reasoning": "理由", "model": "llama",
        "price_stats": {"latest_close": price, "benchmark_symbol": "1306.T", "benchmark_price": 1000.0},
    }


def test_build_entries_pairs_a_and_b_and_skips_failed():
    a_today = {"AAA": {"recommendation": "買い候補", "score": 30}, "BBB.T": {"recommendation": "様子見"}}
    results = [_result("AAA", "売り候補"), _result("BBB.T", "買い候補", failed=True)]
    entries = main_b.build_entries(results, {"AAA": "watchlist", "BBB.T": "candidate"}, a_today, TODAY)
    assert len(entries) == 1
    e = entries[0]
    assert e["a"]["recommendation"] == "買い候補" and e["b"]["recommendation"] == "売り候補"
    assert e["resolve_after"] == "2027-01-08" and e["benchmark_price"] == 1000.0


def test_judge():
    assert main_b.judge("買い候補", 3) == "hit"
    assert main_b.judge("買い候補", -3) == "miss"
    assert main_b.judge("売り候補", -3) == "hit"
    assert main_b.judge("売り候補", 0.5) == "even"
    assert main_b.judge("様子見", 10) == "none"


def test_exactly_one_percent_is_not_scored():
    entries = [_entry("AAA", "買い候補", "買い候補")]
    main_b.resolve_entries(entries, {"AAA": 103.0, "1306.T": 1020.0}, TODAY)  # 3% − 2% = 1%
    assert entries[0]["result"]["a"] == "even"


def _entry(symbol, a_rec, b_rec, date="2026-11-01", resolve_after="2026-12-01"):
    return {
        "date": date, "group": "candidate", "symbol": symbol, "name": symbol, "market": "JP",
        "price": 100.0, "benchmark_symbol": "1306.T", "benchmark_price": 1000.0, "resolve_after": resolve_after,
        "a": {"recommendation": a_rec, "score": 20}, "b": {"recommendation": b_rec, "score": -20},
    }


def test_resolve_and_summarize():
    entries = [
        _entry("AAA", "買い候補", "売り候補"),  # 株価+10%・指数+2% → 指数より+8%: Aの勝ち
        _entry("BBB", "買い候補", "買い候補"),  # 指数より−8%: 両方外れ
        _entry("CCC", "様子見", "売り候補"),  # 指数より−8%: Bの勝ち
        _entry("DDD", "買い候補", "買い候補", resolve_after="2026-12-20"),  # まだ
        _entry("EEE", "買い候補", "様子見"),  # 今の値段が取れない → 次回
    ]
    prices = {"AAA": 110.0, "BBB": 94.0, "CCC": 94.0, "DDD": 120.0, "1306.T": 1020.0}
    assert main_b.resolve_entries(entries, prices, TODAY) == 3
    assert entries[0]["result"]["excess_pct"] == 8.0
    assert "result" not in entries[3] and "result" not in entries[4]
    s = main_b.summarize(entries)
    assert s["resolved"] == 3 and s["pending"] == 2
    assert s["per_ai"]["a"]["hit"] == 1 and s["per_ai"]["a"]["miss"] == 1 and s["per_ai"]["a"]["rate"] == 50
    assert s["per_ai"]["b"]["hit"] == 1 and s["per_ai"]["b"]["miss"] == 2 and s["per_ai"]["b"]["rate"] == 33
    assert s["split"] == {"count": 2, "a_wins": 1, "b_wins": 1}
    assert s["agree"]["count"] == 1 and s["agree"]["miss"] == 1
    # 一度答え合わせしたものはやり直さない
    assert main_b.resolve_entries(entries, {"AAA": 50.0, "1306.T": 1000.0}, TODAY) == 0


def test_update_b_history_keeps_stocks_not_analyzed_today():
    history = {"yutai:DDD.T": {"date": "2026-12-05"}}
    main_b.update_b_history(
        history, [_result("AAA", "買い候補"), _result("BBB.T", "様子見", failed=True)],
        {"AAA": "watchlist", "BBB.T": "candidate"}, TODAY,
    )
    assert set(history) == {"yutai:DDD.T", "watchlist:AAA"}
    assert history["watchlist:AAA"]["date"] == "2026-12-09"


def test_render_page_without_data_and_with_data(tmp_path):
    out = tmp_path / "b" / "index.html"
    main_b.render(main_b.build_view({"entries": []}, TODAY), out)
    # 前のURL（docs/b/index.html）は、いつものページの「AIくらべ」の欄へ送る
    assert 'url=../#compare' in out.read_text(encoding="utf-8")
    fragment = tmp_path / "b" / "compare.html"
    html = fragment.read_text(encoding="utf-8")
    assert "まだ答え合わせが済んだ判定はありません" in html and "OPENROUTER_API_KEY" in html
    assert "<html" not in html and "<style" not in html

    entries = [_entry("AAA", "買い候補", "売り候補")]
    main_b.resolve_entries(entries, {"AAA": 110.0, "1306.T": 1020.0}, TODAY)
    entries.append(_entry("BBB", "買い候補", "買い候補", date="2026-12-09", resolve_after="2027-01-08"))
    entries[-1]["b"]["model"] = "meta-llama/llama-3.3-70b-instruct:free"
    compare = {"entries": entries}
    saved = json.dumps(compare, ensure_ascii=False)
    main_b.render(main_b.build_view(compare, TODAY), out)
    html = fragment.read_text(encoding="utf-8")
    assert "今日の判定のくらべ" in html and "同じ判定" in html and "Llama（アプリB）" in html
    assert "最近の答え合わせ" in html and "+8.0%" in html and "◯" in html and "✕" in html
    # 表示用の項目が記録（compare.json）に混ざらない
    assert json.dumps(compare, ensure_ascii=False) == saved


def test_main_without_key_only_renders(tmp_path, monkeypatch):
    monkeypatch.setattr(main_b, "_COMPARE_PATH", tmp_path / "data" / "compare.json")
    monkeypatch.setattr(main_b, "_B_HISTORY_PATH", tmp_path / "data" / "history.json")
    monkeypatch.setattr(main_b, "_OUTPUT_PATH", tmp_path / "docs" / "index.html")
    monkeypatch.setattr(main_b, "load_dotenv", lambda *a, **k: None)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("AI_PROVIDER", "")  # main が書き換えるのを、テストのあとで元に戻す
    called = []
    monkeypatch.setattr(main_b, "_analyze_today", lambda *a: called.append(1) or [])
    main_b.main()
    assert called == [] and (tmp_path / "docs" / "index.html").exists()


def test_analyze_today_pairs_with_app_a(tmp_path, monkeypatch):
    import fetch_news
    import fetch_prices
    import main

    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "watchlist.yaml").write_text(
        "tickers:\n- {symbol: AAA, name: A, market: US}\n- {symbol: BBB, name: B, market: US}\n", encoding="utf-8"
    )
    a_history = tmp_path / "a.json"
    a_history.write_text(json.dumps({"watchlist:AAA": {"date": "2026-12-09", "recommendation": "様子見"}}), encoding="utf-8")
    monkeypatch.setattr(main_b, "_CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(main_b, "_A_HISTORY_PATH", a_history)
    monkeypatch.setenv("OPENROUTER_MODEL", "meta-llama/llama-3.3-70b-instruct:free")  # モデル一覧を取りに行かない
    monkeypatch.setattr(fetch_news, "fetch_macro_news", lambda *a: [])
    monkeypatch.setattr(fetch_prices, "fetch_benchmarks", lambda: {"^GSPC": {"latest_close": 7000.0}})
    seen = []

    def fake_group(label, tickers, *args, **kwargs):
        seen.extend(t["symbol"] for t in tickers)
        return [{**_result(t["symbol"], "買い候補"), "price_stats": {"latest_close": 10.0, "benchmark_symbol": "^GSPC"}}
                for t in tickers]

    monkeypatch.setattr(main, "_analyze_group", fake_group)
    b_history = {}
    entries = main_b._analyze_today(TODAY, b_history, {})
    assert seen == ["AAA"]  # Aが今日判定していない BBB は分析しない
    assert entries[0]["a"]["recommendation"] == "様子見" and entries[0]["b"]["recommendation"] == "買い候補"
    assert entries[0]["benchmark_price"] == 7000.0
    assert "watchlist:AAA" in b_history


def test_score_counts_only_the_current_ai():
    old = _entry("AAA", "買い候補", "売り候補")
    old["b"]["model"] = "nvidia/nemotron-3-ultra-550b-a55b:free"
    new = _entry("BBB", "買い候補", "買い候補")
    new["b"]["model"] = "Llama-4-Maverick-17B-128E-Instruct-FP8"
    entries = [old, new]
    main_b.resolve_entries(entries, {"AAA": 110.0, "BBB": 110.0, "1306.T": 1000.0}, TODAY)
    view = main_b.build_view({"entries": entries}, TODAY)
    assert view["b_short"] == "Llama"
    assert view["summary"]["resolved"] == 1 and view["summary"]["other_ai"] == 1
    assert view["summary"]["per_ai"]["b"]["hit"] == 1 and view["summary"]["per_ai"]["b"]["miss"] == 0


def test_interim_score_after_14_days():
    young = _entry("AAA", "買い候補", "売り候補", date="2026-11-30", resolve_after="2026-12-30")  # 9日
    mid = _entry("BBB", "買い候補", "売り候補", date="2026-11-20", resolve_after="2026-12-20")  # 19日
    entries = [young, mid]
    prices = {"AAA": 110.0, "BBB": 110.0, "1306.T": 1000.0}
    assert main_b.resolve_entries(entries, prices, TODAY) == 0
    assert "interim" not in young and mid["interim"]["a"] == "hit" and mid["interim"]["b"] == "miss"
    assert "result" not in mid
    # 一度付けた途中成績は書き換えない
    main_b.resolve_entries(entries, {"BBB": 50.0, "1306.T": 1000.0}, TODAY)
    assert mid["interim"]["excess_pct"] == 10.0
    view = main_b.build_view({"entries": entries}, TODAY)
    assert view["summary"]["interim"]["count"] == 1 and view["summary"]["interim"]["a"]["rate"] == 100
    out = __import__("pathlib").Path(__import__("tempfile").mkdtemp()) / "index.html"
    main_b.render(view, out)
    html = (out.parent / "compare.html").read_text(encoding="utf-8")
    assert "途中成績（判定から14日後）" in html


def test_agree_file_for_cards(tmp_path):
    e = _entry("7203.T", "売り候補", "買い候補", date="2026-12-09", resolve_after="2027-01-08")
    e["b"]["model"] = "nvidia/nemotron-3-ultra-550b-a55b:free"
    main_b.render(main_b.build_view({"entries": [e]}, TODAY), tmp_path / "index.html")
    agree = json.loads((tmp_path / "agree.json").read_text(encoding="utf-8"))
    assert agree == {"date": "2026-12-09", "b_name": "Nemotron", "holding": False,
                     "directional": ["買い候補", "売り候補"], "stocks": {"7203.T": {"a": "売り候補", "b": "買い候補"}}}


# --- 保有銘柄の保有継続/売却検討の比べ方（2026-12-14〜） ---

def test_judge_holding_recommendations():
    assert main_b.judge("保有継続", 3.0) == "hit" and main_b.judge("保有継続", -3.0) == "miss"
    assert main_b.judge("売却検討", -3.0) == "hit" and main_b.judge("売却検討", 3.0) == "miss"
    assert main_b.judge("売却検討", 0.5) == "even"


def test_target_defaults_to_holding(monkeypatch):
    monkeypatch.delenv("B_TARGET")
    assert main_b.target({}) == "holding"
    assert main_b.target({"target": "stocks"}) == "stocks"
    assert main_b.target({"target": "何か"}) == "holding"


def test_load_holdings_skips_funds(tmp_path):
    (tmp_path / "portfolio.yaml").write_text(
        "holdings:\n- {symbol: NVDA, name: N, market: US, purchase_date: '2026-07-16'}\n"
        "- {symbol: '03311112', name: 金, market: 投信}\n- {symbol: 7011.T, name: M, market: JP}\n",
        encoding="utf-8",
    )
    assert [t["symbol"] for _, t in main_b.load_holdings(tmp_path)] == ["NVDA", "7011.T"]


def test_analyze_today_holdings_use_holding_prompt_and_keys(tmp_path, monkeypatch):
    import analyze
    import fetch_news
    import fetch_prices
    import main

    monkeypatch.setenv("B_TARGET", "holding")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "portfolio.yaml").write_text(
        "holdings:\n- {symbol: NVDA, name: N, market: US, purchase_date: '2026-07-16'}\n"
        "- {symbol: JPM, name: J, market: US, purchase_date: '2026-08-15'}\n", encoding="utf-8"
    )
    a_history = tmp_path / "a.json"
    a_history.write_text(json.dumps({
        "holding:NVDA:2026-07-16": {"date": "2026-12-09", "recommendation": "保有継続", "score": 20},
        "holding:JPM:2026-08-15": {"date": "2026-12-08", "recommendation": "売却検討"},  # 今日の判定ではない
    }), encoding="utf-8")
    monkeypatch.setattr(main_b, "_CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(main_b, "_A_HISTORY_PATH", a_history)
    monkeypatch.setenv("OPENROUTER_MODEL", "meta-llama/llama-3.3-70b-instruct:free")
    monkeypatch.setattr(fetch_news, "fetch_macro_news", lambda *a: [])
    monkeypatch.setattr(fetch_prices, "fetch_benchmarks", lambda: {"^GSPC": {"latest_close": 7000.0}})
    calls = []

    def fake_group(label, tickers, max_news, macro, history, group, acc, bench, analyze_fn=None):
        calls.append((group, [t["symbol"] for t in tickers], analyze_fn))
        return [{**_result(t["symbol"], "売却検討"), "purchase_date": t["purchase_date"],
                 "price_stats": {"latest_close": 10.0, "benchmark_symbol": "^GSPC"}} for t in tickers]

    monkeypatch.setattr(main, "_analyze_group", fake_group)
    b_history = {}
    entries = main_b._analyze_today(TODAY, b_history, {"target": "holding"})
    (group, symbols, fn), = calls
    assert group == "holding" and symbols == ["NVDA"]
    assert fn.func is analyze.analyze_all_holdings
    assert entries[0]["a"]["recommendation"] == "保有継続" and entries[0]["b"]["recommendation"] == "売却検討"
    assert entries[0]["group"] == "holding" and entries[0]["purchase_date"] == "2026-07-16"
    assert "holding:NVDA:2026-07-16" in b_history


def test_view_counts_only_holding_pairs_and_agree_file(tmp_path, monkeypatch):
    monkeypatch.setenv("B_TARGET", "holding")
    old = _entry("AAA", "買い候補", "売り候補")
    hold = _entry("NVDA", "保有継続", "売却検討")
    hold["group"] = "holding"
    entries = [old, hold]
    main_b.resolve_entries(entries, {"AAA": 110.0, "NVDA": 110.0, "1306.T": 1000.0}, TODAY)
    view = main_b.build_view({"entries": entries}, TODAY, settings={})
    assert view["target"] == "holding"
    assert view["summary"]["resolved"] == 1 and view["summary"]["other_target"] == 1
    assert view["summary"]["per_ai"]["a"]["hit"] == 1 and view["summary"]["per_ai"]["b"]["miss"] == 1
    assert [e["symbol"] for e in view["todays"]] == ["NVDA"]
    assert {e["symbol"] for e in view["recent"]} == {"AAA", "NVDA"}
    out = tmp_path / "b" / "index.html"
    main_b.render(view, out)
    agree = json.loads((out.parent / "agree.json").read_text(encoding="utf-8"))
    assert agree["holding"] is True and agree["stocks"] == {"NVDA": {"a": "保有継続", "b": "売却検討"}}
    html = (out.parent / "compare.html").read_text(encoding="utf-8")
    assert "保有継続は指数より上がれば的中" in html and "それまでの買い/売りの判定 1組" in html
