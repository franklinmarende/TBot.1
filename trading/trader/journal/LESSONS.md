# Lessons

Newest first. Each entry has a date, a status (hypothesis / supported / rejected), the evidence
(trade count, numbers) and what it means for the bot.

## 2026-12-04: quant-projects.zip, 50/200 moving-average crossover vs just holding (pre-registered)
- Tested in its own venv (`C:\Users\frank\quant-projects`, outside this repo), with the pass rule written
  down first (`PREREG.md` there). Yahoo daily closes 2015 to 2026, cash earns 4%, fees 5 bps a change for
  SPY and QQQ and 25 bps for BTC-USD (Alpaca taker).
- **No proven edge on any of the three.** The walk-forward pick (100/250) beat holding on the unseen
  2022–2026 part for SPY, QQQ and BTC. But every bootstrap interval spans zero, and the wins come from 2–5
  trades, mostly avoiding 2022.
- **Supported: just holding was the stronger result.** Full-period CAGR with buy-and-hold was SPY 14.2%,
  QQQ 18.7% and BTC 58% (Sharpe 0.61 / 0.70 / 0.97). The crossover cuts drawdowns, not risk-adjusted
  return.
- Meaning: the bar any bot must clear is an index fund, and the ORB bot (about zero edge) doesn't clear it.
  The crossover is a drawdown-control idea for a long-term holding, not a trading edge. P-11 (crypto)
  stays closed.
## 2026-12-04: P-9 fails its pre-registered out-of-sample test (100 new stocks, 3 years)
- **Rejected: P-9 (breadth 4+ after 10:00).** On 100 liquid stocks it was not chosen on, in 5 groups
  of 20, it lost −0.335R a day with the 0.15% stress costs (t −7.86) and −0.137R a day at normal costs
  (t −3.24). That holds in all groups, years and halves. Its result on the bot's own 20 stocks was
  overfitting, as the council warned (1 of 8 variants tried).
- **Supported: the ORB rule itself has no edge** beyond the 20 stocks either. With no filter it lost
  −0.166R a day at 0.05% costs on the 100 new stocks, even though those stocks are today's survivors,
  which should flatter a long breakout rule.
- Meaning: the live bots are a measurement of execution, not a path to profit. Any new idea needs a
  frozen spec and this kind of out-of-sample test before it trades.
## 2026-12-04: 3-year replay of the bot's own rules (orb_lab.py, 5,344 entries)
- **Supported: the ORB strategy as configured has about zero edge.** With the first 6 trades a day
  at today's sizing, it made +$6.01/day from Feb 2024 to Jun 2025 and lost −$5.61/day from Jul 2025
  to Dec 2026. Over 3 years that's +$74 in total. The 5 live trades so far (all winners) are not
  representative.
- **Supported: the or-mid stop is worse than or-low** with every target, in both halves (P-8).
- **Supported: the target size hardly matters** (1R, 1.5R, 2R and 3R are all within ±0.01R).
  Break-even stops, trailing stops and a MACD exit don't help.
- **Supported: the time machine's past-R gate doesn't predict anything.** The trades it skips do
  as well as the ones it passes (P-1).
- **Hypothesis: breadth matters.** The first breakout of the day loses in both halves. Waiting for
  10:00 and 4+ breakouts among the 20 was positive in both halves (+$5.46 / +$4.75 a day), but
  t is only 1.2–1.6 (P-9).
- **Rejected: picking symbols by their past results.** The 10 best symbols of the first half did
  no better in the second half (−0.008R vs −0.026R).
- Sizing: the $1,500 order cap decides the size in 87% of entries, so the average risk is $26, not
  $50 (P-10).
## 2026-12-03: first session under the new settings (3 trades, +$68.24, avg +0.69R)
- **AMD:** 3 sh, entry $477.60, **target hit** at $491.37 (or-low/1R plan), +$41.31, +1.09R.
  Predicted sim −0.03R, target 28%.
- **INTC:** 24 sh, entry $62.27, flat by close $62.62, +$8.50, +0.27R. Predicted −0.03R, target 32%.
- **QCOM:** 9 sh, entry $166.88, flat by close $168.93, +$18.43, +0.71R. Predicted +0.06R, target 17%.
- **Running totals (n=5, all closed):** 5 wins / 0 losses, total +$121.60, avg realized +0.81R vs
  avg predicted sim −0.02R (gap +0.83R). Profit factor undefined (no losers). Exits: 4 flat by
  close, 1 target, 0 stops. Under the new settings only: 3 trades, +$68.24, avg +0.69R.
- **Hypothesis (n=5, still means nothing):** realized R keeps beating the prediction by ~0.8R.
  Both trading days were up days, and no trade has hit its stop yet. The first losing day will
  tell more than more winners. Predicted-R buckets wait for 10+ trades.
- **Note:** 2 of 3 plans were the new or-low/1R exit (the Monte Carlo grid picks it), so targets
  are closer: AMD reached one. Track 1R vs 2R plans separately once there are enough.
- **Gates:** only the time machine's past-R gate stopped anything today (TSLA −0.12, HOOD −0.16,
  MRVL −0.12, all just under −0.10). "news check failed" was 0 of 3 stops (0%) on the first day
  after P-3. All-time it's 2 of 11 (18%), all from Dec 1. P-3 on track; judge after more days.
- **Reliability (supported):** 0 errors, all positions flat after the close, no open orders
  (checked on Alpaca at review time). The P-2 close-out fix is now on `main` (`671fd5e`) and
  closed INTC and QCOM cleanly on its first live run.
- **Options shadow (day 1):** wheel sold 4 puts (INTC 57P, BAC 45P, WFC 78P, NU 11.5P), $239
  premium, securing $19,150 in total, nearly 2× the $10,000 budget; fine for shadow, but a real
  second account would need that much cash. Gamma bought a SPY 735 straddle (Jan 15) for $3,282,
  hedged −20 SPY at $740.56, marked −$142.80. No realized P&L yet.

## 2026-12-03: settings change (your decision), so compare results before and after it
- Budget $4,500 → **$10,000**. Trades a day 3 → **6**. Orders a day 10 → 20.
- Max loss per trade $30 → **$50**. Max daily loss $150 → **$300** (6 full stop-outs).
- Position cap 66% → **15%** of the budget ($1,500), with max order $4,000 → $1,500, so 6
  positions fit in the $9,000 left after the 10% cash buffer. Before, one $2,000–3,000 position
  could starve the rest.
- At these prices the $50 loss limit and the $1,500 cap give about the same size: AMD 3 shares,
  PLTR 8, TSLA 3. Dollar risk per trade is similar to before, with twice as many trades possible.
- Trades from 2026-12-03 on are under these settings. Keep them apart from earlier trades when
  judging the strategy.

## 2026-12-02: whole session missed, network down (0 trades)
- **Supported (reliability):** the PC couldn't resolve DNS (`getaddrinfo failed`) from 09:12 ET
  to about 15:10 ET. That's 148 errors in a row, and the entry window (9:45–10:30) passed
  without one successful cycle. Nov 24 had a shorter outage of the same kind. The bot survived,
  but nobody was told. See P-4.
- **Note:** the close-out fix (P-2) went live today, but it wasn't exercised, because there was
  nothing to close.

## 2026-12-01: first live paper trades (2 trades, +$53.36, avg +1.00R)
- **AMD:** 2 shares, entry $447.84, sold at the 15:55 close-out for $464.03, +$32.38, +1.24R.
  Predicted: sim −0.06R, target hit in 3% of runs.
- **PLTR:** 5 shares, entry $176.30, sold at the close-out for $180.50, +$20.98, +0.76R.
  Predicted: sim −0.04R, target hit in 0% of runs.
- **Hypothesis (n=2, means nothing yet):** the trades did far better than predicted (+1.00R
  realized vs −0.05R predicted). It was a strong trend day: AMD closed +8.5% and PLTR +7.3% on
  the day. The time machine resamples the stock's last 60 days, so it can't see a trend day
  coming. Over many trades, check whether realized R depends more on the market's day than on
  the prediction.
- **Supported (bug seen live):** the 15:55 close-out failed on its first try. It cancelled AMD's
  bracket legs, waited 1 second, then tried to sell while Alpaca still held the shares for those
  orders (403, `held_for_orders: 2`). The error also stopped the close-out before it reached PLTR.
  The next cycle, 65 seconds later, sold both. If that had happened at 15:59, both positions
  would have stayed open overnight with no stop. This is audit finding H4. See P-2.
- **Hypothesis:** the news check costs trades through errors, not only through bad news.
  "news check failed" blocked AMZN and NVDA. A dividend-deadline headline about META was tagged
  "capital" and blocked it. That's 3 of the 6 symbols scanned today. See P-3.

## 2026-12-01: starting point (from the audit and history before the loop)
- **Status:** supported (backtest).
- **Evidence:** the 2-year hourly backtest of the live setup, `orb_long_nogate`, averaged −0.037R
  over 9,488 trades (t ≈ −5). With the time machine gate (`orb_long_gated`) it averaged about
  −0.019R. From Nov 17 to Nov 30 the bot placed no trades, because every candidate failed the
  time machine at +0.05R.
- **Meaning:** the edge is negative before costs, and the gate only reduces the loss. On
  2026-12-01 the gates were lowered to −0.10R so the bot would collect paper trades. Treat
  everything it trades now as data collection, not proof of an edge.
- **Watch:** whether realized R tracks the time machine's predicted R. The time machine has no
  costs and picks the best of 6 exits, so expect realized R to come in below predicted.
