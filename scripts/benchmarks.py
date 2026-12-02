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
