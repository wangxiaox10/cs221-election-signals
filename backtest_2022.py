"""
backtest_2022.py — does YouTube attention add anything to polls? Test on the 2022 first round.

Ground truth: official first-round results of 10 April 2022 (% of expressed votes,
info.gouv.fr / Conseil constitutionnel decision of 13 April 2022).

Why not views: the Data API returns today's cumulative view and like counts, which include four
years of traffic after the election. Comments keep their own publishedAt, so the backtest uses
the number of top-level comments posted *before the vote* as each video's reach, and ranks with
`now` set to the cutoff.

Steps
    # 1. collect (needs YOUTUBE_API_KEY; walks each channel's uploads back to 2022, ~1 quota unit
    #    per 50 uploads, plus 1 unit per 100 comments for videos that name a candidate)
    python backtest_2022.py collect --out backtest_2022_videos.json
    # 2. evaluate offline
    python backtest_2022.py evaluate --load backtest_2022_videos.json --polls polls_2022.json

Evaluation (honest, nothing fitted on the result)
  * polls:   final-week poll average (polls.py) vs result
  * youtube: ranker shares mapped with an exponent fitted on the *polls*, vs result
  * blend:   average of the two
  * uniform: equal shares
  and the key question: does YouTube point the way polls were wrong? Correlation between
  (youtube - poll) and (result - poll) per candidate.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone

import numpy as np

from candidate_ranker import Candidate, CandidateRanker, RankerConfig, _spearman
from polls import map_names

# Official first-round results, 10 April 2022, % of expressed votes.
# Source: info.gouv.fr "Élection présidentielle 2022 : les résultats du premier tour" (Macron … Poutou);
# Nathalie Arthaud 0.56 % (same definitive results, e.g. Public Sénat / Elabe).
OFFICIAL_2022 = {
    "Emmanuel Macron": 27.84, "Marine Le Pen": 23.15, "Jean-Luc Mélenchon": 21.95, "Éric Zemmour": 7.07,
    "Valérie Pécresse": 4.78, "Yannick Jadot": 4.63, "Jean Lassalle": 3.13, "Fabien Roussel": 2.28,
    "Nicolas Dupont-Aignan": 2.06, "Anne Hidalgo": 1.75, "Philippe Poutou": 0.77, "Nathalie Arthaud": 0.56,
}

CANDIDATES_2022 = [
    Candidate("Emmanuel Macron", ["macron"], negative=["brigitte macron"],
              proxies={"la republique en marche": 0.3, "lrem": 0.3}),
    Candidate("Marine Le Pen", ["marine le pen", "le pen", "mlp"],
              negative=["jean marie le pen", "marion marechal le pen"],
              proxies={"rassemblement national": 0.3}),
    Candidate("Jean-Luc Mélenchon", ["melenchon"], proxies={"france insoumise": 0.3, "lfi": 0.3}),
    Candidate("Éric Zemmour", ["zemmour"], proxies={"reconquete": 0.3}),
    Candidate("Valérie Pécresse", ["pecresse"]),
    Candidate("Yannick Jadot", ["jadot"]),
    Candidate("Jean Lassalle", ["jean lassalle", "lassalle"]),
    Candidate("Fabien Roussel", ["fabien roussel"]),
    Candidate("Nicolas Dupont-Aignan", ["dupont aignan"]),
    Candidate("Anne Hidalgo", ["hidalgo"]),
    Candidate("Philippe Poutou", ["poutou"]),
    Candidate("Nathalie Arthaud", ["arthaud"]),
]

# Election-day silence starts at midnight Paris time on Saturday 9 April (UTC+2): 8 April 22:00 UTC.
CUTOFF = datetime(2022, 4, 8, 22, 0, tzinfo=timezone.utc)
START = CUTOFF - timedelta(days=30)                       # 30 days: the longest lookback window (#24)
REACH_FIELD = "preCutoffComments"

# Channels that existed and covered the 2022 campaign (the 2027 panel minus late-created ones is fine too).
PANEL_2022 = {
    "@franceinfo": "franceinfo", "@FRANCE24": "france 24", "@BFMTV": "bfm", "@TF1INFO": "tf1",
    "@LCI": "lci", "@lemondefr": "le monde", "@LeFigaro": "figaro", "@Mediapart": "mediapart",
    "@PublicSenat": "public senat", "@hugodecrypteactus": "hugodecrypte", "@GaspardG": "gaspard",
    "@Clemovitch": "viktorovitch", "@lemedia-tv": "le media",
}


def backtest_config(**kw) -> RankerConfig:
    """Reach = pre-cutoff comments. Likes are today's totals, so engagement quality is switched off."""
    return RankerConfig(reach_field=REACH_FIELD, engagement_gamma=0.0, **kw)


# --------------------------------------------------------------------------- collection (network)

def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def search_video_ids(channel_id: str, max_pages: int):
    """Search the historical window directly. A remaining page token indicates partial coverage."""
    from run_ranker import get
    ids, token, pages = {}, None, 0
    while pages < max_pages:
        page = get("search", part="snippet", type="video", channelId=channel_id,
                   q="présidentielle", publishedAfter=START.isoformat(),
                   publishedBefore=CUTOFF.isoformat(), maxResults=50,
                   **({"pageToken": token} if token else {}))
        pages += 1
        for item in page.get("items", []):
            ids[item["id"]["videoId"]] = None
        token = page.get("nextPageToken")
        if not token:
            break
    return list(ids), not token, pages


def collect(out: str, max_upload_pages: int, max_comment_pages: int, *,
            discovery: str = "uploads", max_search_pages: int = 2, channels=None):
    from run_ranker import fetch_videos, get, resolve_channel     # same API helpers as the live collector
    ranker = CandidateRanker(CANDIDATES_2022, backtest_config())
    videos, used = [], {"playlistItems": 0, "search": 0, "videos": 0, "commentThreads": 0}
    coverage = []
    for handle in dict.fromkeys(channels or PANEL_2022):
        expected = PANEL_2022[handle]
        resolved = resolve_channel(handle, expected, include_id=discovery == "search")
        if not resolved:
            coverage.append({"channel": handle, "status": "unresolved"})
            continue
        title, playlist, *channel_id = resolved
        if discovery == "search":
            ids, reached, pages = search_video_ids(channel_id[0], max_search_pages)
            used["search"] += pages
        else:
            ids, token, pages, reached = [], None, 0, False
            while pages < max_upload_pages:
                page = get("playlistItems", part="contentDetails", playlistId=playlist, maxResults=50,
                           **({"pageToken": token} if token else {}))
                pages += 1
                for it in page.get("items", []):
                    ts = it["contentDetails"].get("videoPublishedAt")
                    if not ts:
                        continue
                    t = _parse(ts)
                    if t < START:
                        reached = True
                        break
                    if t < CUTOFF:
                        ids.append(it["contentDetails"]["videoId"])
                token = page.get("nextPageToken")
                if reached or not token:
                    reached = True
                    break
            used["playlistItems"] += pages
        vids = fetch_videos(ids)
        used["videos"] += -(-len(ids) // 50)
        matched = 0
        for v in vids:
            if not in_window(v) or not ranker.attribution(v["snippet"]):
                continue                                # only spend comment quota on in-window candidate videos
            n, authors, complete, calls = count_comments_before(v["id"], CUTOFF, max_comment_pages)
            used["commentThreads"] += calls
            v["statistics"][REACH_FIELD] = n
            v["statistics"]["preCutoffAuthors"] = authors
            v["statistics"]["preCutoffComplete"] = complete
            videos.append(v)
            matched += 1
        status = ("search_page_cap" if discovery == "search" else "upload_page_cap") if not reached else "complete"
        coverage.append({"channel": handle, "status": status, "pages": pages,
                         "discovered": len(ids), "candidate_videos": matched})
        print(f"  {handle:<20} {len(ids):5} video IDs, {matched} in-window candidate videos "
              f"({pages} {discovery} pages; {status})", file=sys.stderr)
    with open(out, "w", encoding="utf-8") as stream:
        json.dump({"collected_at": datetime.now(timezone.utc).isoformat(), "cutoff": CUTOFF.isoformat(),
                   "start": START.isoformat(), "discovery": discovery, "coverage": coverage,
                   "quota_calls": used, "videos": videos}, stream, ensure_ascii=False)
    print(f"saved {len(videos)} videos → {out}; API calls {used}", file=sys.stderr)


def api_error_reasons(error) -> set[str]:
    """YouTube API error reasons ("commentsDisabled", "quotaExceeded", ...) from an HTTPError body."""
    try:
        body = json.loads(error.read().decode("utf-8") or "{}")
    except (AttributeError, ValueError, UnicodeDecodeError):
        return set()
    return {e.get("reason", "") for e in body.get("error", {}).get("errors", [])} - {""}


def count_comments_before(video_id: str, cutoff: datetime, max_pages: int):
    """Top-level comments and distinct authors posted before `cutoff`.

    A video whose comments are disabled (API reason "commentsDisabled") is a complete count of 0.
    Any other API failure (quotaExceeded, forbidden, ...) is raised: treating it as zero would
    silently bias the backtest.
    """
    from urllib.error import HTTPError
    from run_ranker import get
    n, authors, token, calls = 0, set(), None, 0
    while calls < max_pages:
        try:
            page = get("commentThreads", part="snippet", videoId=video_id, maxResults=100,
                       order="time", textFormat="plainText", **({"pageToken": token} if token else {}))
        except HTTPError as e:
            reasons = api_error_reasons(e)
            if "commentsDisabled" in reasons:
                return 0, 0, True, calls + 1
            raise RuntimeError(f"commentThreads for {video_id}: HTTP {e.code} {', '.join(sorted(reasons)) or ''}".rstrip()) from e
        calls += 1
        for th in page.get("items", []):
            c = th["snippet"]["topLevelComment"]["snippet"]
            if _parse(c["publishedAt"]) < cutoff:
                n += 1
                authors.add(c.get("authorChannelId", {}).get("value") or c.get("authorDisplayName"))
        token = page.get("nextPageToken")
        if not token:
            return n, len(authors), True, calls
    return n, len(authors), False, calls


# --------------------------------------------------------------------------- evaluation (offline)

def _mae(pred: dict, truth: dict, names) -> float:
    return float(np.mean([abs(pred[n] - truth[n]) for n in names]))


def in_window(video: dict, start: datetime = START, cutoff: datetime = CUTOFF) -> bool:
    """Published in [start, cutoff)."""
    return start <= _parse(video["snippet"]["publishedAt"]) < cutoff


def _shares(scores: np.ndarray, alpha: float) -> np.ndarray:
    """score ** alpha, normalised; a candidate with no attention gets exactly 0."""
    x = np.where(scores > 0, np.power(np.maximum(scores, 1e-300), alpha), 0.0)
    return x / x.sum() if x.sum() > 0 else x


def fit_alpha(scores: np.ndarray, target: np.ndarray, alphas=np.linspace(0.2, 3.0, 57)) -> float:
    """Exponent minimising mean absolute error between YouTube shares and `target` (in %)."""
    return float(min(alphas, key=lambda a: np.mean(np.abs(_shares(scores, a) * 100 - target))))


def is_capped(video: dict) -> bool:
    """The comment walk hit the page cap before reaching the cutoff: its pre-cutoff count is a lower bound."""
    return video.get("statistics", {}).get("preCutoffComplete") is False


def evaluate(videos: list[dict], polls: dict[str, float], official: dict[str, float] = OFFICIAL_2022,
             n_bootstrap: int = 300, start: datetime = START, cutoff: datetime = CUTOFF,
             include_capped: bool = False, sensitivity: bool = True) -> dict:
    """Score polls, YouTube, a 50/50 blend and equal shares against the result.

    Videos whose comment walk hit the page cap are excluded by default (#15): comments are paged
    newest first, so the videos still commented after the vote are the ones whose pre-cutoff counts
    get truncated, a bias that tracks later popularity. `include_capped=True` keeps them as lower
    bounds. Neither choice is unbiased (excluding also removes those videos from a candidate's summed
    attention), so with `sensitivity` the other choice is scored too and reported under "sensitivity":
    a conclusion that flips between the two isn't robust.
    """
    # The field is fixed by the polls and the result, before looking at YouTube: a candidate no video
    # mentions stays in every comparison with zero attention instead of silently leaving the table
    # (which would renormalise everyone else's official share).
    polls = map_names(polls, list(official))
    names = [n for n in official if n in polls]
    if len(names) < 3:
        raise ValueError("need >= 3 candidates present in both the polls and the results")
    kept = [v for v in videos if in_window(v, start, cutoff)]
    if not kept:
        raise ValueError(f"no video published in [{start.isoformat()}, {cutoff.isoformat()})")
    ranker = CandidateRanker(CANDIDATES_2022, backtest_config(n_bootstrap=n_bootstrap))
    capped = [v for v in kept if is_capped(v)]
    scored = kept if include_capped else [v for v in kept if not is_capped(v)]
    capped_info = {
        "capped_policy": "included" if include_capped else "excluded",
        "excluded_capped": 0 if include_capped else len(capped),
        "excluded_capped_by_candidate": {} if include_capped else {
            n: sum(1 for v in capped if n in ranker.attribution(v["snippet"])) for n in names
            if any(n in ranker.attribution(v["snippet"]) for v in capped)},
    }
    other = None
    if sensitivity and capped:
        alt = evaluate(videos, polls, official, n_bootstrap, start, cutoff,
                       include_capped=not include_capped, sensitivity=False)
        other = {"include_capped": not include_capped, "youtube_status": alt["youtube_status"],
                 "mae": alt["mae"], "n_videos": alt["n_videos"]}

    def renorm(d):
        s = sum(d[n] for n in names)
        return {n: d[n] / s * 100 for n in names}
    truth, poll = renorm(official), renorm(polls)
    uniform = {n: 100 / len(names) for n in names}

    # Usable attention = pre-cutoff comments on in-window videos about a candidate. With none (e.g.
    # the comment page budget ran out before reaching 2022), there is no YouTube forecast to score.
    about = [v for v in scored if ranker.attribution(v["snippet"])]
    usable = sum(float(v.get("statistics", {}).get(REACH_FIELD) or 0) for v in about)
    incomplete = len(capped)
    rows = ranker.video_table(scored, now=cutoff) if usable > 0 else []
    ranking = {r["candidate"]: r for r in ranker.rank(scored, now=cutoff, rows=rows)} if rows else {}
    scores = np.array([ranking[n]["score"] if n in ranking else 0.0 for n in names])
    if usable <= 0 or scores.sum() <= 0:
        reason = (f"no pre-cutoff comments on the {len(about)} scored in-window videos about candidates"
                  + (f" ({incomplete} comment counts hit the page cap before reaching the cutoff"
                     + ("" if include_capped else "; they were excluded, --include-capped keeps them as lower bounds")
                     + ")" if incomplete else ""))
        return {
            "youtube_status": "insufficient_data", "youtube_note": reason,
            "alpha_fitted_on_polls": None,
            "mae": {"polls": _mae(poll, truth, names), "youtube": None, "blend": None,
                    "uniform": _mae(uniform, truth, names)},
            "rank_corr_with_result": {"polls": _spearman([poll[n] for n in names], [truth[n] for n in names]),
                                      "youtube": None},
            "youtube_points_at_poll_error": None,
            "table": [{"candidate": n, "result": round(truth[n], 2), "polls": round(poll[n], 2),
                       "youtube": None, "blend": None,
                       "videos": sum(1 for v in about if n in ranker.attribution(v["snippet"]))}
                      for n in sorted(names, key=lambda n: -truth[n])],
            "n_videos": len(about), "dropped_outside_window": len(videos) - len(kept),
            "candidates_without_videos": [n for n in names
                                          if not any(n in ranker.attribution(v["snippet"]) for v in about)],
            "incomplete_comment_counts": incomplete,
            **capped_info, "sensitivity": other,
        }
    # exponent fitted on the polls (known before the vote), never on the result
    alpha = fit_alpha(scores, np.array([poll[n] for n in names]))
    yt = dict(zip(names, _shares(scores, alpha) * 100))
    blend = {n: (poll[n] + yt[n]) / 2 for n in names}
    poll_err = [truth[n] - poll[n] for n in names]
    yt_dev = [yt[n] - poll[n] for n in names]
    return {
        "youtube_status": "ok", "youtube_note": "",
        "alpha_fitted_on_polls": alpha,
        "mae": {"polls": _mae(poll, truth, names), "youtube": _mae(yt, truth, names),
                "blend": _mae(blend, truth, names), "uniform": _mae(uniform, truth, names)},
        "rank_corr_with_result": {"polls": _spearman([poll[n] for n in names], [truth[n] for n in names]),
                                  "youtube": _spearman([yt[n] for n in names], [truth[n] for n in names])},
        # > 0: where YouTube is above the polls, the result tended to be above the polls too
        "youtube_points_at_poll_error": _spearman(yt_dev, poll_err),
        "table": [{"candidate": n, "result": round(truth[n], 2), "polls": round(poll[n], 2),
                   "youtube": round(yt[n], 2), "blend": round(blend[n], 2),
                   "videos": ranking[n]["n_videos"] if n in ranking else 0}
                  for n in sorted(names, key=lambda n: -truth[n])],
        "n_videos": len(rows),
        "dropped_outside_window": len(videos) - len(kept),
        "candidates_without_videos": [n for n in names if n not in ranking],
        "incomplete_comment_counts": incomplete,
        **capped_info, "sensitivity": other,
    }


def print_evaluation(ev: dict):
    ok = ev.get("youtube_status", "ok") == "ok"
    if ok:
        print(f"{ev['n_videos']} videos about candidates; exponent fitted on polls: {ev['alpha_fitted_on_polls']:.2f}")
    else:
        print(f"INSUFFICIENT YOUTUBE DATA: {ev['youtube_note']}.")
        print("YouTube and blended forecasts are unavailable; only the poll baseline is reported.")
    if ev["dropped_outside_window"]:
        print(f"  ({ev['dropped_outside_window']} videos published outside the campaign window were ignored)")
    if ok and ev["candidates_without_videos"]:
        print(f"  (no video about {', '.join(ev['candidates_without_videos'])}: zero YouTube attention)")
    if ev["incomplete_comment_counts"]:
        if ev.get("capped_policy") == "included":
            print(f"  ({ev['incomplete_comment_counts']} videos hit the comment page cap: their counts are lower bounds)")
        else:
            by = ", ".join(f"{n} {k}" for n, k in ev.get("excluded_capped_by_candidate", {}).items())
            print(f"  ({ev['incomplete_comment_counts']} videos hit the comment page cap and were excluded"
                  f"{f': {by}' if by else ''}; --include-capped keeps them as lower bounds)")

    def cell(v, w):
        return f"{'n/a':>{w}}" if v is None else f"{v:{w}.2f}"
    print(f"\n{'candidate':<24} {'result':>7} {'polls':>7} {'youtube':>8} {'blend':>7} {'videos':>7}")
    for r in ev["table"]:
        print(f"{r['candidate']:<24} {r['result']:7.2f} {r['polls']:7.2f} {cell(r['youtube'], 8)} {cell(r['blend'], 7)} {r['videos']:7}")
    m, rc = ev["mae"], ev["rank_corr_with_result"]
    if ok:
        print(f"\nmean absolute error (points): polls {m['polls']:.2f} · youtube {m['youtube']:.2f} · "
              f"blend {m['blend']:.2f} · uniform {m['uniform']:.2f}")
        print(f"rank correlation with result: polls {rc['polls']:.2f} · youtube {rc['youtube']:.2f}")
        print(f"does YouTube point at the poll error? spearman {ev['youtube_points_at_poll_error']:.2f} "
              f"(> 0 means yes; with ~12 candidates, treat |ρ| < 0.5 as noise)")
    else:
        print(f"\nmean absolute error (points): polls {m['polls']:.2f} · uniform {m['uniform']:.2f} "
              f"· youtube n/a · blend n/a")
        print(f"rank correlation with result: polls {rc['polls']:.2f} · youtube n/a")
    alt = ev.get("sensitivity")
    if alt:
        label = "including" if alt["include_capped"] else "excluding"
        y = alt["mae"]["youtube"]
        print(f"sensitivity, {label} capped videos: youtube MAE "
              f"{'n/a' if y is None else f'{y:.2f}'} ({alt['n_videos']} videos)")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect", help="fetch 2022 videos and pre-vote comment counts (needs YOUTUBE_API_KEY)")
    c.add_argument("--out", default="backtest_2022_videos.json")
    c.add_argument("--discovery", choices=("uploads", "search"), default="uploads",
                   help="uploads walks the archive; search queries presidential videos directly in the historical window")
    c.add_argument("--channel", action="append", choices=PANEL_2022, help="repeat to use a subset of channels")
    c.add_argument("--max-search-pages", type=int, choices=range(1, 8), default=2, metavar="1-7",
                   help="maximum search pages per channel (each page uses one search call)")
    c.add_argument("--max-upload-pages", type=int, default=3000, help="per channel, 50 uploads per page")
    c.add_argument("--max-comment-pages", type=int, default=30, help="per video, 100 comments per page")
    e = sub.add_parser("evaluate", help="compare YouTube, polls and the official result")
    e.add_argument("--load", required=True)
    e.add_argument("--polls", default="polls_2022.json")
    e.add_argument("--json", help="also write the evaluation to this file")
    e.add_argument("--include-capped", action="store_true",
                   help="score videos whose comment count hit the page cap (lower bounds); excluded by default")
    args = ap.parse_args(argv)

    if args.cmd == "collect":
        if "YOUTUBE_API_KEY" not in os.environ:
            sys.exit("set YOUTUBE_API_KEY first")
        collect(args.out, args.max_upload_pages, args.max_comment_pages,
                discovery=args.discovery, max_search_pages=args.max_search_pages, channels=args.channel)
        return
    data = json.load(open(args.load, encoding="utf-8"))
    videos = data["videos"] if isinstance(data, dict) else data
    from run_ranker import load_polls
    polls = load_polls(args.polls)
    if not polls:
        sys.exit(f"{args.polls} has no poll figures")
    ev = evaluate(videos, polls, include_capped=args.include_capped)
    print_evaluation(ev)
    if args.json:
        json.dump(ev, open(args.json, "w", encoding="utf-8"), ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
