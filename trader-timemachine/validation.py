"""Is a backtest result real, or luck? Overfitting and robustness checks for lists of trade results in R.

Standard library only (Python 3.8+). Ported and simplified from HKUDS/Vibe-Trading (MIT License, Copyright (c) 2026
Vibe-Trading Contributors): agent/src/quantlib/multipletesting.py and agent/backtest/validation.py.
See THIRD_PARTY_NOTICES.md in this folder.

Sharpe figures here are PER TRADE (mean R / stdev R), never annualised, because PSR and DSR pair the Sharpe
with the number of observations behind it.

* probabilistic_sharpe_ratio: confidence that the true per-trade Sharpe beats a benchmark (default 0),
  allowing for skew and fat tails.
* deflated_sharpe_ratio: the same, but the benchmark is the Sharpe the best of N tried variants would reach
  by luck alone. Use it whenever a result is "the best of several things I tried".
* probability_of_backtest_overfitting: CSCV. Across many in-sample/out-of-sample splits, how often the
  in-sample winner lands in the bottom half out of sample. Above 0.5 means the selection is fitting noise.
* benjamini_hochberg: false-discovery-rate control across many p-values.
* bootstrap_sharpe_ci: resample trades to get a confidence interval on the per-trade Sharpe and total R.
* monte_carlo_drawdown: shuffle the trade order to see the range of drawdowns the same trades could produce.
* window_consistency: split the trades into consecutive windows and count how many were profitable.
"""
import itertools
import math
import random
import statistics

EULER_MASCHERONI = 0.5772156649015329
GAUSSIAN_KURTOSIS = 3.0
MIN_OBSERVATIONS = 2
_NORMAL = statistics.NormalDist()


def _finite(xs):
    return [float(x) for x in xs if x is not None and math.isfinite(float(x))]


def sharpe_ratio(returns, ddof=1):
    """Per-observation Sharpe: mean / stdev. NaN when there is no dispersion."""
    v = _finite(returns)
    if len(v) < 2:
        raise ValueError(f"sharpe_ratio needs at least 2 observations, got {len(v)}")
    m = sum(v) / len(v)
    var = sum((x - m) ** 2 for x in v) / (len(v) - ddof)
    return m / math.sqrt(var) if var > 0 else float("nan")


def moments(returns):
    """(skew, kurtosis) of the returns; kurtosis is NON-excess (3 for a normal distribution)."""
    v = _finite(returns)
    n = len(v)
    if n < 3:
        return 0.0, GAUSSIAN_KURTOSIS
    m = sum(v) / n
    s2 = sum((x - m) ** 2 for x in v) / n
    if s2 <= 0:
        return 0.0, GAUSSIAN_KURTOSIS
    skew = sum((x - m) ** 3 for x in v) / n / s2 ** 1.5
    kurt = sum((x - m) ** 4 for x in v) / n / s2 ** 2
    return skew, kurt


def probabilistic_sharpe_ratio(observed_sharpe, n_observations, benchmark_sharpe=0.0, skew=0.0,
                               kurtosis=GAUSSIAN_KURTOSIS):
    """P(true Sharpe > benchmark). PSR = Z[(SR - SR*) sqrt(T-1) / sqrt(1 - g3 SR + (g4-1)/4 SR^2)]."""
    for name, val in (("observed_sharpe", observed_sharpe), ("benchmark_sharpe", benchmark_sharpe),
                      ("skew", skew), ("kurtosis", kurtosis), ("n_observations", n_observations)):
        if not math.isfinite(val):
            raise ValueError(f"{name} must be finite, got {val}")
    if n_observations < MIN_OBSERVATIONS:
        raise ValueError(f"need at least {MIN_OBSERVATIONS} observations, got {n_observations}")
    if kurtosis < 1.0:
        raise ValueError(f"kurtosis must be non-excess (>= 1, 3 for a normal), got {kurtosis}")
    var_term = 1.0 - skew * observed_sharpe + (kurtosis - 1.0) / 4.0 * observed_sharpe ** 2
    if var_term <= 0:
        raise ValueError("skew and kurtosis are inconsistent with this Sharpe (variance term <= 0)")
    z = (observed_sharpe - benchmark_sharpe) * math.sqrt(n_observations - 1) / math.sqrt(var_term)
    return _NORMAL.cdf(z)


def expected_maximum_sharpe(n_trials, trial_sharpe_std):
    """Sharpe the best of n_trials reaches by luck alone (expected max of N independent normals)."""
    if not (math.isfinite(n_trials) and math.isfinite(trial_sharpe_std)):
        raise ValueError("n_trials and trial_sharpe_std must be finite")
    if n_trials < 1 or trial_sharpe_std < 0:
        raise ValueError("n_trials must be >= 1 and trial_sharpe_std >= 0")
    if n_trials == 1 or trial_sharpe_std == 0:
        return 0.0
    qa = _NORMAL.inv_cdf(1.0 - 1.0 / n_trials)
    qb = _NORMAL.inv_cdf(1.0 - 1.0 / (n_trials * math.e))
    return trial_sharpe_std * ((1.0 - EULER_MASCHERONI) * qa + EULER_MASCHERONI * qb)


def deflated_sharpe_ratio(observed_sharpe, n_trials, n_observations, trial_sharpe_std, skew=0.0,
                          kurtosis=GAUSSIAN_KURTOSIS, confidence=0.95):
    """Deflate the best observed Sharpe by how many variants were tried. Returns a dict; 'survives' is the verdict."""
    if not 0 < confidence < 1:
        raise ValueError("confidence must be in (0, 1)")
    bar = expected_maximum_sharpe(n_trials, trial_sharpe_std)
    dsr = probabilistic_sharpe_ratio(observed_sharpe, n_observations, bar, skew, kurtosis)
    return {"observed_sharpe": observed_sharpe, "expected_max_sharpe_by_luck": bar, "dsr": dsr,
            "n_trials": n_trials, "n_observations": n_observations, "survives": dsr > confidence,
            "confidence": confidence}


def deflated_sharpe_for(best_returns, all_trial_returns, confidence=0.95):
    """Convenience: DSR of `best_returns`, given the return lists of every variant tried (including the best)."""
    sharpes = [sharpe_ratio(r) for r in all_trial_returns if len(_finite(r)) >= 2]
    sharpes = [s for s in sharpes if math.isfinite(s)]
    std = statistics.pstdev(sharpes) if len(sharpes) > 1 else 0.0
    skew, kurt = moments(best_returns)
    sr = sharpe_ratio(best_returns)
    return deflated_sharpe_ratio(sr, max(1, len(all_trial_returns)), len(_finite(best_returns)), std,
                                 skew, kurt, confidence)


def p_value_mean_positive(returns):
    """One-sided p-value that the mean is <= 0 (normal approximation of a t-test). For benjamini_hochberg."""
    v = _finite(returns)
    if len(v) < 2:
        return 1.0
    sd = statistics.stdev(v)
    if sd == 0:
        return 0.0 if statistics.mean(v) > 0 else 1.0
    t = statistics.mean(v) / sd * math.sqrt(len(v))
    return 1.0 - _NORMAL.cdf(t)


def benjamini_hochberg(p_values, fdr=0.05):
    """Which hypotheses survive at false-discovery rate `fdr`. Returns dict with rejected / adjusted, input order."""
    if not 0 < fdr < 1:
        raise ValueError("fdr must be in (0, 1)")
    p = [float(x) for x in p_values]
    if not p:
        raise ValueError("p_values is empty")
    if any(not math.isfinite(x) or x < 0 or x > 1 for x in p):
        raise ValueError("every p-value must be finite and in [0, 1]")
    n = len(p)
    order = sorted(range(n), key=lambda i: p[i])
    cutoff = 0
    for rank, i in enumerate(order, 1):
        if p[i] <= rank / n * fdr:
            cutoff = rank
    adjusted_sorted = [0.0] * n
    running = 1.0
    for rank in range(n, 0, -1):
        running = min(running, n / rank * p[order[rank - 1]])
        adjusted_sorted[rank - 1] = min(1.0, running)
    rejected, adjusted = [False] * n, [0.0] * n
    for rank, i in enumerate(order, 1):
        rejected[i] = rank <= cutoff
        adjusted[i] = adjusted_sorted[rank - 1]
    return {"rejected": rejected, "adjusted_p_values": adjusted, "n_rejected": sum(rejected), "fdr": fdr}


def _avg_rank(values, idx):
    """1-based average rank of values[idx] among values (ties share their average rank)."""
    x = values[idx]
    below = sum(1 for v in values if v < x)
    equal = sum(1 for v in values if v == x)
    return below + (equal + 1) / 2.0


def probability_of_backtest_overfitting(matrix, n_splits=8):
    """CSCV. matrix: rows = periods (e.g. months), columns = variants, values = that period's R.

    For every way of picking half the blocks as in-sample, take the variant with the best in-sample Sharpe and
    see where it ranks out of sample. PBO = share of splits where it ranks at or below the median."""
    if n_splits < 4 or n_splits % 2:
        raise ValueError("n_splits must be an even number >= 4")
    rows = [list(map(float, r)) for r in matrix]
    if not rows or len(rows[0]) < 2:
        raise ValueError("need at least 2 variants (columns)")
    k = len(rows[0])
    size = len(rows) // n_splits
    if size < 2:
        raise ValueError(f"{len(rows)} rows split {n_splits} ways leaves < 2 rows per block")
    blocks = [rows[i * size:(i + 1) * size] for i in range(n_splits)]

    def sr(rs, j):
        try:
            s = sharpe_ratio([r[j] for r in rs])
        except ValueError:
            return float("nan")
        return s

    logits, is_best, oos_best = [], [], []
    for chosen in itertools.combinations(range(n_splits), n_splits // 2):
        ins = [r for i in chosen for r in blocks[i]]
        outs = [r for i in range(n_splits) if i not in chosen for r in blocks[i]]
        in_s = [sr(ins, j) for j in range(k)]
        finite = [j for j in range(k) if math.isfinite(in_s[j])]
        if not finite:
            continue
        best = max(finite, key=lambda j: in_s[j])
        out_s = [sr(outs, j) for j in range(k)]
        fo = [j for j in range(k) if math.isfinite(out_s[j])]
        if best not in fo or len(fo) < 2:
            continue
        vals = [out_s[j] for j in fo]
        omega = _avg_rank(vals, fo.index(best)) / (len(fo) + 1)
        omega = min(max(omega, 1e-12), 1 - 1e-12)
        logits.append(math.log(omega / (1 - omega)))
        is_best.append(in_s[best])
        oos_best.append(out_s[best])
    if not logits:
        raise ValueError("no split produced a usable Sharpe")
    return {"pbo": sum(1 for l in logits if l <= 0) / len(logits), "n_combinations": len(logits),
            "n_variants": k, "n_rows_used": size * n_splits,
            "median_oos_sharpe_of_is_winner": statistics.median(oos_best),
            "median_is_sharpe_of_is_winner": statistics.median(is_best)}


def _percentile(sorted_vals, q):
    if not sorted_vals:
        return float("nan")
    pos = (len(sorted_vals) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def max_drawdown(rs):
    eq = peak = dd = 0.0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    return dd


def bootstrap_sharpe_ci(rs, n_bootstrap=2000, confidence=0.95, seed=42):
    """Resample trades with replacement. CI on per-trade Sharpe and total R, and P(Sharpe > 0)."""
    v = _finite(rs)
    if len(v) < 5:
        return {"error": "need at least 5 trades"}
    rng = random.Random(seed)
    sharpes, totals = [], []
    for _ in range(n_bootstrap):
        s = [v[rng.randrange(len(v))] for _ in v]
        try:
            x = sharpe_ratio(s)
        except ValueError:
            continue
        sharpes.append(x if math.isfinite(x) else 0.0)
        totals.append(sum(s))
    sharpes.sort(); totals.sort()
    a = (1 - confidence) / 2
    return {"observed_sharpe_per_trade": round(sharpe_ratio(v), 4), "sharpe_ci": [round(_percentile(sharpes, a), 4),
            round(_percentile(sharpes, 1 - a), 4)], "total_r": round(sum(v), 2),
            "total_r_ci": [round(_percentile(totals, a), 1), round(_percentile(totals, 1 - a), 1)],
            "prob_sharpe_positive": round(sum(1 for x in sharpes if x > 0) / len(sharpes), 4),
            "confidence": confidence, "n_bootstrap": n_bootstrap, "n_trades": len(v)}


def monte_carlo_drawdown(rs, n_simulations=2000, seed=42):
    """Shuffle the trade order. Range of max drawdowns (in R) the same trades could have produced."""
    v = _finite(rs)
    if len(v) < 3:
        return {"error": "need at least 3 trades"}
    rng = random.Random(seed)
    actual = max_drawdown(v)
    dds = []
    for _ in range(n_simulations):
        s = v[:]
        rng.shuffle(s)
        dds.append(max_drawdown(s))
    dds.sort()
    return {"actual_max_dd_r": round(actual, 1), "median_dd_r": round(_percentile(dds, 0.5), 1),
            "dd_p5_r": round(_percentile(dds, 0.05), 1), "dd_p1_r": round(_percentile(dds, 0.01), 1),
            "share_of_paths_worse_than_actual": round(sum(1 for d in dds if d < actual) / len(dds), 4),
            "n_simulations": n_simulations}


def window_consistency(trades, n_windows=5, key="r"):
    """Split time-ordered trades into n consecutive windows; R, win rate and Sharpe per window."""
    if n_windows < 1:
        raise ValueError("n_windows must be >= 1")
    if len(trades) < n_windows:
        return {"error": f"need at least {n_windows} trades"}
    size = len(trades) // n_windows
    out = []
    for i in range(n_windows):
        w = trades[i * size:(i + 1) * size if i < n_windows - 1 else len(trades)]
        rs = [t[key] for t in w]
        try:
            s = sharpe_ratio(rs)
        except ValueError:
            s = float("nan")
        out.append({"window": i + 1, "start": w[0].get("date"), "end": w[-1].get("date"), "trades": len(w),
                    "r": round(sum(rs), 2), "win_rate": round(sum(1 for r in rs if r > 0) / len(rs), 3),
                    "sharpe_per_trade": round(s, 4) if math.isfinite(s) else None})
    prof = sum(1 for w in out if w["r"] > 0)
    return {"windows": out, "profitable_windows": prof, "consistency_rate": round(prof / n_windows, 3)}


def monthly_matrix(variant_trades):
    """{name: trades} -> (month labels, rows of monthly R per variant, names). Months with no trade count as 0."""
    names = list(variant_trades)
    months = sorted({t["date"][:7] for ts in variant_trades.values() for t in ts})
    idx = {m: i for i, m in enumerate(months)}
    rows = [[0.0] * len(names) for _ in months]
    for j, n in enumerate(names):
        for t in variant_trades[n]:
            rows[idx[t["date"][:7]]][j] += t["r"]
    return months, rows, names
