# Strategy report (2026-12-03)

Every strategy tested for the autopilot so far, the three Alpaca example repos, and what is running.
All figures are after 0.05% round-trip costs. "t (by day)" averages each day's trades into one
number first, because trades on the same day move together.

## 1. What's running now

| Bot | What it trades | Mode | Account | Schedule |
|---|---|---|---|---|
| Autopilot (`trader-autotrade`) | ORB long on 8 large caps, 1 to 3 trades a day, flat by 15:55 | **paper orders** | PA3ZEPONQ | "Day Trader Autopilot", weekdays 16:15 Nairobi |
| Options wheel (`trader-options`) | cash-secured puts, then covered calls, on 12 stocks under $100, $20k budget | **shadow** (no orders) | none: simulated from live quotes | "Options Bots (shadow)", weekdays 16:20 Nairobi |
| Gamma scalping (`trader-options`) | one SPY straddle (30–60 days to expiry), delta-hedged with shares | **shadow** (no orders) | same as above | same task |

Settings changed this week: time machine minimums −0.10R (Dec 1), and entries until **12:00 ET**
(Dec 3) and set back to 10:30 the same day (P-7).

## 2. Day-trading strategies: 2 years of hourly bars, 60 stocks (`strategy_lab.py`)

None is robust (robust means t > 3, positive in 75% or more of quarters, and profit factor
above 1.1). The best and the worst:

| Strategy | Trades | avg R | Win % | PF | Sharpe | max DD (R) | t (by day) |
|---|---|---|---|---|---|---|---|
| Quiet first hour, then ORB, 1R target | 560 | +0.016 | 52 | 1.06 | 0.12 | −11 | 0.13 |
| Gap and go | 3,519 | −0.030 | 47 | 0.92 | −0.58 | −22 | −0.87 |
| ORB when QQQ is in an uptrend | 5,950 | −0.038 | 47 | 0.81 | −3.3 | −27 | −4.3 |
| **ORB, no gate (what the bot trades)** | 9,349 | −0.038 | 46 | 0.81 | −2.8 | −41 | −4.6 |
| ORB with a tighter stop (midpoint) | 9,349 | −0.067 | 44 | 0.80 | −3.3 | −71 | −5.5 |
| **New high of day after 11:30** | 6,746 | −0.037 | 44 | 0.78 | −3.5 | −37 | −5.7 |

The full table of 36 variants is in `trading/forwardtest/strategy_lab.txt`.

## 3. Alpaca Momentum-Trading-Example, adapted (`momentum_lab.py`, 60 days of 5-min bars)

**Original:** stocks priced $2–13 and up more than 4%. It buys a break of the first 15 minutes'
high between 9:45 and 10:30 when MACD(12,26) is positive and rising, and MACD(40,60) is positive
and rising. The stop goes at the last swing low and the target at 3R. It sells when MACD(13,21)
turns negative below the entry or above the target, and flattens 15 minutes before the close.

**Adapted:** the bot's 59 large caps, 5-minute bars, long only, one entry per stock per day.

| Day move | Entries until | Exits | Trades | avg R | Win % | PF | max DD (R) | t (by day) |
|---|---|---|---|---|---|---|---|---|
| > 4% | 10:30 | MACD (original) | 160 | **+0.171** | 41 | **1.55** | −3.6 | −0.01 |
| > 4% | 12:00 | MACD | 235 | +0.118 | 40 | 1.34 | −4.9 | −0.37 |
| > 4% | 10:30 | bot bracket (2R, 15:55) | 160 | +0.035 | 46 | 1.10 | −5.7 | −1.01 |
| > 2% | 10:30 | MACD | 374 | +0.034 | 41 | 1.11 | −5.2 | 0.07 |
| > 2% | 12:00 | bot bracket | 559 | −0.051 | 44 | 0.87 | −9.0 | −1.34 |

What this shows:
- **The MACD exit beats the bot's bracket exit in all 4 pairs.** It cuts losers early and lets
  winners run past 2R.
- **Entries after 10:30 are worse in all 4 pairs.** The hourly lab agrees: breakouts after 11:30
  lose (t −5.7).
- **Not proven:** the per-trade result is positive (+0.17R, PF 1.55), but by day it's about zero
  (t ≈ 0) over only 37 days. A few big days carry it. It's worth forward-testing in shadow mode,
  not trading on yet.

## 4. Alpaca options examples, adapted (`trader-options/options_bots.py`)

| | options-wheel (original) | Adapted here |
|---|---|---|
| Expiry window | 0–21 days defined but never applied | 7–21 days, applied |
| Yield formula | filter and score disagree | one formula |
| Order type | market | sell at the bid, buy at the ask |
| Take profit / stop | none | buy back at 50% of the premium; stop out when it costs 3x the premium |
| Wide quotes | not checked | skip if the spread is over 25% of the mid |
| Budget | `MAX_RISK` 80,000, whole account | `budget_usd` 20,000, its own state |
| Danger | `--fresh-start` sells everything | no liquidate-all at all |

| | gamma-scalping (original) | Adapted here |
|---|---|---|
| Exit | **none** | take profit at +25% of cost, max loss $600, close at 7 days to expiry, kill switch |
| Premium cap | none | $4,000 |
| Hedging | every 5 s when delta is over 2 per share | at most once a minute, over a 20-share band, capped at 300 shares |
| Greeks | QuantLib, paid data | Black-Scholes from the free feed (no extra installs) |
| Underlying | NVDA | SPY (a cheaper straddle per dollar of gamma) |

**Live check (Dec 2 quotes, throwaway state):**
- The wheel would sell 6 puts (INTC, HOOD, SOFI, F, NU, T, at 9–16 days and delta 0.21–0.30),
  securing $18,500.
- Gamma would buy a SPY 740 straddle expiring Jan 15 for $3,071, at 15% implied volatility.

**Not backtestable:** this pack has no historical options data, so both are forward-tested in
shadow mode. They switch to real paper orders only on a second Alpaca paper account
(`"mode": "paper"` plus `ALPACA_OPTIONS_API_KEY` / `ALPACA_OPTIONS_SECRET_KEY`). The code refuses
the autopilot's account (PA3ZEPONQ) and any live account.

## 5. Bottom line
- The autopilot's ORB strategy has a negative edge over 2 years, with t below −4 on 9,000+
  trades. Its two winning paper trades on Dec 1 don't change that.
- The most promising lead is the momentum example's **MACD exit with a "> 4% on the day" filter**,
  limited to entries before 10:30. Next step: shadow-test it for 30+ trades (P-6).
- Widening the window to 12:00 most likely adds losing trades (P-7).
- The options bots are an unrelated kind of return: premium selling and long volatility. Judge
  them on their shadow P&L after 4–6 weeks.
