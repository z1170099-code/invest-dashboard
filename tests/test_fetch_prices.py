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


def test_drop_todays_bar_during_tokyo_session():
    import datetime as dt
    import pandas as pd
    from fetch_prices import _JST, drop_todays_bar_during_tokyo_session as drop

    idx = pd.to_datetime(["2026-12-14", "2026-12-15", "2026-12-16"]).tz_localize(_JST)
    hist = pd.DataFrame({"Close": [100.0, 102.0, 102.0], "Volume": [5000, 6000, 1200]}, index=idx)
    morning = dt.datetime(2026, 12, 16, 9, 40, tzinfo=_JST)
    evening = dt.datetime(2026, 12, 16, 16, 0, tzinfo=_JST)
    assert list(drop("8593.T", hist, morning)["Close"]) == [100.0, 102.0]
    assert len(drop("8593.T", hist, evening)) == 3  # 取引が終わった後は今日の終値を使う
    assert len(drop("NVDA", hist, morning)) == 3  # 米国株はそのまま
    yesterday_only = hist.iloc[:2]
    assert len(drop("8593.T", yesterday_only, morning)) == 2  # 今日の行がまだ無ければそのまま


def test_benchmark_uses_same_point_in_time(monkeypatch):
    import datetime as dt
    import pandas as pd
    import fetch_prices as fp

    idx = pd.to_datetime(["2026-12-14", "2026-12-15", "2026-12-16"]).tz_localize(fp._JST)
    hist = pd.DataFrame({"Close": [100.0, 102.0, 99.0], "Volume": [1, 1, 1]}, index=idx)

    class _T:
        def __init__(self, s):
            pass

        def history(self, **k):
            return hist

    monkeypatch.setattr(fp.yf, "Ticker", _T)
    real = fp.drop_todays_bar_during_tokyo_session
    monkeypatch.setattr(fp, "drop_todays_bar_during_tokyo_session",
                        lambda s, h: real(s, h, dt.datetime(2026, 12, 16, 9, 40, tzinfo=fp._JST)))
    assert fp._fetch_benchmark_stats("1306.T")["latest_close"] == 102.0
    assert fp.fetch_price_stats("8593.T")["latest_close"] == 102.0
