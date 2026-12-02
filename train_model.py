"""Train a model that predicts whether price will rise enough over the next
HORIZON bars to beat trading costs.

v2: built to be STABLE and hard to overfit.
  * Purged walk-forward cross-validation (several folds, an embargo gap so overlapping
    labels never leak from train into test) -> you see mean +/- std of the score, not one lucky split.
  * Small, heavily regularised ensemble: a robust logistic regression + a shallow gradient-boosted
    tree model (averaged), then sigmoid-calibrated on time-ordered folds.
  * Train-vs-test AUC gap is printed so you can tell overfitting (big gap) from "no signal" (both ~0.5).
  * Final hold-out (the most recent 25% of time) is touched ONCE, for the report only.
  * Trades are evaluated NON-overlapping, with a bootstrap confidence interval on the average net return.

Usage:
  python train_model.py --symbols AAPL MSFT NVDA          # downloads free bars from Alpaca
  python train_model.py --csv data/AAPL.csv               # CSV: date,open,high,low,close,volume
  python train_model.py --synthetic                       # random-walk data: AUC must come out ~0.50 (leak check)
"""
import argparse
import datetime
import json
import os
import warnings

import joblib
import numpy as np
import pandas as pd
from sklearn.calibration import CalibratedClassifierCV
from sklearn.ensemble import HistGradientBoostingClassifier, VotingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import TimeSeriesSplit
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import QuantileTransformer

import config
from features import FEATURES, MARKET_SYMBOL, MKT_FEATURES, build_features

HORIZON = 6          # predict 6 bars ahead (30 min on 5-min bars)
COST = 0.0005        # 5 bps per side assumed
TARGET = 2 * COST    # must beat round-trip cost
EMBARGO = HORIZON * 2  # bars dropped between train and test so overlapping labels cannot leak
N_BLOCKS = 6         # walk-forward: time is cut into 6 blocks; fold k trains on blocks < k, tests on block k
HOLDOUT = 0.25       # last 25% of time is the final, untouched report set
MODEL_PATH = "model.joblib"


def load_alpaca(symbols, days):
    import data_alpaca
    out = {}
    for s in symbols:
        df = data_alpaca.get_bars(s, days=days)
        out[s] = df
        print(f"{s}: {len(df)} bars")
    return out


def synthetic():
    rng = np.random.default_rng(0)
    idx = pd.date_range("2025-01-02 09:30", periods=15000, freq="5min")
    out = {}
    mret = rng.normal(0, 0.0008, len(idx))
    out["SYNTH_MKT"] = pd.DataFrame({"date": idx, "open": 1, "high": 1, "low": 1,
                                     "close": 400 * np.exp(np.cumsum(mret)), "volume": 1})
    for k in range(3):
        px = 100 * np.exp(np.cumsum(0.6 * mret + rng.normal(0, 0.0008, len(idx))))
        out[f"SYNTH{k}"] = pd.DataFrame({"date": idx, "open": px, "high": px * 1.001, "low": px * 0.999,
                                         "close": px, "volume": rng.integers(1e4, 1e5, len(idx))})
    return out


def prep(df, mkt=None, feats=FEATURES):
    d = build_features(df, mkt)
    d["fwd"] = d["close"].shift(-HORIZON) / d["close"] - 1
    d["y"] = (d["fwd"] > TARGET).astype(int)
    return d.dropna(subset=feats + ["fwd"])


def make_model():
    """Low-variance ensemble. Every knob here is chosen to limit overfitting."""
    lr = make_pipeline(
        QuantileTransformer(n_quantiles=200, output_distribution="normal", subsample=100_000, random_state=0),
        LogisticRegression(C=0.05, max_iter=500),          # strong L2: small weights
    )
    gb = HistGradientBoostingClassifier(
        max_depth=3, learning_rate=0.03, max_iter=150,      # shallow trees, few slow steps
        min_samples_leaf=300, l2_regularization=10.0,       # every leaf must be backed by lots of rows
        max_features=0.6, random_state=0)                   # each tree sees a random 60% of features
    ens = VotingClassifier([("lr", lr), ("gb", gb)], voting="soft")
    # sigmoid calibration on time-ordered folds -> probabilities mean what they say (and the 0.4/0.6 gauge stays honest)
    return CalibratedClassifierCV(ens, method="sigmoid", cv=TimeSeriesSplit(n_splits=3, gap=EMBARGO))


def split_by_time(frames, lo, hi, embargo_before=0):
    """Take rows [lo,hi) (as fractions of each symbol's history), dropping `embargo_before` leading rows."""
    out = []
    for f in frames:
        n = len(f)
        a, b = int(n * lo) + embargo_before, int(n * hi)
        if b > a:
            out.append(f.iloc[a:b])
    return pd.concat(out).sort_values("date", kind="stable") if out else pd.DataFrame()


def safe_auc(y, p):
    try:
        return float(roc_auc_score(y, p))
    except ValueError:
        return float("nan")


def nonoverlapping(sel):
    """One trade at a time per symbol: after taking a signal, skip the next HORIZON bars."""
    kept = []
    for _, g in sel.groupby("sym"):
        g = g.sort_values("date")
        last = -10**9
        for ix, row in g.iterrows():   # g.index = that symbol's bar number, so spacing is measured in bars
            if ix - last >= HORIZON:
                kept.append(row)
                last = ix
    return pd.DataFrame(kept)


def boot_ci(x, n=2000, seed=0):
    x = np.asarray(x, float)
    if len(x) < 5:
        return None, None
    rng = np.random.default_rng(seed)
    means = rng.choice(x, size=(n, len(x)), replace=True).mean(axis=1)
    return float(np.percentile(means, 5)), float(np.percentile(means, 95))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", nargs="*", default=config.SYMBOLS)
    ap.add_argument("--days", type=int, default=365)
    ap.add_argument("--csv", nargs="*")
    ap.add_argument("--synthetic", action="store_true")
    ap.add_argument("--no-market", action="store_true", help="do not add SPY market-context features")
    a = ap.parse_args()
    warnings.filterwarnings("ignore")

    if a.synthetic:
        data = synthetic()
    elif a.csv:
        data = {os.path.basename(p): pd.read_csv(p) for p in a.csv}
    else:
        data = load_alpaca(a.symbols, a.days)

    # market context (SPY). Falls back to stock-only features if SPY cannot be loaded.
    mkt = None
    if not a.no_market:
        if MARKET_SYMBOL in data:
            mkt = data[MARKET_SYMBOL]
        elif a.synthetic:
            mkt = data.get("SYNTH_MKT")
        else:
            try:
                mkt = load_alpaca([MARKET_SYMBOL], a.days)[MARKET_SYMBOL]
            except Exception as e:
                print(f"  (could not load {MARKET_SYMBOL}: {e}) -> training WITHOUT market features")
    use_mkt = mkt is not None and len(mkt) > 200
    feats = FEATURES + MKT_FEATURES if use_mkt else FEATURES
    print(f"Features: {len(feats)} ({'with' if use_mkt else 'without'} {MARKET_SYMBOL} market context)")

    frames = []
    for s, df in data.items():
        if s in (MARKET_SYMBOL, "SYNTH_MKT"):
            continue                      # the market series is a feature source, not a training stock
        if df is not None and len(df) > 200:
            f = prep(df.reset_index(drop=True), mkt if use_mkt else None, feats).assign(sym=s)
            frames.append(f)
    if not frames:
        raise SystemExit("No usable data.")

    # ---- 1) purged walk-forward CV on the first (1 - HOLDOUT) of time --------------------------------------
    dev_end = 1 - HOLDOUT
    folds = []
    print(f"\nWalk-forward CV ({N_BLOCKS - 2} folds, embargo {EMBARGO} bars):")
    for k in range(2, N_BLOCKS):
        tr = split_by_time(frames, 0, dev_end * k / N_BLOCKS)
        te = split_by_time(frames, dev_end * k / N_BLOCKS, dev_end * (k + 1) / N_BLOCKS, embargo_before=EMBARGO)
        if len(tr) < 1000 or len(te) < 200 or tr["y"].nunique() < 2:
            continue
        m = make_model().fit(tr[feats], tr["y"])
        a_tr = safe_auc(tr["y"], m.predict_proba(tr[feats])[:, 1])
        a_te = safe_auc(te["y"], m.predict_proba(te[feats])[:, 1])
        folds.append((a_tr, a_te))
        print(f"  fold {k - 1}: train AUC {a_tr:.3f}   test AUC {a_te:.3f}   (rows {len(tr)}/{len(te)})")
    cv_te = np.array([f[1] for f in folds])
    cv_tr = np.array([f[0] for f in folds])
    cv_mean, cv_std = (float(np.nanmean(cv_te)), float(np.nanstd(cv_te))) if len(folds) else (None, None)
    tr_mean = float(np.nanmean(cv_tr)) if len(folds) else None
    if folds:
        gap = tr_mean - cv_mean
        print(f"  CV test AUC {cv_mean:.3f} +/- {cv_std:.3f}   |   train AUC {tr_mean:.3f}   |   gap {gap:+.3f}")
        if gap > 0.08:
            verdict = "overfitting: train score far above test score"
        elif cv_mean < 0.53:
            verdict = "weak signal: train and test both near 0.50 (more data / better features needed, not a bigger model)"
        else:
            verdict = "healthy: small train/test gap and test AUC clearly above 0.50"
        if cv_std > 0.03:
            verdict += "; UNSTABLE across folds"
        print("  Diagnosis:", verdict)
    else:
        verdict = "not enough data for cross-validation"
        print("  ", verdict)

    # ---- 2) final untouched hold-out for the report ----------------------------------------------------------
    train = split_by_time(frames, 0, dev_end)
    test = split_by_time(frames, dev_end, 1.0, embargo_before=EMBARGO)
    model = make_model().fit(train[feats], train["y"])
    p = model.predict_proba(test[feats])[:, 1]
    test = test.assign(p=p)

    print(f"\nHold-out: train rows {len(train)}, test rows {len(test)}, base rate up>cost: {test['y'].mean():.1%}")
    stats = {"auc": None, "train_rows": int(len(train)), "test_rows": int(len(test)),
             "base_rate": float(test["y"].mean()), "symbols": [k for k in data.keys() if k not in (MARKET_SYMBOL, "SYNTH_MKT")], "thresholds": [],
             "cv_auc_mean": cv_mean, "cv_auc_std": cv_std, "train_auc": tr_mean, "verdict": verdict,
             "trained_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    stats["auc"] = safe_auc(test["y"], p)
    print(f"Hold-out AUC: {stats['auc']:.3f}   (0.50 = no skill)")

    for thr in (0.5, 0.55, 0.6, 0.65):
        sel = nonoverlapping(test[test["p"] >= thr])
        if len(sel) < 20:
            print(f"p>={thr}: only {len(sel)} non-overlapping signals (too few to judge)")
            stats["thresholds"].append({"p": thr, "signals": int(len(sel)), "avg_net": None, "win_rate": None})
            continue
        net = sel["fwd"] - 2 * COST
        lo, hi = boot_ci(net.values)
        stats["thresholds"].append({"p": thr, "signals": int(len(sel)), "avg_net": float(net.mean()),
                                    "win_rate": float((net > 0).mean()), "ci90": [lo, hi]})
        flag = "" if lo is not None and lo > 0 else "   <- CI includes 0: not proven"
        print(f"p>={thr}: {len(sel):5d} trades, avg net/trade {net.mean():+.4%} (90% CI {lo:+.3%} .. {hi:+.3%}), "
              f"win rate {(net > 0).mean():.1%}{flag}")

    with open("model_stats.json", "w") as f:
        json.dump(stats, f, indent=2)

    # ---- 3) deployed model: same recipe, refit on ALL data so it has seen the most recent market ---------------
    full = pd.concat(frames).sort_values("date", kind="stable")
    final = make_model().fit(full[feats], full["y"])
    joblib.dump({"model": final, "features": feats, "market": bool(use_mkt), "horizon": HORIZON}, MODEL_PATH)
    print(f"\nSaved {MODEL_PATH}. If CV AUC is ~0.50 or the trade CI includes 0, DON'T trade it.")


if __name__ == "__main__":
    main()
