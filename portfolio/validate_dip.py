"""
CLI: validate INDEX_DIP_IBS_V1 alone and as a 30% sleeve next to ETF_TREND_V1.

    python -m portfolio.validate_dip                      # Alpaca daily bars (needs keys)
    python -m portfolio.validate_dip --csv-dir data/daily # local daily CSVs, e.g. Stooq
    python -m portfolio.validate_dip --start 2000-01-01 --csv-dir data/daily

CSV files are named <symbol>.csv (or <symbol>.us.csv) with Date, Open, High,
Low, Close columns (Stooq's format). Bars are real; fills are SIMULATED via the
shared execution scenarios. Gates are those pre-stated in
docs/strategies/INDEX_DIP_IBS_V1.md §8. Without data it exits — no synthetic
substitute for a report that would be read as validation.
"""
from __future__ import annotations

import argparse
import os
import sys

import pandas as pd

from portfolio.backtest import Sleeve, run_portfolio_backtest
from portfolio.dip_backtest import combine_equities, run_dip_backtest, trade_stats
from portfolio.profiles import TREND, CapitalProfile
from portfolio.research_stats import deflated_sharpe_ratio, per_period_sharpe
from portfolio.strategy_validation import (
    buy_hold_equity,
    metrics_from_equity,
    tail_dependence,
    walk_forward,
)
from strategy import etf_trend as trend
from strategy import index_dip_ibs as dip

SCENARIOS = ("ideal", "base", "conservative")
DIP_WEIGHT = 0.30
TREND_UNIVERSE = list(trend.DEFAULTS["universe"])

# Research-only account that gives the trend sleeve (almost) the whole budget,
# so its curve reads as "trend alone". Never used by the live/paper engine.
TREND_ALONE = CapitalProfile(
    id="research_trend_alone", capital=100_000.0, allowed_asset_classes=frozenset({"etf"}),
    fractional=True, min_order_notional=50.0, max_positions=25,
    sleeve_budgets={TREND: 0.95}, max_symbol_weight=0.25, max_gross_exposure=0.90,
    cash_reserve_pct=0.05,
)


# ------------------------------------------------------------------ data
def load_csv_dir(path: str, symbols: list, start: str) -> dict:
    out = {}
    for sym in symbols:
        for name in (f"{sym.lower()}.csv", f"{sym.lower()}.us.csv", f"{sym}.csv"):
            fp = os.path.join(path, name)
            if os.path.exists(fp):
                df = pd.read_csv(fp)
                df.columns = [c.strip().lower() for c in df.columns]
                df["date"] = pd.to_datetime(df["date"])
                df = df.set_index("date").sort_index()
                df = df.loc[df.index >= pd.Timestamp(start), ["open", "high", "low", "close"]]
                if not df.empty:
                    out[sym] = df.astype(float)
                break
    return out


def load_alpaca(symbols: list, start: str) -> dict:
    from config import Config
    from portfolio.validate_etf import fetch_daily_adjusted

    if not (Config.ALPACA_API_KEY and Config.ALPACA_API_SECRET):
        sys.exit("No Alpaca data credentials — set ALPACA_API_KEY / ALPACA_API_SECRET, or use --csv-dir.")
    return fetch_daily_adjusted(symbols, start)


# ------------------------------------------------------------------ run
def run_validation(bars: dict, capital: float = 100_000.0) -> dict:
    dip_runs = {s: run_dip_backtest(bars, capital, s) for s in SCENARIOS}
    trials = [sr for r in dip_runs.values() if (sr := per_period_sharpe(r.daily_returns())) is not None]
    base = dip_runs["base"]
    out = {
        "dip": {
            "scenarios": {s: metrics_from_equity(r.equity) for s, r in dip_runs.items()},
            "trades": {s: trade_stats(r) for s, r in dip_runs.items()},
            "walk_forward_base": walk_forward(base.equity),
            "tail_base": tail_dependence(base.equity),
            "deflated_sharpe": deflated_sharpe_ratio(base.daily_returns(), trials) if trials else None,
        },
        "window": f"{base.equity.index[0].date()}..{base.equity.index[-1].date()}" if len(base.equity) else "-",
    }
    if "SPY" in bars:
        out["spy_buy_hold"] = metrics_from_equity(buy_hold_equity(bars["SPY"], capital))

    trend_syms = [s for s in TREND_UNIVERSE if s in bars]
    if len(trend_syms) >= 3:
        tbars = {s: bars[s] for s in trend_syms}
        combo = {}
        for s in ("base", "conservative"):
            t_eq = run_portfolio_backtest(tbars, TREND_ALONE, [Sleeve(trend)], s).equity
            mixed = combine_equities({"trend": t_eq, "dip": dip_runs[s].equity},
                                     {"trend": 1 - DIP_WEIGHT, "dip": DIP_WEIGHT}, capital)
            combo[s] = {"trend_alone": metrics_from_equity(t_eq),
                        "trend70_dip30": metrics_from_equity(mixed)}
        out["combined"] = combo
        out["combined_walk_forward_base"] = walk_forward(
            combine_equities({"trend": run_portfolio_backtest(tbars, TREND_ALONE, [Sleeve(trend)], "base").equity,
                              "dip": base.equity},
                             {"trend": 1 - DIP_WEIGHT, "dip": DIP_WEIGHT}, capital))
    out["gates"] = evaluate_gates(out)
    return out


def evaluate_gates(v: dict) -> dict:
    d = v["dip"]
    base, cons = d["scenarios"]["base"], d["scenarios"]["conservative"]
    folds = [f for f in d["walk_forward_base"] if f.get("n")]
    pos_folds = sum(1 for f in folds if f.get("cagr", 0) > 0)
    tail = d["tail_base"] or {}
    dsr = (d.get("deflated_sharpe") or {}).get("dsr")
    g = {
        "1_base_positive": base.get("cagr", -1) > 0,
        "2_conservative_not_deeply_negative": cons.get("cagr", -1) >= -0.01,
        "3_walk_forward_3_of_4_positive": pos_folds >= 3,
        "4_ex_best10_positive": tail.get("ex_best10", -1) > 0,
        "5_drawdown_within_15pct": base.get("max_drawdown", 1) <= 0.15,
        "7_deflated_sharpe_095": (dsr is not None and dsr >= 0.95),
    }
    combo = v.get("combined", {}).get("base")
    if combo:
        g["6_beats_cash_and_improves_trend_sharpe"] = (
            base.get("cagr", -1) > 0 and
            combo["trend70_dip30"].get("sharpe", 0) > combo["trend_alone"].get("sharpe", 0))
    else:
        g["6_beats_cash_and_improves_trend_sharpe"] = None   # trend bars not supplied
    blocking = ("1_base_positive", "3_walk_forward_3_of_4_positive", "6_beats_cash_and_improves_trend_sharpe")
    g["verdict"] = "PAPER-ELIGIBLE" if all(g[k] for k in g if k != "verdict") else (
        "FAIL — do not paper-trade" if any(g[k] is False for k in blocking) else "INCOMPLETE / REVIEW")
    return g


# ------------------------------------------------------------------ render
def _row(label, m):
    if not m or not m.get("n"):
        return f"| {label} | — | — | — | — |"
    return (f"| {label} | {m['cagr']*100:.1f}% | {m['sharpe']:.2f} | "
            f"{m['max_drawdown']*100:.1f}% | ${m['final_equity']:,.0f} |")


def render_markdown(v: dict, source: str) -> str:
    H = "| | CAGR | Sharpe | MaxDD | Final |\n|---|---|---|---|---|"
    L = [f"# INDEX_DIP_IBS_V1 validation — {source} bars, simulated fills ({v['window']})\n",
         "## Dip sleeve alone (own $100k budget, cash at 0%)", H]
    for s in SCENARIOS:
        L.append(_row(s, v["dip"]["scenarios"][s]))
    if "spy_buy_hold" in v:
        L.append(_row("SPY buy & hold", v["spy_buy_hold"]))
    t = v["dip"]["trades"]["base"]
    if t.get("n_trades"):
        L.append(f"\nBase trades: {t['n_trades']} ({t['trades_per_year']}/yr), win rate "
                 f"{t['win_rate']*100:.0f}%, average {t['avg_trade_bps']} bps, best "
                 f"{t['best_trade_pct']}%, worst {t['worst_trade_pct']}%, in market "
                 f"{t['exposure_pct_days']}% of days.")
    L += ["\n## Walk-forward folds (base)", H]
    for f in v["dip"]["walk_forward_base"]:
        L.append(_row(f.get("window", "?"), f))
    tail = v["dip"]["tail_base"]
    if tail:
        L.append(f"\nTail: total {tail['total_return']*100:.1f}%, ex-best-10 days {tail['ex_best10']*100:.1f}%.")
    dsr = v["dip"].get("deflated_sharpe")
    if dsr:
        L.append(f"Deflated Sharpe {dsr['dsr']:.2f} over {dsr['n_trials']} trials.")
    if "combined" in v:
        L += ["\n## Trend alone vs 70% trend + 30% dip", H]
        for s, c in v["combined"].items():
            L.append(_row(f"{s}: trend alone", c["trend_alone"]))
            L.append(_row(f"{s}: 70/30", c["trend70_dip30"]))
    L.append("\n## Gates (pre-stated, spec §8)")
    for k, val in v["gates"].items():
        L.append(f"- {k}: {val}")
    return "\n".join(L)


def main() -> None:
    ap = argparse.ArgumentParser(description="INDEX_DIP_IBS_V1 validation (real bars, simulated fills)")
    ap.add_argument("--start", default="2016-01-01")
    ap.add_argument("--csv-dir", default="", help="folder of daily CSVs; omit to use Alpaca")
    ap.add_argument("--dip-only", action="store_true", help="skip the trend comparison")
    args = ap.parse_args()

    symbols = list(dip.DEFAULTS["universe"]) + ([] if args.dip_only else
                                                [s for s in TREND_UNIVERSE if s not in dip.DEFAULTS["universe"]])
    if args.csv_dir:
        bars, source = load_csv_dir(args.csv_dir, symbols, args.start), "CSV"
    else:
        bars, source = load_alpaca(symbols, args.start), "Alpaca"
    if not any(s in bars for s in dip.DEFAULTS["universe"]):
        sys.exit("No SPY/QQQ/IWM bars found.")
    print(render_markdown(run_validation(bars), source))


if __name__ == "__main__":
    main()
