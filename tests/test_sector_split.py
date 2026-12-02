"""業種全体の物差しと比べた採点・AIに渡す業種全体の今の状況（2026-12-02〜）のテスト。"""

import datetime as dt
from pathlib import Path

import analyze
import generate_report as gr
import main
import market_signals
import rescore_sector
import track_record as tr
from benchmarks import sector_benchmark_map

SECTORS_CONFIG = {
    "sectors": [
        {"symbol": "1631.T", "name": "銀行", "theme": "銀行", "market": "JP", "news_query": "銀行株"},
        {"symbol": "XLF", "name": "米国 金融", "theme": "米国 金融", "market": "US", "news_query": "米国 金融株"},
    ],
    "theme_benchmarks": [
        {"theme": "半導体", "market": "JP", "symbol": "200A.T", "name": "日経半導体株指数（ETF 200A）", "news_query": "半導体株"},
        {"theme": "半導体", "market": "US", "symbol": "^SOX", "name": "SOX", "news_query": "米国 半導体株"},
    ],
}


def _pending(symbol="AAA", date="2026-11-10", theme="半導体", rec="買い候補", group="candidate"):
    return {
        "id": f"{group}:{symbol}:{date}",
        "group": group,
        "symbol": symbol,
        "name": symbol,
        "recommendation": rec,
        "theme": theme,
        "score": 30,
        "date": date,
        "price_at_prediction": 100.0,
        "resolve_after": "2026-12-01",
        "benchmark_symbol": "1306.T",
        "benchmark_price_at_prediction": 400.0,
    }


def _sectors(latest=80.0):
    # 業種の物差しは判定の前の日に100、今は latest
    stats = {"latest_close": latest, "daily_closes": {"2026-11-07": 100.0, "2026-11-20": 70.0, "2026-12-01": latest}}
    return {"map": {("半導体", "JP"): "200A.T"}, "stats": {"200A.T": stats}, "markets": {"AAA": "JP", "BBB": "JP"}}


def test_sector_benchmark_map_uses_sector_etfs_and_theme_benchmarks():
    m = sector_benchmark_map(SECTORS_CONFIG)
    assert m[("銀行", "JP")]["symbol"] == "1631.T" and m[("銀行", "JP")]["news_query"] == "銀行株"
    assert m[("銀行", "JP")]["name"] == "業種別ETF「銀行」（1631.T）"
    assert m[("半導体", "US")]["symbol"] == "^SOX"
    assert ("半導体", "JP") in m and ("米国 金融", "US") in m
    assert sector_benchmark_map(None) == {}


def test_sector_symbol_for_skips_etfs_and_unknown_themes():
    sectors = {"map": {("半導体", "JP"): "200A.T", ("銀行", "JP"): "1631.T"}, "markets": {"AAA": "JP"}}
    assert tr.sector_symbol_for(_pending(), sectors) == "200A.T"
    # 設定から外れた銘柄は、ティッカーの形で市場を決める
    assert tr.sector_symbol_for(_pending(symbol="6857.T"), sectors) == "200A.T"
    assert tr.sector_symbol_for(_pending(symbol="NVDA"), sectors) is None  # 米国の半導体の物差しが無い
    assert tr.sector_symbol_for(_pending(theme="防衛"), sectors) is None
    assert tr.sector_symbol_for(_pending(symbol="1631.T", theme="銀行", group="sector"), sectors) is None
    assert tr.sector_symbol_for(_pending(symbol="1631.T", theme="銀行", group="watchlist"), sectors) is None  # 物差しそのもの
    assert tr.sector_symbol_for(_pending(), None) is None


def test_check_interim_adds_sector_comparison_and_breakdown_splits_the_gap(monkeypatch):
    monkeypatch.setattr(tr, "_today", lambda: dt.date(2026, 12, 2))
    record = tr._empty_record()
    a = _pending(symbol="AAA")
    b = _pending(symbol="BBB")
    record["pending"] = [a, b]
    # TOPIX +0%、業種 −20%。AAA −10%（業種より +10%）、BBB −25%（業種より −5%）
    prices = {"AAA": 90.0, "BBB": 75.0, "1306.T": 400.0}
    assert tr.check_interim(record, prices, _sectors()) == 2
    assert a["interim"]["outcome"] == "incorrect"  # 指数比では外れ
    assert a["interim"]["sector_symbol"] == "200A.T"
    assert a["interim"]["sector_pct"] == -20.0 and a["interim"]["vs_sector_pct"] == 10.0
    assert a["interim"]["sector_outcome"] == "correct"  # 業種の中では当たり
    assert b["interim"]["sector_outcome"] == "incorrect"

    (row,) = tr.recent_theme_breakdown(record)
    assert row["accuracy_pct"] == 0.0 and row["sample_size"] == 2
    # 判定の向きにそった指数との差（平均 −17.5%）= 業種全体の分 −20% ＋ 銘柄選びの分 +2.5%
    assert row["sector_by_recommendation"] == [{
        "recommendation": "買い候補", "correct": 1, "sample_size": 2, "accuracy_pct": 50.0,
        "avg_timing_pct": -20.0, "avg_selection_pct": 2.5, "avg_excess_pct": -17.5,
    }]

    # 業種の物差しが無いときは、今までどおり指数比だけ
    record2 = tr._empty_record()
    c = _pending(symbol="CCC", theme="防衛")
    record2["pending"] = [c]
    tr.check_interim(record2, {"CCC": 90.0, "1306.T": 400.0}, _sectors())
    assert "sector_outcome" not in c["interim"]
    (row2,) = tr.recent_theme_breakdown(record2)
    assert row2["sector_by_recommendation"] == []


def test_sell_calls_count_the_gap_in_their_own_direction(monkeypatch):
    monkeypatch.setattr(tr, "_today", lambda: dt.date(2026, 12, 2))
    record = tr._empty_record()
    s = _pending(symbol="AAA", rec="売り候補")
    buy = _pending(symbol="BBB")
    record["pending"] = [s, buy]
    # 業種 −20%、銘柄 −10%：指数比では当たり（下がった）、業種の中では外れ（業種ほど下がらなかった）
    tr.check_interim(record, {"AAA": 90.0, "BBB": 90.0, "1306.T": 400.0}, _sectors())
    assert s["interim"]["outcome"] == "correct" and s["interim"]["sector_outcome"] == "incorrect"
    (row,) = tr.recent_theme_breakdown(record)
    # 買い候補と売り候補は混ぜない（業種全体の下げは買いには逆風、売りには追い風で、混ぜると打ち消し合う）
    buy_row, sell_row = row["sector_by_recommendation"]
    assert buy_row["recommendation"] == "買い候補" and buy_row["avg_timing_pct"] == -20.0
    assert sell_row["recommendation"] == "売り候補"
    assert sell_row["avg_timing_pct"] == 20.0 and sell_row["avg_selection_pct"] == -10.0 and sell_row["accuracy_pct"] == 0.0


def test_resolve_predictions_records_sector_outcomes_and_prunes(monkeypatch):
    monkeypatch.setattr(tr, "_today", lambda: dt.date(2026, 12, 2))
    record = tr._empty_record()
    record["recent_sector_by_theme"] = {"2026-09-01": {"半導体": {"買い候補": {**tr._empty_sector_bucket(), "correct": 9}}}}
    a = _pending(symbol="AAA")
    guarded = _pending(symbol="BBB")
    guarded["guarded"] = "hot"
    record["pending"] = [a, guarded]
    tr.resolve_predictions(record, {"AAA": 90.0, "BBB": 90.0, "1306.T": 400.0}, _sectors())
    bucket = record["recent_sector_by_theme"]["2026-11-10"]["半導体"]["買い候補"]
    assert (bucket["correct"], bucket["incorrect"], bucket["n"]) == (1, 0, 1)
    assert bucket["timing_sum"] == -20.0 and bucket["selection_sum"] == 10.0
    assert "2026-09-01" not in record["recent_sector_by_theme"]  # 60日より前は消す
    assert record["recent_resolved"][0]["sector_outcome"] == "correct"
    # 業種の物差しを渡さないときは記録しない（今までどおり）
    record2 = tr._empty_record()
    record2["pending"] = [_pending(symbol="AAA")]
    tr.resolve_predictions(record2, {"AAA": 90.0, "1306.T": 400.0})
    assert record2["recent_sector_by_theme"] == {}


def test_sector_situation_finds_drawdown_and_rebound():
    closes = {f"2026-10-{d:02d}": 100.0 + d for d in range(1, 29)}  # 10/28 に 128 の高値
    closes.update({"2026-11-04": 110.0, "2026-11-20": 90.0, "2026-11-28": 99.0, "2026-12-01": 108.0})
    stats = {
        "latest_close": 108.0, "latest_date": "2026-12-01", "daily_closes": closes, "ma_50": 112.0, "ma_200": 100.0,
        "change_1w_pct": 9.0, "change_1m_pct": -10.0, "change_3m_pct": None,
    }
    index = {"change_1w_pct": 2.0, "change_1m_pct": -1.0, "change_3m_pct": 3.0}
    s = market_signals.sector_situation(stats, index)
    assert (s["peak_date"], s["low_date"]) == ("2026-10-28", "2026-11-20")
    assert round(s["drawdown_pct"], 1) == -29.7 and round(s["rebound_pct"], 1) == 20.0
    assert round(s["from_peak_pct"], 1) == -15.6
    assert round(s["vs_ma50_pct"], 1) == -3.6 and round(s["vs_ma200_pct"], 6) == 8.0
    assert s["relative"] == {"1w": 7.0, "1m": -9.0, "3m": None}
    assert market_signals.sector_situation({"latest_close": 1.0, "daily_closes": {"2026-12-01": 1.0}}, index) is None
    assert market_signals.sector_situation(None, index) is None


def _situation():
    return {
        "name": "日経半導体株指数（ETF 200A）",
        "peak_date": "2026-10-29", "low_date": "2026-11-25",
        "drawdown_pct": -31.9, "rebound_pct": 16.9, "from_peak_pct": -20.4,
        "vs_ma50_pct": -15.2, "vs_ma200_pct": 4.0,
        "changes": {"1w": 3.0, "1m": -15.6, "3m": None},
        "relative": {"1w": 1.0, "1m": -14.5, "3m": None},
        "news": [{"title": "半導体株が反発", "source": "日経"}],
    }


def test_theme_situation_section_in_prompts():
    text = analyze._build_theme_situation_section(_situation(), "JP")
    assert "【この銘柄の業種全体の今の状況（物差し: 日経半導体株指数（ETF 200A））】" in text
    assert "1週間 +3.0%（TOPIX比 +1.0%）・1か月 -15.6%（TOPIX比 -14.5%）" in text
    assert "直近3か月の高値（10/29）から安値（11/25）まで-31.9%下げ、安値から+16.9%戻っています（高値まではまだ-20.4%）" in text
    assert "50日移動平均より-15.2%・200日移動平均より+4.0%" in text
    assert "  - 半導体株が反発（日経）" in text
    assert "一時的な出来事なのか" in text
    assert analyze._build_theme_situation_section(None, "JP") == ""

    prompt = analyze._build_prompt(
        {"symbol": "6857.T", "name": "アドバンテスト", "market": "JP", "theme": "半導体", "theme_situation": _situation()},
        None, [],
    )
    assert "業種全体の今の状況" in prompt
    holding_prompt = analyze._build_holding_prompt(
        {"symbol": "4063.T", "name": "信越化学", "market": "US", "theme_situation": _situation()},
        None, [], None,
        {"purchase_date": None, "purchase_price": None, "holding_days": None, "gain_loss_pct": None, "latest_close": None},
    )
    assert "S&P500比" in holding_prompt and "業種全体の今の状況" in holding_prompt


def _rec_row(rec="買い候補", n=110, correct=82, pct=74.6, timing=-13.4, selection=4.1):
    return {
        "recommendation": rec, "correct": correct, "sample_size": n, "accuracy_pct": pct,
        "avg_timing_pct": timing, "avg_selection_pct": selection, "avg_excess_pct": timing + selection,
    }


def _theme_row(theme="半導体", rows=None, **kw):
    row = {"theme": theme, "sample_size": 120, "correct": 18, "accuracy_pct": 15.0,
           "sector_by_recommendation": [_rec_row()] if rows is None else rows}
    row.update(kw)
    return row


def _acc(rows, relevant=frozenset({"買い候補", "売り候補"})):
    summary = {"recent_theme_breakdown": [_theme_row(rows=rows)], "recent_window_days": 60}
    return analyze._build_accuracy_section(summary, set(relevant), theme="半導体")


def test_accuracy_section_explains_whether_the_sector_or_the_pick_missed():
    text = _acc([
        _rec_row(),
        _rec_row("売り候補", n=20, correct=2, pct=10.0, timing=15.0, selection=-5.0),
        _rec_row("売却検討", n=30, correct=0, pct=0.0, timing=20.0, selection=-15.0),
    ])
    assert "直近60日に出した判定120件中18件が的中（的中率15%" in text
    assert "同じ業種の指数・ETF（業種全体）と比べた内訳は次のとおりです。" in text
    assert ("  - 買い候補110件: 業種全体より上がったのは82件（75%）。判定の向きにそった指数との差は平均-9.3%で、"
            "うち業種全体の動きの分が-13.4%、銘柄選びの分が+4.1%です。外れの主な原因は銘柄選びではなく業種全体の下げです。") in text
    assert "  - 売り候補20件: 業種全体より下がったのは2件（10%）" in text
    assert "売りの向きが当たったのは業種全体の下げのおかげで" in text
    assert "売却検討" not in text  # 候補の判定には、保有株の売却検討の内訳は出さない
    assert "根本的に見直す" not in text

    assert "業種全体の向きは合っていたのに、業種の中での銘柄選びで外れています" in _acc(
        [_rec_row(pct=30.0, timing=2.0, selection=-6.0)])
    assert "業種全体の向きも、業種の中での銘柄選びも外れています" in _acc(
        [_rec_row(pct=30.0, timing=-2.0, selection=-6.0)])
    assert "業種全体の向きも銘柄選びも合っています" in _acc([_rec_row(pct=60.0, timing=3.0, selection=2.0)])

    holding = _acc([_rec_row(), _rec_row("売却検討", n=30, correct=0, pct=0.0, timing=20.0, selection=-15.0)], {"売却検討"})
    assert "  - 売却検討30件" in holding and "買い候補110件" not in holding

    # 業種と比べた件数が足りなければ、今までどおり指数比の傾向だけ
    few = _acc([_rec_row(n=3)])
    assert "内訳" not in few and "根本的に見直す" in few


def test_with_theme_situation_attaches_by_theme_and_market():
    situations = {("半導体", "JP"): {"name": "x"}}
    tickers = [
        {"symbol": "6857.T", "theme": "半導体", "market": "JP"},
        {"symbol": "NVDA", "theme": "半導体", "market": "US"},
        {"symbol": "1625.T", "theme": "半導体", "market": "JP", "sector": "電機・精密"},
    ]
    out = main._with_theme_situation(tickers, situations)
    assert out[0]["theme_situation"] == {"name": "x"}
    assert "theme_situation" not in out[1] and "theme_situation" not in out[2]
    assert "theme_situation" not in tickers[0]  # 元の設定は書き換えない


def test_build_theme_situations_fetches_each_news_query_once(monkeypatch):
    calls = []
    monkeypatch.setattr(main, "fetch_ticker_news", lambda q, n: calls.append(q) or [{"title": q, "source": "s"}])
    closes = {f"2026-11-{d:02d}": 100.0 + d for d in range(1, 29)}
    stats = {"latest_close": 128.0, "daily_closes": closes, "ma_50": 110.0, "ma_200": 100.0}
    sector_benchmarks = {
        ("半導体", "JP"): {"symbol": "200A.T", "name": "日経半導体", "news_query": "半導体株"},
        ("半導体・AI", "JP"): {"symbol": "200A.T", "name": "日経半導体", "news_query": "半導体株"},
        ("銀行", "JP"): {"symbol": "1631.T", "name": "銀行", "news_query": "銀行株"},
    }
    out = main._build_theme_situations(sector_benchmarks, {"200A.T": stats, "1631.T": None}, {})
    assert set(out) == {("半導体", "JP"), ("半導体・AI", "JP")}  # 値の取れない物差しは飛ばす
    assert calls == ["半導体株"]
    assert out[("半導体", "JP")]["news"][0]["title"] == "半導体株" and out[("半導体", "JP")]["name"] == "日経半導体"


def test_theme_split_rows_and_table(tmp_path):
    accuracy = tr.build_accuracy_summary(tr._empty_record())
    accuracy["recent_theme_breakdown"] = [
        _theme_row(rows=[
            _rec_row(),
            _rec_row("売り候補", n=20, correct=2, pct=10.0, timing=15.0, selection=-5.0),
            _rec_row("売却検討", n=4, correct=0, pct=0.0, timing=20.0, selection=-15.0),
        ]),
        _theme_row("銀行", rows=[_rec_row(n=40)]),
        _theme_row("小売", rows=[]),
    ]
    rows = gr._build_theme_split(accuracy)
    assert [(r["theme"], r["recommendation"]) for r in rows] == [("半導体", "買い候補"), ("銀行", "買い候補"), ("半導体", "売り候補")]
    assert gr._build_theme_split(None) == []

    output = tmp_path / "index.html"
    gr.generate_report([], [], [], [], accuracy, Path(__file__).resolve().parent.parent / "templates", output)
    html = output.read_text(encoding="utf-8")
    box = html.split('id="theme-split"')[1].split("</table>")[0]
    assert "半導体<span class=\"split-n\">買い候補・110件</span>" in box and "<td>75%</td>" in box
    assert 'class="gain-down">-9.3%' in box and 'class="gain-down">-13.4%' in box and 'class="gain-up">+4.1%' in box
    assert "売却検討" not in box

    empty = tmp_path / "empty.html"
    gr.generate_report([], [], [], [], tr.build_accuracy_summary(tr._empty_record()),
                       Path(__file__).resolve().parent.parent / "templates", empty)
    assert 'id="theme-split"' not in empty.read_text(encoding="utf-8")


def test_rescore_sector_rebuilds_recent_window_only():
    closes = {
        ("AAA", "2026-11-10"): None, ("AAA", "2026-12-01"): 90.0,
        ("200A.T", "2026-11-10"): 100.0, ("200A.T", "2026-12-01"): 80.0,
        ("1306.T", "2026-11-10"): 400.0, ("1306.T", "2026-12-01"): 400.0,
    }

    def price_at(symbol, date_str):
        return closes.get((symbol, date_str))

    old = _pending(symbol="AAA", date="2026-09-01")
    guarded = _pending(symbol="AAA")
    guarded["guarded"] = "hot"
    other = _pending(symbol="AAA", theme="防衛")
    items = [(_pending(symbol="AAA"), "2026-12-01"), (old, "2026-10-01"), (guarded, "2026-12-01"), (other, "2026-12-01")]
    out, counted, skipped = rescore_sector.rebuild_sector(
        items, price_at, {"AAA": "JP"}, {("半導体", "JP"): "200A.T"}, dt.date(2026, 12, 2)
    )
    assert (counted, skipped) == (1, 0)
    bucket = out["2026-11-10"]["半導体"]["買い候補"]
    assert bucket["correct"] == 1 and bucket["timing_sum"] == -20.0 and bucket["selection_sum"] == 10.0
    assert set(out) == {"2026-11-10"}
