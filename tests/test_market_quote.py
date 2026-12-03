"""ホームの日経平均株価（market_quote.py、2026-12-03〜）と、判定したときの業種の物差しの値の記録のテスト。"""

import datetime as dt
import json
from pathlib import Path

import generate_report as gr
import market_quote as mq
import track_record as tr

CLOSES = {f"2026-11-{d:02d}": 58000.0 + d * 100 for d in range(1, 29)}
CLOSES.update({"2026-12-01": 60355.9, "2026-12-02": 60632.7})


def _jst(*args):
    return dt.datetime(*args, tzinfo=mq.JST)


def test_nikkei_quote_marks_intraday_and_close():
    morning = mq.nikkei_quote(CLOSES, _jst(2026, 12, 2, 9, 41))
    assert morning["status"] == "intraday" and morning["date"] == "2026-12-02"
    assert morning["value"] == 60632.7 and morning["prev_close"] == 60355.9
    assert morning["change"] == 276.8 and morning["change_pct"] == 0.46
    assert morning["as_of"] == "2026-12-02T09:41+09:00"
    assert len(morning["closes"]) == mq.SPARK_DAYS and morning["closes"][-1] == ["2026-12-02", 60632.7]

    assert mq.nikkei_quote(CLOSES, _jst(2026, 12, 2, 15, 45))["status"] == "close"
    # 祝日や取引の始まる前は、当日の値が無いので前の営業日の終値
    assert mq.nikkei_quote(CLOSES, _jst(2026, 12, 3, 9, 30))["status"] == "close"
    # UTC で渡しても日本時間で判断する
    assert mq.nikkei_quote(CLOSES, dt.datetime(2026, 12, 2, 1, 0, tzinfo=dt.timezone.utc))["status"] == "intraday"
    assert mq.nikkei_quote({"2026-12-02": 1.0}, _jst(2026, 12, 2, 10, 0)) is None
    assert mq.nikkei_quote(None, _jst(2026, 12, 2, 10, 0)) is None


def test_quote_view_labels_and_spark():
    view = mq.quote_view(mq.nikkei_quote(CLOSES, _jst(2026, 12, 2, 9, 41)))
    assert view["label"] == "12/2 09:41時点（取引中）"
    assert view["value_display"] == "60,632.70" and view["change_display"] == "+276.80" and view["pct_display"] == "+0.46%"
    assert view["sign"] == "up" and view["trend"] == "up"
    assert view["spark"].startswith("M0.00,") and view["spark"].count(" L") == mq.SPARK_DAYS - 1
    assert view["url"].startswith("https://finance.yahoo.co.jp/")
    down = mq.quote_view(mq.nikkei_quote({"2026-12-01": 100.0, "2026-12-02": 90.0}, _jst(2026, 12, 2, 16, 0)))
    assert down["label"] == "12/2 終値" and down["sign"] == "down" and down["change_display"] == "-10.00"
    assert down["trend"] == "down"
    assert mq.quote_view(None) is None
    assert mq.spark_path([["2026-12-01", 5.0]]) == ""
    # 値が全部同じでも割り算で落ちない
    assert mq.spark_path([["a", 5.0], ["b", 5.0]]) == "M0.00,16.00 L100.00,16.00"


def test_write_market_json(tmp_path):
    quote = mq.nikkei_quote(CLOSES, _jst(2026, 12, 2, 15, 45))
    path = tmp_path / "docs" / "market.json"
    mq.write_market_json(path, quote)
    assert json.loads(path.read_text(encoding="utf-8"))["nikkei"]["value"] == 60632.7
    mq.write_market_json(path, None)  # 取れなかったときは前の値を残す
    assert json.loads(path.read_text(encoding="utf-8"))["nikkei"]["status"] == "close"


def test_report_shows_nikkei_card_at_the_top(tmp_path):
    output = tmp_path / "index.html"
    templates = Path(__file__).resolve().parent.parent / "templates"
    nikkei = mq.quote_view(mq.nikkei_quote(CLOSES, _jst(2026, 12, 2, 9, 41)))
    gr.generate_report([], [], [], [], tr.build_accuracy_summary(tr._empty_record()), templates, output, nikkei=nikkei)
    html = output.read_text(encoding="utf-8")
    top = html.split('id="top"')[1].split("</section>")[0]
    assert top.index('id="nikkei-card"') < top.index('class="hero"')  # 資産カードより上
    assert 'data-as-of="2026-12-02T09:41+09:00"' in top
    assert "日経平均株価" in top and "60,632.70" in top and "12/2 09:41時点（取引中）" in top
    assert 'class="ix-diff gain-up" data-ix="change">+276.80円' in top
    assert 'fetch("market.json?t="' in html

    empty = tmp_path / "empty.html"
    gr.generate_report([], [], [], [], tr.build_accuracy_summary(tr._empty_record()), templates, empty)
    assert 'id="nikkei-card"' not in empty.read_text(encoding="utf-8")


def _sectors(latest=80.0):
    stats = {"latest_close": latest, "daily_closes": {"2026-11-07": 100.0, "2026-12-01": latest}}
    return {"map": {("半導体", "JP"): "200A.T"}, "stats": {"200A.T": stats}, "markets": {"AAA": "JP"}}


def test_record_predictions_keeps_the_sector_price_at_judgment_time(monkeypatch):
    monkeypatch.setattr(tr, "_today", lambda: dt.date(2026, 11, 10))
    record = tr._empty_record()
    results = [
        {"symbol": "AAA", "name": "A", "recommendation": "買い候補", "theme": "半導体", "score": 30,
         "price_stats": {"latest_close": 100.0, "benchmark_symbol": "1306.T"}},
        {"symbol": "BBB", "name": "B", "recommendation": "買い候補", "theme": "防衛", "score": 30,
         "price_stats": {"latest_close": 100.0}},
    ]
    # 朝の取引中に物差しは 95（前日の終値 100 から下げている）
    tr.record_predictions(record, "candidate", results, {"1306.T": 400.0}, _sectors(latest=95.0))
    a, b = record["pending"]
    assert a["sector_symbol"] == "200A.T" and a["sector_price_at_prediction"] == 95.0
    assert "sector_symbol" not in b

    # 比べるときは記録した 95 を使う（前日の終値 100 ではない）
    monkeypatch.setattr(tr, "_today", lambda: dt.date(2026, 12, 2))
    tr.check_interim(record, {"AAA": 90.0, "1306.T": 400.0}, _sectors(latest=76.0))
    assert a["interim"]["sector_pct"] == -20.0 and a["interim"]["vs_sector_pct"] == 10.0


def test_fill_missing_closes_from_the_previous_market_json(tmp_path):
    # 2026-12-03 朝: Yahoo の終値から 12/2 が抜け、前日比が 12/1 との差になった
    morning = {d: v for d, v in CLOSES.items() if d != "2026-12-02"}
    morning["2026-12-03"] = 60839.11
    evening = mq.nikkei_quote(CLOSES, _jst(2026, 12, 2, 20, 11))  # 前の夕方に書いた market.json
    path = tmp_path / "market.json"
    mq.write_market_json(path, evening)

    closes, filled = mq.fill_missing_closes(morning, mq.read_market_json(path))
    assert filled == ["2026-12-02"] and closes["2026-12-02"] == 60632.7
    assert "2026-12-02" not in morning  # 元の辞書は変えない
    quote = mq.nikkei_quote(closes, _jst(2026, 12, 3, 9, 31))
    assert quote["prev_close"] == 60632.7 and quote["change"] == 206.41

    # 前の値が取引中なら、その最後の1日（途中の値）は終値として使わない
    intraday = mq.nikkei_quote(CLOSES, _jst(2026, 12, 2, 9, 41))
    assert mq.fill_missing_closes(morning, intraday) == (morning, [])
    # 抜けが無ければそのまま。前の market.json が無い・壊れているときも
    assert mq.fill_missing_closes(CLOSES, evening) == (CLOSES, [])
    assert mq.fill_missing_closes(morning, None) == (morning, [])
    assert mq.read_market_json(tmp_path / "none.json") is None
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")
    assert mq.read_market_json(tmp_path / "broken.json") is None


def test_update_market_quote_skips_when_the_close_is_already_written(tmp_path, monkeypatch):
    import update_market_quote as umq

    path = tmp_path / "market.json"
    monkeypatch.setattr(umq, "OUTPUT", path)
    monkeypatch.setattr(umq, "fetch_index_stats", lambda symbol: {"daily_closes": dict(CLOSES)})
    assert umq.main() == 0
    first = path.read_text(encoding="utf-8")
    assert json.loads(first)["nikkei"]["date"] == "2026-12-02"
    # 予備の時刻にもう一度動いても、同じ終値なら書き直さない（as_of も変わらない）
    assert umq.main() == 0 and path.read_text(encoding="utf-8") == first
    # 取れなかったときは失敗として終わり、前の値を残す
    monkeypatch.setattr(umq, "fetch_index_stats", lambda symbol: None)
    assert umq.main() == 1 and path.read_text(encoding="utf-8") == first
