"""AIの過去の判定（買い候補・売り候補・売却検討）が、その後の値動きと
一致していたかを追跡し、的中率として集計するモジュール。

判定日から30日後の株価と比較し、判定の方向（上昇を期待/下落を期待）と
実際の変化率の符号が一致していれば「的中」、逆であれば「不的中」とする。
変化率が±1%以内の場合は判定なし（様子見扱い）として、的中率の集計対象から除外する。

検証期間はもともと7日だったが、プロンプト側で「3ヶ月・6ヶ月・1年の中長期トレンドを
判断の主たる根拠にする」よう指示しているのに対し、7日後の値動きで正解/不正解を
判定するのは物差しとして短すぎ、短期的なノイズで「不正解」扱いになりやすかった。
3ヶ月に合わせると検証に時間がかかりすぎるため、両者の中間として30日を採用している。

その後、ウォッチリスト・候補の判定ごとにAIが見込む期間（horizon: 短期=1〜3ヶ月 /
中長期=半年〜1年以上）を出すようにしたため、短期は30日後、中長期は180日後で検証する。
期間別の的中率もsummary_by_horizonに分けて集計する。

「様子見」「保有継続」は方向性のある予測ではないため、そもそも記録しない。

過去の全件を保持すると際限なく増え続けるため、確定した結果は
種別ごと・テーマごと・確信度ごとの件数（summary系）にのみ集約し、
個別の履歴は直近20件（recent_resolved）だけを残す。

テーマ別・確信度別の内訳を別に持つのは、AIに「どのテーマ／どの確信度帯で
外れやすいか」という、より具体的な傾向を伝えるため（種別ごとの的中率だけでは
「なぜ外れやすいか」が分からず、判断の改善につながりにくい）。

さらに、同一銘柄（同一ポジション）で判定が連続して外れ続けているケースを検知するため、
銘柄ごとの直近の連続的中/連続不的中の回数（streak_by_position）も別途保持する。
テーマ別の的中率は複数銘柄の平均であるため、「特定の1銘柄だけが繰り返し外れている」
という状況を薄めてしまう。個別銘柄の連続外れをAIに直接伝えることで、
「同じ理由付けで同じ判定を繰り返す」ことをより避けやすくする狙い。
recent_resolvedは件数上限があり銘柄をまたいですぐに押し出されてしまうため、
連続回数はrecent_resolvedから再集計するのではなく、専用のカウンタとして
resolve_predictions実行のたびに更新・永続化する。

さらに、「的中したか外れたか」という二値の統計だけでは実際の損益感覚と結びつかないため、
判定通りに行動していた場合の仮想的なリターン（simulated_pl）も種別ごとに集計する。
買い候補は「判定時に買って30日後に売った場合」の値上がり率、売り候補・売却検討は
「判定時に売った/買わなかった場合」に得をした割合（＝値動きの符号を反転させたもの）を
そのままリターンとみなす、等金額・単利（複利しない）・手数料や税金は考慮しない単純な
シミュレーションである。あくまで「このAIの判定を機械的に採用し続けたら平均してどうだったか」
という振り返り指標であり、個別の売買を推奨するものではない。

なお、判定から解決まで30日かかるため、検証期間の延長・確信度閾値の引き下げ・銘柄別連続記録の
フィードバックといった改善施策を導入しても、その効果は全期間の的中率にはすぐ反映されない
（改善前に記録された判定がまだ大量に残っているため）。そこで、施策導入日
（_IMPROVEMENT_COHORT_START）以降に記録された判定だけの的中率も別途集計
（summary_since_improvement）し、改善が実際に効いているかをより早く確認できるようにしている。

2026-12-02 からの3つの変更（11/16 以降の買い候補が指数に大きく負けていたのに、30日後の答え合わせを
待つためにAIへの反省が遅れていた）:
- 途中成績: 判定から INTERIM_AFTER_DAYS（14日＝約10営業日）たった保留中の判定に、その時点の値動きと
  指数比の成績を1回だけ記録する（pending の interim）。直近 INTERIM_WINDOW_DAYS 日に出した判定の途中成績を、
  AIへの質問文とページに出す（interim_breakdown）。
- 分野（テーマ）の成績は、直近 RECENT_WINDOW_DAYS 日に出した判定だけで数える（recent_theme_breakdown）。
  答え合わせ済みの判定は recent_by_theme（判定日ごと・テーマごとの件数）に残し、まだのものは途中成績で数える。
  的中率の低い分野の判定（low_reliability_themes）とAIに伝えるテーマの成績に使う。
- 日本株を比べる指数を日経平均から TOPIX（1306.T）に変えた（benchmarks.py）。保留中の判定は
  backfill_benchmark_prices が次の実行で TOPIX の値に書き直し、答え合わせ済みの判定は
  scripts/rescore_relative_topix.py で採点し直した。
"""

import datetime as dt
import json
import logging
from pathlib import Path
from zoneinfo import ZoneInfo

from benchmarks import BENCHMARK_BY_MARKET
from history import build_key

logger = logging.getLogger(__name__)

_JST = ZoneInfo("Asia/Tokyo")

_NEUTRAL_BAND_PCT = 1.0
_RESOLVE_AFTER_DAYS = 30
# 判定が見込む期間（horizon）ごとの検証タイミング。「半年〜1年以上」を見込んだ中長期の判定を
# 30日後の値動きで採点すると、物差しが短すぎて的中率が実態より低く出てしまうため、
# 中長期は180日後で検証する。horizonの無い判定（保有銘柄・導入前の記録）は従来どおり30日。
_RESOLVE_AFTER_DAYS_BY_HORIZON = {"短期": 30, "中長期": 180}
_RECENT_RESOLVED_LIMIT = 20

_BULLISH = {"買い候補"}
_BEARISH = {"売り候補", "売却検討"}
_TRACKED = _BULLISH | _BEARISH

# |スコア|がこの値以上の判定を「確信度が高い」とみなす（売却検討はスコアが無いため対象外）。
# 実際に出力されるスコアは25〜65程度に収まることが多く、80では「高確信度」がほぼ
# 出現せず区分が機能しなかったため、60に引き下げている。
HIGH_CONFIDENCE_ABS_SCORE = 60

# 銘柄ごとの連続的中/不的中を「傾向」としてプロンプトに含める最低回数。
# 1回だけでは既存の反省機能（前回1件の振り返り）と情報が重複するため、2回以上を対象にする。
MIN_STREAK_FOR_PROMPT = 2

# 検証期間の30日延長・確信度閾値の引き下げ・銘柄別連続記録フィードバックを導入した日。
# 判定から解決まで30日かかるため、この日以降に「記録」された判定でなければ、これらの
# 改善の効果は反映されていない。全期間の的中率だけを見ると改善前の判定に引きずられて
# 低く出続けてしまうため、この日以降に記録された判定だけの的中率も別途集計し、
# 「改善が実際に効いているか」を全期間より早く確認できるようにしている。
_IMPROVEMENT_COHORT_START = "2026-09-08"

# 市場平均比（ベンチマーク比）での検証（2026-11-02〜）。株価が上がったかどうかだけで採点すると、
# 相場全体が下げた期間は良い銘柄を選んでも「外れ」になり、AIの銘柄選びの実力が測れない。
# そこで判定時のベンチマーク指数（日本株は TOPIX（2026-12-01 までは日経225）、米国株はS&P500）の値も記録し、
# 「銘柄の騰落率 − 指数の騰落率」（超過リターン）の符号でも採点する（summary_relative系）。
# ベンチマークの無いETF・暗号資産や、この変更より前の判定は、従来の絶対値の採点だけになる。
#
# スコアの3観点（値動き・ニュース・マクロ）がそれぞれ当たっているかも記録する（summary_by_subscore）。
# 観点の符号（+なら上昇、-なら下落を見込んだ）とその後の値動き（あれば超過リターン）を比べ、
# |観点スコア|がSUBSCORE_MIN_ABS未満の「材料なし」は数えない。十分な件数が貯まったら、
# analyze._SUBSCORE_WEIGHTS（現在は値動き0.4・ニュース0.3・マクロ0.3）を当たる観点に寄せる。
SUBSCORE_MIN_ABS = 10

# この件数以上検証済みで、的中率がこの値未満のテーマは「的中率が低い分野」として、
# レポート上の買い候補・売り候補を様子見扱いで表示する（判定の記録は続け、回復すれば自動で戻る）。
LOW_RELIABILITY_MIN_SAMPLE = 15
LOW_RELIABILITY_MAX_ACCURACY_PCT = 30.0

# 途中成績をつける日数（約10営業日）と、途中成績を集計する範囲（直近この日数に出した判定）。
INTERIM_AFTER_DAYS = 14
INTERIM_WINDOW_DAYS = 30
# 分野（テーマ）の成績を数える範囲（直近この日数に出した判定）。
RECENT_WINDOW_DAYS = 60

_EMPTY_RECORD = {
    "pending": [],
    "summary": {},
    "recent_resolved": [],
    "summary_by_theme": {},
    "summary_by_confidence": {},
    "streak_by_position": {},
    "simulated_pl": {},
    "summary_since_improvement": {},
    "summary_by_horizon": {},
    "summary_relative": {},
    "summary_relative_by_theme": {},
    "summary_by_subscore": {},
    "summary_by_model": {},
    # buy_guard で様子見に下げた買い候補・売り候補（理由ごと）。通常の的中率とは分けて答え合わせする。
    "summary_guarded": {},
    "summary_guarded_relative": {},
    # 「厳選」の印を付けた買い候補（buy_guard.mark_picks、2026-12-17〜）の答え合わせ。指数比があれば指数比で数える。
    "summary_pick": {},
    # 答え合わせ済みの判定の、判定日ごと・テーマごとの件数（直近 RECENT_WINDOW_DAYS 日の分野の成績に使う）。
    "recent_by_theme": {},
    # 同じく、業種全体の物差しと比べた採点（判定日ごと・テーマごと・判定の種類ごと。2026-12-02〜、_add_sector_outcome）。
    "recent_sector_by_theme": {},
}

# 業種全体の物差し（業種別ETF・半導体株指数など。benchmarks.sector_benchmark_map）とも比べる（2026-12-02〜）。
# 2026年10月の半導体株の買い候補は、TOPIX比では30日後に15%しか当たらなかったが、日経半導体株指数と比べると
# 75%が上回っていた。外れの大部分は業種全体の急落（指数より平均−13%）で、銘柄選びの分は+4%だった。
# 指数比の成績だけをAIに伝えると「この分野の判断は根本的に間違っている」と受け取るため、
# 指数との差（判定の向きにそった値）を「業種全体の動きの分（業種 − 指数）」と「銘柄選びの分（銘柄 − 業種）」に分ける。
# sectors 引数は {"map": {(テーマ, 市場): 物差しの記号}, "stats": {記号: 日々の終値つきの価格統計},
# "markets": {銘柄: 市場}}。渡さなければ業種との比較はしない。


def _empty_record() -> dict:
    return {k: ([] if isinstance(v, list) else {}) for k, v in _EMPTY_RECORD.items()}


def _today() -> dt.date:
    return dt.datetime.now(tz=_JST).date()


def _prediction_id(group: str, symbol: str, purchase_date, date_str: str) -> str:
    base = f"{group}:{symbol}:{purchase_date}" if group == "holding" else f"{group}:{symbol}"
    return f"{base}:{date_str}"


def load_track_record(path: Path) -> dict:
    if not path.exists():
        return _empty_record()
    try:
        with path.open(encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        logger.exception("的中率記録の読み込みに失敗したため、記録なしとして続行します: %s", path)
        return _empty_record()
    for key, default in _EMPTY_RECORD.items():
        data.setdefault(key, [] if isinstance(default, list) else {})
    return data


def save_track_record(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump_track_record(record), encoding="utf-8")


def dump_track_record(record: dict) -> str:
    """記録をファイルに書く形にする。

    答え合わせ待ちの判定（pending、数千件）は1件を1行に詰めて書く（2026-12-10〜）。字下げして書くと
    約4.5MBになり、毎朝の読み書きと保存が重かった。中身は同じで約3.3MBになる。1件1行なので、
    日々の変更（足した判定・答え合わせで消えた判定）は今までどおり行ごとに見分けられる。
    """
    parts = []
    for key, value in record.items():
        if key == "pending" and isinstance(value, list):
            lines = ",\n".join("    " + json.dumps(p, ensure_ascii=False, separators=(",", ":")) for p in value)
            parts.append(f"  {json.dumps(key)}: [\n{lines}\n  ]" if value else f"  {json.dumps(key)}: []")
        else:
            body = json.dumps(value, ensure_ascii=False, indent=2).replace("\n", "\n  ")
            parts.append(f"  {json.dumps(key, ensure_ascii=False)}: {body}")
    return "{\n" + ",\n".join(parts) + "\n}\n"


def record_predictions(
    record: dict,
    group: str,
    results: list[dict],
    benchmark_prices: dict[str, float] | None = None,
    sectors: dict | None = None,
) -> None:
    """今回の分析結果のうち、方向性のある判定（買い候補・売り候補・売却検討）を保留リストに追加する。

    benchmark_prices: ベンチマーク指数のsymbol -> 最新終値。市場平均比での検証に使う。
    sectors: 業種全体の物差し（_sector_comparison の説明）。あれば判定したときの物差しの値も残す。
    朝の実行では日本株は取引中の値で記録されるため、物差しも同じ時点の値で比べないと、
    朝の取引の動きの分だけ採点がずれる（2026-12-03〜）。
    """
    today_str = _today().isoformat()
    existing_ids = {p["id"] for p in record["pending"]}

    for r in results:
        # buy_guard で様子見に下げた結果は、AIの判定（買い候補・売り候補）のまま記録し、guarded を付けて別に数える。
        guard = r.get("guard") or {}
        recommendation = guard.get("ai_recommendation") or r.get("recommendation")
        if recommendation not in _TRACKED or r.get("analysis_failed"):
            continue
        price_stats = r.get("price_stats") or {}
        price = price_stats.get("latest_close")
        if not isinstance(price, (int, float)):
            continue

        pred_id = _prediction_id(group, r["symbol"], r.get("purchase_date"), today_str)
        if pred_id in existing_ids:
            continue

        score = r.get("score")
        horizon = r.get("horizon") if r.get("horizon") in _RESOLVE_AFTER_DAYS_BY_HORIZON else None
        resolve_days = _RESOLVE_AFTER_DAYS_BY_HORIZON.get(horizon, _RESOLVE_AFTER_DAYS)
        benchmark_symbol = price_stats.get("benchmark_symbol")
        benchmark_price = (benchmark_prices or {}).get(benchmark_symbol) if benchmark_symbol else None
        subscores = r.get("subscores")
        extra = {}
        if isinstance(benchmark_price, (int, float)):
            extra["benchmark_symbol"] = benchmark_symbol
            extra["benchmark_price_at_prediction"] = benchmark_price
        if isinstance(subscores, dict):
            extra["subscores"] = {k: v for k, v in subscores.items() if isinstance(v, int)}
        if r.get("model"):
            extra["model"] = r["model"]
        if guard.get("reason"):
            extra["guarded"] = guard["reason"]
        if r.get("pick"):
            extra["pick"] = True
        sector_symbol = sector_symbol_for({"symbol": r["symbol"], "group": group, "theme": r.get("theme")}, sectors)
        sector_price = ((sectors or {}).get("stats", {}).get(sector_symbol) or {}).get("latest_close") if sector_symbol else None
        if isinstance(sector_price, (int, float)):
            extra["sector_symbol"] = sector_symbol
            extra["sector_price_at_prediction"] = sector_price
        record["pending"].append(
            {
                **extra,
                "id": pred_id,
                "group": group,
                "symbol": r["symbol"],
                "name": r.get("name", r["symbol"]),
                "recommendation": recommendation,
                "theme": r.get("theme"),
                "score": score if isinstance(score, int) else None,
                "horizon": horizon,
                # 保有銘柄はsymbolだけでは一意にならない（同じ銘柄を複数回買った場合）ため、
                # build_key()での照合（連続的中/不的中の集計キー）にpurchase_dateが必要。
                "purchase_date": r.get("purchase_date"),
                "date": today_str,
                "price_at_prediction": price,
                "resolve_after": (_today() + dt.timedelta(days=resolve_days)).isoformat(),
            }
        )


def _classify(recommendation: str, change_pct: float) -> str:
    if recommendation in _BULLISH:
        if change_pct > _NEUTRAL_BAND_PCT:
            return "correct"
        if change_pct < -_NEUTRAL_BAND_PCT:
            return "incorrect"
        return "neutral"
    # _BEARISH（売り候補・売却検討）
    if change_pct < -_NEUTRAL_BAND_PCT:
        return "correct"
    if change_pct > _NEUTRAL_BAND_PCT:
        return "incorrect"
    return "neutral"


def _simulated_return_pct(recommendation: str, change_pct: float) -> float:
    """判定通りに行動していた場合の仮想リターン(%)を返す。

    買い候補は「判定時に買って30日後に売った」場合の値上がり率をそのまま使う。
    売り候補・売却検討は「判定時に売った/買わなかった」場合に得をした割合なので、
    実際の値動きの符号を反転させる（値下がりすれば得＝プラス、値上がりすれば
    機会損失＝マイナス）。
    """
    if recommendation in _BULLISH:
        return change_pct
    return -change_pct


def _update_simulated_pl(record: dict, recommendation: str, sim_return_pct: float) -> None:
    bucket = record["simulated_pl"].setdefault(
        recommendation, {"trade_count": 0, "total_return_pct": 0.0, "wins": 0, "losses": 0}
    )
    bucket["trade_count"] += 1
    bucket["total_return_pct"] += sim_return_pct
    if sim_return_pct > 0:
        bucket["wins"] += 1
    elif sim_return_pct < 0:
        bucket["losses"] += 1


def _update_streak(record: dict, position_key: str, p: dict, outcome: str) -> None:
    """指定ポジションの連続的中/連続不的中カウンタを更新する（neutralは維持も更新もしない）。"""
    if outcome == "neutral":
        return

    previous = record["streak_by_position"].get(position_key)
    if previous and previous.get("outcome") == outcome:
        count = previous["count"] + 1
    else:
        count = 1

    record["streak_by_position"][position_key] = {
        "outcome": outcome,
        "count": count,
        "symbol": p["symbol"],
        "name": p.get("name"),
        "theme": p.get("theme"),
    }


def _add_outcome(buckets: dict, label: str, outcome: str) -> None:
    bucket = buckets.setdefault(label, {"correct": 0, "incorrect": 0, "neutral": 0})
    bucket[outcome] += 1


def _excess_return_pct(p: dict, change_pct: float, current_prices: dict[str, float]) -> float | None:
    """銘柄の騰落率から、同じ期間のベンチマーク指数の騰落率を引いた超過リターン(%)。算出できなければNone。"""
    benchmark_then = p.get("benchmark_price_at_prediction")
    benchmark_now = current_prices.get(p.get("benchmark_symbol"))
    if not isinstance(benchmark_then, (int, float)) or not benchmark_then or not isinstance(benchmark_now, (int, float)):
        return None
    return change_pct - (benchmark_now / benchmark_then - 1) * 100


def benchmark_for(symbol: str, group: str, markets: dict[str, str]) -> str | None:
    """判定を比べる指数。今の設定の market（JP/US）を優先し、設定から外れた銘柄はティッカーの形で決める。

    つみたて投資枠の指数・ETF・暗号資産・投資信託は、判定するときにも指数と比べていないので対象にしない。
    """
    if group == "tsumitate_fund":
        return None
    if symbol in markets:
        return BENCHMARK_BY_MARKET.get(markets[symbol])
    if symbol.endswith(".T"):
        return BENCHMARK_BY_MARKET["JP"]
    # 暗号資産（-USD）と投資信託の協会コード（03311112・9I312179 のように数字で始まる8桁）
    if symbol.endswith("-USD") or symbol[:1].isdigit():
        return None
    return BENCHMARK_BY_MARKET["US"]


def index_close_before(daily_closes: dict[str, float], date_str: str) -> float | None:
    """date_str より前の最後の終値。判定は朝に行うため、判定時点の株価は前の営業日の終値になる。"""
    earlier = [d for d in daily_closes if d < date_str]
    return daily_closes[max(earlier)] if earlier else None


def backfill_benchmark_prices(record: dict, benchmarks: dict, markets: dict[str, str]) -> int:
    """保留中の判定に、判定日の指数の終値を書き足す（2026-11-25〜）。書き足した・書き直した件数を返す。

    指数の値は 2026-11-02 以降の判定からしか記録していなかった。それより前の判定も、答え合わせのときに
    指数と比べて採点できるよう、fetch_benchmarks の日々の終値（daily_closes）から補う。
    比べる指数が変わった判定（2026-12-02 に日本株を日経平均から TOPIX に変えた）も、新しい指数の
    判定日の終値で書き直す。新しい指数の値が取れなかったときは、前の指数のまま残す。
    """
    filled = 0
    for p in record["pending"]:
        symbol = benchmark_for(p["symbol"], p.get("group", ""), markets)
        recorded = isinstance(p.get("benchmark_price_at_prediction"), (int, float))
        if recorded and (symbol is None or p.get("benchmark_symbol") == symbol):
            continue
        closes = ((benchmarks or {}).get(symbol) or {}).get("daily_closes") if symbol else None
        price = index_close_before(closes, p["date"]) if closes else None
        if isinstance(price, (int, float)):
            p["benchmark_symbol"] = symbol
            p["benchmark_price_at_prediction"] = price
            filled += 1
    return filled


def sector_symbol_for(p: dict, sectors: dict | None) -> str | None:
    """判定を比べる業種全体の物差しの記号。物差しの無い分野・業種別ETFそのもの・つみたて投資枠は None。"""
    if not sectors or p.get("group") in ("sector", "tsumitate_fund") or not p.get("theme"):
        return None
    market = (sectors.get("markets") or {}).get(p["symbol"]) or ("JP" if p["symbol"].endswith(".T") else "US")
    symbol = (sectors.get("map") or {}).get((p["theme"], market))
    return symbol if symbol and symbol != p["symbol"] else None


def _sector_comparison(p: dict, change_pct: float, sectors: dict | None) -> dict | None:
    """同じ期間の業種全体の物差しの騰落率と、それと比べた採点。物差しの値が取れなければ None。

    判定時点の物差しの値は、判定したときに記録した値（record_predictions、2026-12-03〜）。それより前の判定は
    記録が無いので、判定日より前の最後の終値で代わりにする（日本株は朝の取引の動きの分だけずれる）。
    """
    symbol = sector_symbol_for(p, sectors)
    stats = (sectors.get("stats") or {}).get(symbol) if symbol else None
    if not stats:
        return None
    closes, now = stats.get("daily_closes"), stats.get("latest_close")
    then = p.get("sector_price_at_prediction") if p.get("sector_symbol") == symbol else None
    if not isinstance(then, (int, float)):
        then = index_close_before(closes, p["date"]) if closes else None
    if not then or not isinstance(now, (int, float)):
        return None
    sector_pct = (now / then - 1) * 100
    vs_sector = change_pct - sector_pct
    return {
        "sector_symbol": symbol,
        "sector_pct": round(sector_pct, 2),
        "vs_sector_pct": round(vs_sector, 2),
        "sector_outcome": _classify(p["recommendation"], vs_sector),
    }


def _empty_sector_bucket() -> dict:
    return {"correct": 0, "incorrect": 0, "neutral": 0, "n": 0, "timing_sum": 0.0, "selection_sum": 0.0}


def _add_sector_outcome(buckets: dict, theme: str, recommendation: str, comparison: dict, excess_pct) -> None:
    """業種と比べた採点を {テーマ: {判定の種類: 件数}} に足す。指数比の差があれば、判定の向きにそった
    「業種全体の動きの分」と「銘柄選びの分」も足す。

    買い候補は上がる向き、売り候補・売却検討は下がる向きをプラスにする（どちらもプラスなら判定に合った動き）。
    業種全体の動きの分 = 業種 − 指数 = 指数比の差 − 業種比の差、銘柄選びの分 = 業種比の差。
    判定の種類ごとに分けるのは、業種全体の急落が買い候補には逆風、売り候補・売却検討には追い風になり、
    まとめると打ち消し合って原因が見えなくなるため（2026年10〜11月の半導体で、買い候補は業種の中で8割以上
    当たっていたのに、保有株の売却検討と合わせると49%になった）。
    """
    bucket = buckets.setdefault(theme, {}).setdefault(recommendation, _empty_sector_bucket())
    bucket[comparison["sector_outcome"]] += 1
    if excess_pct is None:
        return
    sign = 1 if recommendation in _BULLISH else -1
    bucket["n"] += 1
    bucket["timing_sum"] = round(bucket["timing_sum"] + sign * (excess_pct - comparison["vs_sector_pct"]), 4)
    bucket["selection_sum"] = round(bucket["selection_sum"] + sign * comparison["vs_sector_pct"], 4)


def resolve_predictions(record: dict, current_prices: dict[str, float], sectors: dict | None = None) -> None:
    """判定から30日経過した保留中の予測を、現在の株価と照らして確定させる。

    current_prices: symbol -> 最新終値 の辞書（今回の実行で価格取得できた銘柄のみ）。
    対象銘柄が今回のリストから外れて価格が取得できない場合は、取得できるまで保留し続ける。
    sectors: 業種全体の物差し（このファイルの上の説明）。あれば業種と比べた採点も記録する。
    """
    today = _today()
    still_pending = []

    for p in record["pending"]:
        price_now = current_prices.get(p["symbol"])
        resolve_after = dt.date.fromisoformat(p["resolve_after"])
        if today < resolve_after or not isinstance(price_now, (int, float)):
            still_pending.append(p)
            continue

        price_then = p["price_at_prediction"]
        change_pct = (price_now / price_then - 1) * 100 if price_then else 0.0
        outcome = _classify(p["recommendation"], change_pct)

        excess_pct = _excess_return_pct(p, change_pct, current_prices)
        relative_outcome = _classify(p["recommendation"], excess_pct) if excess_pct is not None else None
        sector = _sector_comparison(p, change_pct, sectors)
        if p.get("guarded"):
            # 表示上は様子見に下げた判定。通常の的中率・連続記録・仮想損益には入れず、決まりの効果を見るためだけに数える。
            _add_outcome(record["summary_guarded"], p["guarded"], outcome)
            if relative_outcome:
                _add_outcome(record["summary_guarded_relative"], p["guarded"], relative_outcome)
            continue
        if p.get("pick"):
            _add_outcome(record.setdefault("summary_pick", {}), PICK_LABEL, relative_outcome or outcome)
        if relative_outcome:
            _add_outcome(record["summary_relative"], p["recommendation"], relative_outcome)
            if p.get("theme"):
                _add_outcome(record["summary_relative_by_theme"], p["theme"], relative_outcome)
        if p.get("theme"):
            add_recent_theme_outcome(record, p["date"], p["theme"], relative_outcome or outcome)
            if sector:
                _add_sector_outcome(
                    record.setdefault("recent_sector_by_theme", {}).setdefault(p["date"], {}),
                    p["theme"], p["recommendation"], sector, excess_pct,
                )
        if p.get("model"):
            # 上位モデルに変えて的中率が上がったかを確かめるため、モデル別にも集計する（市場平均比を優先）。
            _add_outcome(record["summary_by_model"], p["model"], relative_outcome or outcome)
        basis_pct = excess_pct if excess_pct is not None else change_pct
        for key, value in (p.get("subscores") or {}).items():
            if isinstance(value, int) and abs(value) >= SUBSCORE_MIN_ABS:
                _add_outcome(record["summary_by_subscore"], key, _classify("買い候補" if value > 0 else "売り候補", basis_pct))

        bucket = record["summary"].setdefault(
            p["recommendation"], {"correct": 0, "incorrect": 0, "neutral": 0}
        )
        bucket[outcome] += 1

        if p.get("date", "") >= _IMPROVEMENT_COHORT_START:
            since_bucket = record["summary_since_improvement"]
            since_bucket[outcome] = since_bucket.get(outcome, 0) + 1

        theme = p.get("theme")
        if theme:
            theme_bucket = record["summary_by_theme"].setdefault(
                theme, {"correct": 0, "incorrect": 0, "neutral": 0}
            )
            theme_bucket[outcome] += 1

        horizon = p.get("horizon")
        if horizon:
            horizon_bucket = record["summary_by_horizon"].setdefault(
                horizon, {"correct": 0, "incorrect": 0, "neutral": 0}
            )
            horizon_bucket[outcome] += 1

        score = p.get("score")
        if isinstance(score, int):
            confidence_label = "high" if abs(score) >= HIGH_CONFIDENCE_ABS_SCORE else "normal"
            confidence_bucket = record["summary_by_confidence"].setdefault(
                confidence_label, {"correct": 0, "incorrect": 0, "neutral": 0}
            )
            confidence_bucket[outcome] += 1

        position_key = build_key(p["group"], p["symbol"], p.get("purchase_date"))
        _update_streak(record, position_key, p, outcome)

        sim_return_pct = _simulated_return_pct(p["recommendation"], change_pct)
        _update_simulated_pl(record, p["recommendation"], sim_return_pct)

        record["recent_resolved"].insert(
            0,
            {
                **p,
                "resolved_date": today.isoformat(),
                "price_at_resolution": price_now,
                "change_pct": change_pct,
                "outcome": outcome,
                "excess_pct": excess_pct,
                "outcome_relative": relative_outcome,
                "sim_return_pct": sim_return_pct,
                **(sector or {}),
            },
        )

    record["pending"] = still_pending
    record["recent_resolved"] = record["recent_resolved"][:_RECENT_RESOLVED_LIMIT]
    prune_recent_by_theme(record, today)


def add_recent_theme_outcome(record: dict, date_str: str, theme: str, outcome: str) -> None:
    """答え合わせした判定を、判定日ごと・テーマごとの件数に足す（直近の分野の成績に使う）。"""
    _add_outcome(record.setdefault("recent_by_theme", {}).setdefault(date_str, {}), theme, outcome)


def prune_recent_by_theme(record: dict, today: dt.date) -> None:
    """直近 RECENT_WINDOW_DAYS 日より前に出した判定の件数は使わないので消す（ファイルが大きくなり続けないように）。"""
    cutoff = (today - dt.timedelta(days=RECENT_WINDOW_DAYS)).isoformat()
    for key in ("recent_by_theme", "recent_sector_by_theme"):
        log = record.setdefault(key, {})
        for date_str in [d for d in log if d < cutoff]:
            del log[date_str]


def check_interim(record: dict, current_prices: dict[str, float], sectors: dict | None = None) -> int:
    """判定から INTERIM_AFTER_DAYS 日たった保留中の判定に、その時点の途中成績を1回だけ記録する。記録した件数を返す。

    指数の値があれば指数比、無ければ値上がり・値下がりで採点する（答え合わせと同じ ±1% の幅）。
    業種全体の物差しがあれば、それと比べた採点も入れる（_sector_comparison）。
    価格が取れなかった判定は、取れた日に記録する。
    """
    today = _today()
    count = 0
    for p in record["pending"]:
        if p.get("interim"):
            continue
        if (today - dt.date.fromisoformat(p["date"])).days < INTERIM_AFTER_DAYS:
            continue
        price_now, price_then = current_prices.get(p["symbol"]), p.get("price_at_prediction")
        if not isinstance(price_now, (int, float)) or not price_then:
            continue
        change_pct = (price_now / price_then - 1) * 100
        excess_pct = _excess_return_pct(p, change_pct, current_prices)
        basis = excess_pct if excess_pct is not None else change_pct
        p["interim"] = {
            "date": today.isoformat(),
            "change_pct": round(change_pct, 2),
            "excess_pct": round(excess_pct, 2) if excess_pct is not None else None,
            "outcome": _classify(p["recommendation"], basis),
            **(_sector_comparison(p, change_pct, sectors) or {}),
        }
        count += 1
    return count


def interim_breakdown(record: dict, today: dt.date | None = None) -> list[dict]:
    """直近 INTERIM_WINDOW_DAYS 日に出した判定の途中成績を、判定の種類ごとに集計する（様子見に下げた判定は除く）。"""
    today = today or _today()
    cutoff = (today - dt.timedelta(days=INTERIM_WINDOW_DAYS)).isoformat()
    buckets, excess = {}, {}
    for p in record["pending"]:
        interim = p.get("interim")
        if not interim or p.get("guarded") or p["date"] < cutoff:
            continue
        _add_outcome(buckets, p["recommendation"], interim["outcome"])
        if interim.get("excess_pct") is not None:
            excess.setdefault(p["recommendation"], []).append(interim["excess_pct"])
    order = {"買い候補": 0, "売り候補": 1, "売却検討": 2}
    rows = sorted(_bucketed_breakdown(buckets, "recommendation"), key=lambda b: order.get(b["recommendation"], 9))
    for row in rows:
        values = excess.get(row["recommendation"])
        row["avg_excess_pct"] = sum(values) / len(values) if values else None
    return rows


# 買い候補をスコアで2つに分けて途中成績を比べる境目（2026-12-18〜）。
# 8/12〜12/4 の買い候補を、判定から10営業日後に「同じ日に同じ市場の全銘柄を買った場合」と比べると、
# スコア15〜19が−2.4ポイント・20〜24が−0.3に対して、25〜29は−10.7・30以上は−10.0だった
# （全部で2,661件。3観点が残っている 11/1〜12/4 の1,964件を、12/15 からの日本株の重みで計算し直しても、
# 30以上は−10.0のままだった）。
# ただし計算し直したスコアで、11/1〜20 の判定では30以上が+6.9、11/21〜12/4 では−12.3と時期で入れ替わり、点の付け方の形
# （値動きとニュースの点が両方高い、など）で分けても同じように入れ替わった。2015年からの株価でも
# 「直近1か月で上がって高値に近い株はその後弱い」とは言えなかった。決まりで固定せず、AIに自分の
# 最近の成績として伝え、高いスコアのほうが外れているときだけ警告する（analyze._build_score_band_lines）。
SCORE_BAND_HIGH = 25


def score_band_breakdown(record: dict, today: dt.date | None = None) -> list[dict]:
    """直近 INTERIM_WINDOW_DAYS 日に出した買い候補の途中成績を、スコア SCORE_BAND_HIGH 以上と未満に分けて集計する。

    様子見に下げた判定も含める（AIが付けた点そのものの当たり外れを伝えるため）。指数と比べた途中成績が
    ある判定だけを数える（つみたて投資枠・暗号資産のように指数と比べない判定は、値上がり・値下がりの
    採点が混ざらないよう除く）。高いほうを先に並べる。
    """
    today = today or _today()
    cutoff = (today - dt.timedelta(days=INTERIM_WINDOW_DAYS)).isoformat()
    high, low = f"スコア{SCORE_BAND_HIGH}以上", f"スコア{SCORE_BAND_HIGH}未満"
    buckets, excess = {}, {}
    for p in record["pending"]:
        interim = p.get("interim")
        score = p.get("score")
        if (not interim or p["recommendation"] != "買い候補" or p["date"] < cutoff
                or interim.get("excess_pct") is None or not isinstance(score, (int, float))):
            continue
        band = high if score >= SCORE_BAND_HIGH else low
        _add_outcome(buckets, band, interim["outcome"])
        excess.setdefault(band, []).append(interim["excess_pct"])
    rows = sorted(_bucketed_breakdown(buckets, "band"), key=lambda b: 0 if b["band"] == high else 1)
    for row in rows:
        values = excess.get(row["band"])
        row["avg_excess_pct"] = sum(values) / len(values) if values else None
        row["high"] = row["band"] == high
    return rows


PICK_LABEL = "厳選の買い候補"


def pick_breakdown(record: dict) -> dict:
    """「厳選」の印を付けた買い候補の成績（2026-12-17〜）。

    interim: 判定から INTERIM_AFTER_DAYS 日の途中経過（印を付けた判定は中長期だけなので、180日間は pending に残る。
             期間で区切らず全部数える）。avg_excess_pct は指数との差の平均。
    resolved: 答え合わせ済みの分（summary_pick）。どちらも無ければ None。
    """
    buckets, excess = {}, []
    for p in record["pending"]:
        interim = p.get("interim")
        if not p.get("pick") or not interim:
            continue
        _add_outcome(buckets, PICK_LABEL, interim["outcome"])
        if interim.get("excess_pct") is not None:
            excess.append(interim["excess_pct"])
    interim_rows = _bucketed_breakdown(buckets, "recommendation")
    resolved_rows = _bucketed_breakdown(record.get("summary_pick") or {}, "recommendation")
    interim_row = interim_rows[0] if interim_rows else None
    if interim_row:
        interim_row["avg_excess_pct"] = sum(excess) / len(excess) if excess else None
    resolved_row = resolved_rows[0] if resolved_rows else None
    if resolved_row:
        resolved_row["avg_excess_pct"] = None  # 答え合わせ済みの分は件数だけを数えている
    return {
        "interim": interim_row,
        "resolved": resolved_row,
        "pending_count": sum(1 for p in record["pending"] if p.get("pick")),
    }


def _all_calls_vs_market(calls: list[dict]) -> dict | None:
    """判定を全部同じ金額ずつ買った場合と、同じ日に市場平均を買った場合の、途中経過の時点での値上がり率。

    同じ金額ずつ買ったときの値上がり率は、1件ごとの値上がり率の平均と同じになる。市場平均の値上がり率は、
    同じ判定の値上がり率から指数との差を引いて戻す（_excess_return_pct の逆）。日本株と米国株が混ざるときは、
    それぞれの判定の日・市場の指数を、判定の数の割合で混ぜたことになる。
    """
    scored = [p["interim"] for p in calls]
    if not scored:
        return None
    change = sum(i["change_pct"] for i in scored) / len(scored)
    market = sum(i["change_pct"] - i["excess_pct"] for i in scored) / len(scored)
    return {
        "sample_size": len(scored),
        "avg_change_pct": change,
        "market_change_pct": market,
        "gap_pct": change - market,
    }


def all_calls_vs_market(record: dict, today: dt.date | None = None) -> dict:
    """買い候補・売り候補・厳選の買い候補を全部買った（売った）場合を、市場平均と比べる（2026-12-18〜）。

    buy / sell: 直近 INTERIM_WINDOW_DAYS 日に出した買い候補・売り候補のうち、様子見に下げていないもの
                （interim_breakdown と同じ判定）。
    pick: 厳選の印を付けた買い候補（pick_breakdown と同じく期間で区切らない）。
    どれも判定から INTERIM_AFTER_DAYS 日の途中経過で、指数と比べた判定だけを数える（つみたて投資枠・
    暗号資産のように指数と比べない判定は除く）。判定が無ければ None。
    """
    today = today or _today()
    cutoff = (today - dt.timedelta(days=INTERIM_WINDOW_DAYS)).isoformat()
    scored = [
        p for p in record["pending"]
        if p.get("interim") and p["interim"].get("excess_pct") is not None
        and isinstance(p["interim"].get("change_pct"), (int, float))
    ]
    recent = [p for p in scored if not p.get("guarded") and p["date"] >= cutoff]
    return {
        "buy": _all_calls_vs_market([p for p in recent if p["recommendation"] == "買い候補"]),
        "sell": _all_calls_vs_market([p for p in recent if p["recommendation"] == "売り候補"]),
        "pick": _all_calls_vs_market([p for p in scored if p.get("pick")]),
    }


def recent_theme_breakdown(record: dict, today: dt.date | None = None) -> list[dict]:
    """直近 RECENT_WINDOW_DAYS 日に出した判定の、テーマごとの成績。

    答え合わせ済みの判定はその結果（recent_by_theme）、まだのものは途中成績で数える。どちらも、
    指数の値があれば指数比、無ければ値上がり・値下がりで採点したもの。様子見に下げた判定は除く。
    業種全体の物差しと比べた採点（recent_sector_by_theme と途中成績）があれば、判定の種類ごとの内訳を
    sector_by_recommendation に付ける（_sector_rows）。
    """
    today = today or _today()
    cutoff = (today - dt.timedelta(days=RECENT_WINDOW_DAYS)).isoformat()
    buckets, sector = {}, {}
    for date_str, themes in (record.get("recent_by_theme") or {}).items():
        if date_str < cutoff:
            continue
        for theme, counts in themes.items():
            bucket = buckets.setdefault(theme, {"correct": 0, "incorrect": 0, "neutral": 0})
            for k in bucket:
                bucket[k] += counts.get(k, 0)
    for date_str, themes in (record.get("recent_sector_by_theme") or {}).items():
        if date_str < cutoff:
            continue
        for theme, by_rec in themes.items():
            for rec, counts in by_rec.items():
                bucket = sector.setdefault(theme, {}).setdefault(rec, _empty_sector_bucket())
                for k in bucket:
                    bucket[k] += counts.get(k, 0)
    for p in record["pending"]:
        interim = p.get("interim")
        if interim and p.get("theme") and not p.get("guarded") and p["date"] >= cutoff:
            _add_outcome(buckets, p["theme"], interim["outcome"])
            if interim.get("sector_outcome"):
                _add_sector_outcome(sector, p["theme"], p["recommendation"], interim, interim.get("excess_pct"))
    rows = _bucketed_breakdown(buckets, "theme")
    for row in rows:
        row["sector_by_recommendation"] = _sector_rows(sector.get(row["theme"]) or {})
    return rows


_RECOMMENDATION_ORDER = {"買い候補": 0, "売り候補": 1, "売却検討": 2}


def _sector_rows(by_rec: dict) -> list[dict]:
    """判定の種類ごとの、業種と比べた的中率（業種より上がった・下がった割合）と、指数との差の内訳の平均。

    avg_excess_pct = 判定の向きにそった指数との差（プラスなら指数比で判定どおり）
                   = avg_timing_pct（業種全体の動きの分） + avg_selection_pct（銘柄選びの分）
    """
    rows = []
    for rec, b in sorted(by_rec.items(), key=lambda kv: _RECOMMENDATION_ORDER.get(kv[0], 9)):
        scored = b["correct"] + b["incorrect"]
        if not scored and not b["n"]:
            continue
        timing = b["timing_sum"] / b["n"] if b["n"] else None
        selection = b["selection_sum"] / b["n"] if b["n"] else None
        rows.append({
            "recommendation": rec,
            "correct": b["correct"],
            "sample_size": scored,
            "accuracy_pct": b["correct"] / scored * 100 if scored else None,
            "avg_timing_pct": timing,
            "avg_selection_pct": selection,
            "avg_excess_pct": timing + selection if timing is not None else None,
        })
    return rows


def _bucketed_breakdown(buckets: dict, label_key: str) -> list[dict]:
    """{ラベル: {correct, incorrect, neutral}} 形式の集計を、的中率つきのリストに変換する。"""
    breakdown = []
    for label, counts in buckets.items():
        correct = counts.get("correct", 0)
        incorrect = counts.get("incorrect", 0)
        neutral = counts.get("neutral", 0)
        scored = correct + incorrect
        breakdown.append(
            {
                label_key: label,
                "correct": correct,
                "incorrect": incorrect,
                "neutral": neutral,
                "accuracy_pct": (correct / scored * 100) if scored else None,
                "sample_size": scored,
            }
        )
    breakdown.sort(key=lambda b: b[label_key])
    return breakdown


def _build_simulated_pl_summary(record: dict) -> dict:
    """判定通りに行動し続けた場合の仮想リターンを、種別ごと・全体で集計する。"""
    by_recommendation = []
    total_trades = 0
    total_return_pct = 0.0

    for recommendation, bucket in record["simulated_pl"].items():
        count = bucket["trade_count"]
        avg = (bucket["total_return_pct"] / count) if count else None
        by_recommendation.append(
            {
                "recommendation": recommendation,
                "trade_count": count,
                "avg_return_pct": avg,
                "wins": bucket["wins"],
                "losses": bucket["losses"],
            }
        )
        total_trades += count
        total_return_pct += bucket["total_return_pct"]

    by_recommendation.sort(key=lambda b: b["recommendation"])

    return {
        "by_recommendation": by_recommendation,
        "overall_trade_count": total_trades,
        "overall_avg_return_pct": (total_return_pct / total_trades) if total_trades else None,
    }


def _build_accuracy_since_improvement(record: dict) -> dict:
    """改善施策（30日検証・確信度60・銘柄別連続記録）導入日以降に記録された判定だけの的中率。"""
    bucket = record.get("summary_since_improvement", {})
    correct = bucket.get("correct", 0)
    incorrect = bucket.get("incorrect", 0)
    neutral = bucket.get("neutral", 0)
    scored = correct + incorrect
    return {
        "cohort_start": _IMPROVEMENT_COHORT_START,
        "correct": correct,
        "incorrect": incorrect,
        "neutral": neutral,
        "accuracy_pct": (correct / scored * 100) if scored else None,
        "sample_size": scored,
    }


def _overall_theme_rows(record: dict) -> dict[str, dict]:
    """全期間のテーマ別の成績。指数比が LOW_RELIABILITY_MIN_SAMPLE 件以上あればそれ、無ければ値上がり・値下がり。"""
    relative = {b["theme"]: b for b in _bucketed_breakdown(record.get("summary_relative_by_theme", {}), "theme")}
    absolute = {b["theme"]: b for b in _bucketed_breakdown(record.get("summary_by_theme", {}), "theme")}
    rows = {}
    for theme in set(relative) | set(absolute):
        for source in (relative, absolute):
            b = source.get(theme)
            if b and b["sample_size"] >= LOW_RELIABILITY_MIN_SAMPLE:
                rows[theme] = b
                break
    return rows


def low_reliability_themes(record: dict, today: dt.date | None = None) -> dict[str, dict]:
    """的中率が低い分野（テーマ）を返す: テーマ -> {accuracy_pct, sample_size, basis, overall_pct, overall_sample_size}。

    全期間でも直近 RECENT_WINDOW_DAYS 日でも、LOW_RELIABILITY_MIN_SAMPLE 件以上あって的中率が
    LOW_RELIABILITY_MAX_ACCURACY_PCT 未満の分野だけ（2026-12-02〜。ユーザーが選んだ）。
    全期間だけで数えると、一度外れが続いた分野をずっと様子見にしてしまう。直近だけで数えると、
    相場の変わり目に1回外れた分野（12/02 時点の半導体など）や、銘柄を足したばかりの分野まで様子見になる。
    accuracy_pct・sample_size は直近の数字（回復すれば自動で外れる）。
    """
    overall = _overall_theme_rows(record)
    themes = {}
    for b in recent_theme_breakdown(record, today):
        o = overall.get(b["theme"])
        if (
            b["sample_size"] >= LOW_RELIABILITY_MIN_SAMPLE and b["accuracy_pct"] < LOW_RELIABILITY_MAX_ACCURACY_PCT
            and o and o["accuracy_pct"] < LOW_RELIABILITY_MAX_ACCURACY_PCT
        ):
            themes[b["theme"]] = {
                "accuracy_pct": b["accuracy_pct"],
                "sample_size": b["sample_size"],
                "basis": f"直近{RECENT_WINDOW_DAYS}日の判定",
                "overall_pct": o["accuracy_pct"],
                "overall_sample_size": o["sample_size"],
            }
    return themes


_GUARD_LABELS = {
    "hot": "急騰の直後（1か月で+20%超）",
    "falling": "急落の途中（52週高値から-30%以下）",
    "short": "短期（1〜3か月）の買い候補",
    "member": "業種の代表銘柄の買い候補",
    "weak_news": "ニュースのスコアが20未満",
    "volatile": "値動きの荒い銘柄（3か月の値動きが年率35%以上）",
    "sector_buy": "業種別ETFの買い候補",
    "member_sell": "業種の代表銘柄の売り候補",
    "sector_sell": "業種別ETFの売り候補",
    "near_high_sell": "52週高値から30%以内の銘柄の売り候補",
}


def _guarded_breakdown(record: dict) -> list[dict]:
    """buy_guard で様子見に下げた買い候補・売り候補が、その後どうなったか（理由ごと）。"""
    absolute = {b["reason"]: b for b in _bucketed_breakdown(record.get("summary_guarded", {}), "reason")}
    relative = {b["reason"]: b for b in _bucketed_breakdown(record.get("summary_guarded_relative", {}), "reason")}
    rows = []
    for reason, label in _GUARD_LABELS.items():
        a, r = absolute.get(reason), relative.get(reason)
        if not a and not r:
            continue
        rows.append({
            "reason": reason,
            "label": label,
            "accuracy_pct": a["accuracy_pct"] if a else None,
            "sample_size": a["sample_size"] if a else 0,
            "relative_accuracy_pct": r["accuracy_pct"] if r else None,
            "relative_sample_size": r["sample_size"] if r else 0,
        })
    return rows


def build_accuracy_summary(record: dict) -> dict:
    """レポート表示用に、判定種別・テーマ別・確信度別、および全体の的中率を集計する。"""
    relative_breakdown = _bucketed_breakdown(record.get("summary_relative", {}), "recommendation")
    relative_correct = sum(b["correct"] for b in relative_breakdown)
    relative_scored = sum(b["sample_size"] for b in relative_breakdown)
    subscore_labels = {"trend": "値動き", "news": "ニュース", "macro": "マクロ"}
    subscore_breakdown = [
        {**b, "label": subscore_labels.get(b["subscore"], b["subscore"])}
        for b in _bucketed_breakdown(record.get("summary_by_subscore", {}), "subscore")
    ]
    breakdown = _bucketed_breakdown(record["summary"], "recommendation")
    theme_breakdown = _bucketed_breakdown(record["summary_by_theme"], "theme")
    confidence_breakdown = _bucketed_breakdown(record["summary_by_confidence"], "confidence")
    horizon_breakdown = _bucketed_breakdown(record["summary_by_horizon"], "horizon")

    total_correct = sum(b["correct"] for b in breakdown)
    total_incorrect = sum(b["incorrect"] for b in breakdown)
    total_neutral = sum(b["neutral"] for b in breakdown)
    total_scored = total_correct + total_incorrect

    return {
        "overall_accuracy_pct": (total_correct / total_scored * 100) if total_scored else None,
        "overall_sample_size": total_scored,
        "overall_neutral": total_neutral,
        "pending_count": len(record["pending"]),
        "breakdown": breakdown,
        "theme_breakdown": theme_breakdown,
        "confidence_breakdown": confidence_breakdown,
        "horizon_breakdown": horizon_breakdown,
        "recent_resolved": record["recent_resolved"],
        "streaks": record["streak_by_position"],
        "simulated_pl": _build_simulated_pl_summary(record),
        "accuracy_since_improvement": _build_accuracy_since_improvement(record),
        "relative_accuracy_pct": (relative_correct / relative_scored * 100) if relative_scored else None,
        "relative_sample_size": relative_scored,
        "relative_breakdown": relative_breakdown,
        "relative_theme_breakdown": _bucketed_breakdown(record.get("summary_relative_by_theme", {}), "theme"),
        "relative_backfill": record.get("relative_backfill"),
        "guarded_breakdown": _guarded_breakdown(record),
        "subscore_breakdown": subscore_breakdown,
        "model_breakdown": _bucketed_breakdown(record.get("summary_by_model", {}), "model"),
        "low_reliability_themes": low_reliability_themes(record),
        "relative_rescore": record.get("relative_rescore"),
        "interim_breakdown": interim_breakdown(record),
        "score_band_breakdown": score_band_breakdown(record),
        "score_band_high": SCORE_BAND_HIGH,
        "interim_after_days": INTERIM_AFTER_DAYS,
        "interim_window_days": INTERIM_WINDOW_DAYS,
        "recent_theme_breakdown": recent_theme_breakdown(record),
        "recent_window_days": RECENT_WINDOW_DAYS,
        "pick": pick_breakdown(record),
        "vs_market": all_calls_vs_market(record),
    }


def get_streak(accuracy_summary: dict | None, group: str, symbol: str, purchase_date: str | None = None) -> dict | None:
    """特定の銘柄（ポジション）の現在の連続的中/連続不的中を取得する。データが無ければNone。"""
    if not accuracy_summary:
        return None
    return accuracy_summary.get("streaks", {}).get(build_key(group, symbol, purchase_date))
