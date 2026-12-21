import datetime as dt

import analyze


def test_active_profit_taking_none_without_policy():
    assert analyze.active_profit_taking(None, dt.date(2026, 10, 9)) is None
    assert analyze.active_profit_taking({}, dt.date(2026, 10, 9)) is None


def test_active_profit_taking_active_before_deadline():
    result = analyze.active_profit_taking({"profit_taking_until": "2026-12-31"}, dt.date(2026, 10, 9))
    assert result == {"until": "2026-12-31", "days_left": 83}


def test_active_profit_taking_active_on_deadline_day():
    result = analyze.active_profit_taking({"profit_taking_until": "2026-12-31"}, dt.date(2026, 12, 31))
    assert result["days_left"] == 0


def test_active_profit_taking_expires_after_deadline():
    assert analyze.active_profit_taking({"profit_taking_until": "2026-12-31"}, dt.date(2027, 1, 1)) is None


def test_active_profit_taking_invalid_date_is_ignored():
    assert analyze.active_profit_taking({"profit_taking_until": "someday"}, dt.date(2026, 10, 9)) is None


def test_profit_taking_section_empty_when_inactive():
    assert analyze._build_profit_taking_section(None, 10.0) == ""


def test_profit_taking_section_pushes_sell_for_gains():
    section = analyze._build_profit_taking_section({"until": "2026-12-31", "days_left": 83}, 14.8)
    assert "+14.80%の含み益" in section
    assert "売却検討" in section


def test_profit_taking_section_normal_judgment_for_losses():
    section = analyze._build_profit_taking_section({"until": "2026-12-31", "days_left": 83}, -5.0)
    assert "利確の対象ではありません" in section


def test_profit_taking_section_treats_unknown_gain_as_not_profitable():
    section = analyze._build_profit_taking_section({"until": "2026-12-31", "days_left": 83}, None)
    assert "利確の対象ではありません" in section


def test_fmt_pct_formats_number_and_handles_missing():
    assert analyze._fmt_pct(5.0) == "+5.00%"
    assert analyze._fmt_pct(-5.0) == "-5.00%"
    assert analyze._fmt_pct(None) == "データなし"
    assert analyze._fmt_pct("N/A") == "データなし"


def test_format_price_section_handles_missing_price_stats():
    assert analyze._format_price_section(None) == "株価データは取得できませんでした。"


def test_format_price_section_includes_relative_when_present():
    price_stats = {
        "latest_close": 100,
        "change_1d_pct": 1.0,
        "change_1w_pct": -5.0,
        "change_1w_pct_relative": -4.0,
        "benchmark_symbol": "^GSPC",
    }
    section = analyze._format_price_section(price_stats)
    assert "1週間騰落率: -5.00%（S&P500比 -4.00%）" in section


def test_format_price_section_omits_relative_when_absent():
    price_stats = {"latest_close": 100, "change_1w_pct": -5.0}
    section = analyze._format_price_section(price_stats)
    assert "1週間騰落率: -5.00%\n" in section
    assert "（" not in section  # 指数比の注記が付かない


def test_build_reflection_section_empty_when_no_previous():
    assert analyze._build_reflection_section(None, 100) == ""


def test_build_reflection_section_includes_previous_details():
    previous = {
        "date": "2026-01-01",
        "recommendation": "買い候補",
        "score": 70,
        "reasoning": "好材料があった",
        "latest_close": 100,
    }
    section = analyze._build_reflection_section(previous, 110)
    assert "2026-01-01" in section
    assert "買い候補" in section
    assert "好材料があった" in section
    assert "+10.00%" in section


def test_describe_trend_low_accuracy_warns():
    assert "外れやすい" in analyze._describe_trend(40)


def test_describe_trend_severely_low_accuracy_warns_more_strongly():
    text = analyze._describe_trend(30)
    assert "偶然" in text
    assert "外れやすい" not in text  # より強い警告文言に置き換わっている


def test_describe_trend_high_accuracy_praises():
    assert "的中しやすい" in analyze._describe_trend(80)


def test_describe_trend_mid_accuracy_neutral():
    assert analyze._describe_trend(60) == "的中率は平均的です。"


def test_build_accuracy_section_empty_when_no_summary():
    assert analyze._build_accuracy_section(None, {"買い候補", "売り候補"}) == ""


def test_build_accuracy_section_empty_below_min_sample():
    summary = {
        "breakdown": [
            {"recommendation": "買い候補", "correct": 2, "incorrect": 1, "neutral": 0, "accuracy_pct": 66.7, "sample_size": 3},
        ],
        "confidence_breakdown": [],
        "theme_breakdown": [],
    }
    assert analyze._build_accuracy_section(summary, {"買い候補", "売り候補"}) == ""


def test_build_accuracy_section_includes_recommendation_breakdown_above_min_sample():
    summary = {
        "breakdown": [
            {"recommendation": "買い候補", "correct": 8, "incorrect": 4, "neutral": 2, "accuracy_pct": 66.7, "sample_size": 12},
        ],
        "confidence_breakdown": [],
        "theme_breakdown": [],
    }
    section = analyze._build_accuracy_section(summary, {"買い候補", "売り候補"})
    assert "買い候補" in section
    assert "12件中8件" in section


def test_build_accuracy_section_filters_out_irrelevant_recommendation():
    summary = {
        "breakdown": [
            {"recommendation": "売却検討", "correct": 8, "incorrect": 4, "neutral": 0, "accuracy_pct": 66.7, "sample_size": 12},
        ],
        "confidence_breakdown": [],
        "theme_breakdown": [],
    }
    # 買い候補・売り候補だけを対象にしているので、売却検討の内訳は含まれない
    assert analyze._build_accuracy_section(summary, {"買い候補", "売り候補"}) == ""


def test_build_accuracy_section_includes_confidence_breakdown():
    summary = {
        "breakdown": [],
        "confidence_breakdown": [
            {"confidence": "high", "correct": 2, "incorrect": 5, "neutral": 0, "accuracy_pct": 28.6, "sample_size": 7},
        ],
        "theme_breakdown": [],
    }
    section = analyze._build_accuracy_section(summary, {"買い候補", "売り候補"})
    assert "確信度が高い判定" in section
    assert "7件中2件" in section


def test_build_accuracy_section_includes_matching_theme_only():
    summary = {
        "breakdown": [],
        "confidence_breakdown": [],
        # 分野の成績は直近60日の判定だけで伝える（全期間の theme_breakdown は使わない）
        "theme_breakdown": [
            {"theme": "半導体", "correct": 2, "incorrect": 60, "neutral": 0, "accuracy_pct": 3.2, "sample_size": 62},
        ],
        "recent_theme_breakdown": [
            {"theme": "半導体", "correct": 2, "incorrect": 6, "neutral": 0, "accuracy_pct": 25.0, "sample_size": 8},
        ],
        "recent_window_days": 60,
    }
    matching = analyze._build_accuracy_section(summary, {"買い候補", "売り候補"}, "半導体")
    assert "テーマ「半導体」: 直近60日に出した判定8件中2件" in matching and "62件" not in matching

    non_matching = analyze._build_accuracy_section(summary, {"買い候補", "売り候補"}, "資源・エネルギー")
    assert non_matching == ""


def test_build_accuracy_section_warns_when_high_confidence_underperforms_normal():
    summary = {
        "breakdown": [],
        "confidence_breakdown": [
            {"confidence": "high", "correct": 0, "incorrect": 9, "neutral": 3, "accuracy_pct": 0.0, "sample_size": 9},
            {"confidence": "normal", "correct": 12, "incorrect": 46, "neutral": 10, "accuracy_pct": 20.7, "sample_size": 58},
        ],
        "theme_breakdown": [],
    }
    section = analyze._build_accuracy_section(summary, {"買い候補", "売り候補"})
    assert "警告" in section
    assert "確信度スコアが実際の正しさを反映できていない" in section


def test_build_accuracy_section_no_warning_when_high_confidence_outperforms_normal():
    summary = {
        "breakdown": [],
        "confidence_breakdown": [
            {"confidence": "high", "correct": 8, "incorrect": 2, "neutral": 0, "accuracy_pct": 80.0, "sample_size": 10},
            {"confidence": "normal", "correct": 3, "incorrect": 7, "neutral": 0, "accuracy_pct": 30.0, "sample_size": 10},
        ],
        "theme_breakdown": [],
    }
    section = analyze._build_accuracy_section(summary, {"買い候補", "売り候補"})
    assert "警告" not in section


def test_build_accuracy_section_includes_horizon_breakdown_above_min_sample():
    summary = {
        "breakdown": [],
        "confidence_breakdown": [],
        "theme_breakdown": [],
        "horizon_breakdown": [
            {"horizon": "短期", "correct": 2, "incorrect": 6, "neutral": 0, "accuracy_pct": 25.0, "sample_size": 8},
            {"horizon": "中長期", "correct": 1, "incorrect": 1, "neutral": 0, "accuracy_pct": 50.0, "sample_size": 2},
        ],
    }
    section = analyze._build_accuracy_section(summary, {"買い候補", "売り候補"})
    assert "期間「短期」の判定: 過去8件中2件" in section
    assert "中長期" not in section.split("】", 1)[1].split("上記の傾向")[0]  # 件数不足の中長期は出さない


def test_response_schema_requires_horizon():
    assert "horizon" in analyze._RESPONSE_SCHEMA["required"]
    assert analyze._RESPONSE_SCHEMA["properties"]["horizon"]["enum"] == ["中長期", "短期"]


def test_build_accuracy_section_no_theme_arg_omits_theme_line():
    summary = {
        "breakdown": [
            {"recommendation": "買い候補", "correct": 8, "incorrect": 4, "neutral": 0, "accuracy_pct": 66.7, "sample_size": 12},
        ],
        "confidence_breakdown": [],
        "theme_breakdown": [
            {"theme": "半導体", "correct": 2, "incorrect": 6, "neutral": 0, "accuracy_pct": 25.0, "sample_size": 8},
        ],
    }
    section = analyze._build_accuracy_section(summary, {"買い候補", "売り候補"})
    assert "半導体" not in section


def test_describe_streak_none_when_no_streak():
    assert analyze._describe_streak(None) is None


def test_describe_streak_none_below_min_count():
    assert analyze._describe_streak({"outcome": "incorrect", "count": 1}) is None


def test_describe_streak_warns_on_incorrect_streak():
    text = analyze._describe_streak({"outcome": "incorrect", "count": 4})
    assert "4回連続" in text
    assert "外れ" in text


def test_describe_streak_praises_correct_streak():
    text = analyze._describe_streak({"outcome": "correct", "count": 3})
    assert "3回連続" in text
    assert "的中" in text


def test_build_accuracy_section_includes_streak_line():
    streak = {"outcome": "incorrect", "count": 4}
    section = analyze._build_accuracy_section(None, {"買い候補"}, streak=streak)
    # accuracy_summaryがNoneの場合は全体が空文字のままになる（streak単独では表示しない仕様）
    assert section == ""


def test_build_accuracy_section_combines_streak_with_other_data():
    summary = {
        "breakdown": [
            {"recommendation": "買い候補", "correct": 8, "incorrect": 4, "neutral": 0, "accuracy_pct": 66.7, "sample_size": 12},
        ],
        "confidence_breakdown": [],
        "theme_breakdown": [],
    }
    streak = {"outcome": "incorrect", "count": 4}
    section = analyze._build_accuracy_section(summary, {"買い候補", "売り候補"}, streak=streak)
    assert "4回連続" in section
    assert "買い候補" in section


def test_build_yutai_section_empty_without_yutai():
    assert analyze._build_yutai_section(None) == ""


def test_build_prompt_includes_yutai_details():
    ticker = {
        "symbol": "9434.T",
        "name": "ソフトバンク",
        "market": "JP",
        "yutai": {"content": "PayPayマネーライト1,000円分", "shares": 100, "months": [3, 9]},
    }
    prompt = analyze._build_prompt(ticker, None, [])
    assert "【株主優待】" in prompt
    assert "PayPayマネーライト1,000円分" in prompt
    assert "権利確定月: 3月・9月末" in prompt


def test_build_prompt_includes_sector_instruction_only_for_sector_etfs():
    ticker = {"symbol": "1621.T", "name": "医薬品", "market": "JP", "sector": "医薬品"}
    prompt = analyze._build_prompt(ticker, None, [])
    assert "【業種別ETF】" in prompt
    assert "「医薬品」業種全体" in prompt
    assert analyze._build_sector_section(None) == ""


def test_build_sector_peer_table_lists_only_sector_etfs():
    tickers = [
        {"symbol": "1621.T", "name": "医薬品", "sector": "医薬品"},
        {"symbol": "1631.T", "name": "銀行", "sector": "銀行"},
        {"symbol": "AAPL", "name": "Apple"},
    ]
    stats = {"1621.T": {"change_1m_pct": 2.0, "change_3m_pct": 8.5}, "1631.T": None}
    table = analyze.build_sector_peer_table(tickers, stats)
    assert "- 医薬品: 1ヶ月 +2.00% / 3ヶ月 +8.50% / 6ヶ月 データなし" in table
    assert "- 銀行: 1ヶ月 データなし" in table
    assert "Apple" not in table
    assert analyze.build_sector_peer_table([{"symbol": "AAPL", "name": "Apple"}], {}) == ""


def test_us_sector_etf_prompt_and_peer_table_are_separate_from_japan():
    us = {"symbol": "XLV", "name": "米国 ヘルスケア", "market": "US", "sector": "ヘルスケア"}
    prompt = analyze._build_prompt(us, None, [])
    assert "米国のS&P500採用企業のうち「ヘルスケア」業種全体" in prompt and "東証" not in prompt

    tickers = [{"symbol": "1621.T", "name": "医薬品", "market": "JP", "sector": "医薬品"}, us]
    stats = {"1621.T": {"change_1m_pct": 2.0}, "XLV": {"change_1m_pct": 3.0}}
    us_table = analyze.build_sector_peer_table(tickers, stats, market="US")
    jp_table = analyze.build_sector_peer_table(tickers, stats, market="JP")
    assert "米国 ヘルスケア" in us_table and "医薬品" not in us_table
    assert "医薬品" in jp_table and "米国" not in jp_table


def test_build_prompt_includes_sector_peer_table_when_given():
    ticker = {"symbol": "1621.T", "name": "医薬品", "market": "JP", "sector": "医薬品", "sector_peers": "- 医薬品: 1ヶ月 +2.00%"}
    prompt = analyze._build_prompt(ticker, None, [])
    assert "【全業種の騰落率（比較用）】" in prompt
    assert "- 医薬品: 1ヶ月 +2.00%" in prompt


def test_build_sector_peer_table_can_list_tsumitate_indexes():
    tickers = [
        {"symbol": "2559.T", "name": "全世界株式", "tsumitate": {"index": "MSCI ACWI"}},
        {"symbol": "1621.T", "name": "医薬品", "sector": "医薬品"},
    ]
    stats = {"2559.T": {"change_1y_pct": 20.0}}
    table = analyze.build_sector_peer_table(tickers, stats, key="tsumitate")
    assert "- 全世界株式: 1ヶ月 データなし" in table
    assert "1年 +20.00%" in table
    assert "医薬品" not in table


def test_build_prompt_includes_tsumitate_section():
    ticker = {
        "symbol": "2559.T",
        "name": "全世界株式（オール・カントリー）",
        "market": "ETF",
        "tsumitate": {"index": "MSCI ACWI", "example_funds": ["eMAXIS Slim 全世界株式（オール・カントリー）"]},
        "tsumitate_peers": "- 全世界株式: 1年 +20.00%",
    }
    prompt = analyze._build_prompt(ticker, None, [])
    assert "【NISAつみたて投資枠】" in prompt
    assert "「MSCI ACWI」に連動するETF" in prompt
    assert "（例: eMAXIS Slim 全世界株式（オール・カントリー））" in prompt
    assert "【NISAで積み立てる主な指数の騰落率（比較用）】" in prompt
    assert "対象外" not in prompt
    assert analyze._build_tsumitate_section(None) == ""


def test_tsumitate_section_for_nav_fund_says_it_is_the_fund_itself():
    section = analyze._build_tsumitate_section(
        {"index": "米国の株式市場ほぼ全体", "nav_fund": "楽天・全米株式インデックス・ファンド",
         "example_funds": ["楽天・全米株式インデックス・ファンド"]}
    )
    assert "連動する投資信託「楽天・全米株式インデックス・ファンド」" in section
    assert "このファンドの基準価額" in section
    assert "ETF" not in section and "代用" not in section
    assert "horizonは原則「中長期」" in section


def test_tsumitate_section_for_growth_frame_explains_non_stock_asset():
    section = analyze._build_tsumitate_section(
        {"index": "国内の金価格", "example_funds": ["三菱UFJ 純金ファンド"], "nisa_frame": "成長投資枠"}
    )
    assert "【NISA成長投資枠】" in section
    assert "NISAの成長投資枠で毎月一定額" in section
    assert "つみたて投資枠の対象外" in section
    assert "実質金利" in section


def test_combine_subscores_weights_and_thresholds():
    assert analyze.combine_subscores({"trend": 50, "news": 20, "macro": -10}) == (23, "買い候補")
    assert analyze.combine_subscores({"trend": -40, "news": -10, "macro": 0}) == (-19, "売り候補")
    assert analyze.combine_subscores({"trend": 20, "news": 10, "macro": -10}) == (8, "様子見")
    # 範囲外の値は±100に丸め、欠けている観点は0として扱う
    assert analyze.combine_subscores({"trend": 300}) == (40, "買い候補")
    assert analyze.combine_subscores({}) == (0, "様子見")


def test_response_schema_asks_for_subscores_not_raw_score():
    assert "subscores" in analyze._RESPONSE_SCHEMA["required"]
    assert "score" not in analyze._RESPONSE_SCHEMA["properties"]


def test_active_profit_taking_carries_target_accounts():
    policy = {"profit_taking_until": "2026-12-31", "profit_taking_accounts": ["PayPay証券"]}
    result = analyze.active_profit_taking(policy, dt.date(2026, 10, 27))
    assert result["accounts"] == ["PayPay証券"]


def test_profit_taking_applies_only_to_target_accounts():
    pt = {"until": "2026-12-31", "days_left": 65, "accounts": ["PayPay証券"]}
    assert analyze.profit_taking_applies(pt, {"symbol": "NVDA"})  # account未入力はPayPay証券扱い
    assert not analyze.profit_taking_applies(pt, {"symbol": "LMT", "account": "楽天証券"})
    assert analyze.profit_taking_applies({"until": "2026-12-31", "days_left": 65}, {"account": "楽天証券"})  # 指定なしは全口座
    assert not analyze.profit_taking_applies(None, {"symbol": "NVDA"})


def test_build_fundamentals_section_formats_values_and_near_earnings():
    import datetime as dt
    f = {"trailingPE": 13.6, "forwardPE": 11.9, "priceToBook": 1.43, "trailingAnnualDividendYield": 0.0306,
         "revenueGrowth": 0.109, "recommendationMean": 2.1, "numberOfAnalystOpinions": 14,
         "next_earnings_date": "2026-11-04"}
    text = analyze._build_fundamentals_section(f, today=dt.date(2026, 11, 2))
    assert "PER（実績）: 13.6倍 / PER（予想）: 11.9倍 / PBR: 1.43倍" in text
    assert "配当利回り（実績）: +3.1%" in text
    assert "売上成長率（前年同期比）: +10.9% / 利益成長率: データなし" in text
    assert "アナリスト評価の平均: 2.10（1=強い買い〜5=売り、14人）" in text
    assert "次回決算発表予定: 2026-11-04（あと2日）" in text
    far = analyze._build_fundamentals_section({**f, "next_earnings_date": "2027-03-01"}, today=dt.date(2026, 11, 2))
    assert "次回決算" not in far
    assert analyze._build_fundamentals_section(None) == ""


def test_holding_stats_and_prompt_for_fund_with_unknown_cost():
    holding = {"symbol": "03311112", "name": "三菱UFJ 純金ファンド", "market": "投信", "units": 11968,
               "purchase_price": None}
    stats = analyze._compute_holding_stats(holding, {"latest_close": 48000})
    assert stats["gain_loss_pct"] is None
    assert round(stats["market_value_jpy"]) == 57446
    prompt = analyze._build_holding_prompt(holding, {"latest_close": 48000}, [], [], stats)
    assert "購入価格: 不明（未登録）" in prompt
    assert "保有口数: 11,968口（投資信託" in prompt
    assert "購入日: 不明" in prompt


def test_sell_once_holding_asks_about_rise_by_deadline_instead_of_profit_taking():
    holding = {"symbol": "64315091", "name": "世界経済インデックスファンド", "market": "投信", "units": 11899,
               "purchase_price": 43702.8, "sell_once": {"deadline": "2026-12-30", "min_gain_pct": 3}}
    stats = analyze._compute_holding_stats(holding, {"latest_close": 48715})
    profit_taking = {"until": "2026-12-31", "days_left": 45}
    prompt = analyze._build_holding_prompt(holding, {"latest_close": 48715}, [], [], stats, profit_taking=profit_taking)
    assert "利確優先" in prompt  # 「利確優先の方針より優先」の一文だけ
    assert "一つでもあれば「売却検討」" not in prompt
    assert "さらに上昇すると見込めるか" in prompt and "2026-12-30まで" in prompt

    # sell_once の無い銘柄には、これまでどおり利確優先の指示を渡す
    plain = {k: v for k, v in holding.items() if k != "sell_once"}
    assert "一つでもあれば「売却検討」" in analyze._build_holding_prompt(
        plain, {"latest_close": 48715}, [], [], stats, profit_taking=profit_taking
    )


def test_sell_once_section_variants():
    rule = {"deadline": "2026-12-30"}
    loss = analyze._build_sell_once_section(rule, -3.9, dt.date(2026, 11, 16))
    assert "含み益が出ていない" in loss and "2026-12-30まで（残り44日）" in loss
    after = analyze._build_sell_once_section(rule, 5.0, dt.date(2027, 1, 5))
    assert "今後1か月程度（売却期限の2026-12-30は過ぎています）" in after
    assert analyze._build_sell_once_section(None, 5.0) == ""


class _FakeModels:
    def __init__(self, failures):
        self.failures = failures  # model -> 投げる例外（無ければ成功）
        self.calls = []

    def generate_content(self, model, contents, config):
        self.calls.append(model)
        if model in self.failures:
            raise self.failures[model]

        class R:
            text = '{"ok": true}'
        return R()


class _FakeClient:
    def __init__(self, failures):
        self.models = _FakeModels(failures)


def test_generate_json_switches_to_fallback_after_daily_quota(monkeypatch):
    monkeypatch.setattr(analyze.time, "sleep", lambda s: None)
    monkeypatch.setattr(analyze, "_exhausted_models", set())
    daily = Exception("429 RESOURCE_EXHAUSTED quotaId: GenerateRequestsPerDayPerProjectPerModel-FreeTier")
    client = _FakeClient({"primary": daily})
    assert analyze._generate_json(client, "primary", "p", "s", {}, "AAA") == ({"ok": True}, analyze.FALLBACK_MODEL)
    # 上限に達したモデルは、次の銘柄からは呼ばない
    client.models.calls.clear()
    analyze._generate_json(client, "primary", "p", "s", {}, "BBB")
    assert client.models.calls == [analyze.FALLBACK_MODEL]


def test_generate_json_retries_then_falls_back_and_returns_none(monkeypatch):
    monkeypatch.setattr(analyze.time, "sleep", lambda s: None)
    monkeypatch.setattr(analyze, "_exhausted_models", set())
    boom = Exception("500 internal")
    client = _FakeClient({"primary": boom, analyze.FALLBACK_MODEL: boom})
    assert analyze._generate_json(client, "primary", "p", "s", {}, "AAA") is None
    assert client.models.calls == ["primary", "primary"] + [analyze.FALLBACK_MODEL] * 3


def test_model_for_group_uses_premium_model_only_for_holdings_and_watchlist(monkeypatch):
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    assert analyze.model_for_group("holding") == analyze.DEFAULT_MODEL
    assert analyze.model_for_group("watchlist") == analyze.DEFAULT_MODEL
    assert analyze.model_for_group("candidate") == analyze.FALLBACK_MODEL
    monkeypatch.setenv("GEMINI_MODEL", "custom")
    assert analyze.model_for_group("candidate") == "custom"


def test_generate_json_switches_to_fallback_immediately_on_503(monkeypatch):
    monkeypatch.setattr(analyze.time, "sleep", lambda s: None)
    monkeypatch.setattr(analyze, "_exhausted_models", set())
    client = _FakeClient({"primary": Exception("503 UNAVAILABLE high demand")})
    assert analyze._generate_json(client, "primary", "p", "s", {}, "AAA") == ({"ok": True}, analyze.FALLBACK_MODEL)
    # 混雑は一時的なので、上限切れとは違い次の銘柄では再びprimaryを試す
    assert client.models.calls == ["primary", analyze.FALLBACK_MODEL]
    assert "primary" not in analyze._exhausted_models


def test_generate_json_stops_calling_missing_model_without_retries(monkeypatch):
    monkeypatch.setattr(analyze.time, "sleep", lambda s: None)
    monkeypatch.setattr(analyze, "_exhausted_models", set())
    missing = Exception("404 NOT_FOUND. models/gemini-flash-lite-latest is not found for API version v1")
    client = _FakeClient({analyze.FALLBACK_MODEL: missing})
    assert analyze._generate_json(client, analyze.FALLBACK_MODEL, "p", "s", {}, "AAA") is None
    # 再試行せず1回で諦め、次の銘柄からは呼ばない
    assert client.models.calls == [analyze.FALLBACK_MODEL]
    assert analyze._generate_json(client, analyze.FALLBACK_MODEL, "p", "s", {}, "BBB") is None
    assert client.models.calls == [analyze.FALLBACK_MODEL]


def test_get_client_pins_v1beta(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "dummy")
    client = analyze._get_client()
    assert client._api_client._http_options.api_version == "v1beta"


def test_dividend_section_only_for_high_dividend_list():
    assert analyze._build_dividend_section(None) == ""
    text = analyze._build_dividend_section({"policy": "累進配当"})
    assert "【高配当株】" in text and "累進配当" in text and "配当性向" in text
    assert "dividend" in analyze._PASSTHROUGH_FIELDS


def test_fundamentals_section_shows_payout_ratio():
    text = analyze._build_fundamentals_section({"trailingAnnualDividendYield": 0.04, "payoutRatio": 0.45})
    assert "配当利回り（実績）: +4.0% / 配当性向: +45.0%" in text


def test_generate_json_switches_to_second_key_when_first_key_is_used_up(monkeypatch):
    monkeypatch.setattr(analyze.time, "sleep", lambda s: None)
    monkeypatch.setattr(analyze, "_exhausted_models", set())
    monkeypatch.setattr(analyze, "_spare_exhausted_models", set())
    daily = Exception("429 RESOURCE_EXHAUSTED quotaId: GenerateRequestsPerDayPerProjectPerModel-FreeTier")
    first = _FakeClient({"primary": daily, analyze.FALLBACK_MODEL: daily})
    second = _FakeClient({})
    monkeypatch.setattr(analyze, "_spare_client_cache", [second])
    assert analyze._generate_json(first, "primary", "p", "s", {}, "AAA") == ({"ok": True}, "primary")
    assert first.models.calls == ["primary", analyze.FALLBACK_MODEL] and second.models.calls == ["primary"]
    # 次の銘柄からは1本目を呼ばずに2本目へ
    first.models.calls.clear()
    analyze._generate_json(first, "primary", "p", "s", {}, "BBB")
    assert first.models.calls == [] and second.models.calls == ["primary", "primary"]


def test_generate_json_does_not_use_second_key_for_other_errors(monkeypatch):
    monkeypatch.setattr(analyze.time, "sleep", lambda s: None)
    monkeypatch.setattr(analyze, "_exhausted_models", set())
    second = _FakeClient({})
    monkeypatch.setattr(analyze, "_spare_client_cache", [second])
    boom = Exception("500 internal")
    first = _FakeClient({"primary": boom, analyze.FALLBACK_MODEL: boom})
    assert analyze._generate_json(first, "primary", "p", "s", {}, "AAA") is None
    assert second.models.calls == []


def test_spare_client_is_none_without_second_key(monkeypatch):
    monkeypatch.setattr(analyze, "_spare_client_cache", [])
    monkeypatch.delenv("GEMINI_API_KEY_2", raising=False)
    assert analyze._spare_client() is None
    monkeypatch.setattr(analyze, "_spare_client_cache", [])
    monkeypatch.setenv("GEMINI_API_KEY_2", "  ")
    assert analyze._spare_client() is None


def test_combine_subscores_japan_weights():
    # 日本株は値動き0.25・ニュース0.55・マクロ0.2（2026-12-15〜）。米国株などは今までどおり
    assert analyze.combine_subscores({"trend": 60, "news": 20, "macro": 40}, "JP") == (34, "買い候補")
    assert analyze.combine_subscores({"trend": 60, "news": 20, "macro": 40}, "US") == (42, "買い候補")
    assert analyze.combine_subscores({"trend": 60, "news": 20, "macro": 40}) == (42, "買い候補")



def test_active_profit_taking_without_deadline():
    from analyze import _build_profit_taking_section, active_profit_taking

    policy = {"profit_taking": True, "profit_taking_accounts": ["PayPay証券"]}
    result = active_profit_taking(policy, dt.date(2027, 6, 1))
    assert result == {"until": None, "days_left": None, "accounts": ["PayPay証券"]}
    assert active_profit_taking({"profit_taking_accounts": ["PayPay証券"]}) is None
    assert active_profit_taking({"profit_taking": False}) is None

    text = _build_profit_taking_section(result, 5.0)
    assert "期限なし" in text and "None" not in text
    text = _build_profit_taking_section(result, -3.0)
    assert "今後1か月程度で含み益に転じる" in text and "None" not in text


def test_wait_for_request_slot_counts_from_the_start_of_the_previous_request(monkeypatch):
    """問い合わせの間隔は、前の問い合わせを始めた時刻から数える（返事を待った時間も間隔に含める、2026-12-22〜）。"""
    now = [100.0]
    sleeps = []
    monkeypatch.setattr(analyze.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(analyze.time, "sleep", lambda s: (sleeps.append(s), now.__setitem__(0, now[0] + s)))
    monkeypatch.setattr(analyze, "use_alt_ai", lambda: False)
    monkeypatch.setattr(analyze, "_last_request_start", 0.0)

    analyze._wait_for_request_slot()  # 最初の1回は待たない
    assert sleeps == []
    now[0] += 2.5  # 返事が返るまで2.5秒かかった
    analyze._wait_for_request_slot()
    assert sleeps == [2.0]  # 始めてから4.5秒になるまでの残りだけ待つ
    now[0] += 6.0  # 返事に6秒かかったときは、もう待たない
    analyze._wait_for_request_slot()
    assert sleeps == [2.0]


def test_wait_for_request_slot_does_not_wait_for_the_alternative_ai(monkeypatch):
    """アプリBのAIは問い合わせの間隔を alt_ai の中で空けるので、ここでは待たない。"""
    sleeps = []
    monkeypatch.setattr(analyze.time, "sleep", sleeps.append)
    monkeypatch.setattr(analyze, "use_alt_ai", lambda: True)
    analyze._wait_for_request_slot()
    analyze._wait_for_request_slot()
    assert sleeps == []
