# The improvement loop

Every US trading day, after the close, a scheduled Claude run ("Autopilot: nightly review")
works through these steps:

1. **Measure.** `python trader-autotrade/review.py` reads the bot's log and its Alpaca paper fills.
   It writes `days/<date>.md` and updates `trades.csv` and `gates.csv`.
2. **Learn.** It compares each trade with what the time machine predicted, and checks which gates
   stopped which setups. Lessons backed by evidence go in `LESSONS.md`.
3. **Propose.** Changes to settings or code go in `PROPOSALS.md`, each with its evidence and a
   test that would prove it right or wrong.
4. **Notify.** It sends one short push notification with the day's result.
5. **Human gate.** You approve a proposal by writing `APPROVED` under it. A later Claude session
   applies it, with tests, on a git branch. The nightly run never applies anything itself.

## Hard rules for the nightly run
- Read-only towards the broker: it never places, changes or cancels an order.
- It never edits `config.json`, the code, the scheduled tasks or the kill switch.
- It never reads, prints or logs API keys.
- No lesson from fewer than 20 closed trades counts as more than a "hypothesis". A setting
  change needs at least 30 closed trades of evidence, or a clear bug.
- Exception: if a bot position is still open after the close, or the day's loss passed
  `max_daily_loss_usd`, it notifies right away and proposes `trader/STOP`. It does not create
  that file itself.

## Files
| File | What |
|---|---|
| `trades.csv` | one row per bot trade: fills, R, how it exited, what was predicted |
| `gates.csv` | per day, how many candidates each gate stopped |
| `days/<date>.md` | the day's report |
| `LESSONS.md` | what the loop has learned, dated, with evidence |
| `PROPOSALS.md` | changes waiting for your yes |
