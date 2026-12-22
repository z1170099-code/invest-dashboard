"""前回分析結果を次回実行時の「振り返り」に使うための最小限の永続化ヘルパー。

保存するのは各銘柄の最新1件のみ（履歴の蓄積はしない）。振り返りに使うのは
常に「前回」の1件で十分なため、リスト化はしない。
"""

import datetime as dt
import json
import logging
from pathlib import Path
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

_JST = ZoneInfo("Asia/Tokyo")


def build_key(group: str, symbol: str, purchase_date: str | None = None) -> str:
    if group == "holding":
        return f"holding:{symbol}:{purchase_date}"
    return f"{group}:{symbol}"


def today_str() -> str:
    return dt.datetime.now(tz=_JST).date().isoformat()


# 連続日数を数える判定（様子見・保有継続は数えない）。表示は、ページに出る判定（様子見に下げたあと）で数える
STREAK_RECOMMENDATIONS = ("買い候補", "売り候補", "売却検討")
# 前回の判定からこの日数を超えて空いたときは、連続とは数えない（実行が何日も止まったとき）
STREAK_MAX_GAP_DAYS = 3


def next_streak(previous: dict | None, shown: str | None, today: str | None = None) -> int | None:
    """銘柄の判定が、買い候補・売り候補・売却検討のどれかで何日連続になったか（今日を含む）。当てはまらなければ None。

    previous は前回の履歴の1件（date と streak を持つ）、shown は今日ページに出す判定。同じ日にもう一度実行したときは
    日数を増やさない（previous の日付が今日のとき）。前回の判定が違うとき・前回との間が STREAK_MAX_GAP_DAYS 日を
    超えて空いたときは1日目から数え直す。履歴に streak が無い（この機能の前の記録）ときも1日目。
    """
    if shown not in STREAK_RECOMMENDATIONS:
        return None
    today = today or today_str()
    streak = (previous or {}).get("streak") or {}
    if not streak.get("recommendation") == shown or not isinstance(streak.get("days"), int):
        return 1
    try:
        gap = (dt.date.fromisoformat(today) - dt.date.fromisoformat(previous["date"])).days
    except (KeyError, TypeError, ValueError):
        return 1
    if gap <= 0:
        return streak["days"]
    return streak["days"] + 1 if gap <= STREAK_MAX_GAP_DAYS else 1


def annotate_streaks(history: dict, group: str, results: list[dict]) -> None:
    """今日の結果に、連続日数 streak_days を付ける（in-place）。ページに出す判定で数える（2026-12-22〜）。

    分析に失敗して前回の判定を表示している銘柄は、前回の連続日数をそのまま出す（今日の判定ではないので増やさない）。
    """
    for r in results:
        previous = history.get(build_key(group, r["symbol"], r.get("purchase_date")))
        if r.get("analysis_failed"):
            streak = (previous or {}).get("streak") or {}
            days = streak.get("days") if streak.get("recommendation") == r.get("recommendation") else None
        else:
            days = next_streak(previous, r.get("recommendation"))
        r["streak_days"] = days


def load_history(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        with path.open(encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        logger.exception("履歴ファイルの読み込みに失敗したため、履歴なしとして続行します: %s", path)
        return {}


def save_history(path: Path, history: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")


def apply_group_results(history: dict, group: str, results: list[dict]) -> None:
    """今回の分析結果でhistoryを更新する（in-place）。

    分析失敗した銘柄は前回のエントリをそのまま残し（1回の失敗で振り返りの
    連続性を失わないため）、今回のリストに存在しない銘柄のエントリは削除する
    （config/*.yamlから外した銘柄を自動的に忘れる）。
    """
    seen_keys = set()
    for r in results:
        key = build_key(group, r["symbol"], r.get("purchase_date"))
        seen_keys.add(key)
        if r.get("analysis_failed"):
            continue
        price_stats = r.get("price_stats") or {}
        # buy_guard で様子見に下げた結果は、AI自身の判定（買い候補）を残す。次回のAIの振り返りで
        # 「前回は様子見だった」と誤解させないため。下げた理由も残し、振り返りの文に添える。
        guard = r.get("guard") or {}
        entry = {
            "date": today_str(),
            "recommendation": guard.get("ai_recommendation") or r.get("recommendation"),
            "score": r.get("score"),
            "reasoning": r.get("reasoning"),
            "horizon": r.get("horizon"),
            "latest_close": price_stats.get("latest_close"),
        }
        if guard.get("reason"):
            entry["guard_reason"] = guard["reason"]
        days = next_streak(history.get(key), r.get("recommendation"), entry["date"])
        if days:
            entry["streak"] = {"recommendation": r["recommendation"], "days": days}
        history[key] = entry

    prefix = f"{group}:"
    for key in [k for k in history if k.startswith(prefix) and k not in seen_keys]:
        del history[key]


def fill_failed_from_history(history: dict, group: str, results: list[dict]) -> int:
    """分析失敗した銘柄に、前回の判定（推奨・スコア・理由）を表示用として埋める（in-place）。

    AIの利用上限などで分析できなかった日も「分析失敗」だらけにせず、前回の判定を
    日付付きで見せるため。analysis_failed は True のまま残すので、的中率の記録や
    historyの更新には使われない（前回の判定を今日の判定として数え直さない）。
    埋めた件数を返す。
    """
    filled = 0
    for r in results:
        if not r.get("analysis_failed"):
            continue
        previous = history.get(build_key(group, r["symbol"], r.get("purchase_date")))
        if not previous or not previous.get("recommendation"):
            continue
        r["recommendation"] = previous["recommendation"]
        r["score"] = previous.get("score")
        r["reasoning"] = previous.get("reasoning") or ""
        if previous.get("horizon"):
            r["horizon"] = previous["horizon"]
        r["stale_date"] = previous.get("date")
        filled += 1
    return filled
