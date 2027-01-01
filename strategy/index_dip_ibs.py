"""
INDEX_DIP_IBS_V1 — index ETF dip-buying on Internal Bar Strength (intent producer).

Implements the frozen spec docs/strategies/INDEX_DIP_IBS_V1.md. On each decision
day, for SPY/QQQ/IWM: IBS = (close - low) / (high - low). IBS < 0.10 -> hold the
symbol for exactly one session (buy at today's close, sell at the next close),
1/3 of the sleeve budget per active signal. Emits StrategyIntent targets; it
never places orders.
"""
from __future__ import annotations

import hashlib

import pandas as pd

from portfolio.intent import StrategyIntent

STRATEGY_ID = "INDEX_DIP_IBS_V1"
VERSION = "v1"
CADENCE = "daily"

DEFAULTS = {
    "universe": ("SPY", "QQQ", "IWM"),
    "ibs_threshold": 0.10,
    "weight_per_signal": 1.0 / 3.0,   # fraction of the sleeve budget
    "hold_sessions": 1,
}


def config_hash(config: dict | None = None) -> str:
    cfg = {**DEFAULTS, **(config or {})}
    keys = ("universe", "ibs_threshold", "weight_per_signal", "hold_sessions")
    blob = "|".join(f"{k}={cfg[k]}" for k in keys)
    return hashlib.sha256((VERSION + "|" + blob).encode()).hexdigest()[:12]


def ibs(high: float, low: float, close: float) -> float | None:
    """Internal Bar Strength in [0, 1]; None when the bar has no range."""
    rng = float(high) - float(low)
    if rng <= 0:
        return None
    return min(1.0, max(0.0, (float(close) - float(low)) / rng))


def signals(as_of, bars_by_symbol: dict, config: dict | None = None) -> dict:
    """{symbol: ibs} for symbols whose bar ON `as_of` has IBS below threshold.

    Uses only the `as_of` bar itself (no future data). A symbol with no bar on
    `as_of` produces no signal."""
    cfg = {**DEFAULTS, **(config or {})}
    day = pd.Timestamp(as_of)
    out = {}
    for sym in cfg["universe"]:
        bars = bars_by_symbol.get(sym)
        if bars is None or bars.empty or day not in bars.index:
            continue
        row = bars.loc[day]
        v = ibs(row["high"], row["low"], row["close"])
        if v is not None and v < cfg["ibs_threshold"]:
            out[sym] = v
    return out


def target_weights(as_of, bars_by_symbol: dict, config: dict | None = None) -> dict:
    cfg = {**DEFAULTS, **(config or {})}
    w = float(cfg["weight_per_signal"])
    return {sym: w for sym in signals(as_of, bars_by_symbol, cfg)}


def generate_intents(as_of, bars_by_symbol: dict, config: dict | None = None) -> list:
    cfg = {**DEFAULTS, **(config or {})}
    ch = config_hash(cfg)
    ts = pd.Timestamp(as_of).isoformat()
    sigs = signals(as_of, bars_by_symbol, cfg)
    return [
        StrategyIntent(
            strategy_id=STRATEGY_ID, version=VERSION, config_hash=ch,
            signal_ts=ts, data_cutoff=ts, symbol=sym,
            target_weight=round(float(cfg["weight_per_signal"]), 6),
            horizon="daily", reason_codes=("ibs_low",),
            features={"ibs": round(v, 4)},
            invalidation="exit at next session's close regardless of price",
        )
        for sym, v in sigs.items()
    ]
