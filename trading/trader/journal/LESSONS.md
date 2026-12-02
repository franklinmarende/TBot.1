# Lessons

Newest first. Each entry has a date, a status (hypothesis / supported / rejected), the evidence
(trade count, numbers) and what it means for the bot.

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
