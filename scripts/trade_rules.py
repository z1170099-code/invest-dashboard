"""保有している個別株の売買の決まり（損切り・利確）。

config/portfolio.yaml の trade_rules に書いた割合で、毎朝、前の営業日の終値を確かめる。

- 損切り: 取得単価から stop_loss_pct（20%）下がったら、全部売る合図
- 利確: 取得単価から take_profit_pct（50%）上がったら、持っている分の take_profit_fraction（半分）を売る合図

数字は 2026-11-29 の試算で決めた（sectors.yaml の318銘柄、2012〜2025年の毎月はじめに買って1年持つ。
README「保有株の売買の決まり」）。損切りは−20%が、大きく負けた回の損を減らす量と平均の儲けが減る量の
釣り合いがいちばんよかった。−10%は普通の上下でも半分以上の回で引っかかった。利確は平均を下げるが、
+50%で半分なら下げ幅が小さく、上がった分の一部を確実に残せる。下がったら買い増す決まりは入れない
（下げた後の買いは、生き残った銘柄だけの試算では良く見えるが、ダッシュボードの記録では短期で下げが続いた）。

決まりを始めた日（start_date）より前に買い、始めたあと最初に確かめた日にもう損切りの線より下にあった
銘柄は、その日の株価を出発点にして、そこから stop_loss_pct 下がったら合図を出す。始めた日にまとめて
「売り」の合図を出さないためで、すでに大きく下げた株がその後とくに悪かったという結果は試算に無かった。

合図は種類ごとに1回だけ出して data/trade_rules.json に記録し、取り消さない（sell_once と同じ考え）。
あとで合図の日からの値動きを表示して、決まりどおりに売った場合と比べられるようにする。
投資信託（units のある銘柄）と sell_once を設定した銘柄は、それぞれの決まりがあるので対象にしない。
"""

import datetime as dt
import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULTS = {"stop_loss_pct": 20.0, "take_profit_pct": 50.0, "take_profit_fraction": 0.5, "markets": ["JP", "US"]}
KINDS = ("stop_loss", "take_profit")
KIND_LABELS = {"stop_loss": "損切り", "take_profit": "利確"}


def load_state(path: Path) -> dict:
    state = {}
    if path.exists():
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.exception("売買の決まりの記録を読めませんでした: %s", path)
    state.setdefault("baselines", {})
    state.setdefault("signals", {})
    return state


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def normalize_rules(config: dict | None) -> dict | None:
    """portfolio.yaml の trade_rules を、既定値で埋めた形にする。書いていなければ None。"""
    if not config or config.get("enabled") is False:
        return None
    rules = {**DEFAULTS, **{k: v for k, v in config.items() if v is not None}}
    for k in ("stop_loss_pct", "take_profit_pct", "take_profit_fraction"):
        rules[k] = float(rules[k])
    rules["start_date"] = str(rules["start_date"]) if rules.get("start_date") else None
    return rules


def _key(result: dict) -> str:
    return f"{result['symbol']}|{result.get('purchase_date') or ''}"


def _price(result: dict):
    stats = result.get("price_stats") or {}
    latest = stats.get("latest_close")
    return (latest, stats.get("latest_date")) if isinstance(latest, (int, float)) and latest > 0 else (None, None)


def applies(result: dict, rules: dict | None) -> bool:
    if not rules or result.get("units") or result.get("sell_once"):
        return False
    purchase = result.get("purchase_price")
    return result.get("market") in rules["markets"] and isinstance(purchase, (int, float)) and purchase > 0


def evaluate(result: dict, rules: dict | None, state: dict, today: dt.date) -> dict | None:
    """決まりの線と合図の状態を返す。新しく合図を出すときは state に記録する。"""
    if not applies(result, rules):
        return None
    latest, latest_date = _price(result)
    if latest is None:
        return None
    purchase = float(result["purchase_price"])
    stop = rules["stop_loss_pct"] / 100
    key = _key(result)

    baseline = state["baselines"].get(key)
    if baseline is None:
        start = rules.get("start_date")
        bought_before = not result.get("purchase_date") or (start and str(result["purchase_date"]) < start)
        reset = bool(bought_before and latest <= purchase * (1 - stop))
        baseline = {"date": today.isoformat(), "price_date": latest_date, "price": latest if reset else purchase,
                    "reset": reset}
        state["baselines"][key] = baseline
        if reset:
            logger.info("%s は決まりを始めた時点で損切りの線より下のため、%sを出発点にします。", result["symbol"], latest)

    stop_line = baseline["price"] * (1 - stop)
    take_line = purchase * (1 + rules["take_profit_pct"] / 100)
    gain = (latest / purchase - 1) * 100
    recorded = state["signals"].get(key, {})
    new = []
    for kind, hit in (("stop_loss", latest <= stop_line), ("take_profit", latest >= take_line)):
        if hit and kind not in recorded:
            recorded[kind] = {"date": today.isoformat(), "price_date": latest_date, "price": latest,
                              "gain_pct": round(gain, 2)}
            new.append(kind)
            logger.info("%s に%sの合図を出しました（含み損益%+.1f%%）", result["symbol"], KIND_LABELS[kind], gain)
    if recorded:
        state["signals"][key] = recorded

    return {
        "stop_loss_pct": rules["stop_loss_pct"],
        "take_profit_pct": rules["take_profit_pct"],
        "take_profit_fraction": rules["take_profit_fraction"],
        "latest": latest,
        "gain_pct": round(gain, 2),
        "stop_line": stop_line,
        "take_line": take_line,
        "to_stop_pct": round((stop_line / latest - 1) * 100, 1),
        "to_take_pct": round((take_line / latest - 1) * 100, 1),
        "baseline": baseline,
        "signals": {
            kind: {**rec, "since_pct": round((latest / rec["price"] - 1) * 100, 1)}
            for kind, rec in recorded.items()
        },
        "new": new,
    }


def _fmt_price(value: float, symbol: str) -> str:
    text = f"{value:,.0f}" if value >= 1000 else f"{value:,.2f}"
    return f"{text}円" if symbol.endswith(".T") else f"{text}ドル"


def _md(date_str: str) -> str:
    d = dt.date.fromisoformat(date_str)
    return f"{d.month}/{d.day}"


def describe(state: dict | None, symbol: str) -> dict | None:
    """画面とメールに出す、線の説明と合図の文を作る。"""
    if not state:
        return None
    stop_pct, take_pct = state["stop_loss_pct"], state["take_profit_pct"]
    fraction = state["take_profit_fraction"]
    share = "半分" if fraction == 0.5 else f"{fraction * 100:g}%"
    base = state["baseline"]
    lines_text = (
        f"損切りの線 {_fmt_price(state['stop_line'], symbol)}（今の値から{state['to_stop_pct']:+.1f}%）・"
        f"利確の線 {_fmt_price(state['take_line'], symbol)}（{state['to_take_pct']:+.1f}%）"
    )
    base_day = _md(base.get("price_date") or base["date"])
    if base.get("reset"):
        lines_text += (
            f"。決まりを始めたときすでに取得単価から−{stop_pct:g}%を下回っていたため、"
            f"{base_day}の終値{_fmt_price(base['price'], symbol)}から−{stop_pct:g}%を損切りの線にしています"
        )

    signals = []
    for kind in KINDS:
        rec = state["signals"].get(kind)
        if not rec:
            continue
        price_date = rec.get("price_date") or "前の営業日"
        if kind == "stop_loss":
            cond = "取得単価" if not base.get("reset") else f"{base_day}の終値"
            action = "決まりでは全部売ります"
            text = f"{_md(rec['date'])}に{cond}から−{stop_pct:g}%を下回りました"
        else:
            action = f"決まりでは持っている分の{share}を売ります（1株だけの銘柄は分けられないので、全部売るか持ち続けるかを選びます）"
            text = f"{_md(rec['date'])}に取得単価から+{take_pct:g}%を超えました"
        signals.append({
            "kind": kind,
            "label": f"{KIND_LABELS[kind]}の合図 {_md(rec['date'])}",
            "message": (
                f"{text}（{price_date}の終値{_fmt_price(rec['price'], symbol)}、含み損益{rec['gain_pct']:+.1f}%）。"
                f"{action}。合図のあとの値動きは{rec['since_pct']:+.1f}%です。この合図は1回だけで、取り消しません。"
            ),
            "new": kind in state["new"],
        })
    return {
        "lines": lines_text, "signals": signals, "signaled": bool(signals),
        "stop_loss_pct": stop_pct, "take_profit_pct": take_pct, "share": share,
    }
