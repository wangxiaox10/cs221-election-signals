"""
backtest_report.py — saved aggregates for the dashboard's Historical Backtests tab (#24).

Scores the 2022 first round against the **official result**, for three lookback windows ending at
the pre-vote cutoff (8 April 2022, 22:00 UTC):

    uniform             every candidate gets 100 / 12
    attention           YouTube attention share (ranker defaults, pre-cutoff comment counts as reach)
    attention_stance    attention × (shrunk commenter support ÷ average support), α = β = 1

No poll file is needed. Polls, when given, appear as a separately labelled reference and never feed
a method. The parameters are prespecified (the live dashboard's defaults, α = β = 1, 20
pseudo-commenters), so this is a holdout run, not a fit: nothing here is tuned on the 2022 result.

Inputs only exist before the cutoff:
    videos     backtest_2022.py collect (videos published in [cutoff − 30 d, cutoff), with
               preCutoffComments; today's views and likes are never used)
    comments   stance.py fetch --candidates 2022 --before 2022-04-08T22:00:00Z (pre-cutoff text,
               comments edited after the cutoff dropped)

    python backtest_report.py --videos backtest_2022_videos.json --comments comments_2022.json \\
        --out backtests/pres2022.json [--backend nli] [--polls polls_2022.json]

The output holds aggregates only (counts, shares, errors), no comment text, so the dashboard reads
it offline without any API call.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone

import numpy as np

import backtest_2022 as bt
from candidate_ranker import CandidateRanker

WINDOWS = (7, 14, 30)
DEFAULT_WINDOW = 30
PRIOR_STRENGTH = 20.0
ELECTION = {"key": "pres2022", "label": "Présidentielle 2022 — premier tour", "unit": "candidat",
            "vote_date": "2022-04-10", "cutoff": bt.CUTOFF.isoformat(),
            "official_source": "Ministère de l'Intérieur, résultats définitifs du 1er tour (11 avril 2022)"}
METHODS = ("uniform", "attention", "attention_stance")


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _ranks(shares: dict[str, float], names: list[str]) -> dict[str, int]:
    """Competition ranks (1 = largest); ties share the better rank."""
    order = sorted(names, key=lambda n: -shares[n])
    out, prev, rank = {}, None, 0
    for i, n in enumerate(order, 1):
        if shares[n] != prev:
            rank, prev = i, shares[n]
        out[n] = rank
    return out


def _avg_ranks(x: list[float]) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    order = np.argsort(x, kind="mergesort")
    r = np.empty(len(x))
    r[order] = np.arange(len(x), dtype=float)
    for v in np.unique(x):                       # ties share their average rank
        m = x == v
        r[m] = r[m].mean()
    return r


def spearman(a: list[float], b: list[float]) -> float | None:
    """Rank correlation with tied ranks averaged; None when either side is constant (e.g. uniform)."""
    ra, rb = _avg_ranks(a), _avg_ranks(b)
    if ra.std() == 0 or rb.std() == 0:
        return None
    return float(np.corrcoef(ra, rb)[0, 1])


def _renorm(values: dict[str, float], names: list[str]) -> dict[str, float] | None:
    tot = sum(max(values.get(n, 0.0), 0.0) for n in names)
    return {n: max(values.get(n, 0.0), 0.0) / tot * 100 for n in names} if tot > 0 else None


def _score(pred: dict[str, float], official: dict[str, float], names: list[str]) -> dict:
    err = {n: pred[n] - official[n] for n in names}
    return {"shares": {n: round(pred[n], 3) for n in names}, "errors": {n: round(err[n], 3) for n in names},
            "ranks": _ranks(pred, names), "mae": round(float(np.mean([abs(e) for e in err.values()])), 3),
            "spearman": (lambda r: None if r is None else round(r, 3))(
                spearman([pred[n] for n in names], [official[n] for n in names]))}


def label_once(videos: list[dict], comments: list[dict], backend: str = "lexicon") -> list[dict]:
    """Stance labels per (comment, target), computed once and reused by every window."""
    import stance as st
    ranker = CandidateRanker(bt.CANDIDATES_2022)
    clf = st.get_classifier(backend, candidates=bt.CANDIDATES_2022)
    return st.label_records(st.label_comments(videos, comments, clf, ranker))


def window_report(videos: list[dict], days: int, collection: dict, labels: list[dict] | None,
                  official: dict[str, float], polls: dict[str, float] | None = None) -> dict:
    """One lookback window ending at the cutoff: coverage, the three methods, errors."""
    names = list(official)
    cutoff = bt.CUTOFF
    start = cutoff - timedelta(days=days)
    coll_start = datetime.fromisoformat(collection["start"].replace("Z", "+00:00")) if collection.get("start") else None
    covered_from = max(start, coll_start) if coll_start else start
    state = "complete" if not coll_start or coll_start <= start else "partial"
    in_win = [v for v in videos if bt.in_window(v, start, cutoff)]
    capped = [v for v in in_win if bt.is_capped(v)]
    scored = [v for v in in_win if not bt.is_capped(v)]
    ranker = CandidateRanker(bt.CANDIDATES_2022, bt.backtest_config())
    about = [v for v in scored if ranker.attribution(v["snippet"])]
    reach = sum(float(v.get("statistics", {}).get(bt.REACH_FIELD) or 0) for v in about)
    gaps = [g for g in collection.get("coverage", []) if g.get("status") != "complete"]
    out = {
        "days": days, "start": _iso(start), "cutoff": _iso(cutoff), "covered_from": _iso(covered_from),
        "state": state if in_win or state == "partial" else "empty",
        "coverage": {"videos": len(in_win), "videos_scored": len(scored), "capped_excluded": len(capped),
                     "channels": len({v["snippet"].get("channelTitle") for v in in_win}),
                     "eligible_comments": int(reach), "collection_gaps": gaps,
                     "candidates_without_videos": []},
        "official": {n: official[n] for n in names}, "official_ranks": _ranks(official, names),
        "methods": {}, "unavailable": {},
    }
    out["methods"]["uniform"] = _score({n: 100 / len(names) for n in names}, official, names)
    if not about or reach <= 0:
        why = ("aucune vidéo sur un candidat dans la fenêtre" if not about else
               "aucun commentaire antérieur au seuil sur les vidéos de la fenêtre")
        out["unavailable"]["attention"] = why
        out["unavailable"]["attention_stance"] = why
        out["coverage"]["candidates_without_videos"] = names
        return out
    rows = ranker.video_table(scored, now=cutoff)
    ranking = ranker.rank(scored, now=cutoff, rows=rows)
    att = {r["candidate"]: r["share"] for r in ranking}
    out["coverage"]["candidates_without_videos"] = [n for n in names if att.get(n, 0) <= 0]
    att_n = _renorm(att, names)
    out["methods"]["attention"] = _score(att_n, official, names)
    out["methods"]["attention"]["videos"] = {r["candidate"]: r["n_videos"] for r in ranking if r["candidate"] in official}
    if labels is None:
        out["unavailable"]["attention_stance"] = "commentaires non collectés (stance.py fetch --before)"
    else:
        ids = {v["id"] for v in scored}
        import stance as st
        stance = st.aggregate_labels(labels, ids)
        expressed = sum(s["support"] + s["oppose"] for s in stance.values())
        out["coverage"]["stance_comments"] = sum(s["comments"] for s in stance.values())
        out["coverage"]["stance_commenters_expressed"] = expressed
        if not expressed:
            out["unavailable"]["attention_stance"] = "aucun commentateur n'a pris position dans la fenêtre"
        else:
            from estimate import combine
            est = combine(ranking, stance, None, prior_strength=PRIOR_STRENGTH, draws=200)
            est_n = _renorm({r["candidate"]: r["estimate"] for r in est["table"]}, names)
            sc = _score(est_n, official, names)
            sc["stance"] = {n: {k: stance[n][k] for k in ("support", "oppose", "neutral", "authors")}
                            for n in names if n in stance}
            sc["stance_effect"] = {n: round(est_n[n] - att_n[n], 3) for n in names}
            out["methods"]["attention_stance"] = sc
    if polls:
        pn = _renorm(polls, names)
        if pn:
            out["poll_reference"] = {**_score(pn, official, names), "note": "référence séparée, n'alimente aucune méthode"}
    return out


def build_report(videos_doc, comments=None, backend: str = "lexicon", polls=None, windows=WINDOWS,
                 official=None) -> dict:
    """Full report. `videos_doc` is the collect output (dict with videos/start/coverage) or a list."""
    official = official or bt.OFFICIAL_2022
    doc = videos_doc if isinstance(videos_doc, dict) else {"videos": videos_doc}
    videos = doc.get("videos", [])
    labels = label_once(videos, comments, backend) if comments is not None else None
    return {
        "election": ELECTION, "generated_at": _iso(datetime.now(timezone.utc)), "status": "ok",
        "default_window": DEFAULT_WINDOW,
        "inputs": {"collection_start": doc.get("start"), "collected_at": doc.get("collected_at"),
                   "discovery": doc.get("discovery"), "videos": len(videos),
                   "comments": None if comments is None else len(comments),
                   "stance_backend": None if comments is None else backend,
                   "reach": "commentaires antérieurs au seuil (vues et likes d'époque indisponibles)",
                   "polls": bool(polls)},
        "parameters": {"alpha": 1.0, "beta": 1.0, "prior_strength": PRIOR_STRENGTH,
                       "ranker": "réglages par défaut du tableau de bord en direct, engagement désactivé",
                       "fit": False,
                       "fit_note": "Aucun paramètre n'est choisi avec le résultat de 2022 : c'est un test rétrospectif, pas un ajustement."},
        "windows": {str(w): window_report(videos, w, doc, labels, official, polls) for w in windows},
    }


def empty_report(reason: str = "aucun backtest enregistré", official=None) -> dict:
    """Official results and the uniform baseline only: what the tab shows without saved data."""
    official = official or bt.OFFICIAL_2022
    names = list(official)
    windows = {}
    for w in WINDOWS:
        start = bt.CUTOFF - timedelta(days=w)
        windows[str(w)] = {
            "days": w, "start": _iso(start), "cutoff": _iso(bt.CUTOFF), "covered_from": None, "state": "missing",
            "coverage": None, "official": dict(official), "official_ranks": _ranks(official, names),
            "methods": {"uniform": _score({n: 100 / len(names) for n in names}, official, names)},
            "unavailable": {"attention": reason, "attention_stance": reason},
        }
    return {"election": ELECTION, "status": "missing", "reason": reason, "default_window": DEFAULT_WINDOW,
            "inputs": None, "parameters": None, "windows": windows}


def load_report(path: str | None) -> dict:
    """The saved report, or the official-results-only fallback if it's absent or unreadable."""
    if not path or not os.path.isfile(path):
        return empty_report("aucun backtest enregistré" + (f" ({path} introuvable)" if path else ""))
    try:
        rep = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError) as e:
        return empty_report(f"fichier de backtest illisible : {e}")
    if not isinstance(rep, dict) or "windows" not in rep:
        return empty_report("fichier de backtest sans fenêtres")
    return rep


def main(argv=None):
    ap = argparse.ArgumentParser(description="Saved 2022 backtest aggregates for the dashboard (#24)")
    ap.add_argument("--videos", required=True, help="backtest_2022.py collect output")
    ap.add_argument("--comments", help="stance.py fetch --candidates 2022 --before … output (optional)")
    ap.add_argument("--backend", choices=("lexicon", "nli"), default="lexicon")
    ap.add_argument("--polls", help="polls.json for a separately labelled poll reference (optional)")
    ap.add_argument("--out", default=os.path.join("backtests", "pres2022.json"))
    args = ap.parse_args(argv)
    doc = json.load(open(args.videos, encoding="utf-8"))
    comments = None
    if args.comments:
        from stance import load_comments
        comments = load_comments(args.comments)
    polls = None
    if args.polls:
        raw = json.load(open(args.polls, encoding="utf-8"))
        polls = {k: float(v) for k, v in raw.items() if not k.startswith("_") and v is not None}
    rep = build_report(doc, comments, args.backend, polls)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    json.dump(rep, open(args.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    for w, r in rep["windows"].items():
        m = r["methods"]
        maes = " · ".join(f"{k} {m[k]['mae']:.2f}" for k in METHODS if k in m)
        print(f"{w:>2} days ({r['state']}): MAE {maes}"
              + (f"; unavailable: {', '.join(r['unavailable'])}" if r["unavailable"] else ""), file=sys.stderr)
    print(f"→ {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
