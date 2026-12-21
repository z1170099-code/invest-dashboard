"""Gemini APIを使って、価格データとニュースから銘柄ごとのスコア・推奨・理由を生成する。

注意: このスクリプトが生成する内容はAIによる自動分析であり、投資助言ではない。
生成されるレポートには必ず免責事項を表示すること（generate_report.py側で対応）。
"""

import datetime as dt
import json
import logging
import os
import time

from google import genai
from google.genai import types

import alt_ai
from benchmarks import BENCHMARK_BY_MARKET, benchmark_name
from buy_guard import REASON_LABELS, prompt_caution
from history import build_key
from track_record import HIGH_CONFIDENCE_ABS_SCORE, MIN_STREAK_FOR_PROMPT, get_streak

logger = logging.getLogger(__name__)

# 2026-11-02に、更新を1日1回に減らしたうえで上位のflashを使うようにした。ただしflashの無料枠は
# 1日20回ほどしかなく（2026-11-02の実行で確認）、全約150銘柄には使えない。そこで、実際にお金が
# かかっている保有銘柄と、自分で選んだウォッチリスト（合わせて約15銘柄）だけflashで分析し、
# ほかはflash-liteで分析する。flashが上限や混雑で使えないときも、その銘柄はflash-liteで分析する。
# 最新版を指す gemini-flash-latest（3.8）は無料枠では混雑（503）で毎回断られた（11/04〜11/06）ため、
# 2026-11-06に、応答が安定していた gemini-3.5-flash（中身は3.6）に変えた。
DEFAULT_MODEL = "gemini-3.5-flash"
FALLBACK_MODEL = "gemini-flash-lite-latest"
# 1回の問い合わせを待つ上限（ミリ秒）。上位モデルでも2分ほどで返るが、応答が返らないまま
# 5時間待ち続けて実行が打ち切られたことがある（11/06）ため、4分で失敗とみなす。
_REQUEST_TIMEOUT_MS = 240_000
PREMIUM_GROUPS = {"holding", "watchlist"}
# この実行中に使えなくなったモデル（1日の上限に達した・モデルが見つからない）。_generate_jsonが追加する。
_exhausted_models: set[str] = set()

# Gemini への問い合わせを始める時刻の最短の間隔（秒）。無料枠は1分あたり15回までなので、15回/分になる4.0秒より
# 少し余裕を持たせた 4.5秒（13回/分）にしている。以前は「返事が返ってから5秒待つ」作りで、返事を待つ2〜3秒ぶん
# 余計に待っていた（1銘柄約7.5秒）。始めた時刻から数えれば、返事を待つ間も間隔に含められる（2026-12-22〜）。
# 12/21 の実行では1分あたりの上限に当たった回は0回だった。上限に当たる日が続くなら、5.0 に戻す。
_MIN_REQUEST_INTERVAL_SEC = 4.5
_last_request_start = 0.0


def _wait_for_request_slot() -> None:
    """前の問い合わせを始めてから _MIN_REQUEST_INTERVAL_SEC 秒たつまで待ち、今回の開始時刻を控える。

    アプリBのAIは問い合わせの間隔を alt_ai の中で空けるため、ここでは待たない。
    """
    global _last_request_start
    if not use_alt_ai():
        wait = _last_request_start + _MIN_REQUEST_INTERVAL_SEC - time.monotonic()
        if wait > 0:
            time.sleep(wait)
    _last_request_start = time.monotonic()


def use_alt_ai() -> bool:
    """比較用のアプリB（main_b.py）では、Gemini の代わりに別の会社のAI（alt_ai.py）で分析する（2026-12-09〜）。"""
    return alt_ai.provider() is not None


def _fallback_model() -> str:
    # アプリBでは Gemini の予備のモデルは使わない。予備は alt_ai が選んだ2番目の無料モデル。
    return alt_ai.fallback_model() if use_alt_ai() else FALLBACK_MODEL


def model_for_group(group: str) -> str:
    if use_alt_ai():
        return alt_ai.model_name()
    """グループに使うモデル。環境変数GEMINI_MODELがあれば全グループでそれを使う。"""
    if os.environ.get("GEMINI_MODEL"):
        return os.environ["GEMINI_MODEL"]
    return DEFAULT_MODEL if group in PREMIUM_GROUPS else FALLBACK_MODEL
# 低めに設定し、際どいスコアの銘柄で日によって判定が無意味にブレるのを抑える。
_TEMPERATURE = 0.2
# 的中率をプロンプトに含める最低件数。少数件でのブレを過大評価しないための閾値。
_MIN_SAMPLE_FOR_PROMPT = 5

_SYSTEM_INSTRUCTION = """\
あなたは個人投資家向けの情報整理アシスタントです。
与えられた株価の変化率、関連ニュースの見出し、そして世界情勢・マクロ経済ニュースから、
その銘柄について「参考情報としてのスコア・注目度」を整理してください。
特に、世界情勢・マクロ経済ニュースがその銘柄にプラス/マイナスどちらに働きそうかを
判断材料の一つとして重視してください。

判断の期間（horizon）について:
- 判定ごとに、その判定が「どの期間の値動きを見込んだものか」をhorizonで指定してください。
  - 「中長期」: 半年〜1年以上かけて実現が見込まれる判定。業績の成長・構造的なテーマ・
    6ヶ月/1年の騰落率に表れる中長期トレンドなど、時間をかけて効いてくる根拠に基づくもの。
  - 「短期」: 1〜3ヶ月程度で値動きが見込まれる判定。決算・イベント・直近のニュース・
    1週間〜1ヶ月の値動きなど、近いうちに効いてくる根拠に基づくもの。
- 中長期と短期で見通しが食い違う場合（例: 短期的には下げそうだが中長期では有望）は、
  より根拠が強い方の期間を選び、もう一方の見通しはreasoningやrisksで触れてください。
- 中長期の判定では、数日〜数週間の値動きだけを理由に中長期のトレンドと矛盾する判断を
  しないでください。短期の判定では、直近の材料やモメンタムを根拠にしてかまいませんが、
  下の「高スコアの注意」は同じく守ってください。
- 「様子見」の場合も、どちらの期間で見て様子見なのかをhorizonで指定してください。

スコアの付け方:
- |スコア|60以上の「確信度が高い」判定は、中長期トレンド・ニュース内容・マクロ経済動向のうち
  複数の独立した根拠が同じ方向を示している場合に限定してください。直近の値上がり/値下がりの
  勢いが強いという理由だけで高いスコアを付けるのは避けてください（過去の実績上、確信度が
  高い判定ほど的中率が低いという逆転現象が確認されており、モメンタムへの過信が一因と
  考えられます）。
- ただしこれは「安易に極端な高スコアを付けない」という注意であり、「様子見を多用すべき」
  という意味ではありません。「様子見」は、上昇材料と下降材料が本当に拮抗していて
  方向性を見出せない場合に限定してください。
- スコアは3つの観点に分けて、subscoresにそれぞれ-100〜100で付けてください。最終スコアと
  判定（買い候補/様子見/売り候補）は、この3つからプログラムが計算します。
  - trend: 株価の動き（中長期トレンド、指数比、直近の勢い）が上昇・下落のどちらを示しているか
  - news: その銘柄・業種に固有のニュースや業績材料が追い風か逆風か
  - macro: 世界情勢・金利・為替などのマクロ環境が追い風か逆風か
  3つは互いに独立に採点し、材料の強さの違いがそのまま点数の差に表れるようにしてください。
  材料がほぼ無い観点は0付近、はっきりした材料があれば±50以上も使ってください。
  ほかの銘柄と同じような値に揃える必要はありません。
- 騰落率に「指数比」（ベンチマーク指数との比較値）が付記されている場合、それも判断に
  活用してください。たとえば1ヶ月で-5%でも指数比が-1%程度なら「市場全体の地合いが悪い
  中での平均的な動き」であり、銘柄固有の悪材料とは言えません。逆に指数比が-8%のように
  大きく市場を下回っている場合は、銘柄固有の弱さを示す材料として重視してください。

厳守事項:
- あなたの出力は投資助言ではなく、あくまで個人が判断材料として参考にするための情報整理です。
- 断定的な将来予測（「必ず上がる」等）はせず、根拠となる事実（価格の動き・ニュース内容・世界情勢）に基づいて説明してください。
- 出力は指定されたJSON形式のみとし、それ以外の文章（前置き・コードブロック記号など）は一切含めないでください。
- reflectionフィールドには、前回分析がある場合のみ、前回の判断がその後の値動きと照らして
  妥当だったかを簡潔に振り返って記入してください。前回分析がない場合（初回分析）は空文字のままにしてください。
- 前回分析がある場合、その振り返りは記録するだけで終わらせず、今回の判断そのものに反映させてください。
  振り返りと今回の判断が矛盾しないようにすること（例: 前回の判断が外れていたと振り返りながら、
  今回も同じ理由で同じ判断を繰り返すのは避ける）。
- 【あなたの過去の判定的中率】が示されている場合は、その傾向も踏まえてスコアや確信度の付け方を調整してください。
"""

_RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "subscores": {
            "type": "object",
            "properties": {
                "trend": {"type": "integer", "description": "株価の動き（-100〜100）"},
                "news": {"type": "integer", "description": "銘柄・業種固有のニュース・業績材料（-100〜100）"},
                "macro": {"type": "integer", "description": "マクロ環境・世界情勢（-100〜100）"},
            },
            "required": ["trend", "news", "macro"],
        },
        "horizon": {
            "type": "string",
            "enum": ["中長期", "短期"],
            "description": "判定が見込む期間。中長期=半年〜1年以上、短期=1〜3ヶ月程度",
        },
        "reasoning": {
            "type": "string",
            "description": "2〜3文の日本語での説明",
        },
        "key_factors": {
            "type": "array",
            "items": {"type": "string"},
            "description": "判断の根拠となった要因の短い箇条書き（2〜4個）",
        },
        "risks": {
            "type": "string",
            "description": "注意すべきリスクを1文で",
        },
        "reflection": {
            "type": "string",
            "description": "前回分析からの振り返り（初回分析の場合は空文字）",
        },
    },
    "required": ["subscores", "horizon", "reasoning", "key_factors", "risks"],
}

# 最終スコア＝3観点の加重平均。1つの点数を直接付けさせると+25や+42のような決まった値に
# 集まってしまうため、観点ごとに採点させて合成し、銘柄ごとの差が出るようにしている。
_SUBSCORE_WEIGHTS = {"trend": 0.4, "news": 0.3, "macro": 0.3}
# 日本株（業種別ETFを含む）の重み（2026-12-15〜、ユーザーの指定で点数の付け方を見直した）。
# 11月の日本株の買い候補・売り候補（約2,100件、判定から約2週間後の指数比）では、3観点とその後の値動きの
# 相関が 値動き−0.08・ニュース−0.01・マクロ−0.13 と、値動きとマクロの点が高いほどむしろ指数に負けていた
# （米国株は+0.17・+0.18・+0.14 で、点が高いほど勝っていた）。そこで日本株だけ、値動きとマクロを軽くし、
# いちばん害の少なかったニュースを重くした。同じデータで計算し直すと、スコア40以上の買い候補が指数に勝った
# 割合は18%→35%（35件→79件）。買い候補全体の当たり（約35%）は変わらないため、魔法の直し方ではない。
_SUBSCORE_WEIGHTS_BY_MARKET = {"JP": {"trend": 0.25, "news": 0.55, "macro": 0.2}}
# 判定の境目。スコアと判定の食い違い（例: -22なのに様子見）が起きないよう、プログラムで決める。
_RECOMMENDATION_THRESHOLD = 15


def _recommendation_for(score: int) -> str:
    if score >= _RECOMMENDATION_THRESHOLD:
        return "買い候補"
    if score <= -_RECOMMENDATION_THRESHOLD:
        return "売り候補"
    return "様子見"


def combine_subscores(subscores: dict, market: str | None = None) -> tuple[int, str]:
    """3観点のサブスコアから、最終スコアと判定（買い候補/様子見/売り候補）を計算する。"""
    weights = _SUBSCORE_WEIGHTS_BY_MARKET.get(market or "", _SUBSCORE_WEIGHTS)
    total = 0.0
    for key, weight in weights.items():
        value = subscores.get(key, 0)
        value = value if isinstance(value, (int, float)) else 0
        total += max(-100, min(100, value)) * weight
    score = int(round(total))
    return score, _recommendation_for(score)


def _build_reflection_section(previous: dict | None, latest_close) -> str:
    """前回の分析結果と、その後の実際の値動きをプロンプト用に整形する。前回分析がなければ空文字。"""
    if not previous:
        return ""

    def fmt_close(value):
        return value if isinstance(value, (int, float)) else "データなし"

    prev_close = previous.get("latest_close")
    change_note = "データなし"
    if isinstance(prev_close, (int, float)) and isinstance(latest_close, (int, float)) and prev_close:
        change_note = f"{(latest_close / prev_close - 1) * 100:+.2f}%"

    score_line = f"（スコア {previous['score']:+d}）" if isinstance(previous.get("score"), int) else ""
    guard_label = REASON_LABELS.get(previous.get("guard_reason"))
    if guard_label:
        score_line += f"（{guard_label}だったため、ダッシュボードでは様子見として表示）"

    return f"""
【前回の分析（{previous.get('date', '不明')}）】
前回の判断: {previous.get('recommendation', '不明')}{score_line}
前回の理由: {previous.get('reasoning', '（記録なし）')}
前回終値: {fmt_close(prev_close)} → 今回終値: {fmt_close(latest_close)}（変化率: {change_note}）

上記の前回判断が、その後の実際の値動きと照らして妥当だったかをreflectionフィールドに簡潔に記入してください。
さらに重要な点として、この振り返りは記録するだけでなく、今回のスコア・推奨・理由の判断そのものに
反映させてください。例えば前回の判断が結果的に外れていた場合、同じ考え方をそのまま繰り返さず、
何が読み違いだったのか（重視しすぎた材料、軽視していたリスクなど）を踏まえて今回は判断を調整すること。
前回の判断が結果的に妥当だった場合は、その判断の根拠となった考え方を今回も引き続き重視してよい。
ただし、上記の「前回終値→今回終値」の変化はあくまで短期の値動きです。中長期トレンド
（3ヶ月・6ヶ月・1年騰落率）に変化が無いにもかかわらず、この短期的な値動きだけを理由に
判断を反転させることのないよう注意してください。
"""


def _describe_trend(accuracy_pct: float) -> str:
    if accuracy_pct < 35:
        return "偶然（五分五分）よりも明確に悪い結果であり、判断の根拠を根本的に見直す必要があります。"
    if accuracy_pct < 50:
        return "外れやすい傾向があるため、判断の重み付けを見直してください。"
    if accuracy_pct >= 70:
        return "的中しやすい傾向があるため、この判断軸は引き続き重視してよいです。"
    return "的中率は平均的です。"


def _describe_streak(streak: dict | None) -> str | None:
    """特定銘柄の連続的中/連続不的中を説明する1行を作る。件数が足りなければNone。"""
    if not streak or streak["count"] < MIN_STREAK_FOR_PROMPT:
        return None

    if streak["outcome"] == "incorrect":
        return (
            f"- この銘柄は直近{streak['count']}回連続で判定が外れています。"
            "同じ理由付けをそのまま繰り返さず、判断の根拠を根本的に見直してください。"
        )
    return (
        f"- この銘柄は直近{streak['count']}回連続で判定が的中しています。"
        "この判断の考え方は引き続き重視してよいです。"
    )


def _build_accuracy_section(
    accuracy_summary: dict | None,
    relevant: set[str],
    theme: str | None = None,
    streak: dict | None = None,
) -> str:
    """過去の的中率を、判定タイプ別・確信度別・テーマ別・銘柄別の傾向としてプロンプト用に整形する。

    十分な件数（_MIN_SAMPLE_FOR_PROMPT件以上）が確定している内訳のみを対象にする。
    少数件だけでAIが自分の傾向を過大評価しないようにするため。
    """
    if not accuracy_summary:
        return ""

    lines = []

    # 指数比（同じ期間の日経平均・S&P500と比べて上か下か）の検証が十分にあれば、そちらを伝える（2026-11-25〜）。
    # 値上がりしたかどうかだけで数えると、相場全体が下げた時期は銘柄選びが良くても買い候補が
    # まとめて「外れ」になり、AIが買い判定を必要以上にためらうようになるため。
    use_relative = any(
        b["recommendation"] in relevant and b["sample_size"] >= _MIN_SAMPLE_FOR_PROMPT
        for b in accuracy_summary.get("relative_breakdown", [])
    )
    rec_rows = accuracy_summary.get("relative_breakdown" if use_relative else "breakdown", [])
    for b in rec_rows:
        if b["recommendation"] in relevant and b["sample_size"] >= _MIN_SAMPLE_FOR_PROMPT:
            lines.append(
                f"- {b['recommendation']}: 過去{b['sample_size']}件中{b['correct']}件が的中"
                f"（的中率{b['accuracy_pct']:.0f}%）。{_describe_trend(b['accuracy_pct'])}"
            )

    # 確信度別・期間別は値上がり・値下がりでしか数えていないため、指数比で伝えるときは混ぜない。
    confidence_breakdown = [] if use_relative else accuracy_summary.get("confidence_breakdown", [])
    horizon_breakdown = [] if use_relative else accuracy_summary.get("horizon_breakdown", [])

    confidence_rows = {}
    for c in confidence_breakdown:
        if c["sample_size"] < _MIN_SAMPLE_FOR_PROMPT:
            continue
        confidence_rows[c["confidence"]] = c
        label = (
            f"確信度が高い判定（|スコア|{HIGH_CONFIDENCE_ABS_SCORE}以上）"
            if c["confidence"] == "high"
            else "通常の確信度の判定"
        )
        lines.append(
            f"- {label}: 過去{c['sample_size']}件中{c['correct']}件が的中"
            f"（的中率{c['accuracy_pct']:.0f}%）。{_describe_trend(c['accuracy_pct'])}"
        )

    for h in horizon_breakdown:
        if h["sample_size"] >= _MIN_SAMPLE_FOR_PROMPT:
            lines.append(
                f"- 期間「{h['horizon']}」の判定: 過去{h['sample_size']}件中{h['correct']}件が的中"
                f"（的中率{h['accuracy_pct']:.0f}%）。{_describe_trend(h['accuracy_pct'])}"
            )

    high_row = confidence_rows.get("high")
    normal_row = confidence_rows.get("normal")
    if (
        high_row
        and normal_row
        and high_row["accuracy_pct"] is not None
        and normal_row["accuracy_pct"] is not None
        and high_row["accuracy_pct"] < normal_row["accuracy_pct"]
    ):
        lines.append(
            "- 警告: 確信度が高い判定の的中率（"
            f"{high_row['accuracy_pct']:.0f}%）が、通常の確信度の判定（{normal_row['accuracy_pct']:.0f}%）"
            "より低くなっています。確信度スコアが実際の正しさを反映できていないということです。"
            "直近の値動きの勢いが強いというだけの理由で高いスコアを付けるのは避け、"
            "根拠が弱い場合は無理に高いスコアを付けないでください。"
        )

    # テーマ別は、直近の判定だけで数えた成績を伝える（2026-12-02〜）。全期間の累計だと、半導体のように
    # 急落の直前の買い候補がまとめて外れた分野を、戻り始めてからも避け続けてしまうため。
    if theme:
        window = accuracy_summary.get("recent_window_days")
        theme_row = next(
            (t for t in accuracy_summary.get("recent_theme_breakdown", [])
             if t["theme"] == theme and t["sample_size"] >= _MIN_SAMPLE_FOR_PROMPT),
            None,
        )
        if theme_row:
            split = _describe_sector_split(theme_row, relevant)
            lines.append(
                f"- この銘柄のテーマ「{theme}」: 直近{window}日に出した判定{theme_row['sample_size']}件中"
                f"{theme_row['correct']}件が的中（的中率{theme_row['accuracy_pct']:.0f}%。まだ答え合わせ前の判定は"
                "途中成績で数えています）。"
                + ("同じ業種の指数・ETF（業種全体）と比べた内訳は次のとおりです。\n" + split if split
                   else _describe_trend(theme_row["accuracy_pct"]))
            )

    streak_line = _describe_streak(streak)
    if streak_line:
        lines.append(streak_line)

    interim_block = _build_interim_block(accuracy_summary, relevant)
    if not lines and not interim_block:
        return ""

    if use_relative:
        basis = (
            "短期の判定は30日後、中長期の判定は180日後の値動きを、同じ期間の指数（日本株はTOPIX、米国株はS&P500）と"
            "比べて採点。買い候補は指数より上がれば的中、売り候補・売却検討は指数より下がれば的中。差が±1%以内は除く"
        )
    else:
        basis = "短期の判定は30日後、中長期の判定は180日後の値動きとの一致率、±1%以内の判定なしは除く"
    past_block = f"\n【あなたの過去の判定的中率と傾向（{basis}）】\n" + "\n".join(lines) + "\n" if lines else ""
    return f"""{past_block}{interim_block}
上記の傾向を踏まえて、外れやすいと分かっている判定タイプ・確信度帯・テーマ・銘柄については
判断の重み付けを見直すなど精度を上げる工夫をしてください。的中しやすい部分は、
その判断軸を引き続き重視してよいです。
"""


def _describe_sector_split(theme_row: dict, relevant: set[str]) -> str | None:
    """分野の成績を、判定の種類ごとに業種全体の動きの分と業種の中での銘柄選びの分に分けて伝える文（2026-12-02〜）。

    2026年10月の半導体株の買い候補は、指数比では外れたが業種の中では当たっていた。指数比の的中率だけを伝えると、
    AIは銘柄選びの考え方まで捨ててしまうため、外れの原因がどちらにあるかを添える。件数が足りる行が無ければNone。
    """
    lines = []
    for r in theme_row.get("sector_by_recommendation") or []:
        rec = r["recommendation"]
        timing, selection, pct = r.get("avg_timing_pct"), r.get("avg_selection_pct"), r.get("accuracy_pct")
        if rec not in relevant or r["sample_size"] < _MIN_SAMPLE_FOR_PROMPT or None in (timing, selection, pct):
            continue
        bullish = rec == "買い候補"
        total = timing + selection
        text = (
            f"  - {rec}{r['sample_size']}件: 業種全体より{'上がった' if bullish else '下がった'}のは{r['correct']}件（{pct:.0f}%）。"
            f"判定の向きにそった指数との差は平均{total:+.1f}%で、うち業種全体の動きの分が{timing:+.1f}%、"
            f"銘柄選びの分が{selection:+.1f}%です。"
        )
        against = "業種全体の下げ" if bullish else "業種全体の上げ"
        if total < 0 and pct >= 50 and timing < 0:
            text += (
                f"外れの主な原因は銘柄選びではなく{against}です。業種の中での銘柄の選び方は保ち、業種全体がこの先も"
                "指数より強いか弱いかの見立て（【この銘柄の業種全体の今の状況】）を見直してください。"
            )
        elif total < 0 and timing >= 0:
            text += (
                "業種全体の向きは合っていたのに、業種の中での銘柄選びで外れています。"
                "同じ業種のほかの銘柄と比べて、この銘柄を選ぶ理由が十分かを見直してください。"
            )
        elif total < 0:
            text += "業種全体の向きも、業種の中での銘柄選びも外れています。判断の根拠を根本的に見直してください。"
        elif pct < 50 and timing > 0:
            text += (
                "指数に勝てたのは業種全体の上げのおかげで、業種の中では弱い銘柄を選んでいます。" if bullish else
                "売りの向きが当たったのは業種全体の下げのおかげで、この業種のほかの銘柄ほどは下がっていません。"
            )
        else:
            text += "業種全体の向きも銘柄選びも合っています。この考え方は引き続き重視してよいです。"
        lines.append(text)
    return "\n".join(lines) if lines else None


def _build_theme_situation_section(situation: dict | None, market: str) -> str:
    """業種全体の今の値動きの段階と業種のニュース（2026-12-02〜、market_signals.sector_situation）。無ければ空文字。

    業種全体が急落した時期は、業種の中で強い銘柄を選んでも指数に負ける。値動きの段階と、ニュースに出ている
    原因（一時的な出来事か、続きやすい変化か）から、業種全体の向きを見立てさせる。
    """
    if not situation:
        return ""
    index = benchmark_name(BENCHMARK_BY_MARKET.get(market)) or "指数"
    parts = []
    for period, label in (("1w", "1週間"), ("1m", "1か月"), ("3m", "3か月")):
        value = (situation.get("changes") or {}).get(period)
        if value is None:
            continue
        relative = (situation.get("relative") or {}).get(period)
        parts.append(f"{label} {value:+.1f}%" + (f"（{index}比 {relative:+.1f}%）" if relative is not None else ""))
    lines = ["- 騰落率: " + "・".join(parts)] if parts else []

    def md(date_str: str | None) -> str:
        return f"{int(date_str[5:7])}/{int(date_str[8:10])}" if date_str else "?"

    drawdown, rebound, from_peak = situation.get("drawdown_pct"), situation.get("rebound_pct"), situation.get("from_peak_pct")
    if drawdown is not None and drawdown <= -5 and rebound is not None and from_peak is not None:
        lines.append(
            f"- 直近3か月の高値（{md(situation.get('peak_date'))}）から安値（{md(situation.get('low_date'))}）まで"
            f"{drawdown:.1f}%下げ、安値から{rebound:+.1f}%戻っています（高値まではまだ{from_peak:+.1f}%）"
        )
    elif from_peak is not None:
        lines.append(f"- 直近3か月の高値（{md(situation.get('peak_date'))}）から{from_peak:+.1f}%の位置です")
    ma_parts = [
        f"{label}より{value:+.1f}%"
        for label, value in (("50日移動平均", situation.get("vs_ma50_pct")), ("200日移動平均", situation.get("vs_ma200_pct")))
        if value is not None
    ]
    if ma_parts:
        lines.append("- " + "・".join(ma_parts))
    news = situation.get("news") or []
    if news:
        lines.append("- 業種のニュース見出し:")
        lines += [f"  - {a['title']}（{a.get('source', '')}）" for a in news]
    if not lines:
        return ""
    body = "\n".join(lines)
    return f"""
【この銘柄の業種全体の今の状況（物差し: {situation.get('name', '業種の指数')}）】
{body}
業種全体の上げ下げは、銘柄の選び方が良くても判定の当たり外れを大きく左右します（業種全体の急落の時期には、
業種の中で強い銘柄を選んでも{index}に負けます）。業種全体がこの先も{index}より強いか弱いかを、上の値動きの段階と、
ニュースに出ている原因（一時的な出来事なのか、需要・業績・金利・規制など続きやすい変化なのか）から見立てて、
判定とその理由に入れてください。
"""


def _build_interim_block(accuracy_summary: dict, relevant: set[str]) -> str:
    """最近の判定の途中成績（判定から約10営業日の時点）。30日後の答え合わせを待たずに、相場の流れの変化を伝える。

    2026-11-16 以降の買い候補は途中の時点で指数に大きく負けていたが、答え合わせが30日後のため、
    AIには10月の判定の成績しか伝わっていなかった。その遅れを埋めるため（2026-12-02〜）。
    """
    rows = [
        b for b in accuracy_summary.get("interim_breakdown", [])
        if b["recommendation"] in relevant and b["sample_size"] >= _MIN_SAMPLE_FOR_PROMPT
    ]
    window = accuracy_summary.get("interim_window_days")
    after = accuracy_summary.get("interim_after_days")
    lines = []
    for b in rows:
        verb = "上回って" if b["recommendation"] == "買い候補" else "下回って"
        excess = f"、指数との差の平均{b['avg_excess_pct']:+.1f}%" if b.get("avg_excess_pct") is not None else ""
        lines.append(
            f"- 直近{window}日に出した{b['recommendation']}: {b['sample_size']}件中{b['correct']}件が指数を{verb}います"
            f"（的中率{b['accuracy_pct']:.0f}%{excess}）。{_describe_trend(b['accuracy_pct'])}"
        )
    if "買い候補" in relevant:
        lines += _build_score_band_lines(accuracy_summary)
    if not lines:
        return ""
    return (
        f"\n【最近の判定の途中経過（判定から{after}日（約10営業日）たった時点の値動きを、同じ期間の指数"
        "（日本株はTOPIX、米国株はS&P500）と比べたもの。30日後の答え合わせより早く、いまの相場で判定が"
        "合っているかを示す）】\n" + "\n".join(lines) + "\n"
    )


# スコアの高い買い候補と低い買い候補の的中率がこれだけ離れたら、どちらが当たっているかを伝える（ポイント）
_SCORE_BAND_GAP_PCT = 5


def _build_score_band_lines(accuracy_summary: dict) -> list[str]:
    """買い候補をスコアの高い・低いに分けた途中成績の行（2026-12-18〜、track_record.score_band_breakdown）。

    指数比で採点するようになった 11/25 から、確信度別（|スコア|60以上）の的中率はプロンプトに入っていない。
    そもそも買い候補のスコアは60にほとんど届かないため、AIは自分の高いスコアが当たっているかを知らなかった。
    高いほうが外れているときだけ警告し、当たっているときはそのまま続けてよいと伝える（相場で入れ替わるため）。
    """
    rows = {b["high"]: b for b in accuracy_summary.get("score_band_breakdown", [])
            if b["sample_size"] >= _MIN_SAMPLE_FOR_PROMPT and b["accuracy_pct"] is not None}
    if len(rows) < 2:
        return []
    border = accuracy_summary.get("score_band_high", 25)
    window = accuracy_summary.get("interim_window_days")
    hi, lo = rows[True], rows[False]
    lines = []
    for b, label in ((hi, f"スコア+{border}以上"), (lo, f"スコア+{_RECOMMENDATION_THRESHOLD}〜+{border - 1}")):
        excess = f"、指数との差の平均{b['avg_excess_pct']:+.1f}%" if b.get("avg_excess_pct") is not None else ""
        lines.append(f"- 直近{window}日に出した{label}の買い候補（ダッシュボードで様子見に下げたものも含む）: "
                     f"{b['sample_size']}件中{b['correct']}件が指数を上回っています（的中率{b['accuracy_pct']:.0f}%{excess}）。")
    gap = hi["accuracy_pct"] - lo["accuracy_pct"]
    if gap <= -_SCORE_BAND_GAP_PCT:
        lines.append(
            f"- 警告: スコアの高い買い候補のほうが、低い買い候補より外れています（{hi['accuracy_pct']:.0f}%と"
            f"{lo['accuracy_pct']:.0f}%）。いまの相場では、高いスコアが当たりやすさを表せていません。"
            "3つの観点を高くするのは、それぞれに別の根拠があるときだけにしてください。株価がすでに上がったことと、"
            "上がった理由のニュースは同じ材料なので、それだけで値動きとニュースの両方を高くしないでください。"
        )
    elif gap >= _SCORE_BAND_GAP_PCT:
        lines.append(
            f"- スコアの高い買い候補のほうが当たっています（{hi['accuracy_pct']:.0f}%と{lo['accuracy_pct']:.0f}%）。"
            "点の高さと当たりやすさが合っているので、いまの付け方を続けてよいです。"
        )
    return lines


def _fmt_pct(value) -> str:
    return f"{value:+.2f}%" if isinstance(value, (int, float)) else "データなし"


def _format_price_section(price_stats: dict | None) -> str:
    """価格統計をプロンプト用のテキストに整形する。

    1週間〜1年の騰落率には、可能ならベンチマーク比（attach_relative_performanceで
    付加された値）も併記する。個別銘柄の値動きが「市場全体と一緒に動いただけ」なのか
    「銘柄固有の動き」なのかをAIが区別しやすくするため。
    """
    if price_stats is None:
        return "株価データは取得できませんでした。"

    benchmark_symbol = price_stats.get("benchmark_symbol")

    def fmt_period(key: str, label: str) -> str:
        value = price_stats.get(key)
        text = _fmt_pct(value)
        relative = price_stats.get(f"{key}_relative")
        if isinstance(relative, (int, float)) and benchmark_symbol:
            text += f"（{benchmark_name(benchmark_symbol)}比 {relative:+.2f}%）"
        return f"{label}: {text}\n"

    if price_stats.get("price_basis") == "open":
        latest_line = (f"今日の始値: {price_stats.get('latest_close')}（日本株は取引時間中のため、今日の始値を最新の値段として"
                       "使っています。前日比は前の営業日の終値→今日の始値）\n")
    else:
        latest_line = f"直近終値: {price_stats.get('latest_close')}\n"
    return (
        latest_line
        + f"前日比: {_fmt_pct(price_stats.get('change_1d_pct'))}\n"
        + fmt_period("change_1w_pct", "1週間騰落率")
        + fmt_period("change_1m_pct", "1ヶ月騰落率")
        + fmt_period("change_3m_pct", "3ヶ月騰落率")
        + fmt_period("change_6m_pct", "6ヶ月騰落率")
        + fmt_period("change_1y_pct", "1年騰落率")
        + f"直近20日ボラティリティ: {_fmt_pct(price_stats.get('volatility_20d_pct'))}\n"
        f"52週高値からの乖離: {_fmt_pct(price_stats.get('off_52w_high_pct'))}\n"
    )


def _build_fundamentals_section(fundamentals: dict | None, today: dt.date | None = None) -> str:
    """財務・バリュエーション指標と次回決算日をプロンプト用に整形する。データが無ければ空文字。"""
    if not fundamentals:
        return ""
    today = today or dt.date.today()

    def num(key, fmt):
        value = fundamentals.get(key)
        return fmt.format(value) if isinstance(value, (int, float)) else "データなし"

    def pct(key):
        value = fundamentals.get(key)
        return f"{value * 100:+.1f}%" if isinstance(value, (int, float)) else "データなし"

    lines = [
        f"PER（実績）: {num('trailingPE', '{:.1f}倍')} / PER（予想）: {num('forwardPE', '{:.1f}倍')} / PBR: {num('priceToBook', '{:.2f}倍')}",
        f"配当利回り（実績）: {pct('trailingAnnualDividendYield')} / 配当性向: {pct('payoutRatio')}",
        f"売上成長率（前年同期比）: {pct('revenueGrowth')} / 利益成長率: {pct('earningsGrowth')}",
        f"純利益率: {pct('profitMargins')} / ROE: {pct('returnOnEquity')}",
    ]
    if isinstance(fundamentals.get("recommendationMean"), (int, float)):
        count = fundamentals.get("numberOfAnalystOpinions")
        lines.append(
            f"アナリスト評価の平均: {fundamentals['recommendationMean']:.2f}（1=強い買い〜5=売り"
            + (f"、{int(count)}人" if isinstance(count, (int, float)) else "")
            + "）"
        )
    earnings = fundamentals.get("next_earnings_date")
    if earnings:
        try:
            days = (dt.date.fromisoformat(earnings) - today).days
            if 0 <= days <= 60:
                lines.append(f"次回決算発表予定: {earnings}（あと{days}日）")
        except ValueError:
            pass
    joined = "\n".join(lines)
    return f"""
【財務・バリュエーション】
{joined}
※ データ提供元の値で、株式分割の直後などに誤った値が混じることがあります。極端な値（予想PERが1倍台など）は参考程度にしてください。
PERやPBRは同じ業種の水準と比べて割高・割安を判断し、成長率や利益率は業績の勢いとしてnewsの採点に反映してください。
決算発表が近い銘柄は、決算の内容次第で株価が大きく動きやすい点も考慮してください。
"""


def _build_dividend_section(dividend: dict | None) -> str:
    """高配当株リストの銘柄に、配当の方針と判定の観点を添える。リストの銘柄でなければ空文字。"""
    if not dividend:
        return ""
    return f"""
【高配当株】
この銘柄は、配当を受け取りながら長く持つ候補として登録しています。配当の方針: {dividend.get("policy", "不明")}
配当利回りだけで判定せず、配当を続けられるか（配当性向が高すぎないか・業績や本業の利益が落ちていないか・
方針が守られそうか）と、株価そのものが指数に負けずにいられるかを踏まえて判定してください。
利回りが急に高くなっている場合は、株価の下落によるものではないかも確かめてください。
"""


def _build_yutai_section(yutai: dict | None) -> str:
    """株主優待銘柄の優待内容と権利確定月をプロンプト用に整形する。優待情報がなければ空文字。"""
    if not yutai:
        return ""
    months = "・".join(f"{m}月" for m in yutai.get("months") or [])
    return f"""
【株主優待】
内容: {yutai.get("content", "")}
必要株数: {yutai.get("shares", 100)}株 / 権利確定月: {months}末
株主優待のある銘柄は、権利確定月に向けて優待目当ての買いで株価が上がりやすく、
権利落ち日（権利確定日の前営業日）の後に下がりやすい傾向があります。この傾向も踏まえつつ、
優待の有無ではなく株価そのものの上昇が見込めるかを中心に判定してください。
"""


def build_sector_peer_table(
    tickers: list[dict], price_stats_by_symbol: dict[str, dict | None], key: str = "sector", market: str | None = None
) -> str:
    """業種別ETF（key="tsumitate"ならつみたて投資枠の指数）全体の騰落率を1つの比較表にする。

    1本ずつ判定するAIに、ほかの業種・指数との比較材料を渡すため。market を指定すると、その市場の
    ETFだけで表を作る（日本のTOPIX-17業種と米国の11業種を混ぜて比べないため）。
    """
    rows = []
    for t in tickers:
        if not t.get(key):
            continue
        if market and t.get("market", "JP") != market:
            continue
        ps = price_stats_by_symbol.get(t["symbol"]) or {}
        rows.append(
            f"- {t['name']}: 1ヶ月 {_fmt_pct(ps.get('change_1m_pct'))} / 3ヶ月 {_fmt_pct(ps.get('change_3m_pct'))}"
            f" / 6ヶ月 {_fmt_pct(ps.get('change_6m_pct'))} / 1年 {_fmt_pct(ps.get('change_1y_pct'))}"
        )
    return "\n".join(rows)


def _build_sector_section(sector: str | None, peer_table: str | None = None, market: str = "JP") -> str:
    """業種別ETFの場合に、個別企業ではなく業種全体として判定するよう指示する。業種でなければ空文字。"""
    if not sector:
        return ""
    universe = "米国のS&P500採用企業" if market == "US" else "東証上場企業"
    section = f"""
【業種別ETF】
この銘柄は、{universe}のうち「{sector}」業種全体の値動きに連動するETFです。
特定の1社の材料ではなく、業種全体の業績・需要・金利や為替などのマクロ環境への感応度をもとに、
この業種が他の業種と比べて強そうか弱そうかという観点で判定してください。
"""
    if peer_table:
        section += f"""
【全業種の騰落率（比較用）】
{peer_table}
この表とマクロ環境から見て、この業種がほかの業種より相対的に強いか弱いかを判定の中心にしてください。
全業種がほぼ同じスコアになると比較の意味がなくなるため、相対的に強い業種ほど高く、弱い業種ほど低い
スコアにして、業種間の差をはっきりつけてください。
"""
    return section


def _build_tsumitate_section(tsumitate: dict | None, peer_table: str | None = None) -> str:
    """NISAで積み立てる指数の場合に、長期積立の前提で判定するよう指示する。該当しなければ空文字。

    金のようにつみたて投資枠の対象外で、成長投資枠でなら積み立てられるものは nisa_frame に
    "成長投資枠" を指定する。株式の指数とは性質が違うため、その前提も伝える。
    nav_fund があるものは、ETFで代用せずその投資信託の基準価額（円建て）を使っている。
    """
    if not tsumitate:
        return ""
    funds = "、".join(tsumitate.get("example_funds") or [])
    frame = tsumitate.get("nisa_frame") or "つみたて投資枠"
    nav_fund = tsumitate.get("nav_fund")
    if nav_fund:
        what = f"""この銘柄は「{tsumitate.get("index", "")}」に連動する投資信託「{nav_fund}」で、
NISAの{frame}で毎月一定額、10年以上積み立てる場合の判断材料として使います。値動きはこのファンドの基準価額
（円建て）です。"""
    else:
        what = f"""この銘柄は「{tsumitate.get("index", "")}」に連動するETFで、同じ値動きを目指す投資信託{f"（例: {funds}）" if funds else ""}を
NISAの{frame}で毎月一定額、10年以上積み立てる場合の判断材料として使います。値動きはこのETFで代用しています。"""
    section = f"""
【NISA{frame}】
{what}
数日〜数週間の値動きよりも、この指数の中長期の見通し（構成国・企業の成長性、分散の効き方、割高・割安感、
為替や金利の影響）を中心に判定し、horizonは原則「中長期」にしてください。
"""
    if frame != "つみたて投資枠":
        section += """これはつみたて投資枠の対象外で、成長投資枠の積立設定で買う前提です。株式と違って配当や利益の成長は
ありません。実質金利・ドル円・インフレ・地政学リスクへの反応や、株式と値動きが異なることによる分散の効果を
中心に判定してください。
"""
    if peer_table:
        section += f"""
【NISAで積み立てる主な指数の騰落率（比較用）】
{peer_table}
この表とマクロ環境から見て、この指数がほかの指数より長期の積立先として相対的に有利そうか不利そうかを
判定の中心にし、指数間でスコアの差をはっきりつけてください。
"""
    return section


def _build_prompt(
    ticker: dict,
    price_stats: dict | None,
    news: list[dict],
    macro_news: list[dict] | None = None,
    previous: dict | None = None,
    accuracy_summary: dict | None = None,
    streak: dict | None = None,
) -> str:
    name = ticker["name"]
    symbol = ticker["symbol"]
    market = ticker.get("market", "")
    theme = ticker.get("theme")

    price_section = _format_price_section(price_stats)

    if news:
        news_section = "\n".join(f"- {a['title']}（{a.get('source', '')}）" for a in news)
    else:
        news_section = "関連ニュースは見つかりませんでした。"

    if macro_news:
        macro_section = "\n".join(f"- {a['title']}（{a.get('source', '')}）" for a in macro_news)
    else:
        macro_section = "特筆すべき世界情勢・マクロ経済ニュースはありません。"

    theme_line = f"\n注目テーマ: {theme}\n" if theme else ""
    theme_line += _build_fundamentals_section((price_stats or {}).get("fundamentals"))
    theme_line += _build_yutai_section(ticker.get("yutai"))
    theme_line += _build_dividend_section(ticker.get("dividend"))
    theme_line += _build_sector_section(ticker.get("sector"), ticker.get("sector_peers"), ticker.get("market", "JP"))
    theme_line += _build_theme_situation_section(ticker.get("theme_situation"), market)
    theme_line += _build_tsumitate_section(ticker.get("tsumitate"), ticker.get("tsumitate_peers"))
    theme_line += prompt_caution(price_stats, market)
    reflection_section = _build_reflection_section(
        previous, price_stats.get("latest_close") if price_stats else None
    )
    accuracy_section = _build_accuracy_section(accuracy_summary, {"買い候補", "売り候補"}, theme, streak)

    return f"""\
銘柄: {name}（{symbol}, {market}）
{theme_line}
【株価データ】
{price_section}

【関連ニュース見出し】
{news_section}

【世界情勢・マクロ経済ニュース】
{macro_section}
{reflection_section}
{accuracy_section}

上記をもとに、指定されたJSONスキーマに従って分析結果を出力してください。
"""


_HOLDING_SYSTEM_INSTRUCTION = """\
あなたは個人投資家向けの情報整理アシスタントです。
ユーザーが既に保有している銘柄について、購入価格・購入日からの含み損益、保有期間、
株価の動き、関連ニュース、世界情勢・マクロ経済ニュースを踏まえて、
「保有を続けるべきか、売却を検討すべきか」の参考情報を整理してください。

判断にあたって考慮してほしい観点（すべてを機械的に当てはめるのではなく、総合的に判断すること）:
- 含み益が出ている場合、その利益を確定させる材料（過熱感、悪材料の出現など）があるか
- 含み損が出ている場合、損切りすべき悪材料があるか、それとも一時的な下落で保有継続が妥当か
- 保有期間の長さ（短期急騰・急落なのか、長期でじっくり保有してきたものか）
- 世界情勢・マクロ経済ニュースが今後の見通しにプラス/マイナスどちらに働きそうか
- 銘柄自体の3ヶ月・6ヶ月・1年騰落率などの中長期トレンド（前日比・1週間といった
  短期の値動きは参考情報にとどめ、中長期トレンドを主たる判断根拠にすること。
  数日単位の含み損益の変化だけを理由に判断を変えないよう注意する）

厳守事項:
- あなたの出力は投資助言ではなく、あくまで個人が判断材料として参考にするための情報整理です。
- 断定的な将来予測はせず、根拠となる事実に基づいて説明してください。
- 出力は指定されたJSON形式のみとし、それ以外の文章は一切含めないでください。
- reflectionフィールドには、前回分析がある場合のみ、前回の判断がその後の値動きと照らして
  妥当だったかを簡潔に振り返って記入してください。前回分析がない場合（初回分析）は空文字のままにしてください。
- 前回分析がある場合、その振り返りは記録するだけで終わらせず、今回の判断そのものに反映させてください。
  振り返りと今回の判断が矛盾しないようにすること（例: 前回の判断が外れていたと振り返りながら、
  今回も同じ理由で同じ判断を繰り返すのは避ける）。
- 【あなたの過去の判定的中率】が示されている場合は、その傾向も踏まえて判断の確信度を調整してください。
"""

_HOLDING_RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "recommendation": {
            "type": "string",
            "enum": ["売却検討", "保有継続"],
        },
        "reasoning": {
            "type": "string",
            "description": "含み損益・保有期間・ニュースを踏まえた2〜3文の日本語での説明",
        },
        "key_factors": {
            "type": "array",
            "items": {"type": "string"},
            "description": "判断の根拠となった要因の短い箇条書き（2〜4個）",
        },
        "risks": {
            "type": "string",
            "description": "保有継続・売却それぞれの場合に注意すべき点を1文で",
        },
        "reflection": {
            "type": "string",
            "description": "前回分析からの振り返り（初回分析の場合は空文字）",
        },
    },
    "required": ["recommendation", "reasoning", "key_factors", "risks"],
}


# portfolio.yaml で account（証券会社の口座）を書いていない保有銘柄は、最初に使っていたPayPay証券とみなす。
DEFAULT_ACCOUNT = "PayPay証券"


def holding_account(holding: dict) -> str:
    return holding.get("account") or DEFAULT_ACCOUNT


def profit_taking_applies(profit_taking: dict | None, holding: dict) -> bool:
    """利確優先モードがこの保有銘柄に適用されるか。対象口座の指定が無ければ全保有銘柄に適用する。"""
    if not profit_taking:
        return False
    accounts = profit_taking.get("accounts")
    return not accounts or holding_account(holding) in accounts


def active_profit_taking(sell_policy: dict | None, today: dt.date | None = None) -> dict | None:
    """利確優先モードが有効なら {"until": 期限日(str), "days_left": 残り日数, "accounts": 対象口座} を返す。無効ならNone。

    accounts は sell_policy.yaml の profit_taking_accounts（無ければNone＝全口座が対象）。
    profit_taking: true で期限（profit_taking_until）を書かなければ、期限なしで有効
    （until・days_left は None）。2026-12-20 のユーザーの指示で 12/31 の期限を撤廃した。
    """
    policy = sell_policy or {}
    until_str = policy.get("profit_taking_until")
    if not until_str:
        if policy.get("profit_taking") is not True:
            return None
        result = {"until": None, "days_left": None}
        if policy.get("profit_taking_accounts"):
            result["accounts"] = list(policy["profit_taking_accounts"])
        return result
    try:
        until = dt.date.fromisoformat(str(until_str))
    except ValueError:
        logger.warning("sell_policy.yamlのprofit_taking_untilが日付として読めません: %s", until_str)
        return None
    today = today or dt.date.today()
    if today > until:
        return None
    result = {"until": until.isoformat(), "days_left": (until - today).days}
    accounts = (sell_policy or {}).get("profit_taking_accounts")
    if accounts:
        result["accounts"] = list(accounts)
    return result


def _build_profit_taking_section(profit_taking: dict | None, gain_loss_pct) -> str:
    if not profit_taking:
        return ""
    until = profit_taking.get("until")
    days_left = profit_taking.get("days_left")
    if until:
        heading = f"【ユーザーの売却方針（{until}まで・利確優先、残り{days_left}日）】"
        by_when = f"{until}までに"
        horizon = "期限までの残り期間で"
        recover = "期限までに"
    else:
        heading = "【ユーザーの売却方針（利確優先・期限なし）】"
        by_when = ""
        horizon = "今後1か月程度で"
        recover = "今後1か月程度で"

    if isinstance(gain_loss_pct, (int, float)) and gain_loss_pct > 0:
        return f"""
{heading}
ユーザーは{by_when}含み益が出ている銘柄をなるべく利益確定したいと考えています。
この銘柄は現在、購入価格から{gain_loss_pct:+.2f}%の含み益です。
今後の値下がりが見込まれる材料（中長期トレンドの鈍化、指数比での弱さ、悪材料のニュース、
52週高値からの反落、直近の下落基調など）が一つでもあれば「売却検討」としてください。
「保有継続」とするのは、{horizon}さらに上昇が続くと考えられる明確な根拠が
ある場合に限ってください。その場合も、含み益が消えるリスクをrisksに必ず記載してください。
この方針は通常の「中長期トレンドを主たる根拠にする」という判断軸より優先してください。
"""
    return f"""
{heading}
ユーザーは{by_when}含み益のある銘柄を優先的に利益確定したいと考えています。
この銘柄は現在含み益が出ていないため、利確の対象ではありません。通常どおり判断し、
{recover}含み益に転じる見込みがあるかどうかも理由に含めてください。
"""


def _build_sell_once_section(rule: dict | None, gain_loss_pct, today: dt.date | None = None) -> str:
    """sell_once（期限までに1回だけ売る）の保有銘柄に、AIへ判定の問いかけを渡す。

    2026-11-16 のユーザーの指示で、含み益があっても「期限までにさらに値上がりが見込める」なら売らない。
    「売却検討」は、期限までにこれ以上の値上がりが見込めないと判断した場合だけにする。
    """
    if not rule:
        return ""
    today = today or dt.date.today()
    deadline = None
    if rule.get("deadline"):
        try:
            deadline = dt.date.fromisoformat(str(rule["deadline"]))
        except ValueError:
            deadline = None

    if deadline and today <= deadline:
        period = f"{deadline.isoformat()}まで（残り{(deadline - today).days}日）"
    elif deadline:
        period = f"今後1か月程度（売却期限の{deadline.isoformat()}は過ぎています）"
    else:
        period = "今後1か月程度"

    if not (isinstance(gain_loss_pct, (int, float)) and gain_loss_pct > 0):
        return f"""
【ユーザーの売却方針（1回だけ売る・損切りはしない）】
ユーザーはこの銘柄を、利益が出ているときに1回だけ売る予定です。損切りはしません。
現在は含み益が出ていないので、売却の対象ではありません。通常どおり判断し、
{period}に含み益に転じる見込みがあるかどうかも理由に含めてください。
"""
    return f"""
【ユーザーの売却方針（1回だけ売る・損切りはしない）】
ユーザーはこの銘柄を、利益が出ているときに1回だけ売る予定です。
現在は購入価格から{gain_loss_pct:+.2f}%の含み益です。
含み益があっても、{period}にさらに値上がりが見込めるなら、売らずに待ちます。
判定の問いは「{period}に、今の水準からさらに上昇すると見込めるか」です。
- 見込めない（横ばい、または値下がりが想定される）と判断した場合だけ「売却検討」としてください。
- 上昇が見込めると判断した場合は「保有継続」とし、その根拠を理由に書いてください。
直近の値動きが鈍いことだけ、悪材料が一つあることだけで「売却検討」にはしないでください。
上昇・下落それぞれの材料を比べたうえで、{period}の見通しとして判断してください。
理由には、{period}の見通しをどう考えたかを必ず書いてください。
この方針は、利確優先の方針や通常の「中長期トレンドを主たる根拠にする」という判断軸より優先してください。
"""


def _compute_holding_stats(holding: dict, price_stats: dict | None) -> dict:
    purchase_price = holding.get("purchase_price")
    purchase_date_str = holding.get("purchase_date")
    latest_close = price_stats.get("latest_close") if price_stats else None

    gain_loss_pct = None
    if isinstance(purchase_price, (int, float)) and purchase_price and isinstance(
        latest_close, (int, float)
    ):
        gain_loss_pct = (latest_close / purchase_price - 1) * 100

    holding_days = None
    if purchase_date_str:
        try:
            purchase_date = dt.date.fromisoformat(str(purchase_date_str))
            holding_days = (dt.date.today() - purchase_date).days
        except ValueError:
            holding_days = None

    # 投資信託は units（口数）を書く。基準価額は1万口あたりなので、評価額は 口数×基準価額÷1万。
    market_value_jpy = None
    units = holding.get("units")
    if isinstance(units, (int, float)) and isinstance(latest_close, (int, float)):
        market_value_jpy = units * latest_close / 10000

    return {
        "purchase_price": purchase_price,
        "purchase_date": purchase_date_str,
        "latest_close": latest_close,
        "gain_loss_pct": gain_loss_pct,
        "holding_days": holding_days,
        "market_value_jpy": market_value_jpy,
    }


def _build_holding_prompt(
    holding: dict,
    price_stats: dict | None,
    news: list[dict],
    macro_news: list[dict] | None,
    holding_stats: dict,
    previous: dict | None = None,
    accuracy_summary: dict | None = None,
    streak: dict | None = None,
    profit_taking: dict | None = None,
) -> str:
    name = holding["name"]
    symbol = holding["symbol"]
    market = holding.get("market", "")
    theme = holding.get("theme")

    price_section = _format_price_section(price_stats)
    # 的中率フィードバック（売却検討は外れやすい等）より後ろに置き、ユーザーの方針を優先させる。
    # sell_once の銘柄は「期限までにさらに上がるか」で判定させ、利確優先（値下がり材料が一つでもあれば
    # 売却検討）の指示は渡さない。
    if holding.get("sell_once"):
        profit_taking_section = _build_sell_once_section(holding["sell_once"], holding_stats.get("gain_loss_pct"))
    else:
        profit_taking_section = _build_profit_taking_section(profit_taking, holding_stats.get("gain_loss_pct"))

    purchase_price = holding_stats["purchase_price"]
    holding_section = (
        f"購入日: {holding_stats['purchase_date'] or '不明'}\n"
        f"購入価格: {purchase_price if purchase_price is not None else '不明（未登録）'}\n"
        f"保有日数: {holding_stats['holding_days'] if holding_stats['holding_days'] is not None else '不明'}日\n"
        f"購入価格からの含み損益: {_fmt_pct(holding_stats['gain_loss_pct'])}\n"
    )
    if holding.get("units"):
        holding_section += (
            f"保有口数: {holding['units']:,}口（投資信託。価格は1万口あたりの基準価額で、"
            "注文した日の夕方に決まる値段で売買される）\n"
        )

    if news:
        news_section = "\n".join(f"- {a['title']}（{a.get('source', '')}）" for a in news)
    else:
        news_section = "関連ニュースは見つかりませんでした。"

    if macro_news:
        macro_section = "\n".join(f"- {a['title']}（{a.get('source', '')}）" for a in macro_news)
    else:
        macro_section = "特筆すべき世界情勢・マクロ経済ニュースはありません。"

    reflection_section = _build_reflection_section(previous, holding_stats.get("latest_close"))
    accuracy_section = _build_accuracy_section(accuracy_summary, {"売却検討"}, theme, streak)

    return f"""\
銘柄: {name}（{symbol}, {market}）

【保有状況】
{holding_section}

【株価データ】
{price_section}
{_build_fundamentals_section((price_stats or {}).get("fundamentals"))}{_build_theme_situation_section(holding.get("theme_situation"), market)}
【関連ニュース見出し】
{news_section}

【世界情勢・マクロ経済ニュース】
{macro_section}
{reflection_section}
{accuracy_section}
{profit_taking_section}

上記をもとに、指定されたJSONスキーマに従って「保有継続」か「売却検討」かの分析結果を出力してください。
"""


def analyze_holding(
    client: genai.Client,
    holding: dict,
    price_stats: dict | None,
    news: list[dict],
    macro_news: list[dict] | None = None,
    model: str | None = None,
    previous: dict | None = None,
    accuracy_summary: dict | None = None,
    streak: dict | None = None,
    profit_taking: dict | None = None,
) -> dict:
    """1つの保有銘柄を分析し、結果の辞書を返す。失敗した場合は分析失敗を示す辞書を返す。"""
    model = model or os.environ.get("GEMINI_MODEL", DEFAULT_MODEL)
    holding_stats = _compute_holding_stats(holding, price_stats)
    prompt = _build_holding_prompt(
        holding,
        price_stats,
        news,
        macro_news,
        holding_stats,
        previous,
        accuracy_summary,
        streak,
        profit_taking,
    )

    generated = _generate_json(
        client, model, prompt, _HOLDING_SYSTEM_INSTRUCTION, _HOLDING_RESPONSE_SCHEMA, holding["symbol"]
    )
    if generated:
        data, used_model = generated
        return {
            **_base_fields(holding),
            **holding_stats,
            "price_stats": price_stats,
            "news": news,
            "analysis_failed": False,
            "reflection": "",
            "model": used_model,
            **data,
        }

    return {
        **_base_fields(holding),
        **holding_stats,
        "price_stats": price_stats,
        "news": news,
        "analysis_failed": True,
        "recommendation": "分析失敗",
        "reasoning": "AIによる分析中にエラーが発生したため、この銘柄の分析結果はありません。",
        "key_factors": [],
        "risks": "",
        "reflection": "",
    }


def analyze_all_holdings(
    holdings: list[dict],
    price_stats_by_symbol: dict[str, dict | None],
    news_by_symbol: dict[str, list[dict]],
    macro_news: list[dict] | None = None,
    history: dict | None = None,
    group: str = "holding",
    accuracy_summary: dict | None = None,
    profit_taking: dict | None = None,
) -> list[dict]:
    client = _get_client()
    results = []
    for holding in holdings:
        # 問い合わせの間隔は _wait_for_request_slot が、問い合わせを始める直前に空ける
        symbol = holding["symbol"]
        purchase_date = holding.get("purchase_date")
        previous = (history or {}).get(build_key(group, symbol, purchase_date))
        streak = get_streak(accuracy_summary, group, symbol, purchase_date)
        result = analyze_holding(
            client,
            holding,
            price_stats_by_symbol.get(symbol),
            news_by_symbol.get(symbol, []),
            macro_news,
            model=model_for_group(group),
            previous=previous,
            accuracy_summary=accuracy_summary,
            streak=streak,
            profit_taking=profit_taking if profit_taking_applies(profit_taking, holding) else None,
        )
        results.append(result)
    return results


def _is_daily_quota_error(exc: Exception) -> bool:
    """無料枠の「1日あたりの回数上限」に達したエラーか（1分あたりの上限とは区別する）。"""
    text = str(exc)
    return "429" in text and "PerDay" in text


def _is_model_missing_error(exc: Exception) -> bool:
    """指定したモデルが存在しない（呼べない）エラーか。"""
    text = str(exc)
    return "404" in text and "NOT_FOUND" in text


def _generate_json(
    client: genai.Client, model: str, prompt: str, system_instruction: str, schema: dict, symbol: str
) -> tuple[dict, str] | None:
    """Geminiに問い合わせてJSONの結果と使ったモデル名を返す。失敗したらNone。

    各モデル2回まで試し、ダメなら予備のモデル（FALLBACK_MODEL）でも試す。1日の上限に
    達したモデルは_exhausted_modelsに入れ、この実行の残りの銘柄では呼ばない（上限切れの
    モデルを毎回呼んでリトライ待ちを繰り返すと、実行時間が何十分も延びるため）。

    1本目のキーで、どのモデルも1日の上限に達して使えなくなったときだけ、2本目のキー
    （環境変数 GEMINI_API_KEY_2、別のプロジェクトで作ったもの）で同じ順に試す（2026-12-08〜）。
    上限はプロジェクトごとに数えられるため、同じプロジェクトのキーを入れても増えない。
    """
    models = list(dict.fromkeys([model, _fallback_model()]))
    result = _try_models(client, models, _exhausted_models, prompt, system_instruction, schema, symbol, "")
    if result is not None or not all(m in _exhausted_models for m in models):
        return result
    spare = _spare_client()
    if spare is None:
        return None
    return _try_models(spare, models, _spare_exhausted_models, prompt, system_instruction, schema, symbol, "（2本目のキー）")


def _try_models(
    client: genai.Client,
    models: list[str],
    exhausted: set[str],
    prompt: str,
    system_instruction: str,
    schema: dict,
    symbol: str,
    key_label: str,
) -> tuple[dict, str] | None:
    """1つのキーで、models を順に試す。使えなくなったモデルは exhausted に入れる。"""
    for current in models:
        if current in exhausted:
            continue
        # 予備のモデルは最後の砦なので、混雑（503）でも待ち時間を延ばしながら3回まで試す。
        attempts = 3 if current == _fallback_model() else 2
        for attempt in range(attempts):
            try:
                _wait_for_request_slot()
                response = client.models.generate_content(
                    model=current,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=system_instruction,
                        response_mime_type="application/json",
                        response_schema=schema,
                        temperature=_TEMPERATURE,
                    ),
                )
                return json.loads(response.text), current
            except Exception as exc:
                if _is_daily_quota_error(exc):
                    logger.warning("%s%s は1日の利用上限に達したため、以降の銘柄では使いません。", current, key_label)
                    exhausted.add(current)
                    break
                if _is_model_missing_error(exc):
                    # 名前の誤りや提供終了で、何度呼んでも結果は同じ。再試行の待ち時間で実行が
                    # 1時間以上延びたことがある（11/06）ため、すぐに使わないモデルとして扱う。
                    logger.error("%s%s が見つからないため、以降の銘柄では使いません: %s", current, key_label, exc)
                    exhausted.add(current)
                    break
                if current != _fallback_model() and "503" in str(exc):
                    # 混雑による一時的な失敗。再試行も1日の回数に数えられるため、すぐ予備のモデルに切り替える。
                    logger.warning("%s が混雑しているため、%s は予備のモデルで分析します。", current, symbol)
                    break
                logger.exception(
                    "AI分析に失敗しました（%s%s、試行%d回目）: %s", current, key_label, attempt + 1, symbol
                )
                time.sleep(8 * (attempt + 1))
    return None


# 2本目のキー（GEMINI_API_KEY_2）のクライアントと、そのキーで使えなくなったモデル。未設定なら使わない。
_spare_client_cache: list = []
_spare_exhausted_models: set[str] = set()


def _spare_client() -> genai.Client | None:
    if not _spare_client_cache:
        api_key = "" if use_alt_ai() else (os.environ.get("GEMINI_API_KEY_2") or "").strip()
        _spare_client_cache.append(_make_client(api_key) if api_key else None)
        if api_key:
            logger.info("1本目のキーが1日の上限に達したため、2本目のキーに切り替えます。")
    return _spare_client_cache[0]


def _get_client() -> genai.Client:
    name = alt_ai.provider()
    if name:
        api_key = alt_ai.api_key(name)
        if not api_key:
            raise RuntimeError(f"環境変数 {alt_ai.PROVIDERS[name]['key_env']} が設定されていません。GitHub Secretsを確認してください。")
        return alt_ai.AltAIClient(name, api_key)
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError(
            "環境変数 GEMINI_API_KEY が設定されていません。"
            ".env またはGitHub Secretsを確認してください。"
        )
    return _make_client(api_key)


def _make_client(api_key: str) -> genai.Client:
    # 問い合わせ先は v1beta に固定する。v1 には gemini-flash-lite-latest のような「-latest」の
    # 呼び名がなく、google-genai 3.0.0 で既定が v1 に変わったときに予備のモデルが全滅した（11/06）。
    return genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(api_version="v1beta", timeout=_REQUEST_TIMEOUT_MS),
    )


_PASSTHROUGH_FIELDS = (
    "theme", "risk_level", "nisa_growth_eligible", "amount_invested_jpy", "yutai", "dividend", "sector", "members", "account",
    "account_type", "tsumitate", "units", "sell_once",
)


def _base_fields(ticker: dict) -> dict:
    base = {
        "symbol": ticker["symbol"],
        "name": ticker["name"],
        "market": ticker.get("market", ""),
    }
    for field in _PASSTHROUGH_FIELDS:
        if field in ticker:
            base[field] = ticker[field]
    return base


def analyze_ticker(
    client: genai.Client,
    ticker: dict,
    price_stats: dict | None,
    news: list[dict],
    macro_news: list[dict] | None = None,
    model: str | None = None,
    previous: dict | None = None,
    accuracy_summary: dict | None = None,
    streak: dict | None = None,
) -> dict:
    """1銘柄を分析し、結果の辞書を返す。失敗した場合は分析失敗を示す辞書を返す。"""
    model = model or os.environ.get("GEMINI_MODEL", DEFAULT_MODEL)
    prompt = _build_prompt(ticker, price_stats, news, macro_news, previous, accuracy_summary, streak)

    generated = _generate_json(client, model, prompt, _SYSTEM_INSTRUCTION, _RESPONSE_SCHEMA, ticker["symbol"])
    if generated:
        data, used_model = generated
        data["score"], data["recommendation"] = combine_subscores(data.get("subscores") or {}, ticker.get("market"))
        return {
            **_base_fields(ticker),
            "price_stats": price_stats,
            "news": news,
            "analysis_failed": False,
            "reflection": "",
            "model": used_model,
            **data,
        }

    return {
        **_base_fields(ticker),
        "price_stats": price_stats,
        "news": news,
        "analysis_failed": True,
        "score": None,
        "recommendation": "分析失敗",
        "reasoning": "AIによる分析中にエラーが発生したため、この銘柄の分析結果はありません。",
        "key_factors": [],
        "risks": "",
        "reflection": "",
    }


def analyze_all(
    tickers: list[dict],
    price_stats_by_symbol: dict[str, dict | None],
    news_by_symbol: dict[str, list[dict]],
    macro_news: list[dict] | None = None,
    history: dict | None = None,
    group: str = "watchlist",
    accuracy_summary: dict | None = None,
) -> list[dict]:
    client = _get_client()
    results = []
    for ticker in tickers:
        # 問い合わせの間隔は _wait_for_request_slot が、問い合わせを始める直前に空ける
        symbol = ticker["symbol"]
        previous = (history or {}).get(build_key(group, symbol))
        streak = get_streak(accuracy_summary, group, symbol)
        result = analyze_ticker(
            client,
            ticker,
            price_stats_by_symbol.get(symbol),
            news_by_symbol.get(symbol, []),
            macro_news,
            model=model_for_group(group),
            previous=previous,
            accuracy_summary=accuracy_summary,
            streak=streak,
        )
        results.append(result)
    return results
