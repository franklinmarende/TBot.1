"""Watchdog: a phone alert when a bot has stopped while the market is open. READ ONLY.

Council loop 1 (2026-12-04), all four seats: the biggest gap was a bot dying silently (a crash, a
reboot, a task that never started) while it has positions. The Alpaca outage alert inside the
autopilot can't fire if the autopilot itself is dead, so this runs as its own Windows task.

Every run (every 10 minutes is enough), during New York market hours only:
  - stock autopilot: the last line of trader/state/autotrade.log must be under 15 minutes old
    (it logs every cycle, every 1-5 minutes), unless it is disabled or trader/STOP exists;
  - options wheel: options/state/heartbeat.json must be under 15 minutes old (written every loop),
    unless the wheel is disabled or options/STOP exists.
A bot that goes quiet alerts once (high priority); when it comes back, one "back" alert. The last
check runs at 15:50 New York, because the autopilot exits after its 15:55 close-out.
Outside market hours (Alpaca's clock), on holidays and weekends it does nothing.

It never places, changes or cancels orders. Keys: the autopilot's (only GET /v2/clock).

    python watchdog.py --project C:\\Users\\frank\\day-trader-skill\\trading
"""
import argparse, datetime, json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import autotrade as at  # noqa: E402

STATE = "trader/state/watchdog.json"
STALE_MIN = 15
LAST_CHECK = 15 * 60 + 50          # New York minutes: the autopilot exits after 15:55
STAMP = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) ET")


def last_log_time(path):
    """New York time of the last stamped line of a log, or None."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 8192))
            tail = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(tail):
        m = STAMP.match(line)
        if m:
            return datetime.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
    return None


def heartbeat_time(path):
    hb = at.read_json(path, {}) or {}
    try:
        return datetime.datetime.strptime(hb.get("t", ""), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def bots_to_watch(cfg, auto, opt_cfg, v1_cfg=None):
    """[(name, how to get its last sign of life)] for the bots that should be running."""
    out = []
    if auto.get("enabled") and not os.path.exists(at.STOP_FILE):
        out.append(("Stock autopilot", lambda: last_log_time(at.LOG)))
    wheel_on = (opt_cfg.get("wheel") or {}).get("enabled", True) and opt_cfg.get("mode", "shadow") in ("paper", "shadow")
    if opt_cfg and wheel_on and not os.path.exists("options/STOP"):
        out.append(("Options wheel", lambda: heartbeat_time("options/state/heartbeat.json")))
    # the second wheel (P-18 V1, its own account) is watched once its keys are set
    v1 = v1_cfg or {}
    if (v1 and (v1.get("wheel") or {}).get("enabled", True) and not os.path.exists("options_v1/STOP")
            and at.env_value(v1.get("alpaca_key_env") or "ALPACA_V1_API_KEY")):
        out.append(("Wheel V1", lambda: heartbeat_time("options_v1/state/heartbeat.json")))
    return out


def check(now, watched, state):
    """-> (alerts [(title, body, priority)], new state). Pure: easy to test."""
    day = now.strftime("%Y-%m-%d")
    down = dict(state.get("down", {})) if state.get("day") == day else {}
    alerts = []
    for name, last in watched:
        age = None if last is None else (now - last).total_seconds() / 60
        if age is None or age > STALE_MIN:
            if name not in down:
                seen = "never today" if last is None or last.strftime("%Y-%m-%d") != day else \
                    "%d min ago (%s ET)" % (age, last.strftime("%H:%M"))
                alerts.append(("%s is NOT RUNNING" % name,
                               "Market is open but its last sign of life was %s. Check the PC and the Windows "
                               "task; open positions keep their broker-side orders." % seen, "high"))
                down[name] = now.strftime("%H:%M")
        elif name in down:
            alerts.append(("%s is back" % name, "Running again (was down since %s ET)." % down.pop(name), "default"))
    return alerts, {"day": day, "down": down}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--project", default=os.path.join(os.path.dirname(HERE), "trading"))
    ap.add_argument("--dry-run", action="store_true", help="print, don't alert")
    a = ap.parse_args(argv)
    os.chdir(a.project)
    now = at.ny_now()
    m = now.hour * 60 + now.minute
    try:
        cfg, auto = at.load_config()
        clock = at.make_api(cfg).clock()
    except Exception as e:                  # no keys / no network: the autopilot's own alert covers it
        print("watchdog: cannot read Alpaca's clock: %s" % e)
        return 0
    if not clock.get("is_open") or m < 9 * 60 + 40 or m > LAST_CHECK:
        print("watchdog: market closed or outside 9:40-15:50 ET; nothing to check")
        return 0
    opt_cfg = at.read_json("options/config.json", {}) or {}
    v1_cfg = at.read_json("options_v1/config.json", {}) or {}
    alerts, state = check(now, [(n, f()) for n, f in bots_to_watch(cfg, auto, opt_cfg, v1_cfg)], at.read_json(STATE, {}) or {})
    for title, body, pr in alerts:
        print("ALERT %s: %s" % (title, body))
        if not a.dry_run:
            at.phone_push(title, body, priority=pr)
    if not a.dry_run:
        at.write_json(STATE, state)
    if not alerts:
        print("watchdog: all watched bots alive")
    return 0


if __name__ == "__main__":
    sys.exit(main())
