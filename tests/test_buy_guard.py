import datetime as dt

import analyze
import buy_guard
import history
import track_record


def _buy(symbol="6857.T", change_1m=5.0, off_high=-5.0, market="JP", score=30, recommendation="買い候補"):
    return {
        "symbol": symbol, "name": symbol, "market": market, "theme": "半導体", "recommendation": recommendation,
        "score": score, "price_stats": {"latest_close": 100.0, "change_1m_pct": change_1m, "off_52w_high_pct": off_high},
    }


def test_guard_reason_thresholds():
    assert buy_guard.guard_reason({"change_1m_pct": 20.0, "off_52w_high_pct": -29.9}) is None
    assert buy_guard.guard_reason({"change_1m_pct": 20.1})[0] == "hot"
    assert buy_guard.guard_reason({"off_52w_high_pct": -30.0})[0] == "falling"
    assert buy_guard.guard_reason(None) is None


def test_apply_buy_guard_downgrades_hot_and_falling_but_not_crypto_or_sells():
    hot, falling, normal = _buy(change_1m=25.0), _buy("AMD", off_high=-35.0, market="US"), _buy("7203.T")
    crypto = _buy("BTC-USD", change_1m=40.0, market="暗号資産")
    sell = _buy("9984.T", change_1m=30.0, recommendation="売り候補", score=-30)
    results = [hot, falling, normal, crypto, sell]
    assert buy_guard.apply_buy_guard(results) == 2
    assert hot["recommendation"] == "様子見" and hot["guard"] == {"reason": "hot", "ai_recommendation": "買い候補"}
    assert "直近1か月で+25%上がった急騰の直後" in hot["guard_note"] and "AIの判定: 買い候補 +30" in hot["guard_note"]
    assert falling["guard"]["reason"] == "falling" and "52週高値から-35%" in falling["guard_note"]
    assert normal["recommendation"] == crypto["recommendation"] == "買い候補" and sell["recommendation"] == "売り候補"
    # 2回かけても変わらない
    assert buy_guard.apply_buy_guard(results) == 0


def test_prompt_caution_only_for_extremes():
    assert "1か月で+20%を超えて上がった直後" in buy_guard.prompt_caution({"change_1m_pct": 25.0}, "JP")
    assert "52週高値から30%以上下がった" in buy_guard.prompt_caution({"off_52w_high_pct": -40.0}, "US")
    assert buy_guard.prompt_caution({"change_1m_pct": 5.0}, "JP") == ""
    assert buy_guard.prompt_caution({"change_1m_pct": 50.0}, "暗号資産") == ""
    prompt = analyze._build_prompt({"symbol": "6857.T", "name": "アドバンテスト", "market": "JP"},
                                   {"latest_close": 1, "change_1m_pct": 25.0}, [])
    assert "【注意（過去の判定の検証から）】" in prompt


def test_guarded_call_is_recorded_as_ai_buy_and_scored_separately(monkeypatch):
    monkeypatch.setattr(track_record, "_today", lambda: dt.date(2026, 11, 25))
    record = track_record._empty_record()
    r = _buy(change_1m=25.0)
    buy_guard.apply_buy_guard([r])
    track_record.record_predictions(record, "candidate", [r])
    (p,) = record["pending"]
    assert p["recommendation"] == "買い候補" and p["guarded"] == "hot"

    p.update({"benchmark_symbol": "^N225", "benchmark_price_at_prediction": 100.0})
    monkeypatch.setattr(track_record, "_today", lambda: dt.date(2026, 12, 30))
    # 株は -10%、指数は +0% → 絶対でも指数比でも「外れ」。通常の集計には入らない
    track_record.resolve_predictions(record, {"6857.T": 90.0, "^N225": 100.0})
    assert record["summary_guarded"] == {"hot": {"correct": 0, "incorrect": 1, "neutral": 0}}
    assert record["summary_guarded_relative"] == {"hot": {"correct": 0, "incorrect": 1, "neutral": 0}}
    assert record["summary"] == {} and record["summary_relative"] == {} and record["recent_resolved"] == []
    rows = track_record.build_accuracy_summary(record)["guarded_breakdown"]
    assert rows[0]["label"].startswith("急騰の直後") and rows[0]["relative_accuracy_pct"] == 0


def test_history_keeps_ai_call_and_reflection_mentions_guard():
    h = {}
    r = _buy(change_1m=25.0)
    buy_guard.apply_buy_guard([r])
    history.apply_group_results(h, "candidate", [r])
    entry = h["candidate:6857.T"]
    assert entry["recommendation"] == "買い候補" and entry["guard_reason"] == "hot"
    text = analyze._build_reflection_section(entry, 100.0)
    assert "前回の判断: 買い候補（スコア +30）（急騰の直後だったため、ダッシュボードでは様子見として表示）" in text


def test_benchmark_for_and_backfill():
    markets = {"1655.T": "ETF", "7203.T": "JP", "AAPL": "US"}
    assert track_record.benchmark_for("7203.T", "watchlist", markets) == "1306.T"  # TOPIX
    assert track_record.benchmark_for("1655.T", "watchlist", markets) is None  # 設定で ETF
    assert track_record.benchmark_for("285A.T", "holding", markets) == "1306.T"  # 設定から外れた日本株
    assert track_record.benchmark_for("PAYP", "holding", markets) == "^GSPC"
    assert track_record.benchmark_for("BTC-USD", "candidate", markets) is None
    assert track_record.benchmark_for("03311112", "holding", markets) is None
    assert track_record.benchmark_for("9I312179", "holding", markets) is None  # 英字を含む協会コード（楽天・全米株式）
    assert track_record.benchmark_for("2559.T", "tsumitate_fund", markets) is None

    record = track_record._empty_record()
    record["pending"] = [
        {"symbol": "7203.T", "group": "watchlist", "date": "2026-10-20"},
        {"symbol": "AAPL", "group": "watchlist", "date": "2026-10-20", "benchmark_symbol": "^GSPC",
         "benchmark_price_at_prediction": 6000.0},
        {"symbol": "BTC-USD", "group": "candidate", "date": "2026-10-20"},
        # 日経平均で記録した日本株の判定は、TOPIX の値で書き直す
        {"symbol": "7203.T", "group": "watchlist", "date": "2026-10-17", "benchmark_symbol": "^N225",
         "benchmark_price_at_prediction": 49500.0},
    ]
    benchmarks = {"1306.T": {"daily_closes": {"2026-10-16": 390.0, "2026-10-17": 400.0, "2026-10-20": 410.0}}}
    assert track_record.backfill_benchmark_prices(record, benchmarks, markets) == 2
    assert record["pending"][0]["benchmark_symbol"] == "1306.T"
    assert record["pending"][0]["benchmark_price_at_prediction"] == 400.0  # 判定日の前の営業日
    assert record["pending"][1]["benchmark_price_at_prediction"] == 6000.0
    assert "benchmark_symbol" not in record["pending"][2]
    assert record["pending"][3]["benchmark_symbol"] == "1306.T"
    assert record["pending"][3]["benchmark_price_at_prediction"] == 390.0

    # TOPIX の値が取れなかった日は、日経平均のまま残す（答え合わせはできる）
    record["pending"][3].update(benchmark_symbol="^N225", benchmark_price_at_prediction=49500.0)
    assert track_record.backfill_benchmark_prices(record, {}, markets) == 0
    assert record["pending"][3]["benchmark_symbol"] == "^N225"


def test_report_shows_guard_note_tag_and_guarded_breakdown(tmp_path):
    from pathlib import Path

    import generate_report as gr

    hot = _buy("AMD", change_1m=25.0, market="US")
    hot["theme"] = "半導体"
    buy_guard.apply_buy_guard([hot])
    record = track_record._empty_record()
    record["summary_guarded_relative"] = {"hot": {"correct": 3, "incorrect": 7, "neutral": 0}}
    record["summary_guarded"] = {"hot": {"correct": 2, "incorrect": 8, "neutral": 0}}
    output = tmp_path / "index.html"
    gr.generate_report(
        [], [hot], [], [], track_record.build_accuracy_summary(record),
        Path(__file__).resolve().parent.parent / "templates", output,
    )
    html = output.read_text(encoding="utf-8")
    card = html.split('id="ticker-AMD"')[1].split("</details>")[0]
    assert "急騰の直後</span>" in card and "様子見" in card and "直近1か月で+25%上がった急騰の直後" in card
    summary = html.split('id="summary"')[1].split("</section>")[0]
    score_top, lists = summary.split('id="picks"')
    assert "AMD" in score_top and "様子見（急騰の直後）" in score_top  # スコアトップは判定に関係なく載せる
    assert "AMD" not in lists  # 様子見なので、厳選・買い候補・売り候補の一覧には載らない
    accuracy = html.split('id="accuracy"')[1].split("</section>")[0]
    assert "様子見に下げた買い候補・売り候補のその後" in accuracy and "市場平均比 30%（10件）" in accuracy


def test_accuracy_section_uses_relative_when_enough():
    summary = {
        "breakdown": [{"recommendation": "買い候補", "sample_size": 700, "correct": 200, "accuracy_pct": 28.6}],
        "relative_breakdown": [{"recommendation": "買い候補", "sample_size": 555, "correct": 256, "accuracy_pct": 46.1}],
        "confidence_breakdown": [{"confidence": "normal", "sample_size": 600, "correct": 200, "accuracy_pct": 33.3}],
        "horizon_breakdown": [{"horizon": "短期", "sample_size": 45, "correct": 38, "accuracy_pct": 84.4}],
        "theme_breakdown": [{"theme": "金融", "sample_size": 54, "correct": 16, "accuracy_pct": 29.6}],
        "relative_theme_breakdown": [{"theme": "金融", "sample_size": 40, "correct": 22, "accuracy_pct": 55.0}],
        # 分野の成績は直近60日の判定だけで伝える（全期間の累計は使わない）
        "recent_theme_breakdown": [{"theme": "金融", "sample_size": 12, "correct": 9, "accuracy_pct": 75.0}],
        "recent_window_days": 60,
    }
    text = analyze._build_accuracy_section(summary, {"買い候補"}, "金融")
    assert "過去555件中256件" in text and "過去700件" not in text
    assert "同じ期間の指数（日本株はTOPIX" in text and "通常の確信度の判定" not in text and "期間「短期」" not in text
    assert "テーマ「金融」: 直近60日に出した判定12件中9件が的中" in text and "過去40件" not in text

    absolute = analyze._build_accuracy_section({**summary, "relative_breakdown": []}, {"買い候補"}, "金融")
    assert "過去700件中200件" in absolute and "テーマ「金融」: 直近60日に出した判定12件中9件" in absolute
    assert "通常の確信度の判定" in absolute and "期間「短期」" in absolute
    assert "過去54件" not in absolute


def test_accuracy_section_includes_interim_results():
    summary = {
        "relative_breakdown": [{"recommendation": "買い候補", "sample_size": 599, "correct": 290, "accuracy_pct": 48.4}],
        "interim_breakdown": [
            {"recommendation": "買い候補", "sample_size": 400, "correct": 40, "accuracy_pct": 10.0, "avg_excess_pct": -4.2},
            {"recommendation": "売り候補", "sample_size": 100, "correct": 60, "accuracy_pct": 60.0, "avg_excess_pct": -1.0},
            {"recommendation": "売却検討", "sample_size": 3, "correct": 1, "accuracy_pct": 33.3, "avg_excess_pct": 2.0},
        ],
        "interim_after_days": 14,
        "interim_window_days": 30,
    }
    text = analyze._build_accuracy_section(summary, {"買い候補", "売り候補"})
    assert "【最近の判定の途中経過（判定から14日（約10営業日）" in text
    assert "直近30日に出した買い候補: 400件中40件が指数を上回っています（的中率10%、指数との差の平均-4.2%）" in text
    assert "根本的に見直す" in text  # 35%未満は強く見直しを求める
    assert "直近30日に出した売り候補: 100件中60件が指数を下回っています" in text
    holding = analyze._build_accuracy_section(summary, {"売却検討"})
    assert holding == ""  # 件数が足りない途中成績は伝えない

    only_interim = analyze._build_accuracy_section({**summary, "relative_breakdown": []}, {"買い候補"})
    assert "途中経過" in only_interim and "あなたの過去の判定的中率" not in only_interim


def test_apply_buy_guard_downgrades_short_member_and_weak_news_buys():
    short = {**_buy("A"), "horizon": "短期", "subscores": {"trend": 40, "news": 50, "macro": 10}}
    weak = {**_buy("B"), "horizon": "中長期", "subscores": {"trend": 60, "news": 10, "macro": 20}}
    ok = {**_buy("C"), "horizon": "中長期", "subscores": {"trend": 30, "news": 20, "macro": 10}}
    no_sub = _buy("D")  # 観点の内訳が無い古い判定は、ニュースの決まりをかけない
    assert buy_guard.apply_buy_guard([short, weak, ok, no_sub], "watchlist") == 2
    assert short["guard"]["reason"] == "short" and "短期（1〜3か月）を見込んだ買い候補" in short["guard_note"]
    assert weak["guard"]["reason"] == "weak_news" and "ニュースの観点のスコアが+10と低い" in weak["guard_note"]
    assert ok["recommendation"] == no_sub["recommendation"] == "買い候補"

    # 業種の代表銘柄は、スコアやニュースに関係なく様子見に下げる。ほかのリストでは下げない
    member = {**_buy("E"), "horizon": "中長期", "subscores": {"trend": 30, "news": 60, "macro": 10}}
    assert buy_guard.apply_buy_guard([member], "sector_member") == 1
    assert member["guard"] == {"reason": "member", "ai_recommendation": "買い候補"}
    # 急騰の直後は、株価の理由を先に記録する
    hot_short = {**_buy("F", change_1m=30.0), "horizon": "短期"}
    buy_guard.apply_buy_guard([hot_short], "candidate")
    assert hot_short["guard"]["reason"] == "hot"


def test_price_stats_has_60_day_annual_volatility():
    import numpy as np
    import pandas as pd

    import fetch_prices

    days = pd.bdate_range("2026-01-01", periods=120)
    # 1日おきに +2% と -2% をくり返す株価。1日の騰落率の標準偏差は約2%、年率で約32%
    closes = pd.Series(100 * np.cumprod([1.0] + [1.02 if i % 2 else 1 / 1.02 for i in range(119)]), index=days)
    stats = fetch_prices._stats_from_closes("TEST", closes)
    expected = closes.pct_change().dropna().tail(60).std() * (252 ** 0.5) * 100
    assert abs(stats["volatility_60d_annual_pct"] - expected) < 1e-9 and 30 < expected < 34
    # 40日分の値動きが無ければ出さない
    assert fetch_prices._stats_from_closes("TEST", closes.tail(30))["volatility_60d_annual_pct"] is None


def test_volatile_buys_are_downgraded_after_the_other_reasons():
    assert buy_guard.volatility_reason({"volatility_60d_annual_pct": 34.9}) is None
    assert buy_guard.volatility_reason({"volatility_60d_annual_pct": 35.0})[0] == "volatile"
    assert buy_guard.volatility_reason(None) is None

    def buy(symbol, vol, **extra):
        r = {**_buy(symbol), "horizon": "中長期", "subscores": {"trend": 30, "news": 30, "macro": 10}, **extra}
        r["price_stats"]["volatility_60d_annual_pct"] = vol
        return r

    rough, calm = buy("A", 48.2), buy("B", 22.0)
    crypto = buy("BTC-USD", 80.0, market="暗号資産")
    assert buy_guard.apply_buy_guard([rough, calm, crypto], "candidate") == 1
    assert rough["recommendation"] == "様子見" and rough["guard"] == {"reason": "volatile", "ai_recommendation": "買い候補"}
    assert "直近3か月の値動きの荒さが年率48%と大きい銘柄のため" in rough["guard_note"]
    assert calm["recommendation"] == crypto["recommendation"] == "買い候補"

    # ほかの理由にも当てはまるときは、そちらを記録する（値動きの決まりで増えた分だけを別に数えるため）
    hot = buy("C", 60.0, price_stats={"latest_close": 1.0, "change_1m_pct": 30.0, "volatility_60d_annual_pct": 60.0})
    member = buy("D", 60.0)
    buy_guard.apply_buy_guard([hot], "candidate")
    buy_guard.apply_buy_guard([member], "sector_member")
    assert hot["guard"]["reason"] == "hot" and member["guard"]["reason"] == "member"

    # AIへの注意書きには入れない（AIの判定を変えずに、決まりで下げた分を答え合わせする）
    assert buy_guard.prompt_caution({"change_1m_pct": 5.0, "volatility_60d_annual_pct": 60.0}, "JP") == ""

    label = buy_guard.REASON_LABELS["volatile"]
    record = track_record._empty_record()
    record["summary_guarded_relative"] = {"volatile": {"correct": 1, "incorrect": 3, "neutral": 0}}
    rows = track_record.build_accuracy_summary(record)["guarded_breakdown"]
    assert label == "値動きの荒い銘柄" and rows[0]["label"].startswith("値動きの荒い銘柄（") and rows[0]["relative_accuracy_pct"] == 25


def test_sell_guard_downgrades_member_and_sector_etf_sells_only(monkeypatch):
    def sell(symbol, score=-30, **extra):
        return {**_buy(symbol, recommendation="売り候補", score=score), **extra}

    member_sell, member_buy = sell("8306.T"), _buy("8316.T")
    etf_sell = sell("1615.T", score=-18)
    # 52週高値から30%以上下の銘柄（高値に近い銘柄の決まりには当たらない）
    candidate_sell, watch_sell = sell("6857.T"), sell("AMD", market="US")
    for r in (candidate_sell, watch_sell):
        r["price_stats"]["off_52w_high_pct"] = -45.0
    assert buy_guard.apply_sell_guard([member_sell, member_buy], "sector_member") == 1
    assert buy_guard.apply_sell_guard([etf_sell], "sector") == 1
    assert buy_guard.apply_sell_guard([candidate_sell], "candidate") == 0
    assert buy_guard.apply_sell_guard([watch_sell], "watchlist") == 0
    assert buy_guard.apply_sell_guard([sell("7203.T")], None) == 0
    assert member_sell["recommendation"] == "様子見"
    assert member_sell["guard"] == {"reason": "member_sell", "ai_recommendation": "売り候補"}
    assert "業種の代表銘柄の売り候補のため、様子見として表示しています（AIの判定: 売り候補 -30）" in member_sell["guard_note"]
    assert etf_sell["guard"]["reason"] == "sector_sell" and "AIの判定: 売り候補 -18" in etf_sell["guard_note"]
    # 買い候補・ほかのグループの売り候補はそのまま。2回かけても変わらない
    assert member_buy["recommendation"] == "買い候補"
    assert candidate_sell["recommendation"] == watch_sell["recommendation"] == "売り候補"
    assert buy_guard.apply_sell_guard([member_sell, etf_sell], "sector_member") == 0

    # AIの判定（売り候補）のまま記録し、通常の的中率には入れずに別に答え合わせする
    monkeypatch.setattr(track_record, "_today", lambda: dt.date(2026, 12, 16))
    record = track_record._empty_record()
    track_record.record_predictions(record, "sector_member", [member_sell])
    (p,) = record["pending"]
    assert p["recommendation"] == "売り候補" and p["guarded"] == "member_sell"
    p.update({"benchmark_symbol": "1306.T", "benchmark_price_at_prediction": 100.0})
    monkeypatch.setattr(track_record, "_today", lambda: dt.date(2027, 7, 1))
    # 株は -10%、指数は +0% → 売り候補としては当たり
    track_record.resolve_predictions(record, {"8306.T": 90.0, "1306.T": 100.0})
    assert record["summary_guarded_relative"] == {"member_sell": {"correct": 1, "incorrect": 0, "neutral": 0}}
    assert record["summary_relative"] == {} and record["recent_by_theme"] == {}
    rows = track_record.build_accuracy_summary(record)["guarded_breakdown"]
    assert rows[0]["label"] == "業種の代表銘柄の売り候補" and rows[0]["relative_accuracy_pct"] == 100

    # AIの振り返りでは「前回は売り候補（様子見として表示）」と伝える
    h = {}
    history.apply_group_results(h, "sector_member", [member_sell])
    entry = h["sector_member:8306.T"]
    assert entry["recommendation"] == "売り候補" and entry["guard_reason"] == "member_sell"
    text = analyze._build_reflection_section(entry, 100.0)
    assert "前回の判断: 売り候補（スコア -30）（業種の代表銘柄の売り候補だったため、ダッシュボードでは様子見として表示）" in text


def _pick_buy(symbol, vol=22.0, score=24, **extra):
    r = {**_buy(symbol, score=score), "theme": "通信", "horizon": "中長期", **extra}
    r["price_stats"].update(volatility_60d_annual_pct=vol, benchmark_symbol="1306.T")
    return r


def test_mark_picks_conditions_groups_and_low_themes():
    ok, edge = _pick_buy("9432.T"), _pick_buy("4519.T", vol=29.9, score=26)
    rough, high = _pick_buy("RTX", vol=30.0), _pick_buy("JPM", score=27)
    no_vol = _pick_buy("PG")
    no_vol["price_stats"].pop("volatility_60d_annual_pct")
    waiting = _pick_buy("7203.T", recommendation="様子見")
    crypto = _pick_buy("BTC-USD", market="暗号資産")
    low = _pick_buy("8306.T", theme="金融")
    results = [ok, edge, rough, high, no_vol, waiting, crypto, low]
    assert buy_guard.mark_picks(results, "watchlist", {"金融": {"accuracy_pct": 20.0}}) == 2
    assert ok["pick"] is True and edge["pick"] is True
    assert all("pick" not in r for r in (rough, high, no_vol, waiting, crypto, low))
    # 業種の代表銘柄・業種別ETF・保有銘柄には付けない
    for group in ("sector_member", "sector", "holding", None):
        assert buy_guard.mark_picks([_pick_buy("9433.T")], group) == 0
    # かけ直すと、条件から外れたものの印は消える（前回の判定で埋めたときなど）
    ok["score"] = 30
    assert buy_guard.mark_picks(results, "watchlist") == 2  # edge と low（分野の指定なし）
    assert "pick" not in ok and low["pick"] is True


def test_pick_is_recorded_scored_and_shown(monkeypatch, tmp_path):
    from pathlib import Path

    import generate_report as gr

    monkeypatch.setattr(track_record, "_today", lambda: dt.date(2026, 12, 17))
    record = track_record._empty_record()
    pick, plain = _pick_buy("9432.T"), _pick_buy("RTX", vol=40.0, score=30)
    buy_guard.mark_picks([pick, plain], "watchlist")
    track_record.record_predictions(record, "watchlist", [pick, plain], {"1306.T": 100.0})
    by = {p["symbol"]: p for p in record["pending"]}
    assert by["9432.T"]["pick"] is True and "pick" not in by["RTX"]
    assert by["9432.T"]["resolve_after"] == "2027-06-15"  # 中長期なので180日後

    # 約10営業日後の途中経過: 9432.T は +5%、TOPIX は +1% → 指数より上で当たり
    monkeypatch.setattr(track_record, "_today", lambda: dt.date(2026, 12, 31))
    prices = {"9432.T": 105.0, "RTX": 90.0, "1306.T": 101.0}
    assert track_record.check_interim(record, prices) == 2
    summary = track_record.build_accuracy_summary(record)
    assert summary["pick"]["interim"]["accuracy_pct"] == 100 and summary["pick"]["interim"]["sample_size"] == 1
    assert round(summary["pick"]["interim"]["avg_excess_pct"], 1) == 4.0
    assert summary["pick"]["resolved"] is None and summary["pick"]["pending_count"] == 1

    # 180日後の答え合わせ: 厳選の分にも、ふつうの買い候補の的中率にも入る
    monkeypatch.setattr(track_record, "_today", lambda: dt.date(2027, 6, 15))
    track_record.resolve_predictions(record, {"9432.T": 90.0, "RTX": 90.0, "1306.T": 100.0})
    assert record["summary_pick"] == {track_record.PICK_LABEL: {"correct": 0, "incorrect": 1, "neutral": 0}}
    assert record["summary_relative"]["買い候補"]["incorrect"] == 2
    resolved = track_record.pick_breakdown(record)["resolved"]
    assert resolved["accuracy_pct"] == 0 and resolved["avg_excess_pct"] is None

    # ページ: カードの「厳選」の印、売買サマリーの厳選の一覧、的中率の欄
    accuracy = {**summary, "counting_since": "2026-12-17"}
    output = tmp_path / "index.html"
    gr.generate_report(
        [pick, plain], [], [], [], accuracy, Path(__file__).resolve().parent.parent / "templates", output,
    )
    html = output.read_text(encoding="utf-8")
    card = html.split('id="ticker-9432.T"')[1].split("</details>")[0]
    assert '<span class="pick-tag">厳選</span>' in card
    assert '<span class="pick-tag">' not in html.split('id="ticker-RTX"')[1].split("</details>")[0]
    picks = html.split('id="picks"')[1].split("</div>")[0]
    assert "9432.T" in picks and "RTX" not in picks and "1件" in picks
    assert "年率30%未満で、スコアが26以下" in picks
    acc = html.split('id="accuracy"')[1].split("</section>")[0]
    assert "2026年12月17日からの判定だけで数え直しています" in acc
    box = acc.split('id="pick-accuracy"')[1].split("<h3>")[1]  # 次の欄の見出しまで
    assert "100%（1件）" in box and "+4.0%" in box and "データなし" in box


def test_sell_guard_downgrades_sells_near_the_52_week_high(monkeypatch):
    def sell(symbol, off_high, **extra):
        return {**_buy(symbol, off_high=off_high, recommendation="売り候補", score=-28), **extra}

    near, edge, far = sell("7203.T", -12.0), sell("2914.T", -29.9), sell("9984.T", -30.0)
    no_high = sell("4568.T", None)
    no_high["price_stats"].pop("off_52w_high_pct")
    crypto, buy = sell("BTC-USD", -5.0, market="暗号資産"), _buy("8058.T", off_high=-5.0)
    results = [near, edge, far, no_high, crypto, buy]
    assert buy_guard.apply_sell_guard(results, "candidate") == 2
    assert near["guard"] == {"reason": "near_high_sell", "ai_recommendation": "売り候補"}
    assert "52週高値から-12%と高値に近い銘柄の売り候補のため、様子見として表示しています（AIの判定: 売り候補 -28）" in near["guard_note"]
    assert "外れのほうが多かった" in near["guard_note"] and edge["recommendation"] == "様子見"
    assert far["recommendation"] == no_high["recommendation"] == crypto["recommendation"] == "売り候補"
    assert buy["recommendation"] == "買い候補"
    assert buy_guard.apply_sell_guard(results, "candidate") == 0  # 2回かけても変わらない
    # ウォッチリスト・優待・高配当も同じ。保有銘柄・つみたて枠は対象外
    for group in ("watchlist", "yutai", "dividend"):
        assert buy_guard.apply_sell_guard([sell("8001.T", -5.0)], group) == 1
    for group in ("holding", "tsumitate_fund", None):
        assert buy_guard.apply_sell_guard([sell("8001.T", -5.0)], group) == 0
    # 業種の代表銘柄は、高値から遠くても今までどおり member_sell で下げる
    member = sell("8306.T", -45.0)
    assert buy_guard.apply_sell_guard([member], "sector_member") == 1 and member["guard"]["reason"] == "member_sell"

    # 売り候補のまま記録し、別に答え合わせする。カードの札と AI の振り返りにも理由が出る
    monkeypatch.setattr(track_record, "_today", lambda: dt.date(2026, 12, 17))
    record = track_record._empty_record()
    track_record.record_predictions(record, "candidate", [near])
    (p,) = record["pending"]
    assert p["recommendation"] == "売り候補" and p["guarded"] == "near_high_sell"
    record["summary_guarded_relative"] = {"near_high_sell": {"correct": 2, "incorrect": 3, "neutral": 0}}
    rows = track_record.build_accuracy_summary(record)["guarded_breakdown"]
    assert rows[0]["label"] == "52週高値から30%以内の銘柄の売り候補" and rows[0]["relative_accuracy_pct"] == 40
    h = {}
    history.apply_group_results(h, "candidate", [near])
    text = analyze._build_reflection_section(h["candidate:7203.T"], 100.0)
    assert "（高値に近い銘柄の売り候補だったため、ダッシュボードでは様子見として表示）" in text


def test_sector_etf_buys_are_all_downgraded(monkeypatch):
    calm = {**_buy("1621.T", score=35), "theme": "医薬品", "horizon": "中長期", "subscores": {"news": 40}}
    calm["price_stats"]["volatility_60d_annual_pct"] = 20.0
    sell = _buy("1631.T", recommendation="売り候補", score=-25)
    assert buy_guard.apply_buy_guard([calm, sell], "sector") == 1
    assert calm["recommendation"] == "様子見"
    assert calm["guard"] == {"reason": "sector_buy", "ai_recommendation": "買い候補"}
    assert "業種別ETFの買い候補のため、様子見として表示しています（AIの判定: 買い候補 +35）" in calm["guard_note"]
    assert "スコアの並び順で見てください" in calm["guard_note"]
    assert sell["recommendation"] == "売り候補"  # 売り候補は apply_sell_guard（sector_sell）で下げる
    assert buy_guard.apply_buy_guard([calm], "sector") == 0  # 2回かけても変わらない
    # ほかのグループでは、急騰などの理由が無ければ下げない
    plain = {**_buy("7203.T"), "horizon": "中長期", "subscores": {"news": 40}}
    plain["price_stats"]["volatility_60d_annual_pct"] = 20.0
    assert buy_guard.apply_buy_guard([plain], "watchlist") == 0

    monkeypatch.setattr(track_record, "_today", lambda: dt.date(2026, 12, 17))
    record = track_record._empty_record()
    track_record.record_predictions(record, "sector", [calm])
    assert record["pending"][0]["guarded"] == "sector_buy" and record["pending"][0]["recommendation"] == "買い候補"
    record["summary_guarded_relative"] = {"sector_buy": {"correct": 1, "incorrect": 1, "neutral": 0}}
    rows = track_record.build_accuracy_summary(record)["guarded_breakdown"]
    assert rows[0]["label"] == "業種別ETFの買い候補" and rows[0]["relative_accuracy_pct"] == 50


def _band_summary(high_pct, low_pct, n=20):
    def row(high, pct):
        return {"band": "x", "high": high, "sample_size": n, "correct": round(n * pct / 100),
                "accuracy_pct": pct, "avg_excess_pct": -1.0 if high else 0.5}
    return {"interim_breakdown": [], "interim_after_days": 14, "interim_window_days": 30, "score_band_high": 25,
            "score_band_breakdown": [row(True, high_pct), row(False, low_pct)]}


def test_accuracy_section_warns_when_high_score_buys_do_worse():
    """スコアの高い買い候補のほうが外れているときだけ警告する（2026-12-18〜）。"""
    text = analyze._build_accuracy_section(_band_summary(30.0, 45.0), {"買い候補"})
    assert "直近30日に出したスコア+25以上の買い候補（ダッシュボードで様子見に下げたものも含む）: 20件中6件" in text
    assert "スコア+15〜+24の買い候補" in text
    assert "警告: スコアの高い買い候補のほうが、低い買い候補より外れています（30%と45%）" in text
    assert "同じ材料" in text

    better = analyze._build_accuracy_section(_band_summary(55.0, 45.0), {"買い候補"})
    assert "スコアの高い買い候補のほうが当たっています" in better and "警告" not in better
    close = analyze._build_accuracy_section(_band_summary(43.0, 45.0), {"買い候補"})
    assert "スコア+25以上" in close and "警告" not in close and "当たっています" not in close
    # 件数が足りない・売りだけの銘柄には伝えない
    assert analyze._build_accuracy_section(_band_summary(30.0, 45.0, n=3), {"買い候補"}) == ""
    assert analyze._build_accuracy_section(_band_summary(30.0, 45.0), {"売却検討"}) == ""
