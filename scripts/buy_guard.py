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
"""

HOT_1M_PCT = 20.0
FALLING_OFF_HIGH_PCT = -30.0

WEAK_NEWS_SCORE = 20

REASON_LABELS = {
    "hot": "急騰の直後",
    "falling": "急落の途中",
    "short": "短期の買い候補",
    "member": "業種の代表銘柄の買い候補",
    "weak_news": "ニュースの裏付けが弱い買い候補",
}

_REASON_NOTES = {
    "short": "短期（1〜3か月）を見込んだ買い候補",
    "member": "業種の代表銘柄の買い候補",
    "weak_news": "ニュースの観点のスコアが{news:+d}と低い買い候補",
}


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


def apply_buy_guard(results: list[dict], group: str | None = None) -> int:
    """当てはまる買い候補を様子見に下げる（in-place）。下げた件数を返す。

    理由は株価の動き（急騰・急落）を先に見て、無ければ判定の中身（短期・業種の代表銘柄・ニュース）を見る。

    暗号資産は値動きの幅が株と違い、この集計にも入れていないため対象にしない。
    すでに下げた結果にもう一度かけても変わらない（分析に失敗して前回の判定を埋めた後にもかけるため）。
    """
    count = 0
    for r in results:
        if r.get("recommendation") != "買い候補" or r.get("market") == "暗号資産":
            continue
        found = guard_reason(r.get("price_stats")) or judgment_reason(r, group)
        if not found:
            continue
        key, text = found
        score = r.get("score")
        r["guard"] = {"reason": key, "ai_recommendation": "買い候補"}
        r["recommendation"] = "様子見"
        r["guard_note"] = (
            f"{text}のため、様子見として表示しています（AIの判定: 買い候補"
            + (f" {score:+d}" if isinstance(score, int) else "")
            + "）。過去の判定では、このような買い候補はその後の成績（指数との比較）が悪かったためです。"
        )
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
