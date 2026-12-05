"""Nightly prep: build the day's journal in plain Python, then keep the PC awake for the review.

Council loop 2 (2026-12-05): the Dec 4 nightly review (a Claude scheduled task at 00:30 Nairobi)
stalled for about 4 hours, apparently because the PC went to sleep once the bots had exited. A
Claude task can't wake the PC; a Windows task can. This runs at 00:20 Nairobi, Tue-Sat, with
"wake the computer to run this task":
  1. review.py for the New York day that just ended: trades.csv, gates.csv, days/<date>.md
     (read-only towards Alpaca), so the numbers exist even if the Claude review never runs;
  2. keeps the PC awake for --awake-minutes (default 75), so the 00:30 Claude review can finish;
  3. a phone alert if review.py fails.
Weekends and holidays: review.py writes an empty day; nothing is traded either way.

    python nightly_prep.py --project C:\\Users\\frank\\day-trader-skill\\trading
"""
import argparse, os, sys, time, traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import autotrade as at  # noqa: E402


def stay_awake(minutes, sleep=time.sleep):
    """Hold off Windows sleep for `minutes` (released when the process exits)."""
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)  # CONTINUOUS | SYSTEM_REQUIRED
        except Exception:
            pass
    left = minutes * 60
    while left > 0:
        step = min(60, left)
        sleep(step)
        left -= step


def run_review(project, day):
    """-> (ok, message). review.py changes directory itself; restore it afterwards."""
    import review
    cwd = os.getcwd()
    try:
        code = review.main(["--date", day, "--project", project])
        return code == 0, "review.py exit %s" % code
    except SystemExit as e:
        return e.code in (0, None), "review.py exit %s" % e.code
    except Exception as e:
        return False, "review.py failed: %s: %s" % (type(e).__name__, str(e)[:200])
    finally:
        os.chdir(cwd)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--project", default=os.path.join(os.path.dirname(HERE), "trading"))
    ap.add_argument("--awake-minutes", type=float, default=75)
    ap.add_argument("--date", default=None, help="New York date (default: today in New York)")
    a = ap.parse_args(argv)
    day = a.date or at.ny_now().strftime("%Y-%m-%d")
    ok, msg = run_review(a.project, day)
    os.chdir(a.project)
    try:
        at.log("nightly prep %s: %s" % (day, msg))
    except Exception:
        pass
    if not ok:
        at.phone_push("Nightly prep failed %s" % day, msg + ". The Claude review may also be missing numbers.",
                      priority="high")
    stay_awake(a.awake_minutes)
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
