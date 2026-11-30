---
name: trader-autotrade
description: >-
  Autopilot. Runs the whole day-trader pack on its own during US market hours
  and places the trades that clear every gate, with no yes per trade: scan for
  opening-range breakouts, check the news, time the entry, plan the stop and
  target, replay it in the time machine, size it, pass trader-risk, then send
  a bracket order to Alpaca and close everything by 3:55 PM New York time.
  Paper account by default. Use when the user says "trade for me", "autopilot",
  "auto trade", "run the bot", "start/stop autotrading", "kill switch",
  "what did the bot do today", or asks to schedule the pack.
argument-hint: "[check | run --dry-run | run --loop | flatten | log]"
---

# trader-autotrade

Everything the pack does by hand, on a loop, with orders placed straight
through Alpaca's API. It replaces only the per-trade "yes". Every other gate
still applies and none of them can be skipped from here.

`${CLAUDE_SKILL_DIR}` is this folder. Run from the project folder that holds `trader/`.

```bash
python "${CLAUDE_SKILL_DIR}/autotrade.py" check            # settings, keys, account, market clock
python "${CLAUDE_SKILL_DIR}/autotrade.py" run --dry-run    # one cycle, every gate, places nothing
python "${CLAUDE_SKILL_DIR}/autotrade.py" run --loop       # until flat_by; waits for the open
python "${CLAUDE_SKILL_DIR}/autotrade.py" flatten          # close what it opened today, now
python "${CLAUDE_SKILL_DIR}/autotrade.py" log              # today's decisions
```

## The gates, in order, for every candidate

1. **Kill switch.** If `trader/STOP` exists: no new trades, open ones are closed.
2. **Market clock** from Alpaca: open, inside `no_entries_before` .. `no_entries_after`.
3. **Scan**: opening-range breakouts on `autotrade.symbols`, or on the morning's daily scan.
4. **News** (last `news_hours`): skip on any tag in `skip_news_tags`
   (default halt, risk, legal, capital), or a move over `skip_if_moved_pct`.
5. **Entry**: the breakout must have triggered (a 5-minute close above the range).
6. **Exit plan**: stop `or-mid`, target `1R`, flat by 15:55.
7. **Time machine**: simulated avg R >= `min_sim_avg_R`, the same rule on past
   sessions avg R >= `min_history_avg_R` over at least `min_history_trades`.
8. **Budget**: shares sized to `max_loss_per_trade_usd`.
9. **trader-risk PASS**: max loss, daily loss, trades a day, reward:risk, window, size, cash.
10. **Bracket order** to Alpaca (entry, stop-loss, take-profit), logged in
    `trader/state/broker.json` with the reply "yes (standing autotrade approval)".

One new trade per cycle. At `flat_by` it cancels the bracket legs and closes the position.

## Settings: `trader/config.json`

All of trader-budget's settings, plus an `"autotrade"` block
(`autotrade.config.example.json` here has the full list):

```json
"paper": true,
"autotrade": { "enabled": true, "live_acknowledged": false, "symbols": [] }
```

Real money needs **both** `"paper": false` and `"live_acknowledged": true`.

## Keys

Alpaca API keys go in Windows environment variables, typed by the user in
their own PowerShell, never in the chat and never in a file in this repo:

```powershell
setx ALPACA_API_KEY "your key"
setx ALPACA_SECRET_KEY "your secret"
```

Paper keys and live keys are different. Switching to live means new keys.

## Rules for Claude

- Never ask for, read out or write the API keys.
- Never set `live_acknowledged` or `"paper": false` yourself. The user edits those.
- Never raise `max_loss_per_trade_usd`, `max_daily_loss_usd` or `budget` without
  the user naming the new number.
- "Stop", "kill it", "stop trading": create `trader/STOP` and run `flatten`.
- Not financial advice. Most day traders lose money.
