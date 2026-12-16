"""yfinanceを使って株価データを取得し、変化率などの指標を計算する。

投資信託はyfinanceに無いため、運用会社が公開している基準価額のCSVから同じ形の指標を作る。
"""

import csv
import datetime as dt
import io
import logging
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import yfinance as yf

from benchmarks import ALL_BENCHMARK_SYMBOLS, BENCHMARK_BY_MARKET

logger = logging.getLogger(__name__)


def fetch_price_stats(symbol: str) -> dict | None:
    """指定した銘柄の価格統計を取得する。取得できない場合はNoneを返す。"""
    try:
        # 1年騰落率の計算に最低252営業日分必要なため、境界での不足を避けて2年分取得する。
        history = yf.Ticker(symbol).history(period="2y", interval="1d")
    except Exception:
        logger.exception("価格取得に失敗しました: %s", symbol)
        return None

    if history is None or history.empty:
        logger.warning("価格データが空でした: %s", symbol)
        return None

    history = drop_todays_bar_during_tokyo_session(symbol, drop_untraded_last_bar(history))
    return _stats_from_closes(symbol, history["Close"].dropna())


_JST = ZoneInfo("Asia/Tokyo")
# 東証の取引が終わる時刻（2024-11 から 15:30）。これより前は今日の行は取引の途中
_TOKYO_CLOSE = dt.time(15, 30)


def _is_tokyo_symbol(symbol: str) -> bool:
    # 日経平均（^N225）は含めない。ホームの日経平均は、朝の取引中の値を「取引中」として出す作り（market_quote.py）のため
    return symbol.endswith(".T")


def drop_todays_bar_during_tokyo_session(symbol: str, history: pd.DataFrame, now: dt.datetime | None = None) -> pd.DataFrame:
    """東証の銘柄で、取引時間中に取ったときは今日の行を除き、前の営業日の終値までで計算する（2026-12-16〜）。

    朝の更新を 9:00 に早めてから、取引の始まり（9:00〜9:45ごろ）に取った銘柄の前日比が +0.00% になった
    （12/15 は39銘柄、12/16 は46銘柄。高配当株・株主優待・業種別ETFなど、ちょうどその時間に取るリスト）。
    Yahoo が今日の行を前日の終値のまま置いているためで、出来高が0とは限らず drop_untraded_last_bar では
    防げなかった。取引の途中の値段は取る時刻でまちまちになるため、東証の銘柄はどのリストも前の営業日の
    終値でそろえる。米国株は日本の朝には取引が終わっているので、そのまま。
    """
    if not _is_tokyo_symbol(symbol) or len(history) < 2:
        return history
    now = now or dt.datetime.now(tz=_JST)
    if now.time() >= _TOKYO_CLOSE:
        return history
    last = history.index[-1]
    last_date = (last.tz_convert(_JST) if getattr(last, "tzinfo", None) else last).date()
    if last_date >= now.date():
        return history.iloc[:-1]
    return history


def drop_untraded_last_bar(history: pd.DataFrame) -> pd.DataFrame:
    """最後の行が「まだ取引の無い今日の行」（出来高0で、終値が前日と同じ）なら除く（2026-12-15〜）。

    朝の取引時間の始めに取ると、Yahoo が今日の行を前日の終値のまま置いていることがある。12/15 の朝は
    高配当株・株主優待など39銘柄の前日比がすべて +0.00% になり、高配当株の「値上がり順・値下がり順」の
    並べ替えが効かなかった。その行を除けば、前日比は前の日の値動きになる。指数（出来高が0のもの）でも、
    終値が前日と違えば除かない。
    """
    if len(history) < 2 or "Volume" not in history.columns:
        return history
    last, prev = history.iloc[-1], history.iloc[-2]
    if last["Volume"] == 0 and last["Close"] == prev["Close"]:
        return history.iloc[:-1]
    return history


def parse_nav_csv(text: str) -> pd.Series:
    """基準価額のCSV（1列目が基準日、2列目が基準価額）を、日付順の終値の系列にする。

    三菱UFJアセットマネジメント（1行目にファンド名）と三井住友トラスト・アセットマネジメント
    （1行目が見出し）のどちらの形でも読めるよう、「基準日」で始まる行を見出しとして探す。
    投資信託協会の投信総合検索ライブラリー（見出しが「年月日」、日付が 2026年11月13日 の形）も読める。
    """
    rows = list(csv.reader(io.StringIO(text)))
    header = next(
        (i for i, r in enumerate(rows) if r and r[0].strip().startswith(("基準日", "年月日"))), None
    )
    if header is None:
        return pd.Series(dtype=float)
    dates, navs = [], []
    for r in rows[header + 1:]:
        if len(r) < 2 or not r[1].strip().replace(",", "").isdigit():
            continue
        day = r[0].strip().replace("/", "-").replace("年", "-").replace("月", "-").replace("日", "")
        try:
            dates.append(pd.Timestamp(day))
        except ValueError:
            continue
        navs.append(float(r[1].strip().replace(",", "")))
    return pd.Series(navs, index=pd.DatetimeIndex(dates)).sort_index()


def _download_nav_closes(symbol: str, url: str) -> pd.Series:
    try:
        response = requests.get(url, headers={"User-Agent": "Mozilla/5.0 invest-dashboard"}, timeout=30)
        response.raise_for_status()
    except Exception as exc:
        logger.warning("基準価額の取得に失敗しました: %s（%s）: %s", symbol, url, exc)
        return pd.Series(dtype=float)
    raw = response.content
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp932", errors="replace")
    return parse_nav_csv(text)


def fetch_fund_nav_stats(symbol: str, nav_csv: str | list[str]) -> dict | None:
    """投資信託の基準価額（1万口あたり）のCSVを読み、株価と同じ形の価格統計を返す。取得できなければNone。

    nav_csv にURLを複数（リスト）書くと、前から順に試して最初に読めたものを使う。運用会社のサイトが
    GitHub Actions のサーバーからの取得を拒むことがあるため（2026-11-16、三菱UFJアセットマネジメントで403）。
    """
    urls = [nav_csv] if isinstance(nav_csv, str) else list(nav_csv)
    for url in urls:
        closes = _download_nav_closes(symbol, url)
        if len(closes) >= 2:
            # 株価と同じく、1年騰落率の計算に足りる2年分だけ使う
            closes = closes[closes.index >= closes.index.max() - pd.Timedelta(days=730)]
            return _stats_from_closes(symbol, closes)
    logger.error("基準価額をどの取得元からも読めませんでした: %s", symbol)
    return None


def _stats_from_closes(symbol: str, closes: pd.Series) -> dict | None:
    if len(closes) < 2:
        logger.warning("価格データが不足しています: %s", symbol)
        return None

    latest = closes.iloc[-1]

    def pct_change_over(days: int) -> float | None:
        if len(closes) <= days:
            return None
        past = closes.iloc[-(days + 1)]
        if past == 0:
            return None
        return (latest / past - 1) * 100

    daily_returns = closes.pct_change().dropna()
    recent_returns = daily_returns.tail(20)
    volatility = float(recent_returns.std() * 100) if not recent_returns.empty else None
    # 直近60営業日の値動きの荒さを年率に直したもの（buy_guard の「値動きの荒い銘柄」に使う）。
    # 1日の騰落率の標準偏差 × √252。40日分そろわなければ出さない。
    returns_60d = daily_returns.tail(60)
    volatility_60d_annual = float(returns_60d.std() * (252 ** 0.5) * 100) if len(returns_60d) >= 40 else None

    one_year = closes.tail(252) if len(closes) >= 2 else closes
    high_52w = float(one_year.max())
    low_52w = float(one_year.min())
    off_high_pct = (latest / high_52w - 1) * 100 if high_52w else None

    # レポートの1年チャート用。日次252点×銘柄数だとHTMLが重くなるため、
    # 最新日を起点に5営業日おき（≒週次）に間引く。
    weekly = one_year.iloc[::-1].iloc[::5].iloc[::-1]
    history_1y = [[d.date().isoformat(), round(float(v), 4)] for d, v in weekly.items()]

    return {
        "symbol": symbol,
        "latest_close": float(latest),
        "latest_date": closes.index[-1].date().isoformat(),
        "change_1d_pct": pct_change_over(1),
        "change_1w_pct": pct_change_over(5),
        "change_1m_pct": pct_change_over(21),
        "change_3m_pct": pct_change_over(63),
        "change_6m_pct": pct_change_over(126),
        "change_1y_pct": pct_change_over(252),
        "volatility_20d_pct": volatility,
        "volatility_60d_annual_pct": volatility_60d_annual,
        "high_52w": high_52w,
        "low_52w": low_52w,
        "off_52w_high_pct": off_high_pct,
        "history_1y": history_1y,
    }


def fetch_all_price_stats(tickers: list[dict]) -> dict[str, dict | None]:
    """ウォッチリストの全銘柄について価格統計を取得する。

    戻り値は symbol -> stats（取得失敗時はNone）の辞書。
    1銘柄の失敗が他の銘柄の処理を止めないようにする。
    """
    results: dict[str, dict | None] = {}
    for ticker in tickers:
        symbol = ticker["symbol"]
        if ticker.get("nav_csv"):
            results[symbol] = fetch_fund_nav_stats(symbol, ticker["nav_csv"])
        else:
            results[symbol] = fetch_price_stats(symbol)
    return results


# AIに渡す財務・バリュエーションの項目（yfinanceのinfoのキー）。比率の項目は小数（0.12=12%）。
_FUNDAMENTAL_KEYS = (
    "trailingPE", "forwardPE", "priceToBook", "trailingAnnualDividendYield", "payoutRatio", "revenueGrowth",
    "earningsGrowth", "profitMargins", "returnOnEquity", "recommendationMean", "numberOfAnalystOpinions",
)


def fetch_fundamentals(symbol: str) -> dict | None:
    """PER・PBR・成長率・利益率・アナリスト評価・次回決算日を取得する。取得できなければNone。

    株価の変化率とニュース見出しだけでは割高・割安や業績の勢いが分からないため、AIの判断材料に加える。
    提供元のデータには誤り（分割直後の予想PERなど）が混じることがあるため、プロンプト側で注意書きを添える。
    """
    try:
        ticker = yf.Ticker(symbol)
        info = ticker.info or {}
    except Exception:
        logger.exception("財務データの取得に失敗しました: %s", symbol)
        return None

    data = {k: info[k] for k in _FUNDAMENTAL_KEYS if isinstance(info.get(k), (int, float))}
    try:
        dates = (ticker.calendar or {}).get("Earnings Date") or []
        if dates:
            data["next_earnings_date"] = min(dates).isoformat()
    except Exception:
        logger.warning("決算日の取得に失敗しました: %s", symbol)
    return data or None


# 市場ごとの比較対象ベンチマーク指数（benchmarks.py）。ETF・暗号資産など対応する指数が無い市場は対象外。
_BENCHMARK_BY_MARKET = BENCHMARK_BY_MARKET


def fetch_benchmarks() -> dict[str, dict | None]:
    """ベンチマーク指数（米国:S&P500, 日本:TOPIX（1306.T）、相場全体の状態の表示用に日経平均）の価格統計を取得する。

    個別銘柄が「市場全体と一緒に動いただけ」なのか「銘柄固有の動き」なのかをAIが
    区別できるようにするための比較対象。複数銘柄で共有するため、銘柄ごとではなく
    一度だけ取得する。
    """
    return {symbol: _fetch_benchmark_stats(symbol) for symbol in ALL_BENCHMARK_SYMBOLS}


def fetch_sector_benchmarks(symbols) -> dict[str, dict | None]:
    """業種全体の物差し（業種別ETF・半導体株指数など）の価格統計と日々の終値（2026-12-02〜）。

    判定の採点（業種全体の動きと銘柄選びに分ける）と、AIに渡す「業種全体の今の状況」に使う。
    指数と同じく、判定のときに記録した値と比べられるよう調整しない終値を使う。
    """
    return {symbol: _fetch_benchmark_stats(symbol) for symbol in symbols}


def fetch_index_stats(symbol: str) -> dict | None:
    """1つの指数の価格統計と日々の終値（ホームの日経平均を取り直す update_market_quote.py で使う）。"""
    return _fetch_benchmark_stats(symbol)


def _fetch_benchmark_stats(symbol: str) -> dict | None:
    """指数の価格統計に、相場全体の状態を見るための移動平均と、過去の判定と比べるための日々の終値を足す。

    TOPIX の代わりに使うETF（1306.T）は年1回分配金を出す。配当で過去の値を調整した終値だと、
    判定のときに記録した実際の値と比べられなくなるため、調整しない終値（auto_adjust=False）を使う。
    """
    try:
        history = yf.Ticker(symbol).history(period="2y", interval="1d", auto_adjust=False)
    except Exception:
        logger.exception("価格取得に失敗しました: %s", symbol)
        return None
    if history is None or history.empty:
        logger.warning("価格データが空でした: %s", symbol)
        return None
    # 個別銘柄と同じ時点（前の営業日の終値）にそろえる。そろえないと、指数（TOPIXの代わりの1306.T・業種別ETF）
    # だけ取引途中の値段になり、銘柄の値動きを指数と比べた差がずれる
    history = drop_todays_bar_during_tokyo_session(symbol, history)
    closes = history["Close"].dropna()
    stats = _stats_from_closes(symbol, closes)
    if stats:
        add_moving_averages(stats, closes)
    return stats


def add_moving_averages(stats: dict, closes: pd.Series) -> None:
    stats["ma_50"] = float(closes.tail(50).mean()) if len(closes) >= 50 else None
    stats["ma_200"] = float(closes.tail(200).mean()) if len(closes) >= 200 else None
    stats["daily_closes"] = {d.date().isoformat(): round(float(v), 4) for d, v in closes.tail(260).items()}


def attach_relative_performance(
    price_stats: dict | None, market: str | None, benchmarks: dict[str, dict | None]
) -> None:
    """price_statsに、同期間のベンチマーク比の相対パフォーマンス（change_*_pct_relative）を追加する。

    例えば「1ヶ月で-5%」という値動きも、同期間の市場全体が-4%なら「市場並み」、
    市場が+2%なら「銘柄固有の弱さ」と、意味が大きく変わる。この違いをAIに伝えるための
    補助情報であり、対応するベンチマークが無い市場（ETF・暗号資産など）は何もしない。
    """
    if not price_stats or not market:
        return
    benchmark_symbol = _BENCHMARK_BY_MARKET.get(market)
    benchmark = benchmarks.get(benchmark_symbol) if benchmark_symbol else None
    if not benchmark:
        return

    price_stats["benchmark_symbol"] = benchmark_symbol
    for period in ("1w", "1m", "3m", "6m", "1y"):
        key = f"change_{period}_pct"
        ticker_change = price_stats.get(key)
        benchmark_change = benchmark.get(key)
        if isinstance(ticker_change, (int, float)) and isinstance(benchmark_change, (int, float)):
            price_stats[f"{key}_relative"] = ticker_change - benchmark_change
