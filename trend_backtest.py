"""
trend_backtest.py — replay the stance-trend direction rule on the 2022 campaign (#33).

Does the direction of YouTube support predict the direction of the next poll move? This tests the
exact rule the dashboard uses for live calls (TREND_RULE.md, read through trend_rule.py) on the 2022
first-round campaign, before any live call is trusted.

    # 1. collect (needs YOUTUBE_API_KEY; runs in the "Trend backtest 2022" workflow)
    python trend_backtest.py collect --out "$RUNNER_TEMP/trend2022.json"
    # 2. replay offline and save the aggregate report
    python trend_backtest.py evaluate --collection "$RUNNER_TEMP/trend2022.json" --out backtests/trend2022.json

The replay, per prediction time P (each Monday 00:00 Paris with two complete weeks before it):
  * YouTube: the two Monday–Sunday weeks before P, built exactly like the live weekly totals
    (trend_history.weekly_totals): comments posted in a week on videos from that week or the 7 days
    before. Only comments published before P count, and the cutoff guard (PR #25) also drops comments
    edited at or after P, since the API only returns their current text. A week with collection gaps
    (an unresolved channel, a capped channel, a comment walk that didn't reach back to the week) is
    incomplete and gives no call, as for live calls.
  * Call: trends.pair_calls with the rule's thresholds; too few commenters taking a side → abstain.
  * Target: trends.score with the call dated P: the first first-round poll whose fieldwork starts after
    P's day, against the same firm's previous poll with the same line-up. Polls: NSPPolls (the source
    bloc_polls.py --nsppolls reads), with publication dates (#17).
  * Baselines on exactly the same (week, candidate) pairs: "stable", and poll momentum (the target
    firm's latest move already published at P).
Report: hit rates, confusion matrices (up / stable / down) and the abstention rate, each next to both
baselines, with a bootstrap over prediction weeks (a week's calls for different candidates are
correlated). The saved report holds aggregates only: no comment text, author, comment or video id.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone

import trend_rule

ROOT = os.path.dirname(os.path.abspath(__file__))
REPORT = os.path.join(ROOT, "backtests", "trend2022.json")
ROSTER = "2022"
BACKEND = "lexicon"
MOVES = ("up", "stable", "down")
BOOTSTRAP_DRAWS = 2000
SEED = 2022


def _paris():
    import trend_history as th
    return th.PARIS


def window():
    """(cutoff, first week start, video start, prediction times) of the 2022 replay.

    Weeks start on the first Monday after 11 March 2022; the silence starts on Saturday 9 April
    (cutoff: Friday 8 April 22:00 UTC). Videos reach back 7 days before the first week, as the weekly
    totals need. A prediction is made each Monday that has two complete weeks before it."""
    import backtest_2022 as bt
    import trend_history as th
    first = th.week_start(datetime(2022, 3, 11, 12, tzinfo=th.PARIS) + timedelta(days=7))   # Mon 14 March
    video_start = first - timedelta(days=th.VIDEO_LOOKBACK_DAYS)
    preds, p = [], first + timedelta(days=14)
    while p < bt.CUTOFF:
        preds.append(p)
        p = th.week_start(p + timedelta(days=7, hours=12))
    return bt.CUTOFF, first, video_start, preds


# ---------------------------------------------------------------------------- collection (network)

def _uploads_between(playlist: str, start: datetime, end: datetime, max_pages: int):
    """Upload ids published in [start, end), walking the playlist newest first. (ids, complete)."""
    from run_ranker import get
    ids, token, pages = [], None, 0
    while pages < max_pages:
        page = get("playlistItems", part="contentDetails", playlistId=playlist, maxResults=50,
                   **({"pageToken": token} if token else {}))
        pages += 1
        for it in page.get("items", []):
            ts = it["contentDetails"].get("videoPublishedAt")
            if not ts:
                continue
            t = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            if t < start:
                return ids, True
            if t < end:
                ids.append(it["contentDetails"]["videoId"])
        token = page.get("nextPageToken")
        if not token:
            return ids, True
    return ids, False


def collect(out: str, *, channels=None, max_upload_pages: int = 1500, max_comment_pages: int = 50,
            log=lambda m: print(m, file=sys.stderr)) -> dict:
    """Videos and comments for the replay window. The file holds raw comments: it stays on the runner."""
    import backtest_2022 as bt
    import run_ranker as rr
    import stance as st
    from candidate_ranker import CandidateRanker
    cutoff, first, video_start, _ = window()
    ranker = CandidateRanker(st.roster(ROSTER))
    videos, missing, capped = [], [], []
    for handle in dict.fromkeys(channels or bt.PANEL_2022):
        resolved = rr.resolve_channel(handle, bt.PANEL_2022.get(handle, ""))
        if not resolved:
            missing.append(handle)
            log(f"  {handle:<20} not resolved: a gap for every week")
            continue
        title, playlist = resolved[0], resolved[1]
        ids, complete = _uploads_between(playlist, video_start, cutoff, max_upload_pages)
        got = rr.fetch_videos(ids)
        videos += got
        if not complete:
            capped.append(handle)
        log(f"  {handle:<20} {len(got):5} videos{'' if complete else '  (upload page cap: a gap)'}")
    about = [v["id"] for v in videos if ranker.attribution(v["snippet"])]
    truncated, disabled, edited = [], [], []
    comments = st.fetch_comments(about, max_comment_pages, before=cutoff, after=first,
                                 incomplete=truncated, disabled=disabled, edited=edited)
    log(f"  {len(comments)} comments on {len(about)} candidate videos; {len(truncated)} walks hit the page cap, "
        f"{len(edited)} comments dropped as edited after the cutoff")
    doc = {"collected_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "cutoff": cutoff.isoformat(), "first_week": first.isoformat(), "video_start": video_start.isoformat(),
           "channels": list(dict.fromkeys(channels or bt.PANEL_2022)), "channels_missing": missing,
           "channels_capped": capped, "truncated_videos": truncated, "comments_disabled": len(disabled),
           "edited_after_cutoff": len(edited), "max_comment_pages": max_comment_pages,
           "videos": videos, "comments": comments}
    with open(out, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False)
    return doc


# ------------------------------------------------------------------------------------- polls

def load_polls(source: str | None = None) -> list:
    """2022 first-round polls with fieldwork start and publication dates, names on the 2022 roster."""
    import polls as pl
    import stance as st
    names = [c.name for c in st.roster(ROSTER)]
    out = []
    for p in pl.load_nsppolls(source or pl.NSPPOLLS_URL):
        if p.round == 1 and p.start is not None:
            p.shares = pl.map_names(p.shares, names)
            out.append(p)
    return sorted(out, key=lambda p: (p.start, p.end, p.id, p.hypothesis or ""))


# ------------------------------------------------------------------------------------ replay

def _ts(s):
    import trend_history as th
    return th.parse_ts(s)


def weeks_at(doc: dict, P: datetime, clf, ranker, rule: dict) -> tuple[list[dict], dict]:
    """Weekly totals of the two weeks before P, from what was public (and unedited) before P."""
    import stance as st
    import trend_history as th
    w1, w2 = P - timedelta(days=14), P - timedelta(days=7)
    vids = [v for v in doc["videos"] if (t := _ts(v["snippet"].get("publishedAt"))) is not None and t < P]
    keep, edited = [], 0
    for c in doc["comments"]:
        pub = _ts(c.get("publishedAt"))
        if pub is None or pub >= P:
            continue
        if (_ts(c.get("updatedAt")) or pub) >= P:          # cutoff guard: its text may be from after P
            edited += 1
            continue
        keep.append(c)
    # comments are walked newest first: a truncated walk reached back to its oldest returned comment
    oldest = {}
    for c in doc["comments"]:
        t = _ts(c.get("publishedAt"))
        if t is not None and (c["videoId"] not in oldest or t < oldest[c["videoId"]]):
            oldest[c["videoId"]] = t
    report = {"channels_missing": doc.get("channels_missing", []), "channels_capped": doc.get("channels_capped", []),
              "truncated": {v: (th._iso(oldest[v]) if v in oldest else None) for v in doc.get("truncated_videos", [])}}
    labels = st.label_records(st.label_comments(vids, keep, clf, ranker))
    names = [c.name for c in st.roster(ROSTER)]
    lines = th.weekly_totals(labels, vids, names, as_of=P, window_start=_ts(doc["video_start"]),
                             roster=ROSTER, backend=clf.name, weeks=[w1, w2], collection=report,
                             computed_at=P)
    return lines, {"comments": len(keep), "edited_after_prediction": edited}


def replay(doc: dict, polls: list, rule: dict) -> list[dict]:
    """One entry per prediction time: the calls and, when a target poll exists, their scores."""
    import stance as st
    import trends as tr
    from candidate_ranker import CandidateRanker
    _, _, _, preds = window()
    cands = st.roster(ROSTER)
    clf, ranker = st.get_classifier(BACKEND, candidates=cands), CandidateRanker(cands)
    out = []
    for P in preds:
        lines, counts = weeks_at(doc, P, clf, ranker, rule)
        S = tr.series(lines, ROSTER, clf.name)
        w1, w2 = (P - timedelta(days=14)).date().isoformat(), (P - timedelta(days=7)).date().isoformat()
        entry = {"made_at": tr._z(P), "based_on": [w1, w2], **counts,
                 "coverage": {w: S["gaps"].get(w, "complete" if w in S["complete"] else "missing") for w in (w1, w2)}}
        if w1 not in S["complete"] or w2 not in S["complete"]:
            out.append({**entry, "status": "no_call", "reason": "a week isn't complete (collection gaps)", "rows": []})
            continue
        C = tr.pair_calls(S, w1, w2, rule)
        scored = tr.score(C["calls"], P, polls, rule, public_at=P)
        if scored["status"] != "scored":
            out.append({**entry, "status": "no_target", "reason": "no later comparable poll", "rows": scored["rows"]})
            continue
        exp = {r["candidate"]: r.get("expressed") for r in C["calls"]}
        rows = [{**r, "expressed": exp.get(r["candidate"])} for r in scored["rows"]]
        out.append({**entry, "status": "scored", "poll": scored["poll"], "previous_poll": scored["previous_poll"],
                    "momentum_polls": scored.get("momentum_polls"), "rows": rows})
    return out


# ------------------------------------------------------------------------------------ report

def _confusion(pairs, pred_key: str) -> dict:
    m = {p: {a: 0 for a in MOVES} for p in MOVES + ("none",)}
    for r in pairs:
        m[r[pred_key] or "none"][r["poll_move"]] += 1
    if not any(m["none"].values()):
        del m["none"]
    return m


def _rates(pairs) -> dict:
    n = len(pairs)
    if not n:
        return {"rule": None, "stable": None, "momentum": None}
    return {"rule": round(sum(r["hit"] for r in pairs) / n, 3), "stable": round(sum(r["stable_hit"] for r in pairs) / n, 3),
            "momentum": round(sum(r["momentum_hit"] for r in pairs) / n, 3)}


def bootstrap(weeks: list[list[dict]], draws: int = BOOTSTRAP_DRAWS, seed: int = SEED, level: float = 0.90) -> dict:
    """Percentile intervals for the hit rates and the rule's edge, resampling whole weeks."""
    weeks = [w for w in weeks if w]
    if not weeks:
        return {"weeks": 0, "draws": 0, "ci90": None}
    rng = random.Random(seed)
    stats = {k: [] for k in ("rule", "stable", "momentum", "rule_minus_stable", "rule_minus_momentum")}
    for _ in range(draws):
        pick = [r for _ in weeks for r in weeks[rng.randrange(len(weeks))]]
        r = _rates(pick)
        for k in ("rule", "stable", "momentum"):
            stats[k].append(r[k])
        stats["rule_minus_stable"].append(r["rule"] - r["stable"])
        stats["rule_minus_momentum"].append(r["rule"] - r["momentum"])
    lo, hi = (1 - level) / 2, 1 - (1 - level) / 2
    q = lambda xs, p: sorted(xs)[min(len(xs) - 1, max(0, int(round(p * (len(xs) - 1)))))]
    return {"weeks": len(weeks), "draws": draws, "seed": seed,
            "ci90": {k: [round(q(v, lo), 3), round(q(v, hi), 3)] for k, v in stats.items()}}


def report(entries: list[dict], rule: dict, doc_meta: dict, polls: list) -> dict:
    """The aggregate report saved to backtests/trend2022.json."""
    rows = [r for e in entries if e["status"] == "scored" for r in e["rows"]]
    called = [r for e in entries if e["status"] in ("scored", "no_target") for r in e["rows"]]
    insufficient = sum(1 for r in called if r["call"] == "insufficient")
    scored = [r for r in rows if r.get("scored")]
    not_polled = sum(1 for r in rows if r["call"] != "insufficient" and not r.get("scored"))
    # a week counts as scored only if at least one candidate call in it was scored
    per_week = [w for w in ([r for r in e["rows"] if r.get("scored")] for e in entries if e["status"] == "scored") if w]
    beats = None
    rates = _rates(scored)
    if scored:
        beats = {"stable": rates["rule"] > rates["stable"], "momentum": rates["rule"] > rates["momentum"]}
    return {
        "issue": 33, "rule": rule, "roster": ROSTER, "backend": BACKEND,
        "window": {k: doc_meta.get(k) for k in ("first_week", "video_start", "cutoff")},
        "collection": {k: doc_meta.get(k) for k in ("collected_at", "channels", "channels_missing", "channels_capped",
                                                    "max_comment_pages", "comments_disabled", "edited_after_cutoff")}
        | {"truncated_videos": len(doc_meta.get("truncated_videos") or []), "videos": doc_meta.get("n_videos"),
           "comments": doc_meta.get("n_comments")},
        "polls": {"source": "NSPPolls (github.com/nsppolls/nsppolls), first round", "records": len(polls),
                  "with_publication_date": sum(p.published is not None for p in polls)},
        "predictions": [{k: e.get(k) for k in ("made_at", "based_on", "status", "reason", "coverage", "comments",
                                                "edited_after_prediction", "poll", "previous_poll", "momentum_polls")}
                        | {"rows": [{k: r.get(k) for k in ("candidate", "call", "delta", "expressed", "poll_move", "poll_delta",
                                                            "momentum_call", "scored", "hit", "stable_hit", "momentum_hit")}
                                    for r in e["rows"]]} for e in entries],
        "summary": {
            "prediction_times": len(entries),
            "weeks_scored": len(per_week),
            "candidate_weeks": len(called),
            "insufficient": insufficient,
            "abstention_rate": round(insufficient / len(called), 3) if called else None,
            "not_in_target_poll": not_polled,
            "scored": len(scored),
            "hit_rate": rates,
            "beats_baseline": beats,
            "confusion": {k: _confusion(scored, key) for k, key in
                          (("rule", "call"), ("momentum", "momentum_call"))}
                         | {"stable": _confusion([dict(r, stable="stable") for r in scored], "stable")},
            "bootstrap_over_weeks": bootstrap(per_week),
        },
    }


def summary_markdown(rep: dict) -> str:
    """The lines the workflow writes to its run summary (and the CLI prints)."""
    s = rep["summary"]
    b = s["bootstrap_over_weeks"]
    return "\n".join([
        "### Stance-trend replay, 2022 (#33)",
        f"- prediction weeks with at least one scored call: {s['weeks_scored']} of {s['prediction_times']}",
        f"- calls scored: {s['scored']}; insufficient data: {s['insufficient']} (abstention {s['abstention_rate']})",
        f"- hit rate: rule {s['hit_rate']['rule']}, stable {s['hit_rate']['stable']}, momentum {s['hit_rate']['momentum']}",
        f"- 90% interval over {b['weeks']} week(s): {b['ci90']}",
    ]) + "\n"


def evaluate(collection: str, out: str = REPORT, polls_source: str | None = None, rule_path: str | None = None) -> dict:
    rule = trend_rule.load(rule_path) if rule_path else trend_rule.load()
    with open(collection, encoding="utf-8") as f:
        doc = json.load(f)
    polls = load_polls(polls_source)
    entries = replay(doc, polls, rule)
    meta = {k: v for k, v in doc.items() if k not in ("videos", "comments")}
    meta.update(n_videos=len(doc["videos"]), n_comments=len(doc["comments"]))
    rep = report(entries, rule, meta, polls)
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=1, sort_keys=True)
        f.write("\n")
    return rep


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Replay the stance-trend rule on the 2022 campaign (#33)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect", help="collect 2022 videos and comments (needs YOUTUBE_API_KEY)")
    c.add_argument("--out", required=True)
    c.add_argument("--channel", action="append", help="limit to these handles (default: the 2022 panel)")
    c.add_argument("--max-upload-pages", type=int, default=1500)
    c.add_argument("--max-comment-pages", type=int, default=50)
    e = sub.add_parser("evaluate", help="replay offline and save the aggregate report")
    e.add_argument("--collection", required=True)
    e.add_argument("--out", default=REPORT)
    e.add_argument("--polls", help="NSPPolls presidentielle.json path or URL (default: download)")
    m = sub.add_parser("summary", help="print a saved report's summary as Markdown")
    m.add_argument("--report", default=REPORT)
    args = ap.parse_args(argv)
    if args.cmd == "summary":
        with open(args.report, encoding="utf-8") as f:
            sys.stdout.write(summary_markdown(json.load(f)))
        return 0
    if args.cmd == "collect":
        doc = collect(args.out, channels=args.channel, max_upload_pages=args.max_upload_pages,
                      max_comment_pages=args.max_comment_pages)
        print(f"{len(doc['videos'])} videos, {len(doc['comments'])} comments → {args.out}", file=sys.stderr)
        return 0
    rep = evaluate(args.collection, args.out, args.polls)
    s = rep["summary"]
    print(f"{s['weeks_scored']} of {s['prediction_times']} prediction weeks with a scored call; {s['scored']} calls scored, "
          f"{s['insufficient']} insufficient ({s['abstention_rate']}); hit rate {s['hit_rate']} → {args.out}",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
