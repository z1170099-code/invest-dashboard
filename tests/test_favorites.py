"""お気に入り（2026-12-03〜）のテスト。

☆ボタンと「お気に入り」欄の中身はページの JavaScript が作るので、ここでは JavaScript が
読む材料（カードの data-symbol・data-price・data-chg、サマリーの行の data-symbol）と、
欄・タブの置き場所を確かめる。
"""

from pathlib import Path

import generate_report as gr
import track_record as tr

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"


def _analysis(symbol, name, score, recommendation, **extra):
    return {
        "symbol": symbol,
        "name": name,
        "market": "JP",
        "score": score,
        "recommendation": recommendation,
        "horizon": "中長期",
        "reasoning": "理由",
        "key_factors": [],
        "risks": "",
        "price_stats": {"latest_close": 3012.0, "change_1d_pct": 1.23,
                        "history_1y": [["2026-01-01", 2900], ["2026-12-01", 3012]]},
        **extra,
    }


def _render(tmp_path, watchlist, holdings=()):
    output = tmp_path / "index.html"
    gr.generate_report(
        watchlist, [], list(holdings), [], tr.build_accuracy_summary(tr._empty_record()), TEMPLATES, output,
    )
    return output.read_text(encoding="utf-8")


def test_cards_carry_symbol_price_and_change_for_favorites(tmp_path):
    holding = {"symbol": "7203.T", "name": "トヨタ自動車", "market": "JP", "recommendation": "保有継続",
               "reasoning": "", "purchase_price": 2800, "purchase_date": "2026-07-16", "gain_loss_pct": 7.6,
               "price_stats": {"latest_close": 3012.0, "change_1d_pct": -0.5}}
    html = _render(tmp_path, [_analysis("7203.T", "トヨタ自動車", 25, "買い候補"),
                              _analysis("NOPRICE", "値段なし", 0, "様子見", price_stats={})], [holding])

    watch = html.split('id="watchlist"')[1].split("</section>")[0]
    card = watch.split('id="ticker-7203.T"')[1].split(">")[0]
    assert 'data-symbol="7203.T"' in card and 'data-price="3,012"' in card and 'data-chg="▲ +1.23%"' in card
    # 値段が取れなかった銘柄は前日比を持たない（お気に入り欄では値段だけ「—」）
    assert "data-chg" not in watch.split('id="ticker-NOPRICE"')[1].split(">")[0]

    held = html.split('id="holding-7203.T-2026-07-16"')[1].split(">")[0]
    assert 'data-symbol="7203.T"' in held and 'data-chg="▼ -0.50%"' in held

    # サマリーの行にも銘柄コード（お気に入りの銘柄に★を付ける）
    assert '<li data-symbol="7203.T">' in html.split('id="summary"')[1].split("</section>")[0]


def test_favorites_section_sits_below_the_summary_and_in_both_tab_bars(tmp_path):
    html = _render(tmp_path, [_analysis("7203.T", "トヨタ自動車", 25, "買い候補")])
    body = html.split("<body")[1]
    assert body.index('<section id="summary">') < body.index('<section id="favorites">') < body.index('<section id="holdings">')
    fav = body.split('<section id="favorites">')[1].split("</section>")[0]
    assert 'id="fav-list" hidden' in fav and 'id="fav-empty"' in fav and "この端末のブラウザに保存" in fav

    nav = body.split('id="section-nav"')[1].split("</nav>")[0]
    assert nav.index('href="#summary"') < nav.index('href="#favorites"') < nav.index('href="#holdings"')
    tabbar = body.split('id="tabbar"')[1].split("</nav>")[0]
    # 業種別と置きかえて5つ、2026-12-10 にAIくらべを足して6つ
    assert 'href="#favorites"' in tabbar and 'href="#compare"' in tabbar and tabbar.count("<a ") == 6
    assert 'var KEY = "invest-dashboard-favorites"' in html
