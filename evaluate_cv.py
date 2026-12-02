"""
evaluate_cv.py — leave-one-election-out evaluation of poll corrections (#19).

Every model predicts a correction to the polls: target A (result − poll) or target B (poll in
`horizon` days − poll now), from a samples file written by bloc_polls.py, optionally joined with
feature columns (YouTube attention, stance…) computed as of each snapshot date.

Models
    polls      no correction (f = 0): the polls are the forecast
    momentum   f = k · momentum, k fitted by least squares on the training elections
    ridge      f = w · standardised features (+ momentum), ridge-penalised, fitted on the training elections

Validation holds out one election at a time and fits on the others, never a random split: samples
from the same election share its polling error and would leak it across the split. With fewer than
two elections that have the target, there is nothing to cross-validate and the tool says so.

    python evaluate_cv.py --samples samples.csv --target A
    python evaluate_cv.py --samples samples.csv --target B --features yt_dev,stance_dev
"""
from __future__ import annotations

import argparse
import csv
import json
import sys

import numpy as np

TARGETS = {"A": "target_A", "B": "target_B"}


def load_samples(path: str, features: list[str] | None = None) -> list[dict]:
    rows = []
    with open(path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            rows.append(r)
    missing = [c for c in features or [] if rows and c not in rows[0]]
    if missing:
        raise ValueError(f"feature columns not in {path}: {', '.join(missing)}")
    return rows


def _num(v):
    return None if v in (None, "") else float(v)


def design(rows: list[dict], target: str, features: list[str], use_momentum: bool):
    """Rows usable for `target`: target present, momentum present when used, every feature present."""
    cols = (["momentum"] if use_momentum else []) + list(features)
    keep, X, y = [], [], []
    for r in rows:
        t = _num(r.get(TARGETS[target]))
        xs = [_num(r.get(c)) for c in cols]
        if t is None or any(x is None for x in xs):
            continue
        keep.append(r)
        X.append(xs)
        y.append(t)
    return keep, np.array(X, dtype=float).reshape(len(y), len(cols)), np.array(y, dtype=float), cols


def fit_momentum(X: np.ndarray, y: np.ndarray) -> float:
    """k minimising ||y - k m||² (least squares through the origin)."""
    m = X[:, 0]
    d = float(m @ m)
    return float(m @ y / d) if d > 0 else 0.0


def fit_ridge(X: np.ndarray, y: np.ndarray, lam: float):
    """Ridge on standardised columns with an intercept (intercept unpenalised)."""
    mu, sd = X.mean(axis=0), X.std(axis=0)
    sd[sd == 0] = 1.0
    Z = (X - mu) / sd
    b0 = float(y.mean())
    w = np.linalg.solve(Z.T @ Z + lam * np.eye(Z.shape[1]), Z.T @ (y - b0))
    return lambda Xn: b0 + ((Xn - mu) / sd) @ w


def direction_accuracy(pred: np.ndarray, y: np.ndarray, tol: float = 1e-9) -> float | None:
    """Share of non-zero targets whose sign the prediction gets right (a zero prediction counts as wrong)."""
    mask = np.abs(y) > tol
    if not mask.any():
        return None
    return float(np.mean(np.sign(pred[mask]) == np.sign(y[mask])))


def evaluate(rows: list[dict], target: str = "A", features: list[str] | None = None, lam: float = 1.0) -> dict:
    features = list(features or [])
    if target not in TARGETS:
        raise ValueError(f"target must be one of {', '.join(TARGETS)}")
    levels = {r.get("level") for r in rows}
    if len(levels) > 1:
        raise ValueError(f"samples mix bloc levels {sorted(map(str, levels))}: build them all at one level")
    models = {"polls": False, "momentum": True}
    if features:
        models["ridge"] = True
    # one common set of rows so every model is scored on the same samples
    keep, X, y, cols = design(rows, target, features, use_momentum=True)
    elections = sorted({r["election"] for r in keep})
    out = {"target": target, "features": features, "lambda": lam, "n_samples": len(keep),
           "elections": elections, "dropped": len(rows) - len(keep)}
    if len(elections) < 2:
        out["status"] = "insufficient_elections"
        out["note"] = (f"leave-one-election-out needs at least 2 elections with target {target}; "
                       f"found {len(elections)} ({', '.join(elections) or 'none'})")
        return out
    preds = {m: np.zeros(len(y)) for m in models}
    fitted = {m: [] for m in models}
    group = np.array([r["election"] for r in keep])
    for held in elections:
        test, train = group == held, group != held
        preds["polls"][test] = 0.0
        k = fit_momentum(X[train], y[train])
        preds["momentum"][test] = k * X[test, 0]
        fitted["momentum"].append({"held_out": held, "k": round(k, 4)})
        if "ridge" in models:
            f = fit_ridge(X[train], y[train], lam)
            preds["ridge"][test] = f(X[test])
    res = {}
    for m, p in preds.items():
        per = {e: float(np.mean(np.abs(p[group == e] - y[group == e]))) for e in elections}
        res[m] = {"mae": float(np.mean(np.abs(p - y))), "mae_by_election": per,
                  "direction_accuracy": direction_accuracy(p, y) if m != "polls" else None}
        if fitted[m]:
            res[m]["fits"] = fitted[m]
    out.update(status="ok", models=res, columns=cols)
    return out


def print_report(ev: dict):
    print(f"target {ev['target']} · {ev['n_samples']} samples · elections: {', '.join(ev['elections']) or '-'}"
          + (f" · {ev['dropped']} rows without target/features dropped" if ev["dropped"] else ""))
    if ev["status"] != "ok":
        print("NOT EVALUATED:", ev["note"])
        return
    head = f"{'model':<10} {'MAE':>6} {'dir.acc':>8}  " + "  ".join(f"{e:>9}" for e in ev["elections"])
    print(head)
    for m, r in ev["models"].items():
        da = "" if r["direction_accuracy"] is None else f"{r['direction_accuracy']:.2f}"
        print(f"{m:<10} {r['mae']:6.2f} {da:>8}  " + "  ".join(f"{r['mae_by_election'][e]:9.2f}" for e in ev["elections"]))
    print("(MAE in points of correction, held-out election; 'polls' = no correction)")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Leave-one-election-out evaluation of poll corrections")
    ap.add_argument("--samples", required=True)
    ap.add_argument("--target", choices=TARGETS, default="A")
    ap.add_argument("--features", default="", help="comma-separated feature columns for the ridge model")
    ap.add_argument("--lambda", dest="lam", type=float, default=1.0)
    ap.add_argument("--json")
    args = ap.parse_args(argv)
    features = [c.strip() for c in args.features.split(",") if c.strip()]
    ev = evaluate(load_samples(args.samples, features), args.target, features, args.lam)
    print_report(ev)
    if args.json:
        json.dump(ev, open(args.json, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    if ev["status"] != "ok":
        sys.exit(3)


if __name__ == "__main__":
    main()
