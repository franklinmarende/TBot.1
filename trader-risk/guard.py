#!/usr/bin/env python3
"""Fail-closed pre-trade guard: the last check before the autopilot sends an order to Alpaca.

check.py decides whether a trade fits your rules, from the trader/ files. The guard runs after it, right
before the order goes out, on the EXACT order Alpaca will get and on what Alpaca itself reports (positions
and account). It asks one question: is this order inside hard account limits, whatever a plan file, a stale
price or a bug says? Missing or unreadable data DENIES the order. Checks run in this order and the first
failure is the verdict:

  shape       symbol and side present, qty a positive number (whole shares unless "fractional": true),
              a price to value it with
  asset       stocks and ETFs only (no option or crypto symbols), unless "allow_options": true
  blocked     a buy of a ticker on your "blocked" list
  size        qty x price over max_order_usd
  exposure    everything open plus this buy over guard.max_total_exposure_usd
              (default: "budget", or account equity when there is no budget)
  leverage    that exposure over guard.max_leverage x equity (default 1.0, or 2.0 with "allow_margin": true)
  buying      a buy over Alpaca's buying_power
  orders      max_orders_per_day orders already sent today

A sell that only reduces a position is never blocked by the money limits: getting out must always work.

Adapted from HKUDS/Vibe-Trading agent/src/live/enforcement.py (MIT License, Copyright (c) 2026 Vibe-Trading
Contributors). The license text is in trader-timemachine/THIRD_PARTY_NOTICES.md. Standard library only.

    from guard import check
    ok, why = check(tool_input, price, positions, account, orders_today, cfg)
"""

import math
import re

STOCK = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
OCC = re.compile(r"^[A-Z]{1,6}\d{6}[CP]\d{8}$")


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _held(positions, symbol):
    for p in positions:
        if str(p.get("symbol", "")).upper() == symbol:
            return _num(p.get("qty"))
    return 0.0


def check(order, price, positions, account, orders_today, cfg):
    """Return (ok, reason). order: the tool_input Alpaca will get. positions / account: Alpaca's
    /v2/positions list and /v2/account dict, or None if they could not be read (which denies a buy)."""
    cfg = cfg or {}
    g = cfg.get("guard") or {}
    sym = str(order.get("symbol") or "").strip().upper()
    side = str(order.get("side") or "").lower()
    if not sym or side not in ("buy", "sell"):
        return False, "guard: the order is missing a symbol or side"
    qty = _num(order.get("qty"))
    if qty is None or qty <= 0:
        return False, "guard: qty must be a positive number, got %r" % (order.get("qty"),)
    if not cfg.get("fractional") and qty != int(qty):
        return False, "guard: %s shares is not a whole number (fractional is off)" % order.get("qty")
    if OCC.match(sym) or not STOCK.match(sym) or "/" in sym:
        if not (cfg.get("allow_options") and OCC.match(sym)):
            return False, "guard: %s is not a stock or ETF symbol" % sym
    if orders_today is None or orders_today + 1 > int(cfg.get("max_orders_per_day", 10)):
        return False, "guard: %s orders sent today, max %s" % (orders_today, cfg.get("max_orders_per_day", 10))

    if positions is None:
        if side == "buy":
            return False, "guard: open positions could not be read (fail-closed)"
        positions = []
    held = _held(positions, sym)
    if side == "sell" and held is not None and held >= qty:
        return True, "PASS (exit)"
    if side == "buy" and sym in {str(s).upper() for s in cfg.get("blocked") or []}:
        return False, "guard: %s is on the blocked list" % sym

    px = _num(price)
    if px is None or px <= 0:
        return False, "guard: no price to value the order with (fail-closed)"
    notional = qty * px
    cap = _num(cfg.get("max_order_usd"))
    if cap is not None and notional > cap + 0.005:
        return False, "guard: order is $%.2f, max_order_usd is $%.2f" % (notional, cap)

    if not isinstance(account, dict):
        return False, "guard: the account could not be read (fail-closed)"
    equity = _num(account.get("equity"))
    if equity is None or equity <= 0:
        return False, "guard: account equity is missing or not positive (fail-closed)"
    values = []
    for p in positions:
        v = _num(p.get("market_value"))
        if v is None:
            return False, "guard: open position %s could not be valued (fail-closed)" % p.get("symbol")
        values.append(abs(v))
    exposure = sum(values) + (notional if side == "buy" else -min(notional, abs(held or 0) * px))
    max_exp = _num(g.get("max_total_exposure_usd")) or _num(cfg.get("budget")) or equity
    if exposure > max_exp + 0.005:
        return False, "guard: exposure would be $%.2f, max $%.2f" % (exposure, max_exp)
    lev_cap = _num(g.get("max_leverage")) or (2.0 if cfg.get("allow_margin") else 1.0)
    if exposure / equity > lev_cap + 1e-9:
        return False, "guard: exposure would be %.2fx equity, max %.2fx" % (exposure / equity, lev_cap)
    if side == "buy":
        bp = _num(account.get("buying_power"))
        if bp is None:
            return False, "guard: buying power is missing (fail-closed)"
        if notional > bp + 0.005:
            return False, "guard: order is $%.2f, buying power is $%.2f" % (notional, bp)
    return True, "PASS"
