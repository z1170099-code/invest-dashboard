"""急騰の直後と急落の途中に出た「買い候補」を、表示上「様子見」に下げる（2026-11-25 追加）。

8/12〜11/24 の判定4千件余りを、判定後の株価と突き合わせて調べた結果による。暗号資産を除く買い候補で、
10営業日後に値上がりしていた割合は次のとおりだった。

- 判定前の1か月で+20%を超えて上がっていた銘柄（130件）: 23%（10月は17%）
- 52週高値から30%以上下がっていた銘柄（41件）: 15%
- それ以外（約1,200件）: 約45%

AIの判定そのもの（ai_recommendation）は残し、track_record では通常の的中率とは別に
（summary_guarded）答え合わせする。この決まりが本当に効いているかを後で確かめるため。

2026-12-05 に、次の3つを足した。10/20〜11/21 の判定のうち、判定から14日後の途中経過がある買い候補1,030件を
指数比で採点した結果による（全体は46%・指数との差の平均−0.6%）。

- 短期（1〜3か月）を見込んだ買い候補（161件）: 26%・−2.2%（中長期は50%・−0.3%）
- 業種の代表銘柄（sector_member）の買い候補（516件）: 39%・−1.0%。スコアを上げても良くならない
  （+10台37%・+20台43%・+30台38%）。注目テーマ58%・ウォッチリスト62%と比べて低い
- ニュースの観点のスコアが20未満の買い候補（124件）: 22%・−1.9%（20以上は47%）。
  3観点のうち、その後の指数比の値動きといちばん連動していたのがニュース（相関0.13。値動き0.06、マクロ0.02）

3つを除いた残りの買い候補（428件）は59%・+0.1%。

2026-12-07 に「値動きの荒い銘柄」を足した（ユーザーの「もっと買い候補の的中率をあげてほしい」）。8/12〜11/23 の
買い候補（暗号資産・投資信託を除く）を、判定前の株価から計算した特徴と、判定から10・20営業日後の指数比で
突き合わせたところ、いちばんはっきり分かれたのが直近60営業日の値動きの荒さ（1日の騰落率の標準偏差を年率に
直したもの）だった。上の5つの決まりで残る買い候補（10営業日後962件・20営業日後838件）では次のとおり。

- 年率35%以上（220件・212件）: 10営業日後 24%・指数との差の平均−3.8%、20営業日後 24%・−7.2%
- 年率35%未満（742件・626件）: 10営業日後 64%・+2.1%、20営業日後 58%・+1.7%
  （決まりの後の全体は 55%・+0.7%、20営業日後 49%・−0.5%）

期間で分けても（決まりをかける前の買い候補全部、10営業日後）、35%以上は 8/12〜10/19 が22%（35%未満は60%）、
10/20〜11/9 が24%（69%）、11/10〜 が33%（52%）で、どの期間も低かった。ただし 11/10〜 は指数との差の平均では
ほとんど差が無かった（−0.6% と +0.3%）。決まりの後では日本株28%（35%未満68%）・米国株21%（59%）、
注目テーマ26%（62%）・ウォッチリスト14%（86%）で、スコアの高い低いでも変わらなかった。値動きの荒い株ほど
その後の成績が悪いことは、長い期間の研究でも知られている（低ボラティリティ効果。Ang ほか 2006、Baker ほか 2011）。
11/10〜 の弱まりがこの時期だけのものかは、様子見に下げた分の答え合わせ（summary_guarded の volatile）で確かめる。

ほかの決まりと区別して効き目を確かめられるよう、理由はほかの5つに当てはまらないときだけ付ける。AIへの
注意書き（prompt_caution）には入れない。AIの判定を変えずに、決まりだけで下げた分を答え合わせするため。

2026-12-16 に、業種の代表銘柄（sector_member）と業種別ETF（sector）の「売り候補」も様子見に下げるようにした
（apply_sell_guard。ユーザーの「分野別の成績やかい候補を向上させて」から、ユーザーが選んだ）。git の履歴にある
12/2 までの判定を、判定から10営業日後の指数比で採点すると（指数より1%以上下がれば当たり）次のとおりだった。

- 業種の代表銘柄の売り候補（884件）: 48%・指数との差の平均±0.0%。10/20〜11/9 が43%、11/10〜11/23 が54%、
  11/24〜 が44%で、どの時期もくじ引きと同じくらい。20営業日後も47%（174件）
- 業種別ETFの売り候補（141件）: 40%。11/10〜 は29%・25%と下がっていた
- 注目テーマ・ウォッチリストの売り候補: 62〜67%

10/17〜12/2 の判定で試算すると、売り候補の当たりは52%（1,289件）→62%（408件）になる。ただし上がったのは主に
10/20〜11/9 の判定の分で、11/10〜11/23 は52%→55%、11/24〜 は43%→49%だった。当たらない判定を見せないための
決まりで、AIの判定が良くなるわけではない。売り候補は1日約40件から約5〜9件に減る。買い候補と同じく、AIの判定
（売り候補）のまま記録し、summary_guarded の member_sell・sector_sell で別に答え合わせする。

2026-12-17 から、上の決まりで残った買い候補のうち、直近3か月の値動きが年率30%未満で、AIのスコアが26以下のものに
「厳選」の印を付ける（mark_picks。ユーザーの「買い候補の的中率を80%ほどまで頑張ってほしい」から、ユーザーが選んだ）。
買い候補はそのままで、印を付けたものの的中率を track_record の summary_pick で別に数える。業種別ETFを除いた
12/2 までの買い候補では、10営業日後の指数比で87%（182件）、同じ銘柄を14日に1回だけ数えると78%（46件・23銘柄）、
20営業日後は86%だった。ただし 11/24〜 の判定は62%（8件）で、10〜11月の急落の時期に値動きのおだやかな株が
指数より強かったことによるところが大きい。12/15 に日本株の点数の重みを変えたので、スコアの区切りがこれからも
同じように効くかは分からない。1か月ほど、印を付けた分の当たりを見てから次を決める。

2026-12-17 から、注目テーマ・ウォッチリスト・優待・高配当の売り候補のうち、52週高値から30%以内（高値に近い）の
銘柄の売り候補も様子見に下げる（apply_sell_guard の near_high_sell。ユーザーの「売り候補の的中率も上げてほしい」
から、ユーザーが選んだ）。8/12〜12/2 のこれらの売り候補を、10営業日後の指数比で採点すると次のとおりだった
（同じ銘柄は14日に1回だけ数えた件数）。

- 52週高値から30%以内: 44%（50件）。指数が上げた10日・横ばいの10日・下げた10日のどれでも39〜44%
  （毎日数えると43%・188件）。外れたのはトヨタ・日本たばこ・第一三共・ロッキード・P&G など値動きのおだやかな株
- 52週高値から30%以上下: 66%（56件）。ただし指数が上げた10日では39%で、当たりの多くは相場全体が下げたことによる
- 全体: 54%（94件）

買い候補の「急落の途中」と対になる形で、高値に近い（強い）株の売り候補は外れやすく、高値から大きく下がった
（弱い）株の買い候補も外れやすい。52週高値に近い株はその後も強い傾向があることは、長い期間の研究でも知られている
（George・Hwang 2004）。業種の代表銘柄の売り候補では、高値に近いかどうかで差が無かった（54%と54%）。

2026-12-17 から、業種別ETF（sector）の買い候補もすべて様子見に下げる（sector_buy。ユーザーの「分野別の成績も
上げてほしい」から、ユーザーが選んだ）。これで業種別ETFは買い候補も売り候補も様子見になり、業種全体の強さを
スコアの並び順で見る物差しになる。10/25〜12/2 の業種別ETFの買い候補は、10営業日後の指数比で57%（220件・20本）、
同じETFを14日に1回だけ数えると48%（33件）で、10/20〜11/9 の70%から 11/10〜 56%、11/24〜 39%と下がっていた。
分野ごとの成績はETFが1日1件ずつ入るので、ETFの行が多くを占めていた。条件で分ける案（値動きの荒いETFだけ下げる）は、
ETFの値動きそのものでも荒い3分の1が指数を上回ったのは37%（ほかは62%）だったが、指数が上げた10日では逆
（45%と32%）で、相場の向きに賭けるのと同じだったため入れなかった。
"""

HOT_1M_PCT = 20.0
FALLING_OFF_HIGH_PCT = -30.0
VOLATILE_60D_ANNUAL_PCT = 35.0

WEAK_NEWS_SCORE = 20

REASON_LABELS = {
    "hot": "急騰の直後",
    "falling": "急落の途中",
    "short": "短期の買い候補",
    "member": "業種の代表銘柄の買い候補",
    "weak_news": "ニュースの裏付けが弱い買い候補",
    "volatile": "値動きの荒い銘柄",
    "sector_buy": "業種別ETFの買い候補",
    "member_sell": "業種の代表銘柄の売り候補",
    "sector_sell": "業種別ETFの売り候補",
    "near_high_sell": "高値に近い銘柄の売り候補",
}

_REASON_NOTES = {
    "short": "短期（1〜3か月）を見込んだ買い候補",
    "member": "業種の代表銘柄の買い候補",
    "weak_news": "ニュースの観点のスコアが{news:+d}と低い買い候補",
}

# 売り候補を様子見に下げるグループと、その理由のキー（2026-12-16〜）
SELL_GUARD_GROUPS = {"sector_member": "member_sell", "sector": "sector_sell"}
# 52週高値からこの値より上（高値に近い）の銘柄の売り候補を様子見に下げるグループ（2026-12-17〜）
NEAR_HIGH_SELL_OFF_HIGH_PCT = -30.0
NEAR_HIGH_SELL_GROUPS = ("watchlist", "candidate", "yutai", "dividend")

# 「厳選」の印の条件（2026-12-17〜）。業種別ETF・業種の代表銘柄（買い候補はすべて様子見）・つみたて枠・保有銘柄は対象外
PICK_MAX_VOLATILITY_PCT = 30.0
PICK_MAX_SCORE = 26
PICK_GROUPS = ("watchlist", "candidate", "yutai", "dividend")


def guard_reason(price_stats: dict | None) -> tuple[str, str] | None:
    """(理由のキー, 説明) を返す。当てはまらなければNone。"""
    ps = price_stats or {}
    change_1m = ps.get("change_1m_pct")
    off_high = ps.get("off_52w_high_pct")
    if isinstance(change_1m, (int, float)) and change_1m > HOT_1M_PCT:
        return "hot", f"直近1か月で{change_1m:+.0f}%上がった急騰の直後"
    if isinstance(off_high, (int, float)) and off_high <= FALLING_OFF_HIGH_PCT:
        return "falling", f"52週高値から{off_high:.0f}%下がった急落の途中"
    return None


def judgment_reason(result: dict, group: str | None = None) -> tuple[str, str] | None:
    """判定の中身から決める理由（短期・業種の代表銘柄・ニュースの裏付けが弱い）。(キー, 説明) か None。"""
    if result.get("horizon") == "短期":
        return "short", _REASON_NOTES["short"]
    if group == "sector_member":
        return "member", _REASON_NOTES["member"]
    news = (result.get("subscores") or {}).get("news")
    if isinstance(news, (int, float)) and news < WEAK_NEWS_SCORE:
        return "weak_news", _REASON_NOTES["weak_news"].format(news=int(news))
    return None


def volatility_reason(price_stats: dict | None) -> tuple[str, str] | None:
    """直近60営業日の値動きが年率35%以上なら ("volatile", 説明)。当てはまらなければNone。"""
    vol = (price_stats or {}).get("volatility_60d_annual_pct")
    if isinstance(vol, (int, float)) and vol >= VOLATILE_60D_ANNUAL_PCT:
        return "volatile", f"直近3か月の値動きの荒さが年率{vol:.0f}%と大きい銘柄"
    return None


def apply_buy_guard(results: list[dict], group: str | None = None) -> int:
    """当てはまる買い候補を様子見に下げる（in-place）。下げた件数を返す。

    業種別ETF（group "sector"）はすべて sector_buy（2026-12-17〜）。それ以外は、株価の動き（急騰・急落）を先に見て、
    無ければ判定の中身（短期・業種の代表銘柄・ニュース）、最後に値動きの荒さを見る。

    暗号資産は値動きの幅が株と違い、この集計にも入れていないため対象にしない。
    すでに下げた結果にもう一度かけても変わらない（分析に失敗して前回の判定を埋めた後にもかけるため）。
    """
    count = 0
    for r in results:
        if r.get("recommendation") != "買い候補" or r.get("market") == "暗号資産":
            continue
        why = "このような買い候補はその後の成績（指数との比較）が悪かったためです。"
        if group == "sector":
            found = ("sector_buy", REASON_LABELS["sector_buy"])
            why = "業種別ETFの買い候補が指数を上回った割合は半分ほどで、当てにならなかったためです。業種の強さはスコアの並び順で見てください。"
        else:
            found = (
                guard_reason(r.get("price_stats")) or judgment_reason(r, group) or volatility_reason(r.get("price_stats"))
            )
        if not found:
            continue
        key, text = found
        score = r.get("score")
        r["guard"] = {"reason": key, "ai_recommendation": "買い候補"}
        r["recommendation"] = "様子見"
        r["guard_note"] = (
            f"{text}のため、様子見として表示しています（AIの判定: 買い候補"
            + (f" {score:+d}" if isinstance(score, int) else "")
            + f"）。過去の判定では、{why}"
        )
        count += 1
    return count


def sell_guard_reason(result: dict, group: str | None = None) -> tuple[str, str, str] | None:
    """売り候補を様子見に下げる理由。(キー, 説明, 過去の成績の一文) か None。

    業種の代表銘柄・業種別ETFはすべて（2026-12-16〜）。注目テーマ・ウォッチリスト・優待・高配当は、
    52週高値から30%以内の銘柄だけ（2026-12-17〜）。保有銘柄の売却検討・つみたて枠は対象外。
    """
    reason = SELL_GUARD_GROUPS.get(group or "")
    if reason:
        return reason, REASON_LABELS[reason], "このような売り候補が指数より下がった割合は半分ほどで、当てにならなかったためです。"
    off_high = (result.get("price_stats") or {}).get("off_52w_high_pct")
    if group in NEAR_HIGH_SELL_GROUPS and isinstance(off_high, (int, float)) and off_high > NEAR_HIGH_SELL_OFF_HIGH_PCT:
        return (
            "near_high_sell",
            f"52週高値から{off_high:.0f}%と高値に近い銘柄の売り候補",
            "高値に近い銘柄の売り候補が指数より下がった割合は4割ほどで、外れのほうが多かったためです。",
        )
    return None


def apply_sell_guard(results: list[dict], group: str | None = None) -> int:
    """当てはまる売り候補を様子見に下げる（in-place、2026-12-16〜）。下げた件数を返す。理由は sell_guard_reason。

    すでに下げた結果にもう一度かけても変わらない。
    """
    count = 0
    for r in results:
        if r.get("recommendation") != "売り候補" or r.get("market") == "暗号資産":
            continue
        found = sell_guard_reason(r, group)
        if not found:
            continue
        reason, text, why = found
        score = r.get("score")
        r["guard"] = {"reason": reason, "ai_recommendation": "売り候補"}
        r["recommendation"] = "様子見"
        r["guard_note"] = (
            f"{text}のため、様子見として表示しています（AIの判定: 売り候補"
            + (f" {score:+d}" if isinstance(score, int) else "")
            + f"）。過去の判定では、{why}"
        )
        count += 1
    return count


def is_pick(result: dict) -> bool:
    """様子見に下げられずに残った買い候補が「厳選」の条件に合うか（値動きが年率30%未満・スコア26以下）。"""
    if result.get("recommendation") != "買い候補" or result.get("market") == "暗号資産":
        return False
    vol = (result.get("price_stats") or {}).get("volatility_60d_annual_pct")
    score = result.get("score")
    return (
        isinstance(vol, (int, float)) and vol < PICK_MAX_VOLATILITY_PCT
        and isinstance(score, int) and score <= PICK_MAX_SCORE
    )


def mark_picks(results: list[dict], group: str | None = None, low_themes: dict | None = None) -> int:
    """条件に合う買い候補に pick=True を付ける（in-place、2026-12-17〜）。付けた件数を返す。

    様子見に下げる決まり（apply_buy_guard）の後にかける。的中率の低い分野（low_themes）の買い候補は、
    ページで様子見として表示されるので付けない。もう一度かけると付け直す（前回の判定を埋めた後にもかけるため）。
    """
    count = 0
    for r in results:
        r.pop("pick", None)
        if group not in PICK_GROUPS or r.get("theme") in (low_themes or {}) or not is_pick(r):
            continue
        r["pick"] = True
        count += 1
    return count


def prompt_caution(price_stats: dict | None, market: str | None) -> str:
    """AIへの注意書き。当てはまらない銘柄・暗号資産では空文字。"""
    if market == "暗号資産":
        return ""
    found = guard_reason(price_stats)
    if not found:
        return ""
    key, text = found
    if key == "hot":
        detail = (
            "過去の判定を検証したところ、1か月で+20%を超えて上がった直後の銘柄を「買い候補」とした判定は、"
            "10営業日後に値上がりしていたのが約2割にとどまりました。"
            "勢いが強いことだけを理由に買い候補にせず、さらに上がる具体的な根拠があるかを慎重に判断してください。"
        )
    else:
        detail = (
            "過去の判定を検証したところ、52週高値から30%以上下がった銘柄を「買い候補」とした判定は、"
            "10営業日後に値上がりしていたのが約15%にとどまりました。"
            "割安に見えることだけを理由に買い候補にせず、下落が止まった具体的な根拠があるかを慎重に判断してください。"
        )
    return f"\n【注意（過去の判定の検証から）】\nこの銘柄は{text}です。{detail}\n"
