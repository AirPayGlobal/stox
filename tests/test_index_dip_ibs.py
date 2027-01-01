"""INDEX_DIP_IBS_V1 — signal, intents, one-session simulator, costs, combiner."""
import numpy as np
import pandas as pd
import pytest

from portfolio.dip_backtest import (
    combine_equities,
    per_side_friction_bps,
    run_dip_backtest,
    trade_stats,
)
from portfolio.validate_dip import evaluate_gates, run_validation
from strategy import index_dip_ibs as dip
from strategy import registry


def _bars(rows, start="2024-01-01"):
    idx = pd.bdate_range(start, periods=len(rows))
    return pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx, dtype=float)


def test_ibs_math_and_flat_bar():
    assert dip.ibs(110, 100, 101) == pytest.approx(0.1)
    assert dip.ibs(110, 100, 110) == 1.0
    assert dip.ibs(100, 100, 100) is None


def test_signal_fires_only_below_threshold_on_that_day():
    b = _bars([[100, 101, 99, 100], [100, 110, 100, 100.5], [100, 110, 100, 101.5]])
    bars = {"SPY": b}
    d0, d1, d2 = b.index
    assert dip.signals(d0, bars) == {}                 # IBS 0.5
    assert "SPY" in dip.signals(d1, bars)              # IBS 0.05
    assert dip.signals(d2, bars) == {}                 # IBS 0.15 (not < 0.10)


def test_signal_ignores_future_bars():
    b = _bars([[100, 110, 100, 100.5], [100, 200, 0, 199]])
    full = {"SPY": b}
    cut = {"SPY": b.iloc[:1]}
    assert dip.signals(b.index[0], full) == dip.signals(b.index[0], cut)


def test_intents_are_capped_and_traceable():
    rows = [[100, 110, 100, 100.5]]
    bars = {s: _bars(rows) for s in ("SPY", "QQQ", "IWM")}
    intents = dip.generate_intents(bars["SPY"].index[0], bars)
    assert {i.symbol for i in intents} == {"SPY", "QQQ", "IWM"}
    assert sum(i.target_weight for i in intents) <= 1.0 + 1e-9
    assert all(i.config_hash == dip.config_hash() for i in intents)


def test_one_session_round_trip_and_costs():
    # Day 1 closes at the low (signal); day 2 closes +1%.
    b = _bars([[100, 101, 99, 100], [100, 110, 100, 100.0], [100, 102, 100, 101.0], [101, 102, 100, 101.0]])
    bars = {"SPY": b}
    ideal = run_dip_backtest(bars, 90_000, "ideal")
    base = run_dip_backtest(bars, 90_000, "base")
    assert len(ideal.trades) == 1
    t = ideal.trades[0]
    assert t.entry_day == b.index[1] and t.exit_day == b.index[2]
    assert t.net_return == pytest.approx(0.01)
    # 1/3 of the budget traded: +1% on 30k = +300.
    assert ideal.equity.iloc[-1] == pytest.approx(90_300, rel=1e-9)
    assert base.equity.iloc[-1] < ideal.equity.iloc[-1]          # costs bite
    assert per_side_friction_bps("base") == pytest.approx(2.5)


def test_repeat_signal_is_a_fresh_round_trip():
    low = [100, 110, 100, 100.2]
    b = _bars([low, low, low, [100, 101, 99, 100]])
    res = run_dip_backtest({"SPY": b}, 100_000, "ideal")
    assert len(res.trades) == 3                      # closed and reopened each day
    assert trade_stats(res)["n_trades"] == 3


def test_v1_hold_period_is_frozen():
    b = _bars([[100, 101, 99, 100]])
    with pytest.raises(ValueError):
        run_dip_backtest({"SPY": b}, 100_000, "base", {"hold_sessions": 2})


def test_combine_equities_weights():
    idx = pd.bdate_range("2024-01-01", periods=3)
    a = pd.Series([100, 110, 110], index=idx, dtype=float)
    c = pd.Series([100, 100, 90], index=idx, dtype=float)
    mix = combine_equities({"a": a, "c": c}, {"a": 0.7, "c": 0.3}, 1000)
    assert mix.iloc[0] == pytest.approx(1000)
    assert mix.iloc[1] == pytest.approx(1070)
    assert mix.iloc[2] == pytest.approx(1070 * 0.97)
    with pytest.raises(ValueError):
        combine_equities({"a": a, "c": c}, {"a": 0.5, "c": 0.4})


def test_registry_keeps_it_untradeable():
    rec = registry.get("INDEX_DIP_IBS_V1")
    assert rec is not None and rec.lifecycle == "REGISTERED"
    assert not registry.is_tradeable("INDEX_DIP_IBS_V1")


def test_validation_runs_end_to_end_on_synthetic_bars():
    rng = np.random.default_rng(7)
    n = 800
    bars = {}
    for k, sym in enumerate(["SPY", "QQQ", "IWM", "EFA", "IEF", "GLD"]):
        close = 100 * np.exp(np.cumsum(rng.normal(0.0003, 0.01, n)))
        high = close * (1 + rng.uniform(0, 0.01, n))
        low = close * (1 - rng.uniform(0, 0.01, n))
        bars[sym] = pd.DataFrame({"open": close, "high": high, "low": low, "close": close},
                                 index=pd.bdate_range("2020-01-01", periods=n))
    v = run_validation(bars)
    assert set(v["dip"]["scenarios"]) == {"ideal", "base", "conservative"}
    assert "combined" in v and "base" in v["combined"]
    assert v["gates"]["verdict"] in ("PAPER-ELIGIBLE", "FAIL — do not paper-trade", "INCOMPLETE / REVIEW")
    assert evaluate_gates(v) == v["gates"]
