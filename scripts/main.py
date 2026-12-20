"""エントリーポイント: ウォッチリスト読み込み→株価取得→ニュース取得→AI分析→レポート生成 を実行する。"""

import datetime as dt
import functools
import logging
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml
from dotenv import load_dotenv

import all_stocks_baseline
from analyze import active_profit_taking, analyze_all, analyze_all_holdings, build_sector_peer_table
from fetch_news import fetch_macro_news, fetch_ticker_news
from benchmarks import BENCHMARK_BY_MARKET, sector_benchmark_map
from fetch_prices import (
    attach_relative_performance,
    fetch_all_price_stats,
    fetch_benchmarks,
    fetch_fundamentals,
    fetch_sector_benchmarks,
)
from generate_report import generate_report
from buy_guard import PICK_GROUPS, apply_buy_guard, apply_sell_guard, mark_picks
from market_quote import NIKKEI, fill_missing_closes, nikkei_quote, quote_view, read_market_json, write_market_json
from market_signals import buy_call_performance, market_regime, sector_situation
from history import apply_group_results, fill_failed_from_history, load_history, save_history
from notify import failed_analysis_alert, find_newly_flagged_sell, find_newly_strong_buy, send_notification_email, send_plain_email
from sell_once import evaluate_sell_once, load_signals, save_signals
from trade_rules import evaluate as evaluate_trade_rules
from trade_rules import load_state as load_trade_rule_state
from trade_rules import normalize_rules
from trade_rules import save_state as save_trade_rule_state
from track_record import (
    backfill_benchmark_prices,
    build_accuracy_summary,
    check_interim,
    load_track_record,
    low_reliability_themes,
    record_predictions,
    resolve_predictions,
    save_track_record,
)

# GitHub Actions(Ubuntu)ではstdout/stderrがUTF-8でない場合があり、
# 日本語やBOM付き文字列をログ出力しようとしてUnicodeEncodeErrorが発生し、
# 本来のエラー原因が隠れてしまうことがあるため、明示的にUTF-8化する。
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

_ROOT = Path(__file__).resolve().parent.parent
_CONFIG_DIR = _ROOT / "config"
_TEMPLATES_DIR = _ROOT / "templates"
_OUTPUT_PATH = _ROOT / "docs" / "index.html"
_HISTORY_PATH = _ROOT / "data" / "analysis_history.json"
_TRACK_RECORD_PATH = _ROOT / "data" / "track_record.json"
# ページに出す的中率は、この日以降の判定だけで数え直す（2026-12-17〜、ユーザーが選んだ）。
# それより前の判定も入った記録（track_record.json）は、AIへの成績の伝達と「的中率の低い分野」の決まりに使い続ける。
_PAGE_RECORD_PATH = _ROOT / "data" / "track_record_page.json"
PAGE_RECORD_SINCE = "2026-12-17"
# 「同じ日に全銘柄を買った場合」と比べるための、全銘柄の値段の控えと採点結果（2026-12-18〜、all_stocks_baseline）
_ALL_STOCKS_PATH = _ROOT / "data" / "all_stocks_baseline.json"
_SELL_SIGNALS_PATH = _ROOT / "data" / "sell_signals.json"
_TRADE_RULES_PATH = _ROOT / "data" / "trade_rules.json"


def _load_yaml(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


def _analyze_group(
    label: str,
    tickers: list[dict],
    max_per_ticker: int,
    macro_news: list[dict],
    history: dict,
    group: str,
    accuracy_summary: dict,
    benchmarks: dict,
    analyze_fn=analyze_all,
) -> list[dict]:
    if not tickers:
        return []

    logger.info("[%s] 対象銘柄: %d件", label, len(tickers))

    logger.info("[%s] 株価データを取得中...", label)
    price_stats_by_symbol = fetch_all_price_stats(tickers)
    for ticker in tickers:
        stats = price_stats_by_symbol.get(ticker["symbol"])
        attach_relative_performance(stats, ticker.get("market"), benchmarks)
        # 個別株（日本株・米国株）だけ財務データを添える。ETF・暗号資産には決算やPERが無いため。
        if stats and ticker.get("market") in ("JP", "US") and not ticker.get("sector"):
            stats["fundamentals"] = fetch_fundamentals(ticker["symbol"])
    # 業種別ETF・つみたて投資枠の指数は1本ずつ判定されるため、全体の騰落率の比較表を各プロンプトに添える。
    # 業種別ETFは日本（TOPIX-17業種）と米国（S&P500の11業種）を別々の表にする。
    for key in ("sector", "tsumitate"):
        markets = {t.get("market", "JP") for t in tickers if t.get(key)} if key == "sector" else {None}
        for market in markets:
            peer_table = build_sector_peer_table(tickers, price_stats_by_symbol, key=key, market=market)
            if not peer_table:
                continue
            tickers = [
                {**t, f"{key}_peers": peer_table}
                if t.get(key) and (market is None or t.get("market", "JP") == market) else t
                for t in tickers
            ]

    logger.info("[%s] 個別銘柄のニュースを取得中...", label)
    news_by_symbol = {
        t["symbol"]: fetch_ticker_news(t.get("news_query") or t["name"], max_per_ticker) for t in tickers
    }

    logger.info("[%s] Gemini APIで分析中...", label)
    return analyze_fn(
        tickers,
        price_stats_by_symbol,
        news_by_symbol,
        macro_news,
        history=history,
        group=group,
        accuracy_summary=accuracy_summary,
    )


_SECTOR_NEWS_PER_QUERY = 3


def _build_theme_situations(sector_benchmarks: dict, sector_stats: dict, benchmarks: dict) -> dict:
    """分野（テーマ）と市場ごとの、業種全体の今の状況と業種のニュース（AIへの入力用、2026-12-02〜）。

    同じ物差し・同じ検索語は1回だけ計算・取得する（半導体と半導体・AIは同じ指数を使う）。
    """
    news_cache: dict[str, list[dict]] = {}
    out = {}
    for (theme, market), entry in sector_benchmarks.items():
        situation = sector_situation(sector_stats.get(entry["symbol"]), benchmarks.get(BENCHMARK_BY_MARKET.get(market)))
        if not situation:
            continue
        query = entry.get("news_query")
        if query and query not in news_cache:
            news_cache[query] = fetch_ticker_news(query, _SECTOR_NEWS_PER_QUERY)
        out[(theme, market)] = {**situation, "name": entry["name"], "news": news_cache.get(query) or []}
    return out


def _with_theme_situation(tickers: list[dict], situations: dict) -> list[dict]:
    """業種別ETFそのもの以外の銘柄に、その銘柄の業種全体の今の状況を添える（_build_theme_situations）。"""
    out = []
    for t in tickers:
        situation = None if t.get("sector") else situations.get((t.get("theme"), t.get("market", "JP")))
        out.append({**t, "theme_situation": situation} if situation else t)
    return out


def _sector_member_tickers(sector_etfs: list[dict], skip_symbols: set[str]) -> list[dict]:
    """業種別ETFの代表銘柄（members）のうち、まだ買い/売りの判定をしていない銘柄を分析対象として返す。"""
    tickers, seen = [], set(skip_symbols)
    for sector in sector_etfs:
        for member in sector.get("members") or []:
            if member["symbol"] in seen:
                continue
            seen.add(member["symbol"])
            tickers.append({
                "symbol": member["symbol"],
                "name": member["name"],
                "market": sector.get("market", "JP"),
                "theme": sector.get("theme") or sector.get("name"),
                "nisa_growth_eligible": True,
            })
    return tickers


def main() -> None:
    load_dotenv(_ROOT / ".env")

    watchlist = _load_yaml(_CONFIG_DIR / "watchlist.yaml")
    candidate_pool = _load_yaml(_CONFIG_DIR / "candidate_pool.yaml")
    portfolio = _load_yaml(_CONFIG_DIR / "portfolio.yaml")
    news_config = _load_yaml(_CONFIG_DIR / "news_sources.yaml")
    tsumitate_config = _load_yaml(_CONFIG_DIR / "nisa_tsumitate.yaml")
    sell_policy_path = _CONFIG_DIR / "sell_policy.yaml"
    sell_policy = _load_yaml(sell_policy_path) if sell_policy_path.exists() else None
    yutai_path = _CONFIG_DIR / "yutai.yaml"
    yutai_config = (_load_yaml(yutai_path) if yutai_path.exists() else None) or {}
    dividend_path = _CONFIG_DIR / "high_dividend.yaml"
    dividend_config = (_load_yaml(dividend_path) if dividend_path.exists() else None) or {}
    sectors_path = _CONFIG_DIR / "sectors.yaml"
    sectors_config = (_load_yaml(sectors_path) if sectors_path.exists() else None) or {}
    tsumitate_funds_path = _CONFIG_DIR / "tsumitate_funds.yaml"
    tsumitate_funds_config = (_load_yaml(tsumitate_funds_path) if tsumitate_funds_path.exists() else None) or {}

    tickers = watchlist.get("tickers", [])
    candidates = candidate_pool.get("candidates", [])
    holdings = portfolio.get("holdings", []) if portfolio else []
    yutai_stocks = yutai_config.get("stocks") or []
    dividend_stocks = dividend_config.get("stocks") or []
    sector_etfs = sectors_config.get("sectors") or []
    tsumitate_funds = tsumitate_funds_config.get("funds") or []
    tsumitate_entries = (tsumitate_config or {}).get("tsumitate", [])
    profit_taking = active_profit_taking(sell_policy, dt.datetime.now(tz=ZoneInfo("Asia/Tokyo")).date())
    if profit_taking:
        if profit_taking.get("until"):
            logger.info("利確優先モード有効（%sまで、残り%d日）", profit_taking["until"], profit_taking["days_left"])
        else:
            logger.info("利確優先モード有効（期限なし）")

    if not tickers:
        raise RuntimeError("config/watchlist.yaml に銘柄が1件も登録されていません。")

    max_per_ticker = news_config.get("max_articles_per_ticker", 5)

    history = load_history(_HISTORY_PATH)
    track_record = load_track_record(_TRACK_RECORD_PATH)
    page_record = load_track_record(_PAGE_RECORD_PATH)
    # 分析前（＝前回実行までに確定した分）の的中率をAIへの入力として使う。
    # 今回の分析結果で確定する分は、今回のプロンプトには間に合わないため次回以降に反映される。
    accuracy_summary_for_prompt = build_accuracy_summary(track_record)

    logger.info("マクロ経済ニュースを取得中...")
    macro_news = fetch_macro_news(
        news_config.get("macro_queries", []),
        news_config.get("max_articles_per_query", 3),
    )

    logger.info("ベンチマーク指数（S&P500・TOPIX・日経平均）を取得中...")
    benchmarks = fetch_benchmarks()
    # ホームに出す日経平均株価。朝の更新では取引中の値になるので、取り込んだ時刻も残す（2026-12-03〜）。
    # 取引が始まった直後は前の営業日の終値が抜けることがあるので、前の夕方に書いた market.json で補う。
    nikkei_closes, filled = fill_missing_closes(
        (benchmarks.get(NIKKEI) or {}).get("daily_closes"), read_market_json(_OUTPUT_PATH.parent / "market.json")
    )
    if filled:
        logger.warning("日経平均の終値が抜けていた日を、前に書いた market.json で補いました: %s", ", ".join(filled))
    nikkei = nikkei_quote(nikkei_closes, dt.datetime.now(tz=ZoneInfo("Asia/Tokyo")))

    # 業種全体の物差し（業種別ETF・半導体株指数など）。判定の採点を「業種全体の動き」と「業種の中での銘柄選び」に
    # 分けるのと、AIに業種全体の今の状況を渡すのに使う（2026-12-02〜）。
    sector_benchmarks = sector_benchmark_map(sectors_config)
    logger.info("業種全体の物差し（業種別ETF・半導体株指数など）と業種のニュースを取得中...")
    sector_stats = fetch_sector_benchmarks(sorted({b["symbol"] for b in sector_benchmarks.values()}))
    theme_situations = _build_theme_situations(sector_benchmarks, sector_stats, benchmarks)

    watchlist_results = _analyze_group(
        "ウォッチリスト",
        _with_theme_situation(tickers, theme_situations),
        max_per_ticker,
        macro_news,
        history,
        "watchlist",
        accuracy_summary_for_prompt,
        benchmarks,
    )
    candidate_results = _analyze_group(
        "ハイリスク候補",
        _with_theme_situation(candidates, theme_situations),
        max_per_ticker,
        macro_news,
        history,
        "candidate",
        accuracy_summary_for_prompt,
        benchmarks,
    )
    yutai_results = _analyze_group(
        "株主優待",
        _with_theme_situation(yutai_stocks, theme_situations),
        max_per_ticker,
        macro_news,
        history,
        "yutai",
        accuracy_summary_for_prompt,
        benchmarks,
    )
    dividend_results = _analyze_group(
        "高配当株",
        _with_theme_situation(dividend_stocks, theme_situations),
        max_per_ticker,
        macro_news,
        history,
        "dividend",
        accuracy_summary_for_prompt,
        benchmarks,
    )
    sector_results = _analyze_group(
        "業種別ETF",
        sector_etfs,
        max_per_ticker,
        macro_news,
        history,
        "sector",
        accuracy_summary_for_prompt,
        benchmarks,
    )
    tsumitate_fund_results = _analyze_group(
        "つみたて投資枠",
        tsumitate_funds,
        max_per_ticker,
        macro_news,
        history,
        "tsumitate_fund",
        accuracy_summary_for_prompt,
        benchmarks,
    )
    portfolio_results = _analyze_group(
        "保有銘柄",
        _with_theme_situation(holdings, theme_situations),
        max_per_ticker,
        macro_news,
        history,
        "holding",
        accuracy_summary_for_prompt,
        benchmarks,
        analyze_fn=functools.partial(analyze_all_holdings, profit_taking=profit_taking),
    )

    # 業種内の代表銘柄。ほかのリスト（保有銘柄を除く）で判定済みの銘柄はその判定を使い回し、
    # 無い銘柄だけ追加で分析する（保有銘柄は「保有継続/売却検討」という別の物差しなので使い回さない）。
    member_tickers = _sector_member_tickers(
        sector_etfs, {r["symbol"] for r in watchlist_results + candidate_results + yutai_results + dividend_results}
    )
    sector_member_results = _analyze_group(
        "業種内の代表銘柄",
        _with_theme_situation(member_tickers, theme_situations),
        max_per_ticker,
        macro_news,
        history,
        "sector_member",
        accuracy_summary_for_prompt,
        benchmarks,
    )

    # 急騰の直後・急落の途中、短期、業種の代表銘柄、ニュースの裏付けが弱い、値動きの荒い買い候補は、表示上「様子見」に下げる（buy_guard.py）。
    # 的中率の記録より前にかけ、AIの判定のまま「下げた判定」として別に答え合わせする。
    # 業種別ETFの買い候補は、すべて様子見に下げる（2026-12-17〜）。
    guard_groups = (
        (watchlist_results, "watchlist"),
        (candidate_results, "candidate"),
        (yutai_results, "yutai"),
        (dividend_results, "dividend"),
        (sector_member_results, "sector_member"),
        (sector_results, "sector"),
    )
    guarded = sum(apply_buy_guard(results, group) for results, group in guard_groups)
    if guarded:
        logger.info("過去の検証で外れやすかった買い候補%d件を、様子見として表示します。", guarded)
    # 業種の代表銘柄・業種別ETFの売り候補も、当たりがくじ引きと同じくらいだったため様子見に下げる（2026-12-16〜）。
    # ほかのリストでは、52週高値から30%以内（高値に近い）銘柄の売り候補だけを下げる（2026-12-17〜）。
    sell_guard_groups = guard_groups
    guarded_sells = sum(apply_sell_guard(results, group) for results, group in sell_guard_groups)
    if guarded_sells:
        logger.info("業種の代表銘柄・業種別ETF・高値に近い銘柄の売り候補%d件を、様子見として表示します。", guarded_sells)

    all_results = (
        watchlist_results + candidate_results + yutai_results + dividend_results + sector_results
        + sector_member_results + tsumitate_fund_results + portfolio_results
    )
    current_prices = {
        r["symbol"]: r["price_stats"]["latest_close"]
        for r in all_results
        if r.get("price_stats") and isinstance(r["price_stats"].get("latest_close"), (int, float))
    }
    # 市場平均比での検証用に、ベンチマーク指数の終値も記録・照合する。
    benchmark_prices = {
        symbol: stats["latest_close"]
        for symbol, stats in benchmarks.items()
        if stats and isinstance(stats.get("latest_close"), (int, float))
    }
    current_prices.update(benchmark_prices)
    # 指数の値が無い古い判定にも判定日の指数の終値を書き足し、答え合わせを指数比でもできるようにする。
    markets = {r["symbol"]: r.get("market", "") for r in all_results}
    backfilled = backfill_benchmark_prices(track_record, benchmarks, markets)
    if backfilled:
        logger.info("判定%d件に、判定日の指数（日本株はTOPIX）の終値を書き足し・書き直しました。", backfilled)
    backfill_benchmark_prices(page_record, benchmarks, markets)
    # 答え合わせ（pending から消える）より前に、リストごとの過去の買い候補の成績を出す。
    # ページの数字なので、数え直した記録（PAGE_RECORD_SINCE 以降の判定）で数える。
    group_performance = buy_call_performance(
        page_record["pending"], current_prices, benchmarks, dt.datetime.now(tz=ZoneInfo("Asia/Tokyo")).date()
    )
    # 業種全体の物差しとも比べて採点し、指数比の外れを「業種全体の動き」と「銘柄選び」に分ける（2026-12-02〜）。
    sector_context = {
        "map": {key: entry["symbol"] for key, entry in sector_benchmarks.items()},
        "stats": sector_stats,
        "markets": markets,
    }
    resolve_predictions(track_record, current_prices, sector_context)
    resolve_predictions(page_record, current_prices, sector_context)
    # 答え合わせ（30日後）を待たずに、判定から約10営業日たった時点の途中成績を記録する（2026-12-02〜）。
    interim = check_interim(track_record, current_prices, sector_context)
    if interim:
        logger.info("判定から約10営業日たった%d件に、途中成績を記録しました。", interim)
    check_interim(page_record, current_prices, sector_context)
    # 同じ日に全銘柄を買った場合の途中成績（2026-12-18〜）。AIの途中成績と同じ日・同じ値段で採点し、今日の値段を控える。
    today_date = dt.datetime.now(tz=ZoneInfo("Asia/Tokyo")).date()
    all_stocks = all_stocks_baseline.load(_ALL_STOCKS_PATH)
    scored_days = all_stocks_baseline.check_baseline(all_stocks, current_prices, today_date)
    if scored_days:
        logger.info("全銘柄を買った場合の途中成績を%d日分記録しました。", scored_days)
    universe = all_stocks_baseline.universe_results(
        watchlist_results, candidate_results, yutai_results, dividend_results, sector_member_results, portfolio_results
    )
    snapped = all_stocks_baseline.record_snapshot(all_stocks, today_date.isoformat(), universe, benchmark_prices)
    if snapped:
        logger.info("全銘柄（%d銘柄）の今日の値段を控えました。", snapped)

    # 「厳選」の印（buy_guard.mark_picks、2026-12-17〜）。的中率の低い分野は、それより前の判定も入った記録で決める。
    low_themes = low_reliability_themes(track_record)
    pick_groups = {
        "watchlist": watchlist_results, "candidate": candidate_results,
        "yutai": yutai_results, "dividend": dividend_results,
    }
    picks = sum(mark_picks(pick_groups[group], group, low_themes) for group in PICK_GROUPS)
    logger.info("「厳選」の印を付けた買い候補: %d件", picks)

    today_str = dt.datetime.now(tz=ZoneInfo("Asia/Tokyo")).date().isoformat()
    records = (track_record, page_record) if today_str >= PAGE_RECORD_SINCE else (track_record,)
    for group, results in (
        ("watchlist", watchlist_results),
        ("candidate", candidate_results),
        ("yutai", yutai_results),
        ("dividend", dividend_results),
        ("sector", sector_results),
        ("sector_member", sector_member_results),
        ("tsumitate_fund", tsumitate_fund_results),
        ("holding", portfolio_results),
    ):
        for record in records:
            record_predictions(record, group, results, benchmark_prices, sector_context)
    # レポート表示用は、今回確定した分も反映した最新の的中率を使う。ページの数字は数え直した記録から出すが、
    # 「的中率の低い分野」（様子見に下げる決まり）は、それより前の判定も入った記録のまま。
    accuracy_summary = build_accuracy_summary(page_record)
    accuracy_summary["low_reliability_themes"] = low_reliability_themes(track_record)
    accuracy_summary["counting_since"] = PAGE_RECORD_SINCE
    accuracy_summary["all_stocks"] = all_stocks_baseline.compare_buys(page_record, all_stocks, today_date)
    accuracy_summary["all_stocks_sell"] = all_stocks_baseline.compare_sells(page_record, all_stocks, today_date)
    accuracy_summary["pick_all_stocks"] = all_stocks_baseline.compare_buys(page_record, all_stocks, today_date, pick_only=True)

    # 分析できなかった銘柄が多い日はメールで知らせる（下で前回の判定を埋める前に数える）
    failed_alert = failed_analysis_alert({
        "ウォッチリスト": watchlist_results, "買い候補": candidate_results, "株主優待": yutai_results,
        "高配当株": dividend_results, "業種別ETF": sector_results, "業種の代表銘柄": sector_member_results,
        "つみたて枠": tsumitate_fund_results, "保有銘柄": portfolio_results,
    })
    if failed_alert:
        logger.warning(failed_alert[0])
        send_plain_email(*failed_alert)

    # AIの利用上限などで分析できなかった銘柄は、前回の判定を日付付きで表示する。
    # 的中率の記録（上）より後に行い、前回の判定を今回の予測として記録しないようにしている。
    filled = sum(
        fill_failed_from_history(history, group, results)
        for group, results in (
            ("watchlist", watchlist_results),
            ("candidate", candidate_results),
            ("yutai", yutai_results),
            ("dividend", dividend_results),
            ("sector", sector_results),
            ("sector_member", sector_member_results),
            ("tsumitate_fund", tsumitate_fund_results),
            ("holding", portfolio_results),
        )
    )
    if filled:
        logger.warning("分析に失敗した%d銘柄は、前回の判定を表示します。", filled)
        # 前回の判定（AI自身の買い候補）を埋めたものにも、今日の株価で同じ決まりをかける。
        for results, group in guard_groups:
            apply_buy_guard(results, group)
        for results, group in sell_guard_groups:
            apply_sell_guard(results, group)
        for group in PICK_GROUPS:
            mark_picks(pick_groups[group], group, low_themes)

    # sell_once を設定した保有銘柄は、条件を満たした最初の日に1回だけ売却の合図を出す。
    sell_signals = load_signals(_SELL_SIGNALS_PATH)
    today = dt.datetime.now(tz=ZoneInfo("Asia/Tokyo")).date()
    for r in portfolio_results:
        state = evaluate_sell_once(r, sell_signals, today)
        if state:
            r["sell_once_state"] = state
    sell_once_alerts = [r for r in portfolio_results if (r.get("sell_once_state") or {}).get("new")]

    # 個別株の売買の決まり（損切り・利確、trade_rules.py）。AIの判定とは別に、株価だけで合図を出す。
    trade_rules = normalize_rules((portfolio or {}).get("trade_rules"))
    trade_rule_state = load_trade_rule_state(_TRADE_RULES_PATH)
    for r in portfolio_results:
        state = evaluate_trade_rules(r, trade_rules, trade_rule_state, today)
        if state:
            r["trade_rule_state"] = state
    rule_alerts = [r for r in portfolio_results if (r.get("trade_rule_state") or {}).get("new")]

    logger.info("レポートを生成中...")
    generate_report(
        watchlist_results,
        candidate_results,
        portfolio_results,
        macro_news,
        accuracy_summary,
        _TEMPLATES_DIR,
        _OUTPUT_PATH,
        tsumitate_entries,
        profit_taking,
        yutai_results,
        yutai_config,
        sector_results,
        sector_member_results,
        tsumitate_fund_results,
        market_state=market_regime(benchmarks),
        group_performance=group_performance,
        nikkei=quote_view(nikkei),
        trade_rules=trade_rules,
        dividend_results=dividend_results,
        dividend_config=dividend_config,
    )
    # ページが開いたときに読む日経平均の値。夕方に update_market_quote.py がその日の終値で書き直す。
    write_market_json(_OUTPUT_PATH.parent / "market.json", nikkei)

    # historyを更新（＝前回状態を上書き）する前に、前回との比較で
    # 「新たに売却検討になった銘柄」「新たにスコア40以上の買い候補になった銘柄」を通知する。
    # sell_once の銘柄は日ごとのAI判定ではなく、1回だけの合図（sell_once_alerts）で知らせる。
    sell_alerts = [r for r in find_newly_flagged_sell(portfolio_results, history) if not r.get("sell_once")]
    buy_alerts = (
        find_newly_strong_buy(watchlist_results, history, "watchlist")
        + find_newly_strong_buy(candidate_results, history, "candidate")
        + find_newly_strong_buy(yutai_results, history, "yutai")
        + find_newly_strong_buy(dividend_results, history, "dividend")
        + find_newly_strong_buy(sector_results, history, "sector")
        + find_newly_strong_buy(sector_member_results, history, "sector_member")
        + find_newly_strong_buy(tsumitate_fund_results, history, "tsumitate_fund")
    )
    send_notification_email(sell_alerts, buy_alerts, sell_once_alerts, rule_alerts)

    try:
        save_signals(_SELL_SIGNALS_PATH, sell_signals)
    except Exception:
        logger.exception("売却合図の記録の保存に失敗しましたが、レポートは正常に生成されています。")
    if trade_rules:
        try:
            save_trade_rule_state(_TRADE_RULES_PATH, trade_rule_state)
        except Exception:
            logger.exception("売買の決まりの記録の保存に失敗しましたが、レポートは正常に生成されています。")

    try:
        apply_group_results(history, "watchlist", watchlist_results)
        apply_group_results(history, "candidate", candidate_results)
        apply_group_results(history, "yutai", yutai_results)
        apply_group_results(history, "dividend", dividend_results)
        apply_group_results(history, "sector", sector_results)
        apply_group_results(history, "sector_member", sector_member_results)
        apply_group_results(history, "tsumitate_fund", tsumitate_fund_results)
        apply_group_results(history, "holding", portfolio_results)
        save_history(_HISTORY_PATH, history)
    except Exception:
        logger.exception("履歴の保存に失敗しましたが、レポートは正常に生成されています。")

    try:
        save_track_record(_TRACK_RECORD_PATH, track_record)
        save_track_record(_PAGE_RECORD_PATH, page_record)
        all_stocks_baseline.save(_ALL_STOCKS_PATH, all_stocks)
    except Exception:
        logger.exception("的中率記録の保存に失敗しましたが、レポートは正常に生成されています。")

    logger.info("完了しました: %s", _OUTPUT_PATH)


if __name__ == "__main__":
    main()
