# Wheel backtest: pre-registered (2026-12-05, written before any run)

Data: Alpaca historical option bars (daily, trades only; first bar 2024-01-18; no historical bid/ask)
and Alpaca daily stock bars. Period: entries 2024-02-01 to 2026-11-13, marked to 2026-12-03.

Rules: the live wheel's rules as of 2026-12-05, applied once a day at the close.
- The same 12 stocks: F SOFI BAC INTC T PFE KO CSCO NU HOOD UBER WFC. $100,000 budget, sized per stock.
  - Each stock gets budget/12, about $8,333.
  - At least 1 contract and at most 10.
  - The total stays within the budget.
  - Sector cap: 25% per sector.
- Puts:
  - 7-21 days to expiry, put delta 0.15-0.30, yield between 4% and 100% a year.
  - The best score wins (options_bots.pick).
  - Only one position per stock at a time.
- Delta and implied vol: Black-Scholes from the bar's close.
- A contract counts as offered on a day only if it traded that day (has a bar).
- Exits, checked on each day's close:
  - take profit when the cost to buy back is at most 50% of the premium;
  - stop when it is at least 3x the premium;
  - otherwise hold to expiry.
- Expiry: below the strike, the put is assigned (100 shares per contract at the strike). Then the wheel
  sells covered calls (same deltas, strike at or above cost), and the shares are called away above the
  strike.
- P-12: no put whose expiry falls within 7 days of an earnings date, from SEC 8-K item 2.02 filings.
  NU uses bursts of 6-K filings.
- Fills: the bar close moved against the wheel by a haircut. Selling gets close x (1 - h), buying pays
  close x (1 + h), with at least $0.01. The main run uses h = 5%; a stress run uses h = 15%.
  Cash earns nothing.

Benchmark: $100,000 split equally across the same 12 stocks on day one and held to the end.

PASS (for the main run, h = 5%) only if ALL of these hold:
1. The wheel's total return is above 0.
2. The wheel's daily Sharpe is at least the benchmark's.
3. The wheel's max drawdown is no deeper than the benchmark's.
4. The wheel is positive in both halves (2024, and 2025 to 2026).

Otherwise: NO PROVEN EDGE. That would support P-14's kill rule.
Known biases:
- Same 12 stocks picked today (survivorship).
- Daily fills only, at bar closes.
- Contracts that didn't trade that day are invisible.
- One mostly-rising market period.
