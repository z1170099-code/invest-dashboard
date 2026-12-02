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
from market_quote import JST, NIKKEI, nikkei_quote, write_market_json  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

OUTPUT = Path(__file__).resolve().parent.parent / "docs" / "market.json"


def main() -> int:
    stats = fetch_index_stats(NIKKEI)
    quote = nikkei_quote((stats or {}).get("daily_closes"), dt.datetime.now(tz=JST))
    if not quote:
        logger.error("日経平均株価を取得できませんでした。market.json は前のままにします。")
        return 1
    write_market_json(OUTPUT, quote)
    logger.info("日経平均 %s（%s・%s）を書きました: %s", quote["value"], quote["date"], quote["status"], OUTPUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
