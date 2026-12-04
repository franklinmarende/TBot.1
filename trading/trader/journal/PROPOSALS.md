# Proposals

Changes the nightly review suggests. Nothing here is applied until you write `APPROVED`
(or `REJECTED`) under it. A Claude session then applies approved ones on a git branch, with tests.

Template:

    ## P-<n> <title>  (<date>)
    - Change: <setting or code, from -> to>
    - Evidence: <trades / days / numbers>
    - Expected effect: <what should get better>
    - How we'd know it worked: <metric and threshold after N trades>
    - Risk: <what could get worse>
    - Status: open

## P-1 Revisit the -0.10R time machine gates after 30 paper trades  (2026-12-01)
- Change: none yet. Review `min_sim_avg_R` / `min_history_avg_R` (now −0.10) once 30 closed trades exist.
- Evidence: the gates were lowered on 2026-12-01 to collect data. The backtest edge is negative.
- Expected effect: settings chosen from the bot's own fills, not from the backtest.
- How we'd know it worked: compare realized R with predicted R in buckets
  (pred < −0.05, −0.05 to 0, > 0). If the higher buckets don't realize better, the gate has no signal.
- Risk: none until it's applied.
- Status: open

## P-2 Make the close-out wait for cancels and keep going after one failure  (2026-12-01)
- Change (bug fix, code): in `autotrade.py` `flatten()`, after cancelling a symbol's open orders,
  poll until they're cancelled and the shares are free (`qty_available == qty`), with a timeout.
  Then close the position, confirm it's gone, retry if not, and carry on to the next symbol when
  one fails. Also move the close-out earlier (for example 15:50) so retries have room before 16:00.
  This is batch 2 of the audit fix plan.
- Evidence: 2026-12-01 15:55:15 ET, `DELETE /v2/positions/AMD` → 403 "insufficient qty available"
  (`held_for_orders: 2`). PLTR was skipped. Both were sold on the retry at 15:56.
- Expected effect: no failed first close-out, and no position left open overnight without a stop.
- How we'd know it worked: no close-out ERROR lines in `days/*.md` for 20 sessions. Tests with
  mocked Alpaca cover the slow cancel, a failure on one symbol, and a position that won't close.
- Risk: low. Exit behaviour only, and entries don't change.
- Status: APPROVED 2026-12-02. Fixed on branch `fix/flatten-closeout` (worktree
  `C:\Users\frank\day-trader-skill-flatten`), with 7 new tests. Not merged into `main` yet, so the
  scheduled bot still runs the old close-out. The 15:50 close-out time was not changed, because it's
  a setting.
  - Nightly review 2026-12-03: `671fd5e` is now on `main`. First live run closed INTC and QCOM
    with no errors. Keep counting sessions toward the 20-session check.

## P-5 Paper-test Alpaca's options-wheel and gamma-scalping bots, kept apart from the autopilot  (2026-12-02)
- What they are (read from GitHub 2026-12-02):
  - **options-wheel** (Apache-2.0): sells cash-secured puts at delta 0.15–0.30. If assigned, it
    sells covered calls. One contract per symbol, with a `MAX_RISK` budget (80,000 by default). It
    runs a few times a day and has no stop-loss or rolling. It assumes it controls the whole account,
    and `--fresh-start` liquidates ALL positions.
  - **gamma-scalping** (MIT): buys one ATM straddle (30–90 days to expiry, NVDA by default) and
    delta-hedges with shares every few seconds. It has no exit, no max loss and no kill switch, and
    the README says it hasn't been stress-tested.
- Why not inside the autopilot: both hold positions for days or weeks and trade options. The
  autopilot closes everything by 15:55, and its risk check blocks options
  (`allow_options: false`). Neither repo has a backtest, and this pack has no historical options
  data. A cash-secured put on a $100 stock ties up $10,000, more than the $4,500 budget.
- Proposal: run each in its own folder, against a **separate Alpaca paper account** (Alpaca allows
  more than one), so their positions, P&L and liquidations can't touch the autopilot. Add the
  missing guards first: a max loss and a kill-switch file for both, and an exit rule for
  gamma-scalping. The nightly review would track them as separate strategies.
- Needs from you: a second paper account and its keys, set as environment variables. Never paste
  keys in chat.
- Status: APPROVED 2026-12-03. Built in `trader-options/options_bots.py` with 17 tests. Running
  in SHADOW mode from 2026-12-03 (Windows task "Options Bots (shadow)", weekdays 16:20 Nairobi).
  Real paper orders wait for the second account. See STRATEGIES.md section 4.

## P-6 Shadow-test the momentum example's MACD exit and "> 4% day move" filter  (2026-12-03)
- Change: run the adapted momentum rules (`momentum_lab.py`, > 4%, entries 9:45–10:30, MACD exits)
  in shadow beside the autopilot, then compare with the autopilot's ORB trades.
- Evidence: over 60 days of 5-minute bars, 160 trades at +0.171R, PF 1.55. The MACD exit beat
  the bracket exit in all 4 comparisons. But by day t ≈ 0, so it's unproven.
- How we'd know: 30+ shadow trades with average R > 0.05 and PF > 1.2. Then propose it for paper.
- Risk: none while it's in shadow.
- Status: open

## P-7 Put the entry window back to 10:30  (2026-12-03)
- Change: `no_entries_after` 12:00 → 10:30. You widened it on 2026-12-03.
- Evidence: breakouts after 11:30 lose over 2 years (6,746 trades, −0.037R, t −5.7). In the
  momentum test, entries until 12:00 did worse than until 10:30 in all 4 comparisons.
- Expected effect: fewer, better trades.
- Risk: fewer trades, so data comes in more slowly.
- Status: APPROVED and applied 2026-12-03. `no_entries_after` is back to 10:30.

## P-4 Alert when the bot can't reach Alpaca during market hours  (2026-12-02)
- Change (code, reliability): after about 5 minutes of "cannot reach Alpaca" during market hours,
  send a Windows toast or phone alert. Send another when the connection comes back. If a position
  is open while the network is down, say so loudly: the bracket stop is still at the broker, but
  the 15:55 close-out can't run.
- Evidence: 2026-12-02, DNS failures from 09:12 to about 15:10 ET (148 errors) meant the whole
  entry window was missed and nobody knew. Nov 24 had about 40 minutes of the same.
- Expected effect: you find out within minutes and can fix the network, instead of after the close.
- How we'd know it worked: the next outage produces an alert within 5 minutes.
- Risk: none to trading.
- Status: APPROVED and merged 2026-12-02 (`f1cd474`, 8 tests). Windows notification only, because
  phone push needs a service you choose. The bot loads it on its next start (Dec 3, 16:15 Nairobi).

## P-3 Stop the news check blocking trades by failing  (2026-12-01)
- Change: (a) find out why `news.py` fails, for example a timeout or a rate limit on Yahoo or SEC,
  and retry once before skipping. (b) Review the "capital" tag: a dividend-deadline article tripped it.
- Evidence: 2026-12-01: AMZN and NVDA were skipped with "news check failed". META was skipped on
  "Own Nvidia by Dec. 2 to Qualify for Its Dec. 23 Dividend…" (tagged capital).
- Expected effect: more candidates get judged on their merits. Strategy rules don't change.
- How we'd know it worked: "news check failed" drops below 5% of gate stops in `gates.csv`.
- Risk: more trades, and the strategy's expected value is still unproven (see P-1). Part (b)
  changes which news blocks a trade, so it needs your OK.
- Status: APPROVED and applied 2026-12-03 (`a2bed97`, 16 tests).
  - Cause found: `news.py` crashed on a read timeout (an uncaught `TimeoutError`, so exit 1 with no
    output). It now reports the timeout in its notes. The bot retries once after 5 s and gives the
    reason in the skip, for example "news check failed (headlines for NVDA: ... TimeoutError)".
  - Exit 1 from `news.py` means "nothing new", not a failure, so it no longer causes a skip. The bot
    passes `--all`, so every item in the 18-hour window is judged.
  - (b) A Yahoo headline only blocks a stock when it names the ticker or the company (a name list
    for the 20 symbols in `autotrade.py`, extendable with `autotrade.news_names` in config). SEC
    filings and symbols with no name list keep the old rule. The keyword list itself is unchanged.
  - Live check before the Dec 3 open: all 20 symbols passed the news gate. GOOGL ("capital") and
    COIN ("halt") would have been skipped under the old rule.
  - How we'd know it worked: "news check failed" under 5% of gate stops in `gates.csv`.
