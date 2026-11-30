"""
estimate.py — a vote-share estimate combining YouTube attention and commenter support.

    estimate_c  ∝  attention_c ** alpha  ×  (support_c / pooled_support) ** beta

* attention_c: the ranker's attention share (controversy drives it too, so it is not support).
* support_c: support / (support + oppose) among unique commenters, shrunk toward the pooled
  support of all commenters with `prior_strength` pseudo-commenters, so a thin sample barely moves
  the estimate (one supportive comment: (1 + 20 × p0) / 21 ≈ p0). Candidates without stance data
  get the pooled value, i.e. no adjustment, and are flagged.
* alpha, beta: fitted on polls when polls are given (grid search, mean absolute error); otherwise
  alpha = beta = 1, an uncalibrated estimate.

Comparing a model fitted on polls with the same polls is circular, so the comparison reports the
leave-one-out error (each candidate predicted by parameters fitted on the others) and the same
for an attention-only model (beta = 0) and equal shares, to show whether support adds anything.

The interval is approximate: attention share drawn from a normal matching the ranker's 90 %
interval, support from its Beta posterior, 2,000 draws.

This is a model of YouTube signals, not a forecast: commenters are not a representative sample
of voters, and attention follows news cycles. Read it next to the polls, not instead of them.
"""
from __future__ import annotations

import numpy as np

ALPHAS = np.round(np.linspace(0.2, 3.0, 29), 3)
BETAS = np.round(np.linspace(0.0, 3.0, 31), 3)


def _norm(x: np.ndarray) -> np.ndarray:
    s = x.sum()
    return x / s if s > 0 else x


def _model(att: np.ndarray, rel_support: np.ndarray, alpha: float, beta: float) -> np.ndarray:
    raw = np.where(att > 0, np.power(np.maximum(att, 1e-300), alpha), 0.0) * np.power(rel_support, beta)
    return _norm(raw) * 100


def shrunk_support(stance: dict, names: list[str], prior_strength: float = 20.0):
    """Shrunk support share per name, pooled support p0, and per-name (support, oppose)."""
    tot_s = sum(stance[n]["support"] for n in stance)
    tot_o = sum(stance[n]["oppose"] for n in stance)
    p0 = tot_s / (tot_s + tot_o) if tot_s + tot_o else 0.5
    p0 = min(max(p0, 0.01), 0.99)
    so, shrunk = [], []
    for n in names:
        s, o = (stance[n]["support"], stance[n]["oppose"]) if n in stance else (0, 0)
        so.append((s, o))
        shrunk.append((s + prior_strength * p0) / (s + o + prior_strength))
    return np.array(shrunk), p0, so


def _fit(att, rel, target, idx, betas=BETAS):
    best = (np.inf, 1.0, 1.0)
    for a in ALPHAS:
        for b in betas:
            pred = _model(att, rel, a, b)
            mae = float(np.mean(np.abs(pred[idx] - target[idx])))
            if mae < best[0] - 1e-12:
                best = (mae, float(a), float(b))
    return best


def _loo(att, rel, target, betas=BETAS):
    errs = []
    for i in range(len(target)):
        idx = np.array([j for j in range(len(target)) if j != i])
        _, a, b = _fit(att, rel, target, idx, betas)
        errs.append(abs(_model(att, rel, a, b)[i] - target[i]))
    return float(np.mean(errs))


def combine(ranking: list[dict], stance: dict, polls: dict[str, float] | None = None,
            prior_strength: float = 20.0, draws: int = 2000, seed: int = 0) -> dict:
    """ranking: CandidateRanker.rank() output (share in 0-1, ci90). stance: stance.json "candidates".
    polls: {candidate: %} (keys starting with "_" ignored). Returns the estimate table and fit report."""
    names = [r["candidate"] for r in ranking] + [n for n in stance if n not in {r["candidate"] for r in ranking}]
    by = {r["candidate"]: r for r in ranking}
    att = np.array([by[n]["share"] if n in by else 0.0 for n in names])
    sup, p0, so = shrunk_support(stance, names, prior_strength)
    rel = sup / p0

    polls = {k: float(v) for k, v in (polls or {}).items() if not k.startswith("_")}
    common = [i for i, n in enumerate(names) if n in polls]
    report = {"calibrated": False, "alpha": 1.0, "beta": 1.0, "pooled_support": p0,
              "prior_strength": prior_strength, "n_common": len(common)}
    if len(common) >= 4:
        sub = np.array(common)
        a_c, r_c = att[sub], rel[sub]
        target = np.array([polls[names[i]] for i in common])
        target = target / target.sum() * 100
        mae, alpha, beta = _fit(a_c, r_c, target, np.arange(len(common)))
        mae_att, alpha_att, _ = _fit(a_c, r_c, target, np.arange(len(common)), betas=np.array([0.0]))
        report.update({
            "calibrated": True, "alpha": alpha, "beta": beta,
            "mae_in_sample": mae, "loo_mae": _loo(a_c, r_c, target),
            "attention_only": {"alpha": alpha_att, "mae_in_sample": mae_att,
                               "loo_mae": _loo(a_c, r_c, target, betas=np.array([0.0]))},
            "uniform_mae": float(np.mean(np.abs(100 / len(common) - target))),
        })
    alpha, beta = report["alpha"], report["beta"]
    point = _model(att, rel, alpha, beta)

    # approximate interval: attention ~ normal from the 90 % interval, support ~ Beta posterior
    rng = np.random.default_rng(seed)
    lo90 = np.array([by[n]["ci90"][0] if n in by else 0.0 for n in names])
    hi90 = np.array([by[n]["ci90"][1] if n in by else 0.0 for n in names])
    sd = np.maximum((hi90 - lo90) / 3.29, 1e-9)
    a_draw = np.clip(rng.normal(att, sd, size=(draws, len(names))), 0, None) * (att > 0)
    s_draw = np.stack([rng.beta(s + prior_strength * p0, o + prior_strength * (1 - p0), size=draws)
                       for s, o in so], axis=1)
    sims = np.array([_model(a_draw[k], s_draw[k] / p0, alpha, beta) for k in range(draws)])
    lo, hi = np.percentile(sims, 5, axis=0), np.percentile(sims, 95, axis=0)

    # comparison on the polls' own scale: raw poll values, and the estimate rescaled so that the
    # polled candidates add up to the same total as in the polls (the rest is unpolled candidates)
    poll_view = {}
    if common:
        tot = sum(polls[names[i]] for i in common)
        est_tot = sum(point[i] for i in common)
        poll_view = {names[i]: (polls[names[i]], point[i] / est_tot * tot if est_tot else 0.0) for i in common}
    table = []
    for i, n in enumerate(names):
        s, o = so[i]
        row = {"candidate": n, "estimate": round(float(point[i]), 2),
               "interval90": [round(float(lo[i]), 2), round(float(hi[i]), 2)],
               "attention": round(float(att[i]) * 100, 2), "support_raw": (s / (s + o)) if s + o else None,
               "support_shrunk": round(float(sup[i]), 4), "expressed": s + o, "has_stance": n in stance}
        if n in poll_view:
            scale = poll_view[n][1] / point[i] if point[i] > 0 else 0.0
            row["poll"] = round(poll_view[n][0], 2)
            row["estimate_on_poll_field"] = round(poll_view[n][1], 2)
            row["interval90_on_poll_field"] = [round(float(lo[i]) * scale, 2), round(float(hi[i]) * scale, 2)]
            row["error"] = round(poll_view[n][1] - poll_view[n][0], 2)
        table.append(row)
    table.sort(key=lambda r: -r["estimate"])
    if report["calibrated"]:
        best = min(report["loo_mae"], report["attention_only"]["loo_mae"])
        report["verdict"] = (
            "beats_uniform_and_attention_only" if report["loo_mae"] < report["attention_only"]["loo_mae"]
            and report["loo_mae"] < report["uniform_mae"] else
            "support_adds_nothing" if report["loo_mae"] >= report["attention_only"]["loo_mae"]
            and best < report["uniform_mae"] else
            "no_better_than_uniform")
    return {"table": table, "fit": report}
