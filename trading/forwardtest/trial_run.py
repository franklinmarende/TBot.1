"""Dress rehearsal: run the forward pipeline over the last N completed sessions into ./trial (real ledger untouched)."""
import sys, os, shutil, collections, csv
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import multi

N = int(sys.argv[1]) if len(sys.argv) > 1 else 10
trial = os.path.join(multi.HERE, "trial")
shutil.rmtree(trial, ignore_errors=True); os.makedirs(os.path.join(trial, "cache"))
multi.HERE, multi.CACHE = trial, os.path.join(trial, "cache")

Q = multi.sessions(multi.GATE_SYMBOL, multi.now_utc())
days = multi.full_days(Q)[-N:]
multi.FORWARD_START = days[0]
print("Trial over %d sessions: %s to %s\n" % (len(days), days[0], days[-1]))
multi.catch_up()
print()
multi.scorecard()

rows = list(csv.DictReader(open(os.path.join(trial, "multi_ledger.csv"))))
print("\nPer day, total R by strategy:")
by = collections.defaultdict(lambda: collections.defaultdict(float))
for r in rows: by[r["date"]][r["strategy"]] += float(r["R"])
names = list(multi.STRATS)
print("%-11s" % "date" + "".join("%19s" % n for n in names))
for d in days:
    print("%-11s" % d + "".join("%19s" % ("%+.2f" % by[d][n] if n in by[d] else "-") for n in names))
