"""判定を比べる指数（ベンチマーク）の決まり。fetch_prices・track_record・market_signals・analyze で共有する。

日本株は 2026-12-02 から TOPIX（東証全体の値動き）と比べる。それまでは日経平均だったが、日経平均は
半導体などの値がさ株（1株の値段が高い株）の比重が大きい。11月半ばの急落からの戻りでは日経平均が
東証全体より大きく上がり、ほかの業種の銘柄の買い候補がまとめて「指数に負けた」と採点された
（11/16 以降の日本株の買い候補は日経平均比 −5.4%、TOPIX比 −2.9%）。
TOPIX そのもの（^TOPX）は yfinance で取れないため、TOPIX に連動するETF（1306.T）の値動きで代用する。

「相場全体の状態」（market_signals.market_regime）は、なじみのある日経平均と S&P500 で表示する。
"""

TOPIX = "1306.T"
BENCHMARK_BY_MARKET = {"JP": TOPIX, "US": "^GSPC"}
BENCHMARK_NAMES = {TOPIX: "TOPIX", "^GSPC": "S&P500", "^N225": "日経平均"}
MARKET_STATE_INDEXES = (("^N225", "日経平均"), ("^GSPC", "S&P500"))
ALL_BENCHMARK_SYMBOLS = tuple(sorted(set(BENCHMARK_BY_MARKET.values()) | {s for s, _ in MARKET_STATE_INDEXES}))


def benchmark_name(symbol: str | None) -> str:
    return BENCHMARK_NAMES.get(symbol, symbol or "")


def sector_benchmark_map(sectors_config: dict | None) -> dict[tuple[str, str], dict]:
    """分野（テーマ）と市場ごとの、業種全体の物差し {(テーマ, 市場): {symbol, name, news_query}}（2026-12-02〜）。

    指数（TOPIX・S&P500）と比べて外れた判定が、業種全体が逆に動いたせいなのか、業種の中での銘柄選びが
    外れたのかを分けるのに使う。config/sectors.yaml の業種別ETF（sectors）は同じテーマの銘柄の物差しになり、
    業種別ETFの無い分野（半導体など）は theme_benchmarks に書いたものを使う。
    """
    out: dict[tuple[str, str], dict] = {}
    config = sectors_config or {}
    for s in config.get("sectors") or []:
        theme = s.get("theme") or s.get("name")
        if theme and s.get("symbol"):
            out[(theme, s.get("market", "JP"))] = {
                "symbol": s["symbol"],
                "name": f"業種別ETF「{s.get('name') or theme}」（{s['symbol']}）",
                "news_query": s.get("news_query"),
            }
    for b in config.get("theme_benchmarks") or []:
        if b.get("theme") and b.get("symbol"):
            out[(b["theme"], b.get("market", "JP"))] = {
                "symbol": b["symbol"],
                "name": b.get("name") or b["symbol"],
                "news_query": b.get("news_query"),
            }
    return out
