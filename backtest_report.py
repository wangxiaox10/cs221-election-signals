"""
backtest_report.py — saved aggregates for the dashboard's Historical Backtests tab (#24, #12).

Scores the 2022 first round against the **official result**, for three lookback windows ending at
the pre-vote cutoff (8 April 2022, 22:00 UTC). The main comparison replays the live dashboard's
model (#12):

    polls               polls-only baseline: the pre-cutoff weighted poll average (polls_2022.json)
    combined            the live estimate: attention^α × (shrunk support ÷ pooled support)^β, with α and β
                        fitted on those same pre-cutoff polls, as the live tab fits them on 2027 polls
    combined_attention  ablation: the same fit with support switched off (β = 0), so the gap between
                        it and `combined` is what comment stance adds

and three prespecified YouTube-only methods, which use no poll at all:

    uniform             every candidate gets 100 / 12
    attention           YouTube attention share (ranker defaults, pre-cutoff comment counts as reach)
    attention_stance    attention × (shrunk commenter support ÷ average support), α = β = 1

Holdout: the official result is used only to score. Nothing is tuned on it: the YouTube-only methods
use the live defaults, and α, β of the combined methods come from polls published before the cutoff
(every poll behind the average must be verifiably public before 22:00 UTC on 8 April; a file listing
one that isn't is refused). Every method is scored on the same field, the 12
official candidates, renormalised to 100 %.

Inputs only exist before the cutoff:
    videos     backtest_2022.py collect (videos published in [cutoff − 30 d, cutoff), with
               preCutoffComments; today's views and likes are never used)
    comments   stance.py fetch --candidates 2022 --before 2022-04-08T22:00:00Z (pre-cutoff text,
               comments edited after the cutoff dropped)
    polls      polls_2022.json (by default): polls with a recorded publication date by 7 April 2022, the day
               before the cutoff, and fieldwork in the week before
               (polls.py --as-of 2022-04-07 --window 7 --require-published)

The report enforces the cutoff itself rather than trusting its input: comments published or last
edited at or after the cutoff, or without a usable timestamp, are dropped and counted
(inputs.comments_excluded). A fetch file whose recorded --before or --candidates doesn't match the
backtest is rejected with exit code 2.

    python backtest_report.py --videos backtest_2022_videos.json --comments comments_2022.json \\
        --out backtests/pres2022.json [--backend nli] [--polls polls_2022.json | --no-polls]

The output holds aggregates only (counts, shares, errors), no comment text, so the dashboard reads
it offline without any API call.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone

import numpy as np

import backtest_2022 as bt
from candidate_ranker import CandidateRanker
from polls import map_names

WINDOWS = (7, 14, 30)
DEFAULT_WINDOW = 30
PRIOR_STRENGTH = 20.0
ELECTION = {"key": "pres2022", "label": "Présidentielle 2022 — premier tour", "unit": "candidat",
            "vote_date": "2022-04-10", "cutoff": bt.CUTOFF.isoformat(),
            "official_source": "Ministère de l'Intérieur, résultats définitifs du 1er tour (11 avril 2022)"}
METHODS = ("polls", "combined", "combined_attention", "uniform", "attention", "attention_stance")
POLL_METHODS = ("polls", "combined", "combined_attention")
DEFAULT_POLLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "polls_2022.json")
PUBLICATION_LAG_DAYS = 1   # no publication date: fieldwork end + 1 day, polls.known_on's default
MIN_FIT = 4          # estimate.combine fits α, β only with at least this many polled candidates on YouTube


def poll_known_at(q: dict, lag_days: int = PUBLICATION_LAG_DAYS) -> tuple[str, object]:
    """When a listed poll became public, as precisely as its record shows:
    ("instant", aware UTC datetime) for a publication timestamp with a time zone,
    ("day", date) for a recorded publication date only, ("inferred", fieldwork end + `lag_days`) when
    there's no usable date (polls.known_on's rule: a guess, not a record), and ("ambiguous", text) for a
    time without a time zone. A publication before fieldwork end can't be right and counts as missing
    (polls.consistent_publication)."""
    end = date.fromisoformat(str(q["end"])[:10])
    pub = q.get("published")
    if pub:
        text = str(pub).strip()
        if len(text) > 10:                                      # a time is given
            try:
                t = datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                return "ambiguous", text
            if t.tzinfo is None:
                return "ambiguous", text
            t = t.astimezone(timezone.utc)
            if t.date() >= end:
                return "instant", t
        else:
            d = date.fromisoformat(text)
            if d >= end:
                return "day", d
    return "inferred", end + timedelta(days=lag_days)


def published_before_cutoff(q: dict, cutoff: datetime = bt.CUTOFF) -> bool:
    """Whether a listed poll was verifiably public before the cutoff instant (22:00 UTC on 8 April 2022).
    A timestamp is compared with the cutoff itself. A recorded date alone is safe only when the whole day
    precedes the cutoff's UTC date: the cutoff day itself can't be placed before or after 22:00. A date
    inferred from fieldwork end verifies nothing, so a poll without a recorded publication never passes."""
    kind, when = poll_known_at(q)
    if kind == "instant":
        return when < cutoff
    if kind == "day":
        return when < cutoff.astimezone(timezone.utc).date()
    return False


def load_polls(path: str | None = DEFAULT_POLLS) -> tuple[dict[str, float] | None, dict | None]:
    """The pre-cutoff poll average and its provenance, or (None, None) if there's no file.

    The average feeds both the polls-only baseline and the α, β fit, so every poll behind it must be
    verifiably public before the cutoff instant (published_before_cutoff). Raises ValueError for a file
    that doesn't list its polls, has no `_as_of`, or lists a poll that can't be placed before the
    cutoff, including one without a recorded publication date: rebuild it from polls with a recorded
    publication by the day before (polls.py --as-of 2022-04-07 --require-published)."""
    if not path or not os.path.isfile(path):
        return None, None
    raw = json.load(open(path, encoding="utf-8"))
    cutoff_day = bt.CUTOFF.date().isoformat()
    as_of = raw.get("_as_of")
    if not as_of:
        raise ValueError(f"{path} has no _as_of date, so it can't be shown to predate the cutoff")
    if str(as_of) > cutoff_day:
        raise ValueError(f"{path} is dated {as_of}, after the {cutoff_day} cutoff")
    listed = raw.get("_polls")
    if not listed:
        raise ValueError(f"{path} doesn't list the polls behind its average (_polls), so their publication "
                         "can't be checked against the cutoff")
    bad = []
    for q in listed:
        if not published_before_cutoff(q):
            kind, when = poll_known_at(q)
            shown = when.isoformat().replace("+00:00", "Z") if kind == "instant" else str(when)
            how = ("no recorded publication date" if kind == "inferred" else
                   f"public {'at' if kind == 'instant' else 'on'} {shown}")
            bad.append(f"{q.get('institute', '?')} (fieldwork end {q.get('end')}, {how})")
    if bad:
        raise ValueError(f"{path} lists polls not verifiably public before {bt.CUTOFF.isoformat().replace('+00:00', 'Z')}: "
                         f"{'; '.join(bad)}. Rebuild it from polls known by the day before: "
                         "python polls.py --nsppolls --round 1 --as-of 2022-04-07 --window 7 --require-published --out polls_2022.json")
    polls = {k: float(v) for k, v in raw.items() if not k.startswith("_") and v is not None}
    meta = {"file": os.path.basename(path), "as_of": as_of, "source": raw.get("_source"),
            "method": raw.get("_method"), "n_polls": len(listed)}
    return polls, meta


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


# --------------------------------------------------------------------------- comment inputs (cutoff guard)

EXCLUSION_REASONS = ("published_at_or_after_cutoff", "edited_at_or_after_cutoff", "no_timestamp")


def _ts(value) -> datetime | None:
    """A timezone-aware timestamp, or None when missing, unparseable or naive (treated as unknown)."""
    if not isinstance(value, str) or not value:
        return None
    try:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo is not None else None


def pre_cutoff_comments(comments: list[dict], cutoff: datetime = bt.CUTOFF) -> tuple[list[dict], dict[str, int]]:
    """Keep only comments whose text existed before the cutoff, whatever file they came from.

    A comment counts only if it was published strictly before the cutoff and, when it carries an
    `updatedAt`, last edited strictly before it too (the API returns the current text). Comments
    without a usable timestamp can't be shown to be pre-cutoff, so they are dropped as well.
    Returns (kept, number excluded per reason).
    """
    kept, excluded = [], dict.fromkeys(EXCLUSION_REASONS, 0)
    for c in comments:
        published = _ts(c.get("publishedAt"))
        updated = _ts(c["updatedAt"]) if c.get("updatedAt") is not None else published
        if published is None or updated is None:
            excluded["no_timestamp"] += 1
        elif published >= cutoff:
            excluded["published_at_or_after_cutoff"] += 1
        elif updated >= cutoff:
            excluded["edited_at_or_after_cutoff"] += 1
        else:
            kept.append(c)
    return kept, excluded


def read_comments(path: str, cutoff: datetime = bt.CUTOFF, roster: str = "2022") -> tuple[list[dict], dict]:
    """Load a comments file for the backtest and check what the fetch recorded about it.

    A `stance.py fetch --before` file records its cutoff and roster: both must match the backtest,
    otherwise the file is rejected (ValueError). A plain list records neither and is accepted, but
    like every input it is still filtered by timestamp in build_report.
    """
    data = json.load(open(path, encoding="utf-8"))
    if isinstance(data, list):
        return data, {"source": "liste simple (aucun seuil enregistré)", "before": None, "candidates": None}
    if not isinstance(data, dict) or not isinstance(data.get("comments"), list):
        raise ValueError(f"{path}: expected a list of comments or a stance.py fetch file with a 'comments' list")
    before, cands = data.get("before"), data.get("candidates")
    if before is not None:
        t = _ts(before)
        if t is None:
            raise ValueError(f"{path}: unreadable or timezone-less 'before' value {before!r}")
        if t != cutoff:
            raise ValueError(f"{path} was fetched with --before {before}, but the backtest cutoff is {_iso(cutoff)}; "
                             f"refetch with --before {_iso(cutoff)}")
    if cands is not None and str(cands) != roster:
        raise ValueError(f"{path} was fetched with --candidates {cands}, but the backtest uses the {roster} roster; "
                         f"refetch with --candidates {roster}")
    return data["comments"], {"source": "stance.py fetch --before" if before else "fichier sans seuil enregistré",
                              "before": before, "candidates": cands}


def label_once(videos: list[dict], comments: list[dict], backend: str = "lexicon") -> list[dict]:
    """Stance labels per (comment, target), computed once and reused by every window."""
    import stance as st
    ranker = CandidateRanker(bt.CANDIDATES_2022)
    clf = st.get_classifier(backend, candidates=bt.CANDIDATES_2022)
    return st.label_records(st.label_comments(videos, comments, clf, ranker))


def window_report(videos: list[dict], days: int, collection: dict, labels: list[dict] | None,
                  official: dict[str, float], polls: dict[str, float] | None = None,
                  stance_unavailable: str | None = None) -> dict:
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
    poll_field = _poll_baseline(out, polls, official, names)
    if not about or reach <= 0:
        why = ("aucune vidéo sur un candidat dans la fenêtre" if not about else
               "aucun commentaire antérieur au seuil sur les vidéos de la fenêtre")
        for m in ("attention", "attention_stance", "combined", "combined_attention"):
            out["unavailable"].setdefault(m, why)
        out["coverage"]["candidates_without_videos"] = names
        return out
    rows = ranker.video_table(scored, now=cutoff)
    ranking = ranker.rank(scored, now=cutoff, rows=rows)
    att = {r["candidate"]: r["share"] for r in ranking}
    out["coverage"]["candidates_without_videos"] = [n for n in names if att.get(n, 0) <= 0]
    att_n = _renorm(att, names)
    out["methods"]["attention"] = _score(att_n, official, names)
    out["methods"]["attention"]["videos"] = {r["candidate"]: r["n_videos"] for r in ranking if r["candidate"] in official}
    stance = None
    if labels is None:
        out["unavailable"]["attention_stance"] = "commentaires non collectés (stance.py fetch --before)"
    elif stance_unavailable:
        out["unavailable"]["attention_stance"] = stance_unavailable
    else:
        ids = {v["id"] for v in scored}
        import stance as st
        stance = st.aggregate_labels(labels, ids)
        expressed = sum(s["support"] + s["oppose"] for s in stance.values())
        out["coverage"]["stance_comments"] = sum(s["comments"] for s in stance.values())
        out["coverage"]["stance_commenters_expressed"] = expressed
        if not expressed:
            out["unavailable"]["attention_stance"] = "aucun commentateur n'a pris position dans la fenêtre"
            stance = None
        else:
            from estimate import combine
            est = combine(ranking, stance, None, prior_strength=PRIOR_STRENGTH, draws=200)
            est_n = _renorm({r["candidate"]: r["estimate"] for r in est["table"]}, names)
            sc = _score(est_n, official, names)
            sc["stance"] = {n: {k: stance[n][k] for k in ("support", "oppose", "neutral", "authors")}
                            for n in names if n in stance}
            sc["stance_effect"] = {n: round(est_n[n] - att_n[n], 3) for n in names}
            out["methods"]["attention_stance"] = sc
    if poll_field:
        _combined(out, ranking, stance, poll_field, official, names)
    return out


def _poll_baseline(out: dict, polls: dict[str, float] | None, official: dict[str, float], names: list[str]):
    """Score the polls-only baseline; return the polls on the official field, or None (reason recorded)."""
    if not polls:
        why = "aucun sondage antérieur au seuil fourni (--polls)"
        for m in POLL_METHODS:
            out["unavailable"][m] = why
        return None
    mapped = map_names(polls, names)                        # "Eric Zemmour" in polls → "Éric Zemmour"
    absent = [n for n in names if mapped.get(n) is None]
    if absent:
        why = f"sondages incomplets : {', '.join(absent)} absent(s)"
        for m in POLL_METHODS:
            out["unavailable"][m] = why
        return None
    field = {n: mapped[n] for n in names}
    out["methods"]["polls"] = _score(_renorm(field, names), official, names)
    return field


def _combined(out: dict, ranking: list[dict], stance: dict | None, polls: dict[str, float],
              official: dict[str, float], names: list[str]) -> None:
    """The live estimate (α, β fitted on the pre-cutoff polls) and its attention-only ablation."""
    from estimate import combine
    runs = [("combined_attention", {})]                     # no stance: support = pooled for all, β inert
    if stance is None:
        out["unavailable"]["combined"] = out["unavailable"].get("attention_stance", "aucun commentateur n'a pris position dans la fenêtre")
    else:
        runs.insert(0, ("combined", stance))
    for key, st in runs:
        est = combine(ranking, st, polls, prior_strength=PRIOR_STRENGTH, draws=200, min_fit=MIN_FIT)
        fit = est["fit"]
        if not fit.get("calibrated"):
            out["unavailable"][key] = (f"moins de {MIN_FIT} candidats sondés ont des vidéos ({fit.get('n_common', 0)}) : "
                                       "α et β ne peuvent pas être ajustés sur les sondages")
            continue
        shares = {r["candidate"]: r["estimate_on_poll_field"] for r in est["table"] if "estimate_on_poll_field" in r}
        sc = _score(_renorm(shares, names), official, names)
        sc["fit"] = {"alpha": fit["alpha"], "beta": fit["beta"] if key == "combined" else 0.0,
                     "fitted_on": "polls", "n_fit": fit["n_common"], "poll_mae_in_sample": round(fit["mae_in_sample"], 3),
                     "missing_youtube": fit["missing_youtube"]}
        out["methods"][key] = sc
    if "combined" in out["methods"] and "combined_attention" in out["methods"]:
        c, a = out["methods"]["combined"]["shares"], out["methods"]["combined_attention"]["shares"]
        out["methods"]["combined"]["stance_effect"] = {n: round(c[n] - a[n], 3) for n in names}


def build_report(videos_doc, comments=None, backend: str = "lexicon", polls=None, windows=WINDOWS,
                 official=None, comment_file: dict | None = None, polls_meta: dict | None = None) -> dict:
    """Full report. `videos_doc` is the collect output (dict with videos/start/coverage) or a list.

    Comments are filtered here, not trusted from the caller: anything published or last edited at or
    after the cutoff, or without a usable timestamp, is dropped before labelling and counted.
    """
    official = official or bt.OFFICIAL_2022
    doc = videos_doc if isinstance(videos_doc, dict) else {"videos": videos_doc}
    videos = doc.get("videos", [])
    labels, used, excluded, stance_unavailable = None, None, None, None
    if comments is not None:
        used, excluded = pre_cutoff_comments(comments, bt.CUTOFF)
        labels = label_once(videos, used, backend)
        if comments and not used:
            stance_unavailable = (f"aucun commentaire antérieur au seuil ({len(comments)} fourni(s), tous publiés "
                                  "ou modifiés après le seuil, ou non datés)")
    return {
        "election": ELECTION, "generated_at": _iso(datetime.now(timezone.utc)), "status": "ok",
        "default_window": DEFAULT_WINDOW,
        "inputs": {"collection_start": doc.get("start"), "collected_at": doc.get("collected_at"),
                   "discovery": doc.get("discovery"), "videos": len(videos),
                   "comments": None if comments is None else len(comments),
                   "comments_used": None if used is None else len(used),
                   "comments_excluded": excluded,
                   "comment_file": comment_file,
                   "stance_backend": None if comments is None else backend,
                   "reach": "commentaires antérieurs au seuil (vues et likes d'époque indisponibles)",
                   "polls": (polls_meta or {"file": None}) if polls else None},
        "parameters": {"alpha": 1.0, "beta": 1.0, "prior_strength": PRIOR_STRENGTH,
                       "ranker": "réglages par défaut du tableau de bord en direct, engagement désactivé",
                       "fit": False, "combined_fit": "polls" if polls else None,
                       "fit_note": "Aucun paramètre n'est choisi avec le résultat de 2022 : c'est un test rétrospectif, pas un ajustement."},
        "windows": {str(w): window_report(videos, w, doc, labels, official, polls, stance_unavailable)
                    for w in windows},
    }


def empty_report(reason: str = "aucun backtest enregistré", official=None, polls_path: str | None = DEFAULT_POLLS) -> dict:
    """What the tab shows without saved YouTube data: the official results, the uniform baseline and,
    when polls_2022.json is there, the polls-only baseline (it needs no YouTube input)."""
    official = official or bt.OFFICIAL_2022
    names = list(official)
    try:
        polls, polls_meta = load_polls(polls_path)
    except (OSError, ValueError):
        polls, polls_meta = None, None
    windows = {}
    for w in WINDOWS:
        start = bt.CUTOFF - timedelta(days=w)
        win = {
            "days": w, "start": _iso(start), "cutoff": _iso(bt.CUTOFF), "covered_from": None, "state": "missing",
            "coverage": None, "official": dict(official), "official_ranks": _ranks(official, names),
            "methods": {"uniform": _score({n: 100 / len(names) for n in names}, official, names)},
            "unavailable": {},
        }
        _poll_baseline(win, polls, official, names)
        for m in ("combined", "combined_attention", "attention", "attention_stance"):
            win["unavailable"][m] = reason
        windows[str(w)] = win
    return {"election": ELECTION, "status": "missing", "reason": reason, "default_window": DEFAULT_WINDOW,
            "inputs": {"polls": polls_meta} if polls_meta else None, "parameters": None, "windows": windows}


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
    return upgrade_report(rep)


def upgrade_report(rep: dict, polls_path: str | None = DEFAULT_POLLS) -> dict:
    """A report saved before the live-model replay (#12): add the polls-only baseline, which needs only
    the official field and the pre-cutoff polls, and say the replayed estimate needs a new run."""
    if rep.get("status") != "ok":
        return rep
    try:
        polls, polls_meta = load_polls(polls_path)
    except (OSError, ValueError):
        polls, polls_meta = None, None
    upgraded = False
    for win in rep["windows"].values():
        methods, unavailable = win.setdefault("methods", {}), win.setdefault("unavailable", {})
        if any(m in methods or m in unavailable for m in POLL_METHODS) or not win.get("official"):
            continue
        upgraded = True
        names = list(win["official"])
        _poll_baseline(win, polls, win["official"], names)
        if "polls" in methods:
            win.pop("poll_reference", None)
            for m in ("combined", "combined_attention"):
                unavailable[m] = "rapport enregistré avant l'estimation du direct (relancer backtest_report.py)"
    if upgraded and polls_meta:
        rep.setdefault("inputs", {})["polls"] = polls_meta
    return rep


def main(argv=None):
    ap = argparse.ArgumentParser(description="Saved 2022 backtest aggregates for the dashboard (#24)")
    ap.add_argument("--videos", required=True, help="backtest_2022.py collect output")
    ap.add_argument("--comments", help="stance.py fetch --candidates 2022 --before … output (optional)")
    ap.add_argument("--backend", choices=("lexicon", "nli"), default="lexicon")
    ap.add_argument("--polls", default=DEFAULT_POLLS,
                    help="pre-cutoff poll average for the polls-only baseline and the α, β fit (default: polls_2022.json)")
    ap.add_argument("--no-polls", action="store_true", help="score the YouTube-only methods only")
    ap.add_argument("--out", default=os.path.join("backtests", "pres2022.json"))
    args = ap.parse_args(argv)
    doc = json.load(open(args.videos, encoding="utf-8"))
    comments, comment_file = None, None
    if args.comments:
        try:
            comments, comment_file = read_comments(args.comments)
        except (OSError, ValueError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
    polls, polls_meta = None, None
    if not args.no_polls:
        if args.polls != DEFAULT_POLLS and not os.path.isfile(args.polls):
            print(f"error: {args.polls} not found", file=sys.stderr)
            return 2
        try:
            polls, polls_meta = load_polls(args.polls)
        except (OSError, ValueError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
    rep = build_report(doc, comments, args.backend, polls, comment_file=comment_file, polls_meta=polls_meta)
    ex = rep["inputs"]["comments_excluded"]
    if ex and any(ex.values()):
        print(f"comments excluded at the cutoff: {', '.join(f'{k} {v}' for k, v in ex.items() if v)} "
              f"({rep['inputs']['comments_used']} of {rep['inputs']['comments']} kept)", file=sys.stderr)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    json.dump(rep, open(args.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    for w, r in rep["windows"].items():
        m = r["methods"]
        maes = " · ".join(f"{k} {m[k]['mae']:.2f}" for k in METHODS if k in m)
        print(f"{w:>2} days ({r['state']}): MAE {maes}"
              + (f"; unavailable: {', '.join(r['unavailable'])}" if r["unavailable"] else ""), file=sys.stderr)
    print(f"→ {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
