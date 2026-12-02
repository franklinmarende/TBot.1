# Making paper results carry over to a real account

Paper trading on Alpaca is easier than the real thing in six ways. Each section below says what
differs, how to measure it on paper now, and what to do before real money.

## 1. The pattern-day-trader rule (the biggest one)
- **Difference:** a margin account under $25,000 may make only 3 day trades in any 5 business
  days. The bot plans up to 6 a day. The paper account has $100k, so the rule never shows up.
- **Do one of these:**
  - **A cash account (recommended for $10k).** The PDT rule doesn't apply. Sale proceeds settle
    the next business day (T+1), so each dollar can buy only once a day. 6 positions of $1,500
    use $9,000 of settled cash, which fits. Keep `allow_margin: false`, as it is now.
  - **A margin account with $25,000 or more.**
  - **Or keep a margin account under $25k and limit it to 3 day trades in 5 days.**
- **Code to fix first:** the PDT guard counts only the bot's own log (audit M3). It must read
  Alpaca's `daytrade_count` and `pattern_day_trader`, and for a cash account it must check
  settled cash.

## 2. Fills and slippage
- **Difference:** paper orders fill at the quote, with no queue, no partial fills and no market
  impact. Real market orders on a breakout fill worse, often by several cents, and the stop fills
  worse in a fast drop.
- **Measure now:** for every paper trade, the review (`review.py`) already stores the planned
  entry and stop next to the actual fill. Track `fill − planned entry` and `exit − stop` in R.
- **Do before live:**
  - Run the backtests with 0.10% costs on top of the 0.05% already in, and check the edge survives.
  - Use marketable limit orders (limit = ask + a few cents) for entries, not market orders.
  - Size with the realistic loss: a $50 max loss can turn into $60–70 on a gap through the stop.

## 3. Data
- **Difference:** the signals come from free Yahoo bars, and Alpaca's free feed is IEX only
  (about 2–3% of volume). Live fills happen against the full market.
- **Do:** before live, compare the bot's signal prices with the price at the fill for 2 weeks.
  If they drift more than about 0.1R on average, pay for Alpaca's SIP feed or a real-time
  source.

## 4. Enough evidence
- **Now:** 2 closed paper trades (+$53, Dec 1). The 2-year backtest of the same ORB setup is
  negative (−0.038R, t −4.6). The settings changed on Dec 1 and again on Dec 3.
- **Bar before live:**
  - At least 50 closed paper trades under ONE set of settings.
  - Average R > 0 after the extra costs in section 2, profit factor > 1.2, day-clustered t > 2.
  - No change to the strategy during the count. A change restarts it.
- The nightly review (once it's scheduled) tracks this in `trades.csv`.

## 5. The computer running the bot
- **Difference:** on paper, a missed day or a stuck position costs nothing.
  - Dec 2 lost the whole session to a DNS outage.
  - Dec 1's close-out failed on its first try.
  - The task runs only while you're logged in.
- **Before live:**
  - Run it on an always-on machine: a small Windows VPS, or this PC with sleep off and the task
    set to "run whether user is logged on or not".
  - Have the outage alert (P-4) reach your phone, not just this PC.
  - Make the stop order GTC instead of DAY, or add a broker-side safety net, so an overnight
    position is never left without a stop.

## 6. Safety switches still open from the audit
| Item | Why it matters with real money |
|---|---|
| H1/H2 `client_order_id` + record before waiting for the fill | a timeout can leave an order that the bot neither tracks nor closes |
| H5 check positions and orders at startup | a restart forgets what is open |
| H6 the Alpaca MCP order tools skip the risk check | set them to "Needs approval", or don't connect the live account to them |
| M5 separate live keys + PAPER/LIVE flag + account-number check | a key mix-up would send real orders |
| M1 daily loss from real P&L, not planned risk | slippage can push the day past $300 unnoticed |

## 7. Go live in stages
1. **Paper only:** reach the evidence bar in section 4.
2. **Small live:** a cash account, budget $1,000–2,000, max loss $10 per trade. Run the live
   bot and the paper bot on the same signals for 2–4 weeks. Compare them trade by trade: fill
   gap, slippage in R, missed trades.
3. **Scale up** only if live R is within about 0.1R of paper R. Then raise the size in steps,
   for example doubling every 20 trades.
4. **Pre-set stop rules:** halt the live bot (`trader/STOP`) if live drawdown passes 10 R, or
   if live R trails paper by more than 0.15R over 20 trades.

Note: day-trading gains in a taxable account are short-term income, and wash-sale rules apply to
repeat trades in the same stock. Keep the broker's annual tax forms.
