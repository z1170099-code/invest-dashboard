import inspect
import json
from pathlib import Path

import numpy as np
import pandas as pd

import generate_report as gr
import main
import swing
import track_record

ROOT = Path(__file__).resolve().parent.parent


def _series(n=400, seed=0, drift=0.0005, vol=0.03):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2025-01-01", periods=n)
    return pd.Series(100 * np.cumprod(1 + rng.normal(drift, vol, n)), index=idx)


def _stocks(k=4):
    return [{"symbol": f"S{i}", "name": f"銘柄{i}", "market": "US" if i % 2 else "JP"} for i in range(k)]


def test_drop_glitches_removes_one_day_spike_only():
    c = _series(60, vol=0.005)
    spiked = c.copy()
    spiked.iloc[30] = spiked.iloc[30] * 5  # 1日だけ飛んで戻る（壊れた値）
    cleaned = swing.drop_glitches(spiked)
    assert len(cleaned) == len(c) - 1
    # 飛んだまま戻らない本物の急騰（決算など）は残す
    jump = c.copy()
    jump.iloc[30:] = jump.iloc[30:] * 1.6
    assert len(swing.drop_glitches(jump)) == len(c)


def test_analyze_basic_numbers_and_sort():
    stocks = _stocks()
    closes = {s["symbol"]: _series(seed=i, vol=0.01 * (i + 1)) for i, s in enumerate(stocks)}
    res = swing.analyze(stocks, closes)
    assert res["universe_n"] == 4
    vols = [r["vol_ann"] for r in res["rows"]]
    assert vols == sorted(vols, reverse=True)  # 値動きの大きい順
    for r in res["rows"]:
        assert r["atr_pct"] > 0 and r["month_p90"] >= r["week_p90"] * 0.5 and r["dd_1y"] <= 0
    assert -1 < res["basket_worst_month"] < 0 < 1 and res["basket_dd"] <= 0


def test_analyze_skips_short_history_and_needs_three():
    stocks = _stocks(3)
    closes = {s["symbol"]: _series(seed=i) for i, s in enumerate(stocks)}
    closes["S2"] = closes["S2"].iloc[:100]  # 短すぎる銘柄は除く → 2つしか残らない
    assert swing.analyze(stocks, closes) is None


def test_build_swing_without_config_or_failure_returns_none(monkeypatch):
    assert swing.build_swing(None) is None
    assert swing.build_swing({"stocks": []}) is None
    monkeypatch.setattr(swing, "fetch_in_parallel", lambda fn, items: (_ for _ in ()).throw(RuntimeError("boom")))
    assert swing.build_swing({"stocks": _stocks()}) is None  # 失敗してもレポートは作る


def test_swing_json_cannot_break_out_of_script_tag():
    text = swing.swing_json({"rows": [{"name": "</script><b>x</b>&"}], "max_share": 0.2})
    assert "</script" not in text and "<" not in text and ">" not in text
    assert json.loads(text)["rows"][0]["name"] == "</script><b>x</b>&"


def test_real_config_is_valid():
    import yaml
    cfg = yaml.safe_load((ROOT / "config" / "swing.yaml").read_text(encoding="utf-8"))
    symbols = [s["symbol"] for s in cfg["stocks"]]
    assert len(symbols) == len(set(symbols)) >= 3
    assert all(s["market"] in ("JP", "US") for s in cfg["stocks"])
    assert 0 < cfg["max_share"] <= 1


def _render(tmp_path, swing_data):
    out = tmp_path / "index.html"
    gr.generate_report(
        [], [], [], [], track_record.build_accuracy_summary(track_record.load_track_record(tmp_path / "none.json")),
        ROOT / "templates", out, swing=swing_data,
    )
    return out.read_text(encoding="utf-8")


def test_report_has_swing_section_only_when_given(tmp_path):
    assert 'id="swing"' not in _render(tmp_path, None)
    stocks = _stocks()
    closes = {s["symbol"]: _series(seed=i) for i, s in enumerate(stocks)}
    data = swing.analyze(stocks, closes)
    data["max_share"] = 0.2
    data["backtest"] = json.loads((ROOT / "data" / "swing_backtest.json").read_text(encoding="utf-8"))
    html = _render(tmp_path, data)
    assert 'id="swing"' in html and 'href="#swing"' in html and "的中率・サマリー・厳選・買い候補の成績には入りません" in html
    assert "買い持ち" in html and "銘柄0" in html and 'id="swing-data"' in html


def test_swing_stays_out_of_records_and_summaries():
    """別枠は的中率の記録・履歴・サマリー・厳選へ渡さない。main.py の記録まわりに swing が出てこないことを確かめる。"""
    src = inspect.getsource(main.main)
    for line in src.splitlines():
        if any(k in line for k in ("record_predictions", "apply_group_results", "guard_groups", "PICK_GROUPS", "find_newly")):
            assert "swing" not in line
    assert "build_swing(" in src
    # グループ名として記録側に出てこない
    assert '"swing"' not in src
    assert "swing" not in track_record.__dict__.get("PREDICTION_GROUPS", ())
