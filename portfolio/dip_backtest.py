"""
Backtest for the INDEX_DIP_IBS_V1 sleeve (docs/strategies/INDEX_DIP_IBS_V1.md).

Why a separate driver: the shared portfolio driver (portfolio/backtest.py) fills
every decision at the NEXT session's close, which is right for weekly/monthly
sleeves but would turn a buy-at-today's-close / sell-at-next-close strategy into
a different strategy. This driver fills entry at the decision day's close and
exit at the next session's close, charging the shared equity execution scenario
friction (portfolio/execution.py) on BOTH legs.

Results are SIMULATED fills on whatever bars are passed in (real or synthetic —
the caller labels them). Cash earns 0%.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import pandas as pd

from portfolio.execution import _rand01, get_scenario
from strategy import index_dip_ibs as dip


@dataclass
class DipTrade:
    symbol: str
    entry_day: pd.Timestamp
    exit_day: pd.Timestamp
    entry_price: float
    exit_price: float
    qty: float

    @property
    def net_return(self) -> float:
        return self.exit_price / self.entry_price - 1.0

    @property
    def pnl(self) -> float:
        return (self.exit_price - self.entry_price) * self.qty


@dataclass
class DipResult:
    equity: pd.Series
    trades: list = field(default_factory=list)
    scenario: str = "base"
    exposure_days: int = 0

    def daily_returns(self) -> pd.Series:
        return self.equity.pct_change().dropna()


def per_side_friction_bps(scenario: str) -> float:
    sc = get_scenario(scenario)
    if sc.fills_at_ref:
        return 0.0
    return sc.spread_bps / 2 + sc.slippage_bps + sc.adverse_gap_bps


def run_dip_backtest(bars_by_symbol: dict, capital: float = 100_000.0,
                     scenario: str = "base", config: dict | None = None) -> DipResult:
    """Simulate the dip sleeve with its own budget `capital` (compounding)."""
    cfg = {**dip.DEFAULTS, **(config or {})}
    if int(cfg["hold_sessions"]) != 1:
        raise ValueError("V1 is frozen at a one-session hold")
    sc = get_scenario(scenario)
    f = per_side_friction_bps(scenario) / 1e4
    universe = [s for s in cfg["universe"] if s in bars_by_symbol]
    all_days = sorted(set().union(*[set(bars_by_symbol[s].index) for s in universe])) if universe else []

    cash = float(capital)
    open_pos: list[tuple] = []          # (symbol, entry_day, entry_price, qty)
    trades: list[DipTrade] = []
    eq_vals, eq_idx = [], []
    exposure_days = 0

    for day in all_days:
        # 1) Close yesterday's positions at today's close (always exits).
        still_open = []
        for sym, d0, px0, qty in open_pos:
            bars = bars_by_symbol[sym]
            if day not in bars.index:        # symbol did not trade today: carry
                still_open.append((sym, d0, px0, qty))
                continue
            px1 = float(bars.loc[day, "close"]) * (1 - f)
            cash += px1 * qty
            trades.append(DipTrade(sym, d0, day, px0, px1, qty))
        open_pos = still_open

        # 2) New signals on today's bar -> enter at today's close.
        equity_now = cash + sum(q * float(bars_by_symbol[s].loc[day, "close"])
                                for s, _, _, q in open_pos if day in bars_by_symbol[s].index)
        sigs = dip.signals(day, bars_by_symbol, cfg)
        held = {s for s, *_ in open_pos}
        for sym in sigs:
            if sym in held:
                continue
            if sc.unfilled_prob and _rand01(f"dip|{sym}|{day}|fill") < sc.unfilled_prob:
                continue                      # order missed the close
            notional = min(equity_now * float(cfg["weight_per_signal"]), cash)
            if notional <= 0:
                continue
            px0 = float(bars_by_symbol[sym].loc[day, "close"]) * (1 + f)
            qty = notional / px0
            cash -= notional
            open_pos.append((sym, day, px0, qty))

        if open_pos:
            exposure_days += 1
        mv = cash + sum(q * float(bars_by_symbol[s].loc[day, "close"]) if day in bars_by_symbol[s].index
                        else q * p0 for s, _, p0, q in open_pos)
        eq_vals.append(mv)
        eq_idx.append(day)

    return DipResult(pd.Series(eq_vals, index=pd.DatetimeIndex(eq_idx), dtype=float),
                     trades, scenario, exposure_days)


def trade_stats(result: DipResult) -> dict:
    tr = result.trades
    n = len(tr)
    if n == 0:
        return {"n_trades": 0}
    rets = [t.net_return for t in tr]
    wins = [r for r in rets if r > 0]
    years = max(len(result.equity) / 252, 1e-9)
    return {
        "n_trades": n,
        "trades_per_year": round(n / years, 1),
        "win_rate": round(len(wins) / n, 3),
        "avg_trade_bps": round(sum(rets) / n * 1e4, 1),
        "best_trade_pct": round(max(rets) * 100, 2),
        "worst_trade_pct": round(min(rets) * 100, 2),
        "exposure_pct_days": round(result.exposure_days / max(len(result.equity), 1) * 100, 1),
    }


def combine_equities(curves: dict, weights: dict, start_value: float = 100_000.0) -> pd.Series:
    """Daily-rebalanced mix of several equity curves (research approximation of a
    multi-sleeve account with fixed budgets). Only common dates are used."""
    if not curves:
        raise ValueError("no curves")
    total_w = sum(weights[k] for k in curves)
    if not math.isclose(total_w, 1.0, abs_tol=1e-9):
        raise ValueError(f"weights must sum to 1, got {total_w}")
    aligned = pd.concat(curves, axis=1).dropna()
    if aligned.empty:
        raise ValueError("curves share no dates")
    rets = aligned.pct_change().fillna(0.0)
    mix = sum(rets[k] * weights[k] for k in curves)
    return start_value * (1 + mix).cumprod()
