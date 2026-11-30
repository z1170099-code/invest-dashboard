import datetime as dt
from pathlib import Path

import notify
import trade_rules

START = dt.date(2026, 11, 30)
RULES = trade_rules.normalize_rules({"start_date": "2026-11-30", "stop_loss_pct": 20, "take_profit_pct": 30,
                                     "take_profit_trail_pct": 8, "take_profit_fraction": 0.5})
# 初めの決まり（取得単価から+50%で半分）。take_profit_trail_pct を 0 にすると、この形になる
RULES_FIXED = trade_rules.normalize_rules({"start_date": "2026-11-30", "stop_loss_pct": 20, "take_profit_pct": 50,
                                           "take_profit_trail_pct": 0, "take_profit_fraction": 0.5})


def _holding(price, purchase=100.0, symbol="7011.T", purchase_date="2026-07-15", market="JP", **extra):
    return {
        "symbol": symbol, "name": symbol, "market": market, "purchase_price": purchase,
        "purchase_date": purchase_date, "recommendation": "保有継続", "reasoning": "",
        "gain_loss_pct": (price / purchase - 1) * 100,
        "price_stats": {"latest_close": price, "latest_date": "2026-11-27"}, **extra,
    }


def _state():
    return {"baselines": {}, "signals": {}, "peaks": {}}


def test_normalize_rules_defaults_and_disabled():
    assert trade_rules.normalize_rules(None) is None
    assert trade_rules.normalize_rules({"enabled": False, "stop_loss_pct": 20}) is None
    rules = trade_rules.normalize_rules({"start_date": "2026-11-30"})
    assert rules["stop_loss_pct"] == 20.0 and rules["take_profit_pct"] == 30.0
    assert rules["take_profit_trail_pct"] == 8.0
    assert rules["take_profit_fraction"] == 0.5 and rules["markets"] == ["JP", "US"]


def test_funds_sell_once_other_markets_and_missing_cost_are_skipped():
    state = _state()
    fund = _holding(90, symbol="03311112", market="投信", units=11968)
    sell_once = _holding(90, symbol="64315091", market="投信", sell_once={"deadline": "2026-12-30"})
    etf = _holding(70, symbol="1655.T", market="ETF")
    no_cost = _holding(70)
    no_cost["purchase_price"] = None
    for r in (fund, sell_once, etf, no_cost):
        assert trade_rules.evaluate(r, RULES, state, START) is None
    assert trade_rules.evaluate(_holding(70), None, state, START) is None
    assert state == _state()


def test_already_below_line_at_start_uses_that_days_price():
    state = _state()
    r = trade_rules.evaluate(_holding(72), RULES, state, START)  # 取得単価から −28%
    assert r["new"] == [] and r["signals"] == {}
    assert state["baselines"]["7011.T|2026-07-15"]["reset"] is True
    assert round(r["stop_line"], 2) == 57.6 and round(r["take_line"], 2) == 130.0 and r["take_armed"] is False
    text = trade_rules.describe(r, "7011.T")["lines"]
    assert "決まりを始めたときすでに取得単価から−20%を下回っていた" in text and "11/27の終値72.00円" in text

    # 次の日にさらに下がっても、出発点からの −20% までは合図なし
    later = trade_rules.evaluate(_holding(60), RULES, state, START + dt.timedelta(days=1))
    assert later["new"] == []
    hit = trade_rules.evaluate(_holding(57), RULES, state, START + dt.timedelta(days=2))
    assert hit["new"] == ["stop_loss"]
    msg = trade_rules.describe(hit, "7011.T")["signals"][0]["message"]
    assert "12/2に11/27の終値から−20%を下回りました" in msg and "決まりでは全部売ります" in msg


def test_stop_loss_signals_once_and_tracks_move_after_signal():
    state = _state()
    first = trade_rules.evaluate(_holding(85), RULES, state, START)  # −15%: 線より上なので出発点は取得単価
    assert state["baselines"]["7011.T|2026-07-15"]["reset"] is False and first["new"] == []
    assert first["to_stop_pct"] == round((80 / 85 - 1) * 100, 1)

    hit = trade_rules.evaluate(_holding(79), RULES, state, START + dt.timedelta(days=3))
    assert hit["new"] == ["stop_loss"]
    assert state["signals"]["7011.T|2026-07-15"]["stop_loss"] == {
        "date": "2026-12-03", "price_date": "2026-11-27", "price": 79, "gain_pct": -21.0,
    }
    # 戻っても取り消さず、もう新しい合図にはしない。合図のあとの値動きを出す
    back = trade_rules.evaluate(_holding(90), RULES, state, START + dt.timedelta(days=4))
    assert back["new"] == [] and back["signals"]["stop_loss"]["since_pct"] == round((90 / 79 - 1) * 100, 1)
    info = trade_rules.describe(back, "7011.T")
    assert info["signaled"] and info["signals"][0]["label"] == "損切りの合図 12/3"
    assert "取得単価から−20%を下回りました" in info["signals"][0]["message"]


def test_bought_after_start_is_not_reset():
    state = _state()
    r = trade_rules.evaluate(_holding(75, purchase_date="2026-12-01"), RULES, state, START + dt.timedelta(days=5))
    assert r["new"] == ["stop_loss"] and state["baselines"]["7011.T|2026-12-01"]["reset"] is False


def test_fixed_take_profit_at_plus_50_for_us_stock():
    state = _state()
    r = trade_rules.evaluate(_holding(310.5, purchase=206.92, symbol="NVDA", purchase_date="2026-07-16",
                                      market="US"), RULES_FIXED, state, START)
    assert r["new"] == ["take_profit"] and state["peaks"] == {}
    info = trade_rules.describe(r, "NVDA")
    assert info["signals"][0]["label"] == "利確の合図 11/30"
    assert "取得単価から+50%を超えました" in info["signals"][0]["message"]
    assert "持っている分の半分を売ります" in info["signals"][0]["message"] and "310.50ドル" in info["signals"][0]["message"]
    assert info["rule_text"] == "損切り−20%・利確+50%で半分"


def test_trailing_take_profit_after_plus_30_then_minus_8_from_peak():
    state = _state()
    day = lambda n: START + dt.timedelta(days=n)  # noqa: E731
    r = trade_rules.evaluate(_holding(125), RULES, state, day(0))  # +25%: まだ見張りの前
    assert r["take_armed"] is False and r["new"] == []
    info = trade_rules.describe(r, "7011.T")
    assert "利確の見張りを始める線 130.00円" in info["lines"]
    assert info["rule_text"] == "損切り−20%・利確は+30%を超えたあと最高値から−8%で半分"

    r = trade_rules.evaluate(_holding(140), RULES, state, day(1))  # +40%: 見張りを始め、最高値140
    assert r["take_armed"] is True and r["new"] == [] and round(r["take_line"], 2) == 128.8
    assert "利確の線 128.80円" in trade_rules.describe(r, "7011.T")["lines"]
    assert "最高値140.00円から−8%" in trade_rules.describe(r, "7011.T")["lines"]

    assert trade_rules.evaluate(_holding(135), RULES, state, day(2))["new"] == []  # 最高値から−3.6%
    hit = trade_rules.evaluate(_holding(128), RULES, state, day(3))  # 最高値から−8.6%
    assert hit["new"] == ["take_profit"]
    assert state["signals"]["7011.T|2026-07-15"]["take_profit"]["peak"] == 140
    msg = trade_rules.describe(hit, "7011.T")["signals"][0]["message"]
    assert "12/3に、取得単価から+30%を超えたあとの最高値140.00円から−8%を下回りました" in msg
    assert "含み損益+28.0%" in msg and "持っている分の半分を売ります" in msg
    # 合図は1回だけ。さらに下がっても新しい合図にはしない
    assert trade_rules.evaluate(_holding(120), RULES, state, day(4))["new"] == []


def test_first_peak_uses_chart_points_after_purchase_only():
    state = _state()
    h = _holding(131, purchase_date="2026-07-15")
    # 買う前の150は数えない。買ったあとの最高値は138
    h["price_stats"]["history_1y"] = [["2026-07-01", 150.0], ["2026-08-03", 138.0], ["2026-11-20", 132.0]]
    r = trade_rules.evaluate(h, RULES, state, START)
    assert state["peaks"]["7011.T|2026-07-15"] == {"price": 138.0, "date": "2026-08-03"}
    assert r["take_armed"] is True and r["new"] == []  # 138×0.92=126.96 より上
    assert trade_rules.evaluate(_holding(126, purchase_date="2026-07-15"), RULES, state, START)["new"] == ["take_profit"]


def test_state_file_roundtrip(tmp_path):
    path = tmp_path / "trade_rules.json"
    assert trade_rules.load_state(path) == _state()
    state = _state()
    trade_rules.evaluate(_holding(79), RULES, state, START + dt.timedelta(days=1))
    trade_rules.save_state(path, state)
    assert trade_rules.load_state(path) == state


def test_email_section_lists_only_new_signals():
    state = _state()
    r = _holding(79, purchase_date="2026-12-01")
    r["trade_rule_state"] = trade_rules.evaluate(r, RULES, state, START + dt.timedelta(days=2))
    text = notify._build_rule_section([r])
    assert "売買の決まり（損切り・利確）に当たった保有銘柄（1件）" in text and "決まりでは全部売ります" in text


def test_report_shows_rule_box_lines_and_signal(tmp_path):
    import generate_report as gr
    import track_record

    state = _state()
    hit = _holding(79, symbol="4385.T", purchase_date="2026-12-01")
    hit["name"] = "メルカリ"
    hit["trade_rule_state"] = trade_rules.evaluate(hit, RULES, state, START + dt.timedelta(days=2))
    calm = _holding(95, symbol="8306.T", purchase_date="2026-10-30")
    calm["name"] = "三菱UFJ"
    calm["recommendation"] = "保有継続"
    calm["trade_rule_state"] = trade_rules.evaluate(calm, RULES, state, START)
    output = tmp_path / "index.html"
    gr.generate_report(
        [], [], [calm, hit], [], track_record.build_accuracy_summary(track_record._empty_record()),
        Path(__file__).resolve().parent.parent / "templates", output,
    )
    section = output.read_text(encoding="utf-8").split('id="holdings"')[1].split("</section>")[0]
    box = section.split('id="trade-rules"')[1].split("</div>")[0]
    assert "売買の決まりに当たった銘柄があります" in box and "損切りの合図 12/2" in box
    assert "銘柄ごとの損切りの線と利確の線" in box and "三菱UFJ" in box and "損切りの線 80.00円" in box
    # 合図が出た銘柄は、AIが保有継続でも先頭に並ぶ
    assert section.index('id="holding-4385.T-2026-12-01"') < section.index('id="holding-8306.T-2026-10-30"')
    card = section.split('id="holding-4385.T-2026-12-01"')[1].split("</details>")[0]
    assert "損切りの合図 12/2</span>" in card and "利確の見張りを始める線 130.00円" in card
    assert "損切り−20%・利確は+30%を超えたあと最高値から−8%で半分" not in box  # 合図が出ているときは見出しが変わる
    assert "最高値から−8%下がったら持っている分の半分を売る合図" in box
