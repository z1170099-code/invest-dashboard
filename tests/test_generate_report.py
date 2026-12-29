import datetime as dt
from zoneinfo import ZoneInfo

import generate_report as gr

_JST = ZoneInfo("Asia/Tokyo")


def test_fmt_pct_positive_negative_zero_and_missing():
    assert gr._fmt_pct(5.0).startswith("▲")
    assert gr._fmt_pct(-5.0).startswith("▼")
    assert gr._fmt_pct(0).startswith("―")
    assert gr._fmt_pct(None) == "—"
    assert gr._fmt_pct("N/A") == "—"


def test_build_theme_allocation_computes_percentages():
    results = [
        {"theme": "半導体", "amount_invested_jpy": 3000},
        {"theme": "半導体", "amount_invested_jpy": 1000},
        {"theme": "資源・エネルギー", "amount_invested_jpy": 6000},
    ]
    allocation, excluded = gr._build_theme_allocation(results)
    assert excluded == 0
    by_theme = {a["theme"]: a for a in allocation}
    assert by_theme["半導体"]["amount"] == 4000
    assert round(by_theme["半導体"]["pct"]) == 40
    assert round(by_theme["資源・エネルギー"]["pct"]) == 60


def test_build_theme_allocation_excludes_missing_amount():
    results = [
        {"theme": "半導体", "amount_invested_jpy": 1000},
        {"theme": "資源・エネルギー"},  # amount_invested_jpy未入力
    ]
    allocation, excluded = gr._build_theme_allocation(results)
    assert excluded == 1
    assert len(allocation) == 1


def test_build_theme_allocation_defaults_missing_theme_to_unclassified():
    results = [{"amount_invested_jpy": 1000}]
    allocation, _ = gr._build_theme_allocation(results)
    assert allocation[0]["theme"] == "未分類"


def test_build_theme_allocation_empty_when_no_amounts():
    allocation, excluded = gr._build_theme_allocation([{"theme": "半導体"}])
    assert allocation == []
    assert excluded == 1


def test_build_nisa_usage_none_when_no_amounts():
    assert gr._build_nisa_usage([{"theme": "半導体"}]) is None


def test_build_nisa_usage_splits_annual_vs_lifetime():
    current_year = dt.datetime.now(tz=_JST).year
    results = [
        {"amount_invested_jpy": 5000, "purchase_date": f"{current_year}-01-01"},
        {"amount_invested_jpy": 3000, "purchase_date": f"{current_year - 1}-01-01"},
    ]
    usage = gr._build_nisa_usage(results)
    assert usage["current_year"] == current_year
    assert usage["annual_used"] == 5000
    assert usage["lifetime_used"] == 8000
    assert usage["excluded_count"] == 0


def test_build_nisa_usage_caps_percentage_at_100():
    current_year = dt.datetime.now(tz=_JST).year
    results = [{"amount_invested_jpy": 99_000_000, "purchase_date": f"{current_year}-01-01"}]
    usage = gr._build_nisa_usage(results)
    assert usage["annual_pct"] == 100
    assert usage["lifetime_pct"] == 100


def test_build_summary_buy_sorted_descending_sell_sorted_ascending():
    combined = [
        {"recommendation": "買い候補", "score": 50},
        {"recommendation": "買い候補", "score": 90},
        {"recommendation": "売り候補", "score": -30},
        {"recommendation": "売り候補", "score": -90},
        {"recommendation": "様子見", "score": 10},
    ]
    buy_list, sell_list = gr._build_summary(combined)
    assert [b["score"] for b in buy_list] == [90, 50]
    assert [s["score"] for s in sell_list] == [-90, -30]


def test_build_summary_by_horizon_splits_long_and_short():
    combined = [
        {"symbol": "L1", "recommendation": "買い候補", "score": 40, "horizon": "中長期"},
        {"symbol": "S1", "recommendation": "買い候補", "score": 30, "horizon": "短期"},
        {"symbol": "S2", "recommendation": "売り候補", "score": -32, "horizon": "短期"},
        {"symbol": "N1", "recommendation": "買い候補", "score": 35},  # horizon無しは中長期側
        {"symbol": "weak", "recommendation": "買い候補", "score": 19, "horizon": "中長期"},
        {"symbol": "W1", "recommendation": "様子見", "score": 0, "horizon": "短期"},
    ]
    sections = {s["key"]: s for s in gr._build_summary_by_horizon(combined)}

    assert [t["symbol"] for t in sections["long"]["buy"]] == ["L1", "N1"]
    assert sections["long"]["sell"] == []
    assert [t["symbol"] for t in sections["short"]["buy"]] == ["S1"]
    assert [t["symbol"] for t in sections["short"]["sell"]] == ["S2"]


def test_build_summary_keeps_only_strong_calls_up_to_limit():
    low = gr.SUMMARY_MIN_ABS_SCORE
    combined = [{"symbol": f"B{i}", "recommendation": "買い候補", "score": low + i} for i in range(24)]
    combined += [{"symbol": f"S{i}", "recommendation": "売り候補", "score": -low - i} for i in range(8)]
    combined += [
        {"symbol": "weak", "recommendation": "買い候補", "score": low - 1},
        {"symbol": "weak-sell", "recommendation": "売り候補", "score": -low + 1},
    ]
    buy_list, sell_list = gr._build_summary(combined)
    assert [t["symbol"] for t in buy_list] == [f"B{i}" for i in range(23, 3, -1)]  # 買いは上位20件
    assert [t["symbol"] for t in sell_list] == [f"S{i}" for i in range(7, 2, -1)]  # 売りは上位5件
    assert all(t["symbol"].startswith(("B", "S")) for t in buy_list + sell_list)  # 基準未満は載せない


def test_build_summary_caps_each_theme():
    low = gr.SUMMARY_MIN_ABS_SCORE
    combined = [{"symbol": f"BANK{i}", "theme": "銀行", "recommendation": "買い候補", "score": low + 30 - i} for i in range(6)]
    combined += [{"symbol": "SEMI", "theme": "半導体", "recommendation": "買い候補", "score": low + 1}]
    combined += [{"symbol": f"NONE{i}", "recommendation": "買い候補", "score": low} for i in range(4)]  # テーマなしは数えない
    buy_list, _ = gr._build_summary(combined)
    assert [t["symbol"] for t in buy_list] == ["BANK0", "BANK1", "BANK2", "SEMI", "NONE0", "NONE1", "NONE2", "NONE3"]
    assert gr.SUMMARY_MAX_PER_THEME == 3


def test_build_summary_by_horizon_orders_long_section_first():
    sections = gr._build_summary_by_horizon([])
    assert [s["key"] for s in sections] == ["long", "short"]
    assert all(s["buy"] == [] and s["sell"] == [] for s in sections)


def test_sort_holdings_prioritizes_sell_candidates():
    results = [
        {"recommendation": "保有継続", "gain_loss_pct": 20},
        {"recommendation": "売却検討", "gain_loss_pct": -5},
        {"recommendation": "保有継続", "gain_loss_pct": -50},
    ]
    sorted_results = gr._sort_holdings(results)
    assert sorted_results[0]["recommendation"] == "売却検討"


def test_sort_by_score_puts_missing_scores_last():
    results = [{"score": None}, {"score": 10}, {"score": 90}]
    sorted_results = gr._sort_by_score(results)
    assert [r["score"] for r in sorted_results] == [90, 10, None]


_HISTORY = [["2026-01-05", 100.0], ["2026-01-12", 110.0], ["2026-01-19", 90.0], ["2026-01-26", 105.0]]


def test_build_price_chart_none_without_enough_history():
    assert gr._build_price_chart(None) is None
    assert gr._build_price_chart({"history_1y": [["2026-01-05", 100.0]]}) is None


def test_build_price_chart_path_spans_full_width_and_stays_in_bounds():
    chart = gr._build_price_chart({"history_1y": _HISTORY})
    coords = [tuple(map(float, seg.split(","))) for seg in chart["path"][1:].split(" L")]
    assert coords[0][0] == 0
    assert coords[-1][0] == chart["width"]
    assert all(0 <= y <= chart["height"] for _, y in coords)
    # 最高値(110)が一番上(yが最小)、最安値(90)が一番下に描かれる
    assert min(coords, key=lambda c: c[1]) == coords[1]
    assert max(coords, key=lambda c: c[1]) == coords[2]
    assert chart["max_display"] == "110.00"
    assert chart["min_display"] == "90.00"
    assert chart["purchase_y"] is None
    assert chart["purchase_x_pct"] is None


def test_build_price_chart_includes_out_of_range_purchase_price():
    chart = gr._build_price_chart({"history_1y": _HISTORY}, purchase_price=200.0)
    # 取得単価が株価より大きく上でも、チャート内に収まるよう縦軸を広げる
    assert 0 <= chart["purchase_y"] <= chart["height"]
    assert chart["purchase_display"] == "200.00"


def test_build_price_chart_marks_purchase_date_within_range():
    chart = gr._build_price_chart({"history_1y": _HISTORY}, purchase_price=100.0, purchase_date="2026-01-15")
    # 2026-01-15以降で最初の点は3点目(index 2)、全4点なので2/3の位置
    assert chart["purchase_x_pct"] == round(2 / 3 * 100, 2)


def test_build_price_chart_ignores_purchase_date_outside_range():
    chart = gr._build_price_chart({"history_1y": _HISTORY}, purchase_date="2025-06-01")
    assert chart["purchase_x_pct"] is None


def test_fmt_price_uses_no_decimals_for_large_values():
    assert gr._fmt_price(33180.0) == "33,180"
    assert gr._fmt_price(230.36) == "230.36"


def test_parse_date_valid():
    assert gr._parse_date("2026-03-19") == dt.date(2026, 3, 19)


def test_parse_date_invalid_or_missing_returns_none():
    assert gr._parse_date(None) is None
    assert gr._parse_date("") is None
    assert gr._parse_date("not-a-date") is None


def test_months_overlap_counts_inclusive_months():
    assert gr._months_overlap(dt.date(2026, 1, 1), dt.date(2026, 6, 1), dt.date(2026, 1, 1), dt.date(2026, 6, 1)) == 6


def test_months_overlap_no_overlap_returns_zero():
    assert gr._months_overlap(dt.date(2026, 1, 1), dt.date(2026, 3, 1), dt.date(2026, 6, 1), dt.date(2026, 12, 1)) == 0


def test_months_overlap_partial_overlap():
    # rangeは1月〜3月、entryは2月開始 -> 重なるのは2月・3月の2ヶ月
    assert gr._months_overlap(dt.date(2026, 1, 1), dt.date(2026, 3, 1), dt.date(2026, 2, 1), dt.date(2026, 12, 1)) == 2


def test_build_tsumitate_usage_empty_entries_still_computes_suggestion():
    today = dt.datetime.now(tz=_JST).date()
    usage = gr._build_tsumitate_usage([], growth_lifetime_used=0.0)
    months_remaining = 12 - today.month + 1
    assert usage["has_entries"] is False
    assert usage["annual_used"] == 0
    assert usage["lifetime_used"] == 0
    assert usage["months_remaining_this_year"] == months_remaining
    assert round(usage["suggested_monthly_to_fill_annual"], 2) == round(1_200_000 / months_remaining, 2)


def test_build_tsumitate_usage_counts_one_month_for_single_day_entry():
    today = dt.datetime.now(tz=_JST).date()
    year_start = today.replace(month=1, day=1)
    entries = [{"start_date": year_start.isoformat(), "end_date": year_start.isoformat(), "monthly_amount_jpy": 10000}]
    usage = gr._build_tsumitate_usage(entries, growth_lifetime_used=0.0)
    assert usage["has_entries"] is True
    assert usage["annual_used"] == 10000
    assert usage["lifetime_used"] == 10000


def test_build_tsumitate_usage_counts_full_months_from_start_of_year():
    today = dt.datetime.now(tz=_JST).date()
    year_start = today.replace(month=1, day=1)
    entries = [{"start_date": year_start.isoformat(), "monthly_amount_jpy": 10000}]
    usage = gr._build_tsumitate_usage(entries, growth_lifetime_used=0.0)
    expected = today.month * 10000
    assert usage["annual_used"] == expected
    assert usage["lifetime_used"] == expected


def test_build_tsumitate_usage_combines_growth_and_tsumitate_for_lifetime():
    usage = gr._build_tsumitate_usage([], growth_lifetime_used=500_000)
    assert usage["combined_lifetime_used"] == 500_000
    assert usage["lifetime_used"] == 0


def test_build_tsumitate_usage_excludes_invalid_entries():
    entries = [
        {"start_date": None, "monthly_amount_jpy": 10000},
        {"start_date": "not-a-date", "monthly_amount_jpy": 10000},
    ]
    usage = gr._build_tsumitate_usage(entries, growth_lifetime_used=0.0)
    assert usage["excluded_count"] == 2
    assert usage["annual_used"] == 0
    assert usage["lifetime_used"] == 0


def test_next_record_month_picks_upcoming_or_wraps_to_next_year():
    assert gr._next_record_month([3, 9], dt.date(2026, 10, 25)) == dt.date(2027, 3, 1)
    assert gr._next_record_month([4, 10], dt.date(2026, 10, 25)) == dt.date(2026, 10, 1)
    assert gr._next_record_month([2, 8], dt.date(2026, 5, 1)) == dt.date(2026, 8, 1)
    assert gr._next_record_month([], dt.date(2026, 5, 1)) is None


def _yutai_result(latest=500, annual_value=1500, history=None):
    return {
        "symbol": "9831.T",
        "name": "ヤマダホールディングス",
        "yutai": {"content": "優待割引券", "shares": 100, "months": [3, 9], "annual_value_jpy": annual_value},
        "price_stats": {
            "latest_close": latest,
            "history_1y": history if history is not None else [["2026-01-01", 400], ["2026-06-01", 600], ["2026-10-01", latest]],
        },
    }


def test_build_yutai_info_computes_investment_yield_and_range():
    info = gr._build_yutai_info(_yutai_result(), 100000, dt.date(2026, 10, 25))
    assert info["min_investment"] == 50000
    assert info["min_investment_display"] == "約50,000円"
    assert info["within_budget"] is True
    assert info["yield_display"] == "3.00%"
    assert info["range_position_pct"] == 50.0
    assert info["range_label"] == "中間"
    assert info["months_display"] == "3月・9月"
    assert info["next_record_display"] == "2027年3月末"
    assert info["next_record_is_this_month"] is False


def test_build_yutai_info_flags_over_budget_and_low_range():
    history = [["2026-01-01", 2000], ["2026-06-01", 1500], ["2026-10-01", 1100]]
    info = gr._build_yutai_info(_yutai_result(latest=1100, annual_value=None, history=history), 100000, dt.date(2026, 10, 25))
    assert info["within_budget"] is False
    assert info["yield_display"] is None
    assert info["range_label"] == "安値圏"


def test_build_yutai_info_handles_missing_price():
    result = _yutai_result()
    result["price_stats"] = None
    info = gr._build_yutai_info(result, 100000, dt.date(2026, 10, 25))
    assert info["min_investment_display"] == "—"
    assert info["within_budget"] is None
    assert info["range_position_pct"] is None


def _analysis(symbol, name, score, recommendation, **extra):
    return {
        "symbol": symbol,
        "name": name,
        "market": "JP",
        "score": score,
        "recommendation": recommendation,
        "horizon": "中長期",
        "reasoning": "理由",
        "key_factors": ["要因"],
        "risks": "リスク",
        "price_stats": {"latest_close": 1000, "change_3m_pct": 5.0, "history_1y": [["2026-01-01", 900], ["2026-10-01", 1000]]},
        **extra,
    }


def test_generate_report_renders_sector_ranking_and_yutai(tmp_path):
    from pathlib import Path

    import track_record

    sectors = [
        _analysis("1621.T", "医薬品", -20, "売り候補", sector="医薬品", theme="医薬品"),
        _analysis("1631.T", "銀行", 40, "買い候補", sector="銀行", theme="銀行"),
    ]
    yutai = [_analysis("9434.T", "ソフトバンク", 10, "様子見", yutai={"content": "PayPay", "shares": 100, "months": [3], "annual_value_jpy": 1000})]
    output = tmp_path / "index.html"
    gr.generate_report(
        [], [], [], [],
        track_record.build_accuracy_summary(track_record.load_track_record(tmp_path / "none.json")),
        Path(__file__).resolve().parent.parent / "templates",
        output,
        yutai_results=yutai,
        yutai_config={"max_min_investment_jpy": 150000, "checked_on": "2026-10-25"},
        sector_results=sectors,
    )
    html = output.read_text(encoding="utf-8")
    assert 'href="#sectors"' in html and 'id="sectors"' in html
    sector_html = html.split('id="sectors"')[1].split("</section>")[0]
    # スコアが高い銀行が先に並ぶ
    assert sector_html.index("銀行") < sector_html.index("医薬品")
    assert 'id="yutai"' in html and "PayPay" in html
    # 米国の業種が無いときは、日本・米国の小見出しを出さない
    assert "米国（S&amp;P500の業種のうち強いもの）" not in sector_html


def test_generate_report_shows_us_sectors_under_their_own_heading(tmp_path):
    from pathlib import Path

    import track_record

    sectors = [
        _analysis("1621.T", "医薬品", 10, "様子見", sector="医薬品", theme="医薬品"),
        {**_analysis("XLV", "米国 ヘルスケア", 50, "買い候補", sector="ヘルスケア", theme="米国 ヘルスケア"), "market": "US"},
    ]
    output = tmp_path / "index.html"
    gr.generate_report(
        [], [], [], [],
        track_record.build_accuracy_summary(track_record.load_track_record(tmp_path / "none.json")),
        Path(__file__).resolve().parent.parent / "templates",
        output,
        sector_results=sectors,
    )
    sector_html = output.read_text(encoding="utf-8").split('id="sectors"')[1].split("</section>")[0]
    jp_part, us_part = sector_html.split("米国（S&amp;P500の業種のうち強いもの）")
    assert "日本（TOPIX-17業種）" in jp_part and "医薬品" in jp_part.split("日本（TOPIX-17業種）")[1]
    assert "米国 ヘルスケア" in us_part and "医薬品" not in us_part


def test_holding_view_formats_prices_and_gain_class():
    view = gr._build_holding_view_model({
        "symbol": "PAYP",
        "name": "PayPay",
        "recommendation": "売却検討",
        "purchase_price": 20.45,
        "gain_loss_pct": -26.55,
        "price_stats": {"latest_close": 15.020000457763672},
    })
    assert view["latest_close_display"] == "15.02"
    assert view["purchase_price_display"] == "20.45"
    assert view["gain_class"] == "gain-down"
    assert gr._fmt_price_or_dash(None) == "—"
    assert gr._fmt_price_or_dash(12755.0) == "12,755"


def test_generate_report_groups_yutai_buy_candidates_first(tmp_path):
    from pathlib import Path

    import track_record

    yutai = [
        _analysis("7803.T", "ブシロード", 10, "様子見", yutai={"content": "ポイント", "shares": 100, "months": [6, 12]}),
        _analysis("9432.T", "NTT", 30, "買い候補", yutai={
            "content": "dポイント", "shares": 100, "months": [3],
            "link": "https://example.com/ntt", "source": "楽天証券 株主優待検索（10万円以下）",
        }),
    ]
    output = tmp_path / "index.html"
    gr.generate_report(
        [], [], [], [],
        track_record.build_accuracy_summary(track_record.load_track_record(tmp_path / "none.json")),
        Path(__file__).resolve().parent.parent / "templates",
        output,
        yutai_results=yutai,
        yutai_config={"max_min_investment_jpy": 100000},
    )
    html = output.read_text(encoding="utf-8")
    section = html.split('id="yutai"')[1].split("</section>")[0]
    buy_part, rest_part = section.split('class="group-more"')
    assert "NTT" in buy_part and "ブシロード" not in buy_part
    assert "ブシロード" in rest_part
    assert 'href="https://example.com/ntt"' in buy_part
    assert "出典: 楽天証券 株主優待検索（10万円以下）" in buy_part


def test_build_sector_view_attaches_members_by_score_and_top_buy():
    sectors = [_analysis("1617.T", "食品", 30, "買い候補", members=[
        {"symbol": "2914.T", "name": "JT"}, {"symbol": "2802.T", "name": "味の素"}, {"symbol": "9999.T", "name": "未分析"},
    ])]
    members = [_analysis("2914.T", "JT", 10, "様子見"), _analysis("2802.T", "味の素", 35, "買い候補")]
    view = gr._build_sector_view(sectors, members)[0]
    assert [m["name"] for m in view["members"]] == ["味の素", "JT"]  # 判定の無い銘柄は出さない
    assert view["top_member"]["name"] == "味の素"


def test_build_sector_view_has_no_top_member_without_buy():
    sectors = [_analysis("1631.T", "銀行", -20, "売り候補", members=[{"symbol": "8306.T", "name": "MUFG"}])]
    view = gr._build_sector_view(sectors, [_analysis("8306.T", "MUFG", -15, "売り候補")])[0]
    assert view["top_member"] is None
    assert len(view["members"]) == 1


def test_generate_report_renders_sector_members_with_unique_ids(tmp_path):
    from pathlib import Path

    import track_record

    sectors = [_analysis("1617.T", "食品", 30, "買い候補", sector="食品", members=[{"symbol": "2914.T", "name": "JT"}])]
    candidates = [_analysis("2914.T", "JT", 40, "買い候補")]
    output = tmp_path / "index.html"
    gr.generate_report(
        [], candidates, [], [],
        track_record.build_accuracy_summary(track_record.load_track_record(tmp_path / "none.json")),
        Path(__file__).resolve().parent.parent / "templates",
        output,
        sector_results=sectors,
    )
    html = output.read_text(encoding="utf-8")
    sector_html = html.split('id="sectors"')[1].split("</section>")[0]
    assert "業種内の注目" in sector_html and 'id="member-2914.T"' in sector_html
    assert html.count('id="ticker-2914.T"') == 1  # 候補セクションのカードとIDが重複しない


def test_summary_sources_include_yutai_and_new_sector_members_with_anchors():
    watch = [gr._build_view_model(_analysis("7203.T", "トヨタ", 20, "買い候補"), group="ウォッチリスト")]
    cand = [gr._build_view_model(_analysis("2914.T", "JT", 40, "買い候補"), group="ハイリスク候補")]
    yutai = [gr._build_view_model(_analysis("9432.T", "NTT", 30, "買い候補"), group="株主優待")]
    members = [_analysis("6501.T", "日立製作所", 45, "買い候補", theme="電機・精密"), _analysis("2914.T", "JT", 40, "買い候補")]
    combined = gr._build_summary_sources(watch, cand, yutai, members)
    by_symbol = {v["symbol"]: v for v in combined}
    assert set(by_symbol) == {"7203.T", "2914.T", "9432.T", "6501.T"}  # JTは重複させない
    assert by_symbol["6501.T"]["anchor_id"] == "member-6501.T"
    assert by_symbol["6501.T"]["group"] == "業種代表（電機・精密）"
    assert by_symbol["2914.T"]["anchor_id"] == "ticker-2914.T"
    buy = gr._build_summary_by_horizon(combined)[0]["buy"]
    assert buy[0]["name"] == "日立製作所"  # スコア45が先頭


def test_summary_sources_exclude_crypto():
    cand = [
        gr._build_view_model({**_analysis("BTC-USD", "ビットコイン", 40, "買い候補"), "market": "暗号資産"}, group="ハイリスク候補"),
        gr._build_view_model(_analysis("2914.T", "JT", 30, "買い候補"), group="ハイリスク候補"),
    ]
    assert [v["symbol"] for v in gr._build_summary_sources([], cand, [], [])] == ["2914.T"]


def test_generate_report_shows_market_state_and_group_performance(tmp_path):
    from pathlib import Path

    import track_record

    output = tmp_path / "index.html"
    gr.generate_report(
        [], [], [], [],
        track_record.build_accuracy_summary(track_record.load_track_record(tmp_path / "none.json")),
        Path(__file__).resolve().parent.parent / "templates",
        output,
        market_state={"overall": "down", "message": "日経平均が下落基調です。", "indexes": [
            {"name": "日経平均", "key": "down", "label": "下落基調", "gap_200_pct": -4.0, "change_1m_pct": -3.2},
        ]},
        group_performance=[{"group": "sector_member", "label": "業種の代表銘柄", "n": 88,
                            "avg_return_pct": 0.4, "avg_excess_pct": 2.1, "beat_index_pct": 61.0}],
    )
    summary = output.read_text(encoding="utf-8").split('id="summary"')[1].split("</section>")[0]
    assert 'class="market-state down"' in summary
    assert "200日移動平均より-4.0%・1か月-3.2%" in summary and "日経平均が下落基調です。" in summary
    assert "業種の代表銘柄" in summary and "+2.1%" in summary and "61%" in summary


def test_generate_report_without_market_data_omits_boxes(tmp_path):
    from pathlib import Path

    import track_record

    output = tmp_path / "index.html"
    gr.generate_report(
        [], [], [], [],
        track_record.build_accuracy_summary(track_record.load_track_record(tmp_path / "none.json")),
        Path(__file__).resolve().parent.parent / "templates",
        output,
    )
    summary = output.read_text(encoding="utf-8").split('id="summary"')[1].split("</section>")[0]
    assert 'class="market-state' not in summary and 'class="group-perf"' not in summary


def test_subscores_display_formats_signs():
    shown = gr._build_subscores_display({"trend": 40, "news": 0, "macro": -15})
    assert [(s["label"], s["display"], s["sign"]) for s in shown] == [
        ("値動き", "+40", "up"), ("ニュース", "+0", ""), ("マクロ", "-15", "down"),
    ]
    assert gr._build_subscores_display(None) == []


def test_group_holdings_by_account_keeps_order_and_scopes_profit_taking():
    results = [
        {"symbol": "NVDA", "name": "NVIDIA", "recommendation": "売却検討", "gain_loss_pct": 5.0},
        {"symbol": "LMT", "name": "LMT", "recommendation": "保有継続", "gain_loss_pct": 1.0, "account": "楽天証券"},
    ]
    views = [gr._build_holding_view_model(r) for r in results]
    pt = {"until": "2026-12-31", "days_left": 65, "accounts": ["PayPay証券"]}
    groups = gr._group_holdings_by_account(views, results, pt)
    assert [g["account"] for g in groups] == ["PayPay証券", "楽天証券"]
    assert groups[0]["sell_count"] == 1 and groups[0]["profit_taking"] == pt
    assert [h["symbol"] for h in groups[1]["holdings"]] == ["LMT"] and groups[1]["profit_taking"] is None


def test_nisa_usage_skips_taxable_account_holdings():
    year = dt.datetime.now(tz=_JST).year
    results = [
        {"amount_invested_jpy": 5000, "purchase_date": f"{year}-07-01"},
        {"amount_invested_jpy": 31820, "purchase_date": f"{year}-10-26", "account_type": "特定口座"},
    ]
    usage = gr._build_nisa_usage(results)
    assert usage["annual_used"] == 5000 and usage["lifetime_used"] == 5000
    assert usage["excluded_count"] == 0  # 特定口座は「未入力で除外」とは数えない

def test_stale_note_formats_previous_date():
    assert gr._stale_note({"stale_date": "2026-10-27"}) == "10/27の判定"
    assert gr._stale_note({"stale_date": "bad"}) == "前回の判定"
    assert gr._stale_note({}) is None

def test_build_tsumitate_fund_view_sorts_by_score_and_adds_index_info():
    results = [
        {"symbol": "1321.T", "name": "日本株式（日経平均）", "recommendation": "様子見", "score": 3,
         "tsumitate": {"index": "日経平均株価", "proxy": "NEXT FUNDS 日経225連動型上場投信", "example_funds": ["eMAXIS Slim 国内株式（日経平均）"]}},
        {"symbol": "2559.T", "name": "全世界株式", "recommendation": "買い候補", "score": 22,
         "tsumitate": {"index": "MSCI ACWI"}},
    ]
    view = gr._build_tsumitate_fund_view(results)
    assert [v["symbol"] for v in view] == ["2559.T", "1321.T"]
    assert view[0]["tsumitate"] == {"index": "MSCI ACWI", "proxy": "", "nav_fund": "", "example_funds": [], "frame": "つみたて投資枠"}
    assert view[1]["tsumitate"]["example_funds"] == ["eMAXIS Slim 国内株式（日経平均）"]


def test_build_tsumitate_fund_view_keeps_growth_frame():
    results = [{"symbol": "1540.T", "name": "金（ゴールド）", "recommendation": "様子見", "score": 5,
                "tsumitate": {"index": "国内の金価格", "nisa_frame": "成長投資枠"}}]
    assert gr._build_tsumitate_fund_view(results)[0]["tsumitate"]["frame"] == "成長投資枠"


def test_generate_report_shows_sell_once_box_and_fund_fields(tmp_path):
    from pathlib import Path

    import track_record

    state = {"status": "signaled", "date": "2026-11-13", "price_date": "2026-11-12", "price": 49000,
             "gain_pct": 4.2, "reason": "ai", "min_gain_pct": 3.0, "final_days": 14,
             "deadline": "2026-12-30", "days_left": 47, "new": True}
    fund = {
        "symbol": "03311112", "name": "三菱UFJ 純金ファンド", "market": "投信", "recommendation": "保有継続",
        "reasoning": "理由", "key_factors": [], "risks": "", "purchase_price": 46000, "purchase_date": None,
        "gain_loss_pct": 4.2, "units": 11968, "market_value_jpy": 58643.2, "sell_once": {"deadline": "2026-12-30"},
        "sell_once_state": state,
        "price_stats": {"latest_close": 49000, "history_1y": [["2026-01-01", 60000], ["2026-11-12", 49000]]},
    }
    stock = {"symbol": "NVDA", "name": "NVIDIA", "market": "US", "recommendation": "保有継続", "reasoning": "",
             "purchase_price": 200, "purchase_date": "2026-07-16", "gain_loss_pct": 1.0,
             "price_stats": {"latest_close": 202}}
    output = tmp_path / "index.html"
    gr.generate_report(
        [], [], [stock, fund], [],
        track_record.build_accuracy_summary(track_record.load_track_record(tmp_path / "none.json")),
        Path(__file__).resolve().parent.parent / "templates",
        output,
    )
    section = output.read_text(encoding="utf-8").split('id="holdings"')[1].split("</section>")[0]
    box = section.split('id="sell-once"')[1].split("</div>")[0]
    assert "売却の条件を満たした銘柄があります" in box and "三菱UFJ 純金ファンド" in box and "NVIDIA" not in box
    # 合図が出た銘柄は、AIが保有継続でも口座内の先頭に並ぶ
    assert section.index('id="holding-03311112-None"') < section.index('id="holding-NVDA-2026-07-16"')
    card = section.split('id="holding-03311112-None"')[1].split('id="holding-NVDA')[0]
    assert "基準価額" in card and "58,643円" in card and "11,968口" in card and "売却の合図 11/13" in card


def test_generate_report_marks_growth_only_fund_in_tsumitate_section(tmp_path):
    from pathlib import Path

    import track_record

    funds = [
        _analysis("2631.T", "米国株式（NASDAQ100）", 20, "買い候補", market="ETF",
                  tsumitate={"index": "NASDAQ100", "example_funds": ["iFreeNEXT NASDAQ100インデックス"]}),
        _analysis("1540.T", "金（ゴールド）", 10, "様子見", market="ETF",
                  tsumitate={"index": "国内の金価格", "example_funds": ["三菱UFJ 純金ファンド（ファインゴールド）"],
                             "nisa_frame": "成長投資枠"}),
    ]
    output = tmp_path / "index.html"
    gr.generate_report(
        [], [], [], [],
        track_record.build_accuracy_summary(track_record.load_track_record(tmp_path / "none.json")),
        Path(__file__).resolve().parent.parent / "templates",
        output,
        tsumitate_fund_results=funds,
    )
    section = output.read_text(encoding="utf-8").split('id="tsumitate"')[1].split("</section>")[0]

    def card(symbol):
        return section.split(f'id="ticker-{symbol}"')[1].split('<details class="card')[0]

    nasdaq, gold = card("2631.T"), card("1540.T")
    assert "つみたて投資枠の代表的なファンド例" in nasdaq and "成長投資枠のみ" not in nasdaq
    assert "成長投資枠のみ" in gold
    assert "成長投資枠の代表的なファンド例" in gold
    assert "つみたて投資枠では買えません" in gold


def test_generate_report_says_fund_nav_is_the_fund_itself(tmp_path):
    """楽天の4本（2026-12-16〜）はETFで代用せず、ファンドそのものの基準価額を使うことをカードに出す。"""
    from pathlib import Path

    import track_record

    funds = [
        _analysis("9I312179", "米国株式（全米・小型株まで）", 20, "買い候補", market="投信",
                  tsumitate={"index": "米国の株式市場ほぼ全体", "nav_fund": "楽天・全米株式インデックス・ファンド",
                             "example_funds": ["楽天・全米株式インデックス・ファンド"]}),
        _analysis("2633.T", "米国株式（S&P500）", 18, "買い候補", market="ETF",
                  tsumitate={"index": "S&P500", "proxy": "NEXT FUNDS S&P500指数（為替ヘッジなし）連動型上場投信"}),
    ]
    output = tmp_path / "index.html"
    gr.generate_report(
        [], [], [], [],
        track_record.build_accuracy_summary(track_record.load_track_record(tmp_path / "none.json")),
        Path(__file__).resolve().parent.parent / "templates",
        output,
        tsumitate_fund_results=funds,
    )
    section = output.read_text(encoding="utf-8").split('id="tsumitate"')[1].split("</section>")[0]

    def card(symbol):
        return section.split(f'id="ticker-{symbol}"')[1].split('<details class="card')[0]

    rakuten, sp500 = card("9I312179"), card("2633.T")
    assert "「楽天・全米株式インデックス・ファンド」の基準価額" in rakuten and "代用" not in rakuten
    assert "で代用しています" in sp500 and "基準価額" not in sp500


def test_apply_low_reliability_shows_watch_without_touching_original():
    low = {"暗号資産（現物）": {"accuracy_pct": 18.2, "sample_size": 44, "basis": "値上がり・値下がり"}}
    original = {"symbol": "BTC-USD", "theme": "暗号資産（現物）", "recommendation": "買い候補", "score": 25}
    other = {"symbol": "AAPL", "theme": "テクノロジー", "recommendation": "買い候補", "score": 25}
    watch = {"symbol": "ETH-USD", "theme": "暗号資産（現物）", "recommendation": "様子見", "score": 5}
    adjusted = gr._apply_low_reliability([original, other, watch], low)
    assert adjusted[0]["recommendation"] == "様子見"
    assert "的中率が18%（44件）" in adjusted[0]["reliability_note"]
    assert "AIの判定: 買い候補 +25" in adjusted[0]["reliability_note"]
    assert original["recommendation"] == "買い候補"
    assert adjusted[1] is other
    assert "reliability_note" not in adjusted[2]


def test_build_portfolio_total_sums_value_and_gain():
    results = [
        {"symbol": "7011.T", "market": "JP", "amount_invested_jpy": 10000, "gain_loss_pct": -20.0},
        {"symbol": "NVDA", "market": "US", "amount_invested_jpy": 5000, "gain_loss_pct": 10.0},
        # 投資信託は口数×基準価額の評価額を使う
        {"symbol": "64315091", "market": "", "amount_invested_jpy": 50000, "gain_loss_pct": 5.0, "market_value_jpy": 52600},
        {"symbol": "8306.T", "market": "JP", "gain_loss_pct": 3.0},  # 投資額が無いので足さない
    ]
    total = gr._build_portfolio_total(results)
    assert total["value_display"] == "66,100"  # 8,000 + 5,500 + 52,600
    assert total["invested_display"] == "65,000"
    assert total["gain_display"] == "+1,100"
    assert total["gain_pct_display"] == "+1.69%"
    assert total["sign"] == "up"
    assert total["count"] == 3 and total["excluded"] == 1 and total["has_us"] is True


def test_build_portfolio_total_none_without_amounts():
    assert gr._build_portfolio_total([{"symbol": "X", "gain_loss_pct": 1.0}]) is None
    assert gr._build_portfolio_total([]) is None


def test_generate_report_has_stock_search_box(tmp_path):
    from pathlib import Path

    import track_record

    output = tmp_path / "index.html"
    gr.generate_report(
        [_analysis("7203.T", "トヨタ自動車", 30, "買い候補")], [], [], [],
        track_record.build_accuracy_summary(track_record.load_track_record(tmp_path / "none.json")),
        Path(__file__).resolve().parent.parent / "templates",
        output,
    )
    html = output.read_text(encoding="utf-8")
    # 検索欄はJSが動くときだけ出す（hidden で始め、カードがあればJSが表示する）
    assert 'id="stock-search"' in html and 'id="search-input"' in html
    assert 'data-symbol="7203.T"' in html


def test_record_dates_skip_weekends_and_year_end():
    # 2026年12月は12/31が休場なので権利確定日は12/30、権利付き最終日はその2営業日前の12/28
    assert gr._record_dates(2026, 12) == (dt.date(2026, 12, 30), dt.date(2026, 12, 28))
    # 2026年8月末は月曜。権利付き最終日は木曜の8/27
    assert gr._record_dates(2026, 8) == (dt.date(2026, 8, 31), dt.date(2026, 8, 27))
    # 2026年4月は4/29（昭和の日）が休場なので、4/30の2営業日前は4/27
    assert gr._record_dates(2026, 4) == (dt.date(2026, 4, 30), dt.date(2026, 4, 27))


def test_build_upcoming_events_lists_yutai_last_days_and_sell_deadlines():
    today = dt.date(2026, 12, 5)
    yutai = [
        {"symbol": "4344.T", "name": "ソースネクスト", "yutai": {"months": [12]}},
        {"symbol": "8783.T", "name": "abc", "yutai": {"months": [8]}},  # 60日より先なので出さない
    ]
    holdings = [
        {"symbol": "A", "name": "待ち", "sell_once_state": {"status": "waiting", "deadline": "2026-12-30"}},
        {"symbol": "B", "name": "合図済み", "sell_once_state": {"status": "signaled", "deadline": "2026-12-30"}},
    ]
    events = gr._build_upcoming_events(yutai, holdings, today)
    assert [(e["date"], e["kind"], e["symbol"]) for e in events] == [
        ("2026-12-28", "優待", "4344.T"),
        ("2026-12-30", "売却期限", "A"),
    ]
    assert events[0]["date_display"] == "12/28(月)" and events[0]["days_left_display"] == "あと23日"


def test_build_buy_guide_uses_trade_rules_and_market_state():
    rules = {"stop_loss_pct": 20.0, "take_profit_pct": 30.0, "take_profit_trail_pct": 8.0, "take_profit_fraction": 0.5}
    guide = gr._build_buy_guide(rules, {"overall": "down"}, 3)
    assert guide["rules"] == {
        "stop_loss": "−20%",
        "take_profit": "+30%を超えたあと、買ってからの最高値から−8%下がったら",
        "fraction": "50%",
    }
    assert "下落基調" in guide["market_tip"] and guide["buy_count"] == 3
    # 決まりも相場の状態も無いときは、一般的な説明だけにする
    assert gr._build_buy_guide(None, None, 0) == {"market_tip": None, "rules": None, "buy_count": 0}


def test_generate_report_renders_buy_guide(tmp_path):
    from pathlib import Path

    import track_record

    output = tmp_path / "index.html"
    gr.generate_report(
        [], [], [], [],
        track_record.build_accuracy_summary(track_record.load_track_record(tmp_path / "none.json")),
        Path(__file__).resolve().parent.parent / "templates",
        output,
        trade_rules={"stop_loss_pct": 15.0, "take_profit_pct": 30.0, "take_profit_trail_pct": 0, "take_profit_fraction": 1.0},
    )
    html = output.read_text(encoding="utf-8")
    assert 'id="guide"' in html and 'href="#guide"' in html
    assert "−15%" in html and "+30%上がったら" in html and "持っている分の<strong>全部</strong>" in html


def test_build_upcoming_events_lists_holding_earnings_once_per_symbol():
    today = dt.date(2026, 12, 5)
    earnings = {"fundamentals": {"next_earnings_date": "2027-01-15"}}
    holdings = [
        {"symbol": "7203.T", "name": "トヨタ", "purchase_date": "2026-01-01", "price_stats": earnings},
        {"symbol": "7203.T", "name": "トヨタ", "purchase_date": "2026-03-01", "price_stats": earnings},
        {"symbol": "X", "name": "先の決算", "price_stats": {"fundamentals": {"next_earnings_date": "2027-05-01"}}},
    ]
    events = gr._build_upcoming_events([], holdings, today)
    assert [(e["date"], e["kind"], e["anchor"]) for e in events] == [
        ("2027-01-15", "決算", "holding-7203.T-2026-01-01"),
    ]


def test_generate_report_has_glossary_linked_from_guide(tmp_path):
    from pathlib import Path

    import track_record

    output = tmp_path / "index.html"
    gr.generate_report(
        [], [], [], [],
        track_record.build_accuracy_summary(track_record.load_track_record(tmp_path / "none.json")),
        Path(__file__).resolve().parent.parent / "templates",
        output,
    )
    html = output.read_text(encoding="utf-8")
    assert 'id="glossary"' in html and 'id="term-sashine"' in html
    # ガイドの文中の用語リンクは、用語集の項目を指す
    for anchor in ("term-sashine", "term-nariyuki", "term-tangen", "term-dca", "term-kenri"):
        assert f'href="#{anchor}"' in html and f'id="{anchor}"' in html


def test_build_key_metrics_skips_implausible_values():
    stats = {"fundamentals": {
        "forwardPE": 5000.0, "trailingPE": 14.26, "priceToBook": 1.234,
        "trailingAnnualDividendYield": 0.0312, "next_earnings_date": "2027-01-28",
    }}
    assert gr._build_key_metrics(stats) == [
        {"label": "PER（実績）", "value": "14.3倍", "term": "term-per"},
        {"label": "PBR", "value": "1.23倍", "term": "term-pbr"},
        {"label": "配当利回り", "value": "3.12%", "term": "term-haito"},
        {"label": "次の決算", "value": "2027/1/28", "term": None},
    ]
    # 配当利回り20%以上のような誤りらしい値や、財務データが無い銘柄は出さない
    assert gr._build_key_metrics({"fundamentals": {"trailingAnnualDividendYield": 3.5}}) == []
    assert gr._build_key_metrics({}) == []


def test_generate_report_renders_dividend_section_sorted_by_yield(tmp_path):
    from pathlib import Path

    import track_record

    low = _analysis("9433.T", "KDDI", 10, "様子見", dividend={"policy": "連続増配", "source": "記事"})
    low["price_stats"]["fundamentals"] = {"trailingAnnualDividendYield": 0.031, "payoutRatio": 0.42}
    high = _analysis("8593.T", "三菱HCキャピタル", 20, "買い候補", dividend={"policy": "累進配当"})
    high["price_stats"]["fundamentals"] = {"trailingAnnualDividendYield": 0.039}
    missing = _analysis("7164.T", "全国保証", 5, "様子見", dividend={"policy": "連続増配"})
    output = tmp_path / "index.html"
    gr.generate_report(
        [], [], [], [],
        track_record.build_accuracy_summary(track_record.load_track_record(tmp_path / "none.json")),
        Path(__file__).resolve().parent.parent / "templates",
        output,
        dividend_results=[low, missing, high],
        dividend_config={"checked_on": "2026-12-06"},
    )
    html = output.read_text(encoding="utf-8")
    section = html.split('<section id="dividend"')[1].split("</section>")[0]
    # 配当利回りの高い順。利回りが無い銘柄は最後
    assert section.index("三菱HCキャピタル") < section.index("KDDI") < section.index("全国保証")
    assert "累進配当" in section and "配当性向" in section and "42%" in section
    assert 'href="#dividend"' in html and "2026-12-06時点" in section


def test_sector_member_card_bodies_are_moved_to_a_separate_file(tmp_path):
    import json
    from pathlib import Path

    import track_record

    sectors = [_analysis("1617.T", "食品", 30, "買い候補", sector="食品", members=[{"symbol": "2914.T", "name": "JT"}])]
    members = [_analysis("2914.T", "JT", 10, "様子見", reasoning="JTの詳しい理由")]
    output = tmp_path / "index.html"
    gr.generate_report(
        [], [], [], [],
        track_record.build_accuracy_summary(track_record.load_track_record(tmp_path / "none.json")),
        Path(__file__).resolve().parent.parent / "templates",
        output,
        sector_results=sectors,
        sector_member_results=members,
    )
    html = output.read_text(encoding="utf-8")
    bodies = json.loads((tmp_path / gr.LAZY_BODIES_FILE).read_text(encoding="utf-8"))
    assert list(bodies) == ["member-2914.T"]
    assert "price-chart" in bodies["member-2914.T"] or "card-body" not in bodies["member-2914.T"]
    # カードの見出し（名前・判定）はページに残り、中身は空の入れ物になる
    member = html.split('id="member-2914.T"')[1].split("</details>")[0]
    assert "JT" in member and "data-lazy-body" in member and "price-chart" not in member
    # 業種のカード（1617.T）自身の中身はページに残る
    assert 'id="ticker-1617.T"' in html and "業種内の主な銘柄" in html
    assert "__LAZY_BODIES_VERSION__" not in html and "member-bodies.json?v=" in html


def test_split_lazy_bodies_handles_nested_divs():
    html = (
        '<details class="card x" id="member-A"><summary>A</summary>'
        '<div class="card-body"><div><div>in</div></div><p>t</p></div></details><div>after</div>'
    )
    out, bodies = gr.split_lazy_bodies(html)
    assert bodies == {"member-A": "<div><div>in</div></div><p>t</p>"}
    assert out.endswith("</details><div>after</div>") and "data-lazy-body" in out


def test_build_volatile_wait_lists_high_score_volatile_guarded_buys():
    from generate_report import _build_volatile_wait

    def v(symbol, score, vol, guarded=True, rec="様子見"):
        return {"symbol": symbol, "score": score, "volatility_60d": vol, "guarded_buy": guarded, "recommendation": rec}

    items = [
        v("A", 30, 40.0),
        v("B", 45, 60.0),
        v("C", 24, 50.0),  # スコアが25未満
        v("D", 40, 20.0),  # 値動きが穏やか
        v("E", 40, 50.0, guarded=False),  # AIが様子見と判定したもの
        v("F", 40, 50.0, rec="買い候補"),  # 様子見に下げていない
        v("G", 25, 35.0),  # 境目はどちらも含む
    ]
    assert [t["symbol"] for t in _build_volatile_wait(items)] == ["B", "A", "G"]


def test_generate_report_shows_score_band_rows_in_interim_box(tmp_path):
    """途中経過の欄に、スコア25以上と15〜24の買い候補の行を出す（2026-12-18〜）。"""
    from pathlib import Path

    import track_record

    summary = track_record.build_accuracy_summary(track_record.load_track_record(tmp_path / "none.json"))
    summary["interim_breakdown"] = [{"recommendation": "買い候補", "sample_size": 40, "correct": 18,
                                     "accuracy_pct": 45.0, "avg_excess_pct": 0.2}]
    summary["score_band_breakdown"] = [
        {"band": "スコア25以上", "high": True, "sample_size": 12, "correct": 3, "accuracy_pct": 25.0, "avg_excess_pct": -2.0},
        {"band": "スコア25未満", "high": False, "sample_size": 30, "correct": 15, "accuracy_pct": 50.0, "avg_excess_pct": 0.4},
    ]
    output = tmp_path / "index.html"
    gr.generate_report([], [], [], [], summary, Path(__file__).resolve().parent.parent / "templates", output)
    html = output.read_text(encoding="utf-8")
    high = html.split('id="score-band-high"')[1].split("</div>\n      </div>")[0]
    assert "スコア+25以上の買い候補" in high and "25%（12件）" in high
    low = html.split('id="score-band-low"')[1]
    assert "スコア+15〜+24の買い候補" in low and "50%（30件）" in low
    assert "様子見に下げたものも含めたAIの買い候補" in html


def test_generate_report_compares_buying_every_call_with_the_market(tmp_path):
    """買い候補・売り候補・厳選を全部買った（売った）場合を、同じ日に市場平均を買った場合と並べる（2026-12-18〜）。"""
    from pathlib import Path

    import track_record

    summary = track_record.build_accuracy_summary(track_record.load_track_record(tmp_path / "none.json"))
    templates = Path(__file__).resolve().parent.parent / "templates"
    empty = tmp_path / "empty.html"
    gr.generate_report([], [], [], [], summary, templates, empty)
    assert 'id="buy-vs-market"' not in empty.read_text(encoding="utf-8")

    summary["interim_breakdown"] = [{"recommendation": "買い候補", "sample_size": 40, "correct": 18,
                                     "accuracy_pct": 45.0, "avg_excess_pct": -0.7}]
    summary["pick"] = {"interim": {"recommendation": "厳選の買い候補", "sample_size": 10, "correct": 7,
                                   "accuracy_pct": 70.0, "avg_excess_pct": 1.5}, "resolved": None, "pending_count": 10}
    summary["vs_market"] = {
        "buy": {"sample_size": 40, "avg_change_pct": 1.8, "market_change_pct": 2.5, "gap_pct": -0.7},
        "sell": {"sample_size": 12, "avg_change_pct": -1.2, "market_change_pct": 2.0, "gap_pct": -3.2},
        "pick": {"sample_size": 10, "avg_change_pct": 3.0, "market_change_pct": 1.5, "gap_pct": 1.5},
    }
    output = tmp_path / "index.html"
    gr.generate_report([], [], [], [], summary, templates, output)
    html = output.read_text(encoding="utf-8")
    buy = html.split('id="buy-vs-market"')[1].split('id="sell-vs-market"')[0]
    assert "買い候補を全部買った場合" in buy and "+1.8%" in buy and "40件の平均" in buy
    assert "同じ日に市場平均を買った場合" in buy and "+2.5%" in buy
    assert "買い候補を全部買った場合は、市場平均より" in buy and "0.7ポイント下" in buy and "gain-down" in buy
    sell = html.split('id="sell-vs-market"')[1].split("</p>")[0]
    assert "売り候補を全部売った場合" in sell and "-1.2%" in sell and "売った株のその後の値動き" in sell and "12件の平均" in sell
    assert "同じ日からの市場平均" in sell and "+2.0%" in sell
    assert "売った株は市場平均より" in sell and "3.2ポイント下がった" in sell and "gain-up" in sell
    pick = html.split('id="pick-vs-market"')[1].split("</p>")[0]
    assert "厳選を全部買った場合" in pick and "+3.0%" in pick and "1.5ポイント上" in pick and "gain-up" in pick
    assert "売り候補は、売った株がその後どれだけ動いたかで" in html
    assert "全銘柄を買った場合" not in html and "全銘柄を売った場合" not in html


def test_generate_report_shows_streak_days_next_to_the_name(tmp_path):
    """銘柄名の横と売買サマリーに、買い候補・売り候補・売却検討が何日連続かを出す（2026-12-22〜）。"""
    from pathlib import Path

    import track_record

    assert gr._streak_label({"streak_days": 1}) == "初日"
    assert gr._streak_label({"streak_days": 5}) == "5日連続"
    assert gr._streak_label({"streak_days": None}) is None and gr._streak_label({}) is None

    watch = [
        _analysis("AAA", "連続中の銘柄", 40, "買い候補", streak_days=5),
        _analysis("BBB", "新しい銘柄", 35, "買い候補", streak_days=1),
        _analysis("CCC", "様子見の銘柄", 0, "様子見"),
    ]
    holdings = [_analysis("HHH", "保有銘柄", -30, "売却検討", streak_days=3, purchase_date="2026-01-01",
                          purchase_price=900, amount_invested_jpy=1000, gain_loss_pct=-5.0)]
    output = tmp_path / "index.html"
    gr.generate_report(
        watch, [], holdings, [],
        track_record.build_accuracy_summary(track_record.load_track_record(tmp_path / "none.json")),
        Path(__file__).resolve().parent.parent / "templates",
        output,
    )
    html = output.read_text(encoding="utf-8")
    assert '<span class="symbol">AAA</span><span class="streak-tag" title="買い候補が続いている日数">5日連続</span>' in html
    assert '<span class="symbol">BBB</span><span class="streak-tag" title="買い候補が続いている日数">初日</span>' in html
    assert '<span class="symbol">CCC</span></div>' in html  # 様子見には付けない
    assert '<span class="symbol">HHH</span><span class="streak-tag" title="売却検討が続いている日数">3日連続</span>' in html
    # 売買サマリーの行にも出る
    assert '<span class="summary-name">連続中の銘柄</span><span class="streak-tag">5日連続</span>' in html


def test_theme_tags_are_shown_next_to_the_original_theme(tmp_path):
    from pathlib import Path

    import track_record

    tags = gr.theme_tags_by_symbol({"themes": {"フィジカルAI": ["7012.T", "6433.T"], "防衛・地政学": ["7012.T"]}})
    assert tags == {"7012.T": ["フィジカルAI", "防衛・地政学"], "6433.T": ["フィジカルAI"]}
    assert gr.theme_tags_by_symbol(None) == {}

    output = tmp_path / "index.html"
    gr.generate_report(
        [], [_analysis("7012.T", "川崎重工業", 30, "買い候補", theme="防衛・地政学")], [], [],
        track_record.build_accuracy_summary(track_record.load_track_record(tmp_path / "none.json")),
        Path(__file__).resolve().parent.parent / "templates",
        output,
        theme_tags=tags,
    )
    html = output.read_text(encoding="utf-8")
    assert "<span>防衛・地政学</span>" in html
    assert '<span class="extra-theme">フィジカルAI</span>' in html
    assert '<span class="extra-theme">防衛・地政学</span>' not in html
    # テーマ別のボタンで絞り込めるよう、カードに元のテーマと足したテーマの両方を持たせる（重複は1つにする）
    assert 'data-symbol="7012.T" data-themes="防衛・地政学|フィジカルAI"' in html
    assert 'id="theme-filter"' in html


def test_theme_tags_config_only_lists_analyzed_stocks():
    import re
    from pathlib import Path

    import yaml

    config = Path(__file__).resolve().parent.parent / "config"
    analyzed = set()
    for name in ("watchlist", "candidate_pool", "yutai", "high_dividend", "sectors"):
        analyzed |= set(re.findall(r'symbol:\s*"([^"]+)"', (config / f"{name}.yaml").read_text(encoding="utf-8")))
    tags = gr.theme_tags_by_symbol(yaml.safe_load((config / "theme_tags.yaml").read_text(encoding="utf-8")))
    assert set(tags) <= analyzed


def test_build_score_top_ignores_the_recommendation():
    items = [{"symbol": f"S{i}", "score": i, "recommendation": "様子見"} for i in range(12)]
    items += [{"symbol": "BUY", "score": 5, "recommendation": "買い候補"}, {"symbol": "FAIL", "score": None}]
    top = gr._build_score_top(items)
    assert [t["score"] for t in top] == [11, 10, 9, 8, 7, 6, 5, 5, 4, 3]
    assert top[0]["recommendation"] == "様子見"
