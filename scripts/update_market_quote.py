"""日経平均株価だけを取り直して docs/market.json に書く（Gemini は使わない。2026-12-03〜）。

取引が終わったあと（15:45ごろ）に .github/workflows/market-quote.yml から動かす。ページは開いたときに
market.json を読み、朝の更新で埋め込んだ値より新しければ、その日の終値に差し替える（market_quote.py）。

使い方: python scripts/update_market_quote.py
"""

import datetime as dt
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_prices import fetch_index_stats  # noqa: E402
from market_quote import JST, NIKKEI, fill_missing_closes, nikkei_quote, read_market_json, write_market_json  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

OUTPUT = Path(__file__).resolve().parent.parent / "docs" / "market.json"


def main() -> int:
    previous = read_market_json(OUTPUT)
    stats = fetch_index_stats(NIKKEI)
    closes, filled = fill_missing_closes((stats or {}).get("daily_closes"), previous)
    if filled:
        logger.warning("日経平均の終値が抜けていた日を、前に書いた market.json で補いました: %s", ", ".join(filled))
    quote = nikkei_quote(closes, dt.datetime.now(tz=JST))
    if not quote:
        logger.error("日経平均株価を取得できませんでした。market.json は前のままにします。")
        return 1
    # 予備の時刻にも動くので、同じ日の終値がもう入っていれば書き直さない（変わらないコミットを増やさない）
    if (previous and previous.get("status") == "close" and quote["status"] == "close"
            and previous.get("date") == quote["date"] and previous.get("value") == quote["value"]):
        logger.info("日経平均 %s（%s の終値）はもう書いてあります。変更しません。", quote["value"], quote["date"])
        return 0
    write_market_json(OUTPUT, quote)
    logger.info("日経平均 %s（%s・%s）を書きました: %s", quote["value"], quote["date"], quote["status"], OUTPUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
