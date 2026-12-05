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
- Evidence 2026-12-04 (`orb_lab.py`, 3 years of 5-minute bars): the past-R gate as built has no
  predictive power. Entries it passes: +0.005R a trade (holdout −0.030R). Entries it skips: +0.009R
  (holdout +0.029R). The trades it skips do no worse, so it only cuts the number of trades. P-9
  tests a filter that did help in both halves.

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
  - 2026-12-04, your request ("put the options bot on autopilot"): the WHEEL places real paper
    orders from today's 16:20 run, on account PA3ZVKVCS (the retired P-9 account; keys
    ALPACA_P9_*).
    - Gamma scalping is OFF, as the council advised: it loses by design at retail costs.
    - The $20,000 budget and every wheel limit are unchanged.
    - Fixed a paper-mode bug first (`78b3a46`): unfilled orders could be placed again.
    - The Dec 3 shadow positions are archived, not carried over.
    - The council's caution stands: the wheel earns a premium for taking stock-market risk and is not
      a proven edge. Judge it against just holding the same stocks.
  - 2026-12-04, your request: wheel `budget_usd` $20,000 → $100,000. Its other limits are percentages or
    multiples and stay. It still sells one put per stock, so with 12 stocks it can tie up only about
    $57–62k at today's prices. The stock autopilot stays at $10,000.
  - Same day, your OK: per-stock sizing (`20f0b64`). The wheel now sells as many puts on a stock as fit in
    budget ÷ 12 (about $8,300 each), at least 1, at most 10, and no more than a tenth of the open
    interest. That's about $85–89k in use at today's prices. Cheap stocks (F, SOFI, NU) get 6–7 puts,
    so their moves matter more.

## P-6 Shadow-test the momentum example's MACD exit and "> 4% day move" filter  (2026-12-03)
- Change: run the adapted momentum rules (`momentum_lab.py`, > 4%, entries 9:45–10:30, MACD exits)
  in shadow beside the autopilot, then compare with the autopilot's ORB trades.
- Evidence: over 60 days of 5-minute bars, 160 trades at +0.171R, PF 1.55. The MACD exit beat
  the bracket exit in all 4 comparisons. But by day t ≈ 0, so it's unproven.
- How we'd know: 30+ shadow trades with average R > 0.05 and PF > 1.2. Then propose it for paper.
- Risk: none while it's in shadow.
- Status: open
- Evidence 2026-12-04 (`orb_lab.py`): on the bot's own ORB entries over 3 years, the MACD(13,21)
  exit is worse than a bracket (−0.005R vs +0.011R a trade; holdout −0.019R vs −0.017R). A "> 4% on
  the day" filter helped in both halves (+0.104R / +0.022R a trade), but with few trades (488 in
  3 years). The MACD-exit part of P-6 is not supported. The > 4% filter part is still worth shadowing.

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

## P-8 Drop the midpoint stop (or-mid) from the exit search  (2026-12-04)
- Change: `autotrade.mc_stops` ["or-low", "or-mid"] → ["or-low"]. The Monte Carlo search would
  still choose the target (1R / 1.5R / 2R), but always with the stop at the range low.
- Evidence (`orb_lab.py`, Alpaca 5-minute bars Feb 2024 – Dec 2026, 20 symbols, 5,344 entries):
  or-mid is worse than or-low with every target, in both halves. With a 1.5R target, the
  holdout (Jul 2025 on) is −0.059R vs −0.017R per trade. With the bot's first 6 trades a day,
  that's −$9.67/day vs −$5.61/day. The search picked or-mid for TSLA and HOOD on Dec 3.
- Expected effect: about +0.03R to +0.04R per trade on the trades where it would have picked
  or-mid. Fewer trades get skipped for a "stop too tight" plan.
- How we'd know it worked: after 30 trades, no or-mid plans in `trades.csv`, and the R of
  or-low/1R vs 2R plans is tracked separately.
- Risk: low. A wider stop means fewer shares per trade at the same max loss, but the $1,500
  order cap already decides the size in 87% of trades.
- Status: APPROVED and applied 2026-12-04 (`67755b3`). `mc_stops` is now ["or-low"]. Read each cycle
  from config, so it applies from the 2026-12-04 session.

## P-9 Only take breakouts after 10:00, when 4+ of the 20 stocks have broken out  (2026-12-04)
- Change (entries): two new conditions before vetting a breakout.
  - (a) The breakout bar closes after 10:00 ET.
  - (b) At least 4 of the 20 symbols have closed above their own opening range by then. That is
    market breadth, known in real time.
  - New settings `autotrade.min_breakout_time` "10:00" and `autotrade.min_breadth` 4, both off by
    default.
- Evidence (`orb_lab.py` section 6, first 6 trades a day, today's sizing):
  | Rule set | Discovery (Feb 2024 – Jun 2025) | Holdout (Jul 2025 – Dec 2026) |
  |---|---|---|
  | Today's rules | +$6.01/day | −$5.61/day |
  | (a) + (b) | +$5.46/day (t 1.6) | +$4.75/day (t 1.2) |
  - It was the only combination of the 8 tried that is positive in both halves.
  - The pattern behind it: days with 1–5 breakouts lose about −0.2 to −0.45R a trade, and days with
    10+ win. The first breakout of the day loses in both halves (−0.06R / −0.11R).
- Expected effect: about half as many trades (1,657 vs 3,507 over 3 years, about 2.4 a day),
  each slightly positive instead of about zero.
- How we'd know it worked: run it in shadow first (log what (a)+(b) would have taken) for
  30+ trades, and compare with the trades the bot actually takes.
- Risk: t is only 1.2–1.6 and 8 combinations were tried, so this may be luck. Fewer trades
  means slower data.
- Status: APPROVED 2026-12-04 as a SHADOW test (`d94e888`, `be08ae8`, 11 tests).
  - `p9_mode` is "shadow": the bot logs what P-9 would take or skip (log lines "P-9 SHADOW" and
    `journal/shadow_p9.csv`) and trades exactly as before. The new code loads at the 16:15 start.
  - `orb_lab.py --shadow-p9` scores the log on Alpaca bars, and the nightly review reports it.
  - Decide after 30+ "would take" trades. Switching it on (`p9_mode` "on") needs your OK.
  - 2026-12-04, your request: P-9 also runs ON, with real paper orders, in a second bot on a second
    Alpaca paper account (folder `trading/p9`, task "Day Trader Autopilot P-9", keys
    `ALPACA_P9_API_KEY` / `ALPACA_P9_SECRET_KEY`, same $10,000 budget and limits). It refuses
    PA3ZEPONQ. The original bot is unchanged, so the nightly review compares the two side by side.
  - PRE-REGISTERED out-of-sample test, written 2026-12-04 before running it (council verdict, your
    request). The spec is frozen in `trading/forwardtest/p9_oos.py`.
    - Universe: 100 liquid US stocks, none of the bot's 20, in 5 fixed groups of 20.
    - Rule: P-9 exactly. Or-low stop, 1.5R target, first 6 a day per group.
    - Costs: 0.05% plus a 0.10% stress (0.15% round trip).
    - Judged on DAILY R, not per trade, over Feb 2024 – Dec 2026.
    - **PASS** if the daily-R t ≥ 2.0 and the average daily R is positive in both halves.
    - **RETIRE** if t < 2.0. The P-9 bot would then be stopped, with your OK.
    - Known bias: the 100 are large today (survivorship), which flatters long breakouts.
  - RESULT 2026-12-04 (`p9_oos.txt`): **RETIRE.**
    - Daily R −0.335, t −7.86. Halves −0.363 / −0.308. All 5 groups and all 3 years are negative.
    - Even at the normal 0.05% costs it is −0.137R/day (t −3.24).
    - With no filter, these stocks lose −0.166R/day at 0.05%, so P-9 only loses less by trading less.
    - The +$4.75/day on the bot's own 20 stocks was overfitting.
    - RETIRED 2026-12-04 with your OK, before it ever traded:
      - the Windows task "Day Trader Autopilot P-9" is disabled, not deleted;
      - account PA3ZVKVCS is flat;
      - the original bot's `p9_mode` is "off".
      The code, `trading/p9` and the ALPACA_P9_* keys stay for any future second-account test.

## P-10 Position size: the $1,500 order cap halves the risk you set  (2026-12-04)
- Finding, not a change yet: `max_order_usd` 1500 and `max_position_pct` 15% of $10,000 cap
  every order at $1,500. In 87% of backtest entries that cap, not the $50 max loss, decides the
  size, so the average risk is $26 a trade. Live on Dec 3 it was $26–38.
- Options: (a) leave it. (b) Raise `max_order_usd` / `max_position_pct` (for example $3,000 /
  30%) so the $50 max loss decides. That about doubles dollar results, good or bad.
- Recommendation: (a) until 30 trades show a positive edge (P-1). Bigger size doesn't fix a
  zero edge.
- Status: open (your call)

## P-11 Crypto bot with the same rules: the council says don't build it  (2026-12-04)
- Request: a third bot for crypto that follows the stock autopilot's rules.
- Evidence (`trading/forwardtest/crypto_lab.py`, Alpaca crypto 5-minute bars, Jan 2024 – Dec 2026, BTC
  ETH SOL DOGE LTC AVAX LINK XRP, opening range anchored at 9:30 New York, 00:00 UTC and 08:00 UTC):
  - It loses before crypto fees. At stock-level 0.05% costs the holdout is −0.15R a trade (New York
    anchor) and −0.28R (00:00 UTC).
  - Alpaca's fees (0.25% taker / 0.15% maker a side) cost 0.5–1.0R a trade, because stops are only
    0.5–1% away. At taker fees it is −0.5R to −1.4R a trade. All 8 coins lose under every anchor, target
    and stop. At the bot's $50 risk that is about −$25 a trade, or −$75 to −$150 a day, 7 days a week.
  - Alpaca crypto has no bracket orders, so stops would live on the home PC around the clock.
- Council (4 seats, unanimous): don't build it, on paper or live. A 30-day shadow logger was rated the
  weakest option by all four seats, its author included.
- If you want crypto anyway:
  - Holding crypto is an investing decision, not a day-trading bot.
  - A slower daily-trend rule could be backtested offline, no earlier than month 2, judged against just
    holding BTC. The 8 coins move together, so they count as about one asset.
  - Before any live crypto, check whether Alpaca offers it to a Kenya-resident account, and Kenya's tax
    on digital assets.
- Reopen only if: a frozen crypto rule keeps a holdout average above +0.1R after 0.50% round-trip costs.
- Status: REJECTED for now by you, 2026-12-04 ("not now"). No crypto bot is built or run. Reopen only on
  the condition above.
## P-12 Wheel: skip earnings and ex-dividend dates  (2026-12-04, council loop 1, all 4 seats)
- Change: don't sell a put whose expiry spans the stock's next earnings date. Don't sell a covered
  call that is in the money across an ex-dividend date, because those get assigned early (T, PFE, KO,
  BAC and WFC pay dividends).
- Why: short puts lose most on overnight gaps, and the 3x stop can't fill inside a gap.
- Timing: puts sold now expire by about Dec 25, before January earnings, so this is needed by about
  Dec 20.
- Status: APPROVED and applied 2026-12-04 14:27 (`6b8eb84`). The earnings cache is filled each New York day. Earnings dates are estimated from
  each company's SEC earnings filings, and ex-dividend dates come from Alpaca's corporate actions.

## P-13 Wheel: cap exposure by sector and in total  (2026-12-04, council loop 1, 3 of 4 seats)
- Change: no more than about 25% of the budget per sector, for example banks (BAC, WFC) or fintech
  (SOFI, NU, HOOD), plus a cap on total short-put delta.
- Why: the 12 stocks tend to fall together. With per-stock sizing, about $88k of puts is close to one
  leveraged long bet on a sell-off.
- Status: APPROVED and applied 2026-12-04 (`57eb250`). `max_sector_pct` is 25 and `max_delta_pct` is 30. Neither binds at
  today's prices (fintech about $22k, book delta about $18k). They bite in a sell-off.

## P-14 Wheel: success and kill rule, written before results  (2026-12-04, council critique)
- Proposal: judge the wheel after 3 months against simply holding the same 12 stocks and the CBOE PUT
  index. Kill it, with your OK, if its paper drawdown passes 15% of the budget ($15k), or if it trails
  buy-and-hold on a risk-adjusted basis at 3 months.
- Note: the 3x-premium stop triggers on bid/ask quotes with spreads up to 25%, so it can fire on noise.
  Paper fills at the quote also flatter results compared with live.
- Status: open (your decision on the numbers)

## P-15 Keep the stock autopilot running?  (2026-12-04, council loop 1)
- Both out-of-sample tests failed: P-9 lost on 100 new stocks, and so did plain ORB.
- Options: (a) keep it, frozen, as a measurement of live fills and slippage; (b) pause its task.
- Status: open (your decision; nothing is built)
## P-16 Update the nightly-review prompt's wheel budget from $20,000 to $100,000  (2026-12-05)
- Change (review prompt only, not the bot): the scheduled task "autopilot-nightly-review" flags
  secured puts plus assigned stock over **$20,000** as URGENT. You raised the wheel's `budget_usd` to
  **$100,000** on 2026-12-04, and per-stock sizing now uses about $78–89k. So every night would raise
  a false URGENT. Change the prompt's limit to the config's `budget_usd`, or to $100,000.
- Evidence: 2026-12-04, the wheel's first paper day secured $78,450 in 11 short puts. That's within the
  $100,000 config budget and 3.9× the prompt's $20,000.
- Expected effect: URGENT flags only for a real budget breach.
- How we'd know it worked: the next nightly review compares secured cash with `budget_usd` and stays quiet
  below it.
- Risk: none to trading. If you meant $20,000 as a hard ceiling, keep the prompt and lower `budget_usd`
  instead.
- Status: APPROVED and applied 2026-12-05 (your OK). The nightly-review prompt now flags URGENT
  only when secured puts plus assigned stock exceed `wheel.budget_usd` in trading/options/config.json
  ($100,000). The same edit fixed the `--project` path in its status command, which bash had mangled.
