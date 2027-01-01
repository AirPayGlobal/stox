# Pre-Registration — `INDEX_DIP_IBS_V1`

**Index ETF short-term dip-buying on Internal Bar Strength (long/cash, 1-day hold)**

> **This is a frozen pre-registration (blueprint §4A, §7.1).** It is committed
> BEFORE any result on real bars is viewed. Any change to universe, signal,
> threshold, holding period, sizing, costs or gates creates a **new version**
> (`INDEX_DIP_IBS_V2`) and a fresh untouched test. Registry state:
> **REGISTERED** (implemented, not yet validated, not tradeable).
> Config hash: set by `strategy/index_dip_ibs.config_hash()`.

## 1. Hypothesis & economic rationale

When a liquid equity-index ETF closes near the bottom of its daily range, the
next session's return is on average positive (short-horizon reversal of
liquidity-driven selling; "buy the panic"). Published evidence (Quantpedia,
"The Internal Bar Strength Effect Thirteen Years Later", 2013–2026 out of
sample, 15 ETFs, frictionless): long rule IBS < 0.10, exit next close, CAGR
5.05%, Sharpe 1.11, MaxDD 6.3% — down from ~18% CAGR before 2013, so the edge
has **decayed** and costs were **not** modelled. This test asks whether what is
left survives realistic costs on SPY/QQQ/IWM.

Role in the portfolio: a **diversifying second sleeve** next to `ETF_TREND_V1`
(planned split 70% trend / 30% dip). It sits in cash roughly nine days in ten,
so its value is added return and smoother monthly P&L, not standalone size.

## 2. Universe

`SPY, QQQ, IWM`. No other symbols. Must pass tradability checks at decision time.

## 3. Data

Daily OHLC bars, split/dividend adjusted. Primary: Alpaca daily bars
(2016-01-04 → present, free with the account). Optional research source: any
long-history daily CSV (e.g. Stooq) for 2000 → 2015, kept separate from the
live path and fingerprinted in the report.

## 4. Signal (frozen)

For each symbol on decision day *t*:

    IBS_t = (C_t − L_t) / (H_t − L_t)      (undefined if H_t == L_t → no signal)

**Enter long** when `IBS_t < 0.10`. Backtest uses the official close as the
decision price; live uses the price at ~15:50 New York time as a proxy for
`C_t` and the session's high/low so far. That proxy gap is a **known
approximation** the paper test must measure.

## 5. Execution & holding (frozen)

- Entry: market-on-close on day *t*.
- Exit: market-on-close on day *t+1*, unconditionally (exactly one session).
- If a signal fires again on *t+1*, the position is closed and re-opened
  (modelled as a fresh round trip with full costs — no netting credit).
- No stops, no targets, no pyramiding.

## 6. Sizing (frozen)

- Each active signal gets **1/3 of the sleeve budget** (= 10% of total capital
  at a 30% sleeve). At most three positions (one per symbol). Unused budget is
  cash. No leverage.

## 7. Costs (frozen)

The shared equity execution scenarios (`portfolio/execution.py`), applied on
**both** legs of every round trip:

| Scenario | Per side (bps) | Notes |
|---|---|---|
| ideal | 0 | diagnostic only, never used for approval |
| base | 2.5 (½ of 3 bps spread + 1 bps slippage) | central estimate |
| conservative | 31 (6 + 5 + 20 bps adverse gap) | stress; punitive for MOC orders by design |

Cash earns 0% in the backtest (conservative; a T-bill ETF would add yield).

## 8. Gates (§7.6, stated before the run)

1. Base scenario CAGR > 0 after costs.
2. Conservative scenario not deeply negative (CAGR ≥ −1%/yr).
3. At least 3 of 4 walk-forward folds positive under base; no monotonic decay
   to negative.
4. Not dependent on a few days: ex-best-10-days total return > 0.
5. Sleeve max drawdown ≤ 15% under base.
6. Beats cash, **and** the 70/30 trend+dip combination has a higher Sharpe than
   trend alone under base (the sleeve's job is to improve the portfolio).
7. Deflated Sharpe ≥ 0.95 under base, counting every scenario run as a trial.

Fail gate 1, 3 or 6 → **do not paper-trade**; record the result and run trend alone.

## 9. What this pre-registration does NOT allow

No tuning of the 0.10 threshold, the universe or the holding period after seeing
results. A "better" variant found afterwards is a new hypothesis (V2) that needs
its own untouched test.
