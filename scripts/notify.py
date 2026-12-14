"""AIの判定に重要な変化があったとき（新規の売却検討／強い買い候補）に、
メールでまとめて知らせるモジュール。

前回から状態が変わった銘柄だけを対象にする。同じ内容を毎日通知し続けると
煩わしいため、「すでにその状態だった」銘柄は対象外にする。
"""

import logging
import os
import smtplib
from email.mime.text import MIMEText

from history import build_key
from sell_once import describe as describe_sell_once
from trade_rules import describe as describe_trade_rules

logger = logging.getLogger(__name__)

_REPORT_URL = "https://z1170099-code.github.io/invest-dashboard/"
# 2026-12-14 にユーザーの指定で70から40に下げた（70以上はほとんど出ず、通知が届かなかったため）。
# なお、これまでの記録ではスコア40以上の買い候補は指数に負けることが多かった（README「通知の基準」参照）。
_STRONG_BUY_SCORE_THRESHOLD = 40


def find_newly_flagged_sell(portfolio_results: list[dict], history: dict, group: str = "holding") -> list[dict]:
    """前回は「売却検討」ではなかったが、今回新たに「売却検討」になった保有銘柄を返す。"""
    newly_flagged = []
    for r in portfolio_results:
        if r.get("recommendation") != "売却検討":
            continue
        key = build_key(group, r["symbol"], r.get("purchase_date"))
        previous = history.get(key)
        if previous is None or previous.get("recommendation") != "売却検討":
            newly_flagged.append(r)
    return newly_flagged


def find_newly_strong_buy(results: list[dict], history: dict, group: str) -> list[dict]:
    """前回はスコア{閾値}未満だったが、今回新たにスコア{閾値}以上の「買い候補」になった銘柄を返す。"""
    newly_strong = []
    for r in results:
        score = r.get("score")
        if r.get("recommendation") != "買い候補" or not isinstance(score, int):
            continue
        if score < _STRONG_BUY_SCORE_THRESHOLD:
            continue

        key = build_key(group, r["symbol"])
        previous = history.get(key)
        was_already_strong = (
            previous is not None
            and previous.get("recommendation") == "買い候補"
            and isinstance(previous.get("score"), int)
            and previous.get("score") >= _STRONG_BUY_SCORE_THRESHOLD
        )
        if not was_already_strong:
            newly_strong.append(r)
    return newly_strong


def _fmt_pct(value) -> str:
    return f"{value:+.2f}%" if isinstance(value, (int, float)) else "データなし"


def _build_sell_section(sell_alerts: list[dict]) -> str:
    lines = [f"■ 新たに「売却検討」と判断された保有銘柄（{len(sell_alerts)}件）", ""]
    for r in sell_alerts:
        lines.append(f"・{r.get('name')}（{r.get('symbol')}）")
        lines.append(f"  含み損益: {_fmt_pct(r.get('gain_loss_pct'))}")
        lines.append(f"  理由: {r.get('reasoning', '（記録なし）')}")
        lines.append("")
    return "\n".join(lines)


def _build_sell_once_section(sell_once_alerts: list[dict]) -> str:
    lines = [f"■ 売却の条件を満たした保有銘柄（{len(sell_once_alerts)}件・1回だけの合図）", ""]
    for r in sell_once_alerts:
        info = describe_sell_once(r.get("sell_once_state")) or {}
        lines.append(f"・{r.get('name')}（{r.get('symbol')}）")
        lines.append(f"  {info.get('message', '')}")
        if r.get("reasoning"):
            lines.append(f"  AIの見立て: {r['reasoning']}")
        lines.append("")
    return "\n".join(lines)


def _build_rule_section(rule_alerts: list[dict]) -> str:
    lines = [f"■ 売買の決まり（損切り・利確）に当たった保有銘柄（{len(rule_alerts)}件）", ""]
    for r in rule_alerts:
        info = describe_trade_rules(r.get("trade_rule_state"), r["symbol"]) or {}
        lines.append(f"・{r.get('name')}（{r.get('symbol')}）")
        for s in info.get("signals", []):
            if s["new"]:
                lines.append(f"  {s['message']}")
        lines.append("")
    return "\n".join(lines)


def _build_buy_section(buy_alerts: list[dict]) -> str:
    lines = [
        f"■ 新たにスコア{_STRONG_BUY_SCORE_THRESHOLD}以上の「買い候補」になった銘柄（{len(buy_alerts)}件）",
        "",
    ]
    for r in buy_alerts:
        score = r.get("score")
        score_display = f"{score:+d}" if isinstance(score, int) else "—"
        horizon = f" [{r['horizon']}]" if r.get("horizon") else ""
        lines.append(f"・{r.get('name')}（{r.get('symbol')}） スコア {score_display}{horizon}")
        lines.append(f"  理由: {r.get('reasoning', '（記録なし）')}")
        lines.append("")
    return "\n".join(lines)


def send_notification_email(
    sell_alerts: list[dict], buy_alerts: list[dict], sell_once_alerts: list[dict] | None = None,
    rule_alerts: list[dict] | None = None,
) -> None:
    """新規の売却検討／強い買い候補／1回だけの売却合図／売買の決まりの合図がある場合のみ、
    1通にまとめてメール通知する。

    失敗しても例外を送出しない。
    """
    sell_once_alerts = sell_once_alerts or []
    rule_alerts = rule_alerts or []
    if not sell_alerts and not buy_alerts and not sell_once_alerts and not rule_alerts:
        return

    sender = os.environ.get("GMAIL_ADDRESS")
    app_password = os.environ.get("GMAIL_APP_PASSWORD")
    recipient = os.environ.get("NOTIFY_TO_EMAIL") or sender

    if not sender or not app_password:
        logger.info("GMAIL_ADDRESS/GMAIL_APP_PASSWORDが未設定のため、通知メールをスキップします。")
        return

    subject_parts = []
    if rule_alerts:
        subject_parts.append(f"売買の決まり{len(rule_alerts)}件")
    if sell_once_alerts:
        subject_parts.append(f"売却の合図{len(sell_once_alerts)}件")
    if buy_alerts:
        subject_parts.append(f"強い買い候補{len(buy_alerts)}件")
    if sell_alerts:
        subject_parts.append(f"売却検討{len(sell_alerts)}件")
    subject = f"【投資ダッシュボード】{' / '.join(subject_parts)}"

    sections = []
    if rule_alerts:
        sections.append(_build_rule_section(rule_alerts))
    if sell_once_alerts:
        sections.append(_build_sell_once_section(sell_once_alerts))
    if buy_alerts:
        sections.append(_build_buy_section(buy_alerts))
    if sell_alerts:
        sections.append(_build_sell_section(sell_alerts))
    sections.append(f"詳細はレポートをご確認ください: {_REPORT_URL}")
    sections.append("")
    sections.append("※ これは投資助言ではありません。最終的な判断は必ず自己責任で行ってください。")
    body = "\n\n".join(sections)

    if send_plain_email(subject, body):
        logger.info(
            "通知メールを送信しました（売買の決まり%d件・売却の合図%d件・買い候補%d件・売却検討%d件）",
            len(rule_alerts), len(sell_once_alerts), len(buy_alerts), len(sell_alerts),
        )


def send_plain_email(subject: str, body: str) -> bool:
    """自分あて（NOTIFY_TO_EMAIL、無ければ送り主）にメールを1通送る。送れたら True。失敗しても例外は出さない。"""
    sender = os.environ.get("GMAIL_ADDRESS")
    app_password = os.environ.get("GMAIL_APP_PASSWORD")
    recipient = os.environ.get("NOTIFY_TO_EMAIL") or sender
    if not sender or not app_password:
        logger.info("GMAIL_ADDRESS/GMAIL_APP_PASSWORDが未設定のため、メールを送りません: %s", subject)
        return False
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = recipient
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(sender, app_password)
            server.sendmail(sender, [recipient], msg.as_string())
        return True
    except Exception:
        logger.exception("メールの送信に失敗しました（レポートは正常に生成されています）: %s", subject)
        return False


# 分析できなかった銘柄がこの割合を超えたら知らせる（2026-12-10〜）。数件の失敗はよくあるので知らせない。
FAILED_RATIO_TO_NOTIFY = 0.2
_FAILED_MIN_TO_NOTIFY = 10


def failed_analysis_alert(results_by_group: dict[str, list[dict]]) -> tuple[str, str] | None:
    """「分析失敗」が多い日のお知らせ（件名, 本文）。多くなければ None。"""
    total = sum(len(rs) for rs in results_by_group.values())
    failed = {g: sum(1 for r in rs if r.get("analysis_failed")) for g, rs in results_by_group.items()}
    count = sum(failed.values())
    if not total or count < _FAILED_MIN_TO_NOTIFY or count / total <= FAILED_RATIO_TO_NOTIFY:
        return None
    lines = [f"今日の更新で、{total}銘柄のうち{count}銘柄をAIで分析できませんでした（{count * 100 // total}%）。",
             "これらの銘柄は、ページに前回の判定を日付つきで出しています。", ""]
    lines += [f"- {g}: {n}件" for g, n in failed.items() if n]
    lines += ["", "多くの場合、Gemini の1日の回数の上限（手で何回も更新した日など）か、混雑によるものです。",
              "翌朝の更新で戻ることが多いですが、続くようならお知らせください。", "", f"レポート: {_REPORT_URL}"]
    return f"【投資ダッシュボード】分析できなかった銘柄が{count}件ありました", "\n".join(lines)
