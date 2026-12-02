"""
Fetch recent videos from a panel of YouTube channels and rank candidates.

Usage:
    export YOUTUBE_API_KEY=...            # Google Cloud console → YouTube Data API v3 → API key
    python run_ranker.py --days 30 --save videos.json
    python run_ranker.py --load videos.json --polls polls.json   # re-rank offline, compare with polls
    python run_ranker.py --load videos.json --polls polls.json --html dashboard.html
    python run_ranker.py --load videos.json --stance stance.json --html dashboard.html   # + comment stance

polls.json (fill with published poll figures, e.g. an average of recent polls; keys starting
with "_" are ignored, so you can note the source there):
    {"_source": "Ifop, 2026-11-20", "Marine Le Pen": 0, "Jean-Luc Mélenchon": 0, ...}

Quota: uses channels.list + playlistItems.list + videos.list (1 unit per call each),
not search.list (100 units). A 30-day window over the panel is a few hundred units of the
10,000/day default, even for channels that post 100+ videos a day.
"""
import argparse
import json
import os
import sys
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from candidate_ranker import MIN_CALIBRATION_OVERLAP, CandidateRanker, calibrate, normalize, print_report

API = os.environ.get("YOUTUBE_API_BASE", "https://www.googleapis.com/youtube/v3/")   # override for tests
ALLOWED_COUNTRIES = {"FR"}   # channels that declare another country are skipped
# channels known to be wrong matches, dropped from saved data too
EXCLUDED_CHANNEL_IDS = {"UCciBAhIME9MQEmGbBPnh44g"}   # "CNEWS匯流新聞網" (Taiwan), fetched via @CNEWS

# handle -> text the resolved channel title must contain (accent/case-insensitive).
# A handle can point to an unrelated channel: "@CNEWS" resolves to a Taiwanese news channel
# ("CNEWS匯流新聞網"), so it is left out until the French CNEWS channel's handle or ID is confirmed.
# A channel ID ("UC...") can be used in place of a handle.
CHANNELS = {
    "@franceinfo": "franceinfo",
    "@FRANCE24": "france 24",
    "@BFMTV": "bfm",
    "@TF1INFO": "tf1",
    "@LCI": "lci",
    "@RTLFrance": "rtl",
    "@lemondefr": "le monde",
    "@LeFigaro": "figaro",
    "@Mediapart": "mediapart",
    "@PublicSenat": "public senat",
    "@LCP": "lcp",
    "@hugodecrypteactus": "hugodecrypte",
    "@GaspardG": "gaspard",
    "@Clemovitch": "viktorovitch",
    "@JeanMassiet": "massiet",
    "@lemedia-tv": "le media",
}


def get(endpoint, **params):
    params["key"] = os.environ["YOUTUBE_API_KEY"]
    url = API + endpoint + "?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.load(r)


def resolve_channel(handle, expected, *, include_id=False):
    """Return the checked channel title and uploads playlist, with its channel ID if requested."""
    key = {"id": handle} if handle.startswith("UC") else {"forHandle": handle.lstrip("@")}
    items = get("channels", part="snippet,contentDetails", **key).get("items", [])
    if not items:
        print(f"  ! not found: {handle}", file=sys.stderr)
        return None
    title = items[0]["snippet"]["title"]
    if expected and normalize(expected) not in normalize(title):
        print(f"  ! skipped {handle}: resolved to '{title}', expected '{expected}'", file=sys.stderr)
        return None
    country = items[0]["snippet"].get("country")
    if country and country not in ALLOWED_COUNTRIES:
        print(f"  ! skipped {handle}: '{title}' is registered in {country}", file=sys.stderr)
        return None
    channel = items[0]
    result = title, channel["contentDetails"]["relatedPlaylists"]["uploads"]
    return (*result, channel["id"]) if include_id else result


def video_ids_since(playlist, since, limit):
    """Walk the uploads playlist (newest first) until `since`. Returns (ids, complete).

    At most `limit` ids are returned. `complete` is False only when another in-window video exists
    beyond the cap; when exactly `limit` videos are in the window (the next item is older than
    `since`, or the playlist ends) it stays True, which may cost one extra page to confirm.
    """
    ids, token = [], None
    while True:
        page = get("playlistItems", part="contentDetails", playlistId=playlist,
                   maxResults=50, **({"pageToken": token} if token else {}))
        for it in page.get("items", []):
            published = it["contentDetails"].get("videoPublishedAt")
            if published and datetime.fromisoformat(published.replace("Z", "+00:00")) < since:
                return ids, True
            if len(ids) >= limit:
                return ids, False
            ids.append(it["contentDetails"]["videoId"])
        token = page.get("nextPageToken")
        if not token:
            return ids, True


def fetch_videos(ids):
    out = []
    for i in range(0, len(ids), 50):
        out += get("videos", part="snippet,statistics", id=",".join(ids[i:i + 50])).get("items", [])
    return out


def coverage(videos, days, capped=()):
    """Per channel: number of videos and the dates they span. A channel whose span is much shorter
    than the window was cut off by the per-channel cap and is under-represented in the scores."""
    by = defaultdict(list)
    for v in videos:
        by[v["snippet"].get("channelTitle", "?")].append(v["snippet"]["publishedAt"])
    newest = max((t for ts in by.values() for t in ts), default=None)
    out = []
    for ch, ts in sorted(by.items(), key=lambda kv: -len(kv[1])):
        first, last = min(ts), max(ts)
        span = (datetime.fromisoformat(newest.replace("Z", "+00:00"))
                - datetime.fromisoformat(first.replace("Z", "+00:00"))).total_seconds() / 86400
        out.append({"channel": ch, "videos": len(ts), "first": first[:10], "last": last[:10],
                    # heuristic for saved data: a busy channel (100+ videos) spanning well under the
                    # window was cut by the cap; a small channel spanning less just posts rarely
                    "days_covered": round(span, 1),
                    "truncated": ch in capped or (span < 0.8 * days and len(ts) >= 100)})
    return out


LOOKBACK_WINDOWS = (7, 14, 30)


def _ts(v) -> datetime:
    return datetime.fromisoformat(v["snippet"]["publishedAt"].replace("Z", "+00:00"))


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def snapshot_anchor(videos, as_of: str | None = None) -> datetime:
    """End of every live lookback window: --as-of if given, else the newest collected video (the data
    snapshot), else now. Anchoring on the data rather than the clock keeps a re-ranked old
    collection from showing empty recent windows."""
    if as_of:
        t = datetime.fromisoformat(as_of.replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    return max((_ts(v) for v in videos), default=datetime.now(timezone.utc))


def in_lookback(v, start: datetime, end: datetime) -> bool:
    """Live window membership: published in [start, end] (the anchor itself is a collected video)."""
    return start <= _ts(v) <= end


def load_polls(path):
    raw = json.load(open(path, encoding="utf-8"))
    polls = {k: float(v) for k, v in raw.items() if not k.startswith("_") and v is not None}
    if sum(polls.values()) <= 0:
        print(f"\n{path} has no figures yet (all zero), so the poll comparison is skipped. "
              "Fill it with published poll results.", file=sys.stderr)
        return None
    return polls


def _at_least_one(value: str) -> int:
    """argparse type: an integer >= 1."""
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected an integer, got {value!r}") from None
    if n < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {n}")
    return n


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--per-channel", type=int, default=3000,
                    help="safety cap on videos per channel (default 3000, enough for 30 days of a 24h news channel)")
    ap.add_argument("--save"), ap.add_argument("--load"), ap.add_argument("--polls")
    ap.add_argument("--html", help="write an HTML dashboard to this path")
    ap.add_argument("--stance", help="stance.json from stance.py, shown on the dashboard")
    ap.add_argument("--stance-min-expressed", type=_at_least_one, default=30, metavar="N",
                    help="commenters taking a side needed for a comment support rank (default 30)")
    ap.add_argument("--estimate-prior-strength", type=float, default=20.0, metavar="K",
                    help="pseudo-commenters shrinking each candidate's support toward the average (default 20)")
    ap.add_argument("--summary", help="write a JSON summary (ranking, poll comparison, coverage) to this path")
    ap.add_argument("--windows", default=",".join(map(str, LOOKBACK_WINDOWS)),
                    help="lookback windows in days for the dashboard selector (default 7,14,30); "
                         "windows longer than --days are marked not collected")
    ap.add_argument("--as-of", help="end of the lookback windows (ISO time); default: the newest collected video")
    ap.add_argument("--stance-labels", help="per-comment labels from stance.py classify --labels-out, "
                                            "so comment stance follows the selected window")
    ap.add_argument("--backtest", help="saved historical backtest (backtest_report.py) for the Historical tab")
    args = ap.parse_args(argv)

    capped = set()
    if args.load:
        videos = json.load(open(args.load, encoding="utf-8"))
        before = len(videos)
        videos = [v for v in videos if v["snippet"].get("channelId") not in EXCLUDED_CHANNEL_IDS]
        if len(videos) < before:
            print(f"dropped {before - len(videos)} videos from excluded channels", file=sys.stderr)
    else:
        if "YOUTUBE_API_KEY" not in os.environ:
            sys.exit("set YOUTUBE_API_KEY first")
        since = datetime.now(timezone.utc) - timedelta(days=args.days)
        videos = []
        for handle, expected in CHANNELS.items():
            resolved = resolve_channel(handle, expected)
            if not resolved:
                continue
            title, playlist = resolved
            ids, complete = video_ids_since(playlist, since, args.per_channel)
            videos += fetch_videos(ids)
            if not complete:
                capped.add(title)
            print(f"  {handle:<20} {title[:28]:<28} {len(ids):5} videos{'' if complete else '  (cap reached)'}",
                  file=sys.stderr)
        if args.save:
            json.dump(videos, open(args.save, "w", encoding="utf-8"), ensure_ascii=False)

    anchor = snapshot_anchor(videos, args.as_of)
    windows = sorted({int(w) for w in args.windows.split(",") if w.strip()})
    available = [w for w in windows if w <= args.days]
    default_w = 30 if 30 in available else (max(available) if available else args.days)
    if default_w not in windows:
        windows = sorted(set(windows) | {default_w})
    polls = load_polls(args.polls) if args.polls else None
    stance_json = json.load(open(args.stance, encoding="utf-8")) if args.stance else None
    labels = None
    if args.stance_labels:
        raw = json.load(open(args.stance_labels, encoding="utf-8"))
        labels = raw["labels"] if isinstance(raw, dict) else raw
    poll_reference = None
    if args.polls and polls:
        from polls import reference_polls
        raw_polls = json.load(open(args.polls, encoding="utf-8"))
        poll_reference = {"source": raw_polls.get("_source", ""), "as_of": raw_polls.get("_as_of", ""),
                          "average": polls, "polls": reference_polls(raw_polls, 3)}

    views = {w: window_view(videos, w, anchor, args, capped, polls, stance_json, labels) for w in windows}
    main_view = views[default_w]
    if main_view["state"] == "not_collected":
        sys.exit(f"no lookback window fits the {args.days}-day collection")
    ranker, rows, ranking = main_view["_ranker"], main_view["_rows"], main_view["_ranking"]
    calib, calib_status = main_view["_calib"], main_view["calib_status"]
    short = [c for c in main_view["coverage"] if c["truncated"]]
    if short:
        print("\nWarning: these channels cover less than the window, so they are under-weighted:", file=sys.stderr)
        for c in short:
            print(f"  {c['channel'][:30]:<30} {c['videos']:5} videos, {c['days_covered']} of {default_w} days",
                  file=sys.stderr)
    if calib_status and not calib_status["available"]:
        print(f"\npoll calibration unavailable: {calib_status['reason']}", file=sys.stderr)
    print_report(ranking, calib)

    if args.html:
        from dataclasses import asdict
        from dashboard import build_dashboard, prepare
        common = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"), "config": asdict(ranker.cfg),
                  "n_fetched": len(videos), "collection_days": args.days, "anchor": _iso(anchor)}
        if poll_reference:
            common["poll_reference"] = poll_reference
        payload = {}
        for w, view in views.items():
            if view["state"] == "not_collected":
                payload[str(w)] = {k: view[k] for k in ("days", "start", "end", "state", "reason")}
                continue
            meta = {**common, **window_meta(view, args)}
            payload[str(w)] = {**prepare(view["_rows"], view["_ranking"], view["_calib"], meta),
                               "days": w, "start": view["start"], "end": view["end"], "state": view["state"]}
        from backtest_report import load_report
        backtest = load_report(args.backtest)
        with open(args.html, "w", encoding="utf-8") as f:
            f.write(build_dashboard(rows, ranking, calib, {**common, **window_meta(main_view, args)},
                                    windows=payload, default_window=default_w, backtest=backtest))
        print(f"\ndashboard written to {args.html}")

    if args.summary:
        summary = {
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "window_days": default_w, "window_start": main_view["start"], "window_end": main_view["end"],
            "videos_fetched": len(videos), "videos_attributed": len(rows),
            "ranking": _ranking_summary(ranking),
            "poll_comparison": calib and {k: calib[k] for k in ("alpha", "mae_points", "loo_mae_points",
                                                                "spearman", "kendall_tau", "baselines_mae", "table")},
            "truncated_channels": [c["channel"] for c in short],
            "windows": {str(w): ({k: v[k] for k in ("days", "start", "end", "state", "reason")}
                                 if v["state"] == "not_collected" else
                                 {"days": w, "start": v["start"], "end": v["end"], "state": v["state"],
                                  "videos": v["n_videos"], "videos_attributed": len(v["_rows"]),
                                  "stance": v["stance_source"], "ranking": _ranking_summary(v["_ranking"])})
                        for w, v in views.items()},
        }
        if poll_reference:
            summary["poll_reference"] = poll_reference
        if calib_status:
            summary["poll_calibration"] = calib_status
        if main_view.get("stance") is not None:
            summary["comment_support_rank"] = main_view["stance_rank"]
            summary["vote_estimate"] = main_view["vote_estimate"]
        with open(args.summary, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)


def _ranking_summary(ranking):
    return [{"rank": i, "candidate": r["candidate"], "share": round(100 * r["share"], 2),
             "ci90": [round(100 * x, 2) for x in r["ci90"]], "p_top1": round(r["p_top1"], 3),
             "videos": r["n_videos"]} for i, r in enumerate(ranking, 1)]


def window_view(videos, w, anchor, args, capped, polls, stance_json, labels) -> dict:
    """Everything window-dependent for one lookback window ending at `anchor`."""
    start = anchor - timedelta(days=w)
    view = {"days": w, "start": _iso(start), "end": _iso(anchor)}
    if w > args.days:
        return {**view, "state": "not_collected",
                "reason": f"la collecte ne couvre que {args.days} jours (relancer avec --days {w})"}
    vw = [v for v in videos if in_lookback(v, start, anchor)]
    ranker = CandidateRanker()
    rows = ranker.video_table(vw, now=anchor)
    ranking = ranker.rank(vw, now=anchor, rows=rows)
    cov = coverage(vw, w, capped)
    calib, calib_status = None, None
    if polls:
        # the legacy attention-vs-poll calibration needs 3 shared candidates; with fewer it is
        # unavailable, but the published polls and the score's insufficient/missing states still render
        shared = [r["candidate"] for r in ranking if r["candidate"] in polls]
        if len(shared) >= MIN_CALIBRATION_OVERLAP:
            calib = calibrate(ranking, polls)
            calib_status = {"available": True, "shared": len(shared)}
        else:
            calib_status = {"available": False, "shared": len(shared), "needed": MIN_CALIBRATION_OVERLAP,
                            "missing_youtube": [n for n in polls if n not in shared],
                            "reason": f"{len(shared)} polled candidate(s) with YouTube data; "
                                      f"the attention-vs-poll calibration needs {MIN_CALIBRATION_OVERLAP}"}
    stance, stance_source, stance_unavailable = None, None, None
    if labels is not None:
        from stance import aggregate_labels
        stance = {"_backend": (stance_json or {}).get("_backend", "?"),
                  "candidates": aggregate_labels(labels, {v["id"] for v in vw})}
        stance_source = "labels"
    elif stance_json is not None:
        if w == args.days:                    # stance.json covers the whole collection: only that window
            stance, stance_source = stance_json, "collection"
        else:
            stance_unavailable = (f"le soutien des commentateurs n'est calculé que sur la collecte entière "
                                  f"({args.days} jours) ; relancer avec --stance-labels pour chaque fenêtre")
    view.update({"state": "empty" if not rows else "partial" if any(c["truncated"] for c in cov) else "complete",
                 "coverage": cov, "n_videos": len(vw), "calib_status": calib_status,
                 "stance": stance, "stance_source": stance_source, "stance_unavailable": stance_unavailable,
                 "_ranker": ranker, "_rows": rows, "_ranking": ranking, "_calib": calib})
    if stance is not None:
        from estimate import combine
        from stance import support_ranking
        view["stance_rank"] = support_ranking(stance["candidates"], [r["candidate"] for r in ranking],
                                              args.stance_min_expressed)
        view["vote_estimate"] = combine(ranking, stance["candidates"], polls,
                                        prior_strength=args.estimate_prior_strength)
    return view


def window_meta(view, args) -> dict:
    """The dashboard meta for one window (merged over the common meta)."""
    meta = {"window_days": view["days"], "window_start": view["start"], "window_end": view["end"],
            "window_state": view["state"], "coverage": view["coverage"], "poll_calibration": view["calib_status"]}
    if view.get("stance") is not None:
        meta.update(stance=view["stance"], stance_rank=view["stance_rank"],
                    stance_min_expressed=args.stance_min_expressed, vote_estimate=view["vote_estimate"])
    elif view.get("stance_unavailable"):
        meta["stance_unavailable"] = view["stance_unavailable"]
    return meta

if __name__ == "__main__":
    main()
