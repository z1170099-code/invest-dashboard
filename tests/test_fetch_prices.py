import fetch_prices as fp


def test_attach_relative_performance_computes_diff_for_known_market():
    price_stats = {"change_1w_pct": -5.0, "change_1m_pct": -10.0}
    benchmarks = {"^GSPC": {"change_1w_pct": -1.0, "change_1m_pct": -2.0}}
    fp.attach_relative_performance(price_stats, "US", benchmarks)

    assert price_stats["benchmark_symbol"] == "^GSPC"
    assert round(price_stats["change_1w_pct_relative"], 2) == -4.0
    assert round(price_stats["change_1m_pct_relative"], 2) == -8.0


def test_attach_relative_performance_uses_topix_for_jp_market():
    price_stats = {"change_1w_pct": 2.0}
    benchmarks = {"1306.T": {"change_1w_pct": 1.0}, "^N225": {"change_1w_pct": 5.0}}
    fp.attach_relative_performance(price_stats, "JP", benchmarks)

    assert price_stats["benchmark_symbol"] == "1306.T"
    assert round(price_stats["change_1w_pct_relative"], 2) == 1.0


def test_attach_relative_performance_noop_when_price_stats_none():
    # Noneに対してエラーなく何もしないことを確認（呼び出し側で毎回Noneチェックしなくて済むように）
    fp.attach_relative_performance(None, "US", {"^GSPC": {"change_1w_pct": -1.0}})


def test_attach_relative_performance_noop_for_unmapped_market():
    price_stats = {"change_1w_pct": -5.0}
    fp.attach_relative_performance(price_stats, "暗号資産", {"^GSPC": {"change_1w_pct": -1.0}})

    assert "benchmark_symbol" not in price_stats
    assert "change_1w_pct_relative" not in price_stats


def test_attach_relative_performance_noop_when_market_missing():
    price_stats = {"change_1w_pct": -5.0}
    fp.attach_relative_performance(price_stats, None, {"^GSPC": {"change_1w_pct": -1.0}})

    assert "benchmark_symbol" not in price_stats


def test_attach_relative_performance_noop_when_benchmark_data_missing():
    price_stats = {"change_1w_pct": -5.0}
    fp.attach_relative_performance(price_stats, "US", {"^GSPC": None})

    assert "benchmark_symbol" not in price_stats
    assert "change_1w_pct_relative" not in price_stats


def test_attach_relative_performance_skips_period_when_ticker_value_missing():
    price_stats = {"change_1w_pct": None, "change_1m_pct": -10.0}
    benchmarks = {"^GSPC": {"change_1w_pct": -1.0, "change_1m_pct": -2.0}}
    fp.attach_relative_performance(price_stats, "US", benchmarks)

    assert "change_1w_pct_relative" not in price_stats
    assert round(price_stats["change_1m_pct_relative"], 2) == -8.0


MUFG_CSV = """三菱ＵＦＪ 純金ファンド
基準日,基準価額(円),基準価額（分配金再投資）(円),分配金（税引前）(円),純資産総額（億円）
2026/11/10,49189,49189,,8335.38
2026/11/11,48549,48549,,8228.99
"""

SMTAM_CSV = """基準日,基準価額,分配金,純資産総額
2026/11/11,48474,-,5848.35
2026/11/12,48908,-,5905.50
"""


def test_parse_nav_csv_reads_both_asset_manager_formats():
    mufg = fp.parse_nav_csv(MUFG_CSV)
    assert list(mufg.values) == [49189.0, 48549.0]
    assert str(mufg.index[-1].date()) == "2026-11-11"
    smtam = fp.parse_nav_csv(SMTAM_CSV)
    assert list(smtam.values) == [48474.0, 48908.0]
    assert fp.parse_nav_csv("見出しなし\n1,2\n").empty


TOUSHIN_LIB_CSV = """年月日,基準価額(円),純資産総額（百万円）,分配金,決算期
2026年11月12日,47996,813517,,
2026年11月13日,47130,799020,,
"""


def test_parse_nav_csv_reads_toushin_lib_format():
    nav = fp.parse_nav_csv(TOUSHIN_LIB_CSV)
    assert list(nav.values) == [47996.0, 47130.0]
    assert str(nav.index[-1].date()) == "2026-11-13"


def test_fund_nav_stats_falls_back_to_next_url(monkeypatch):
    class _Forbidden:
        def raise_for_status(self):
            raise fp.requests.HTTPError("403 Client Error: Forbidden")

    class _Ok:
        content = TOUSHIN_LIB_CSV.encode("cp932")

        def raise_for_status(self):
            pass

    calls = []

    def _get(url, **kwargs):
        calls.append(url)
        return _Forbidden() if url == "https://blocked.example/nav.csv" else _Ok()

    monkeypatch.setattr(fp.requests, "get", _get)
    stats = fp.fetch_fund_nav_stats("03311112", ["https://blocked.example/nav.csv", "https://ok.example/nav.csv"])
    assert calls == ["https://blocked.example/nav.csv", "https://ok.example/nav.csv"]
    assert stats["latest_close"] == 47130.0 and stats["latest_date"] == "2026-11-13"

    monkeypatch.setattr(fp.requests, "get", lambda url, **k: _Forbidden())
    assert fp.fetch_fund_nav_stats("03311112", ["https://blocked.example/nav.csv"]) is None


def test_fund_nav_stats_has_same_shape_as_stock_stats(monkeypatch):
    class _Response:
        content = SMTAM_CSV.encode("utf-8-sig")

        def raise_for_status(self):
            pass

    monkeypatch.setattr(fp.requests, "get", lambda *a, **k: _Response())
    stats = fp.fetch_fund_nav_stats("64315091", "https://example.com/nav.csv")
    assert stats["latest_close"] == 48908.0 and stats["latest_date"] == "2026-11-12"
    assert round(stats["change_1d_pct"], 2) == 0.90
    assert stats["history_1y"][-1] == ["2026-11-12", 48908.0]


def test_fetch_all_price_stats_uses_nav_csv_for_funds(monkeypatch):
    monkeypatch.setattr(fp, "fetch_fund_nav_stats", lambda symbol, url: {"fund": url})
    monkeypatch.setattr(fp, "fetch_price_stats", lambda symbol: {"stock": symbol})
    stats = fp.fetch_all_price_stats([{"symbol": "64315091", "nav_csv": "u"}, {"symbol": "NVDA"}])
    assert stats == {"64315091": {"fund": "u"}, "NVDA": {"stock": "NVDA"}}


def test_drop_untraded_last_bar():
    import pandas as pd
    from fetch_prices import drop_untraded_last_bar

    idx = pd.to_datetime(["2026-12-12", "2026-12-14", "2026-12-15"])
    placeholder = pd.DataFrame({"Close": [100.0, 102.0, 102.0], "Volume": [5000, 6000, 0]}, index=idx)
    assert list(drop_untraded_last_bar(placeholder)["Close"]) == [100.0, 102.0]
    traded = pd.DataFrame({"Close": [100.0, 102.0, 102.0], "Volume": [5000, 6000, 300]}, index=idx)
    assert len(drop_untraded_last_bar(traded)) == 3
    index_like = pd.DataFrame({"Close": [100.0, 102.0, 103.0], "Volume": [0, 0, 0]}, index=idx)
    assert len(drop_untraded_last_bar(index_like)) == 3


def test_tokyo_session_bar_uses_todays_open():
    import datetime as dt
    import pandas as pd
    from fetch_prices import _JST, tokyo_session_bar as bar

    idx = pd.to_datetime(["2026-12-14", "2026-12-15", "2026-12-16"]).tz_localize(_JST)
    hist = pd.DataFrame({"Open": [99.0, 101.0, 104.0], "Close": [100.0, 102.0, 105.0], "Volume": [5000, 6000, 1200]}, index=idx)
    morning = dt.datetime(2026, 12, 16, 9, 40, tzinfo=_JST)
    evening = dt.datetime(2026, 12, 16, 16, 0, tzinfo=_JST)
    out = bar("8593.T", hist, morning)
    assert list(out["Close"]) == [100.0, 102.0, 104.0] and out.attrs["price_basis"] == "open"
    assert list(hist["Close"]) == [100.0, 102.0, 105.0]  # 元のデータは変えない
    assert list(bar("8593.T", hist, evening)["Close"]) == [100.0, 102.0, 105.0]  # 取引が終わった後は今日の終値
    assert list(bar("NVDA", hist, morning)["Close"]) == [100.0, 102.0, 105.0]  # 米国株はそのまま
    # 前日の終値のまま置かれた行（出来高が無い）は除き、前の営業日の終値
    placeholder = hist.copy()
    placeholder.iloc[-1] = [102.0, 102.0, float("nan")]
    out = bar("8593.T", placeholder, morning)
    assert list(out["Close"]) == [100.0, 102.0] and out.attrs["price_basis"] == "prev_close"
    # 今日の行がまだ無い（9:20ごろより前）
    out = bar("8593.T", hist.iloc[:2], morning)
    assert list(out["Close"]) == [100.0, 102.0] and out.attrs["price_basis"] == "prev_close"


def test_benchmark_uses_same_point_in_time(monkeypatch):
    import datetime as dt
    import pandas as pd
    import fetch_prices as fp

    idx = pd.to_datetime(["2026-12-14", "2026-12-15", "2026-12-16"]).tz_localize(fp._JST)
    hist = pd.DataFrame({"Open": [100.0, 101.0, 98.0], "Close": [100.0, 102.0, 99.0], "Volume": [1, 1, 1]}, index=idx)

    class _T:
        def __init__(self, s):
            pass

        def history(self, **k):
            return hist

    monkeypatch.setattr(fp.yf, "Ticker", _T)
    real = fp.tokyo_session_bar
    monkeypatch.setattr(fp, "tokyo_session_bar",
                        lambda s, h: real(s, h, dt.datetime(2026, 12, 16, 9, 40, tzinfo=fp._JST)))
    assert fp._fetch_benchmark_stats("1306.T")["latest_close"] == 98.0
    stats = fp.fetch_price_stats("8593.T")
    assert stats["latest_close"] == 98.0 and stats["price_basis"] == "open"


def test_tsumitate_funds_read_from_nav_csv_are_set_up_consistently():
    """つみたて投資枠の一覧で、ファンドそのものの基準価額を読むもの（楽天の4本、2026-12-16〜）の設定の形。"""
    from pathlib import Path

    import yaml

    path = Path(__file__).resolve().parent.parent / "config" / "tsumitate_funds.yaml"
    funds = yaml.safe_load(path.read_text(encoding="utf-8"))["funds"]
    symbols = [f["symbol"] for f in funds]
    assert len(symbols) == len(set(symbols))
    nav = [f for f in funds if f.get("nav_csv")]
    assert {f["symbol"] for f in nav} == {"9I312179", "9I311179", "9I31117B", "9I311181"}
    for f in nav:
        info = f["tsumitate"]
        assert len(f["symbol"]) == 8 and f["symbol"][0].isdigit()  # 協会コード
        assert f"associFundCd={f['symbol']}" in f["nav_csv"] and "isinCd=JP90C000" in f["nav_csv"]
        assert info["nav_fund"].startswith("楽天・") and info["nav_fund"] in info["example_funds"]
        assert not info.get("proxy")  # ETFで代用していない
        assert f["market"] == "投信"


def test_fetch_in_parallel_keeps_the_order_of_the_items():
    """同時に取っても、結果は渡した順番のまま返る（2026-12-22〜）。"""
    import time

    import fetch_prices

    def slow_first(n):
        time.sleep(0.05 if n == 0 else 0)
        return n * 10

    assert fetch_prices.fetch_in_parallel(slow_first, list(range(8)), workers=4) == [n * 10 for n in range(8)]
    assert fetch_prices.fetch_in_parallel(slow_first, [], workers=4) == []
    assert fetch_prices.fetch_in_parallel(slow_first, [3], workers=4) == [30]


def test_fetch_all_price_stats_retries_failures_one_by_one(monkeypatch):
    """同時に取って取れなかった銘柄は、1つずつ取り直す。本当に取れない銘柄は None のまま。"""
    import fetch_prices

    calls = []

    def fake_price_stats(symbol):
        calls.append(symbol)
        if symbol == "FLAKY" and calls.count("FLAKY") == 1:
            return None  # 1回目だけ失敗
        if symbol == "GONE":
            return None
        return {"symbol": symbol}

    monkeypatch.setattr(fetch_prices, "fetch_price_stats", fake_price_stats)
    result = fetch_prices.fetch_all_price_stats([{"symbol": "OK"}, {"symbol": "FLAKY"}, {"symbol": "GONE"}])
    assert result == {"OK": {"symbol": "OK"}, "FLAKY": {"symbol": "FLAKY"}, "GONE": None}
    assert calls.count("OK") == 1 and calls.count("FLAKY") == 2 and calls.count("GONE") == 2
