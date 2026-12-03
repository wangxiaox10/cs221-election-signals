"""
trend_history.py — weekly per-candidate stance totals, collected once and kept (#32).

The comments behind a trend aren't kept. Only weekly aggregates are: counts of commenters per
candidate and stance, with no text and nothing that identifies a person, in a JSON Lines file
(history/stance_weekly.jsonl) that the "Stance trends" workflow restores from its previous run and
saves again as a short-lived workflow artifact; it is never committed.

Retention (README, "Data retention"): the aggregates are treated like any other stored API data,
which the YouTube API terms limit to 30 days (Developer Policies III.E.4). Every write drops lines
whose source data was collected KEEP_DAYS or more before the current collection, and the artifact
expires after ARTIFACT_DAYS: each week is removed 4 weeks (28 days) after collection, and no stored
copy outlives RETENTION_DAYS. Trends therefore span about the last four weeks.

Collection (`collect`)
  * a finished week (Monday 00:00 to Sunday 24:00, Europe/Paris) is collected once, after it ends,
    and then **frozen**: later runs never recount it, so a direction call made from it can't change
  * the current week is collected on every run (daily) from Monday 00:00 to now, marked partial,
    and replaced by each later run until it is frozen on the Monday after
  * one run fetches each channel's videos from the earliest week's video lookback (below) to now,
    and the comments of the videos about a candidate, newest first, back to the earliest week's
    Monday; a video whose page cap ran out before that is counted as truncated for the weeks it serves
  * `--weeks N` collects the last N finished weeks too (the one-time backfill); by default a run
    collects the finished weeks since the newest frozen one (up to 4, after missed runs), so a
    daily run normally fetches just the current week

Coverage of a week (the "coverage" field)
  * partial     the week was still running at collection time, or the collection window began after
                the week's 7-day video lookback; replaced by every later count
  * complete    the week had ended and the collection is verified to have no gaps: every channel
                resolved, no channel hit the video cap, and every comment walk serving the week
                reached its Monday. Frozen. A complete line with 0 commenters is a verified zero.
  * incomplete  the week had ended but the collection had gaps, listed in "gaps"
                (channels_missing, channels_capped, videos_truncated). Daily runs don't recount it;
                a manual backfill (`--weeks N`) does, and a gap-free recount replaces it (a gappy
                one doesn't). Trend readers should treat these weeks as unavailable rather than as
                low counts.
  * dates_only  the week had ended, but the counts came from saved files (`update`) without a
                collection report, so gaps are unknown. Not frozen; replaced by any later count.
  A week missing from the file was never collected.

What a week counts (method "stance-weekly-v2")
  * comments published in the week on videos published in the week or the 7 days before it, so
    every week is counted from the same kind of video set
  * commenters: one stance per (commenter, candidate, week), the majority of their comments that
    week, ties → neutral (as stance.aggregate). Over several weeks these add up to commenter-weeks:
    weekly totals can't tell whether two weeks' commenters are the same person, by design
  * shrunk share: (support + k·0.5) / (support + oppose + k), k = 20 pseudo-commenters towards a
    fixed 50 %, so a small candidate's trend is never driven by the other candidates; the interval
    is 90 % of the matching Beta posterior. Raw counts are stored, so any other rule can be recomputed.

    python trend_history.py collect                 # daily: freeze last week if needed, refresh this week
    python trend_history.py collect --weeks 4       # one-time backfill of the last 4 finished weeks
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np

PARIS = ZoneInfo("Europe/Paris")
METHOD = "stance-weekly-v2"
SCHEMA = 3
import trend_rule

_RULE = trend_rule.load()             # the shrinkage prior is part of the rule (TREND_RULE.md)
PRIOR_STRENGTH = _RULE["prior_strength"]
PRIOR_SHARE = _RULE["prior_share"]    # fixed: a pooled, week-dependent target would move small candidates
DEFAULT_HISTORY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "history", "stance_weekly.jsonl")
VIDEO_LOOKBACK_DAYS = 7
MAX_CATCH_UP = 4                      # finished weeks a default run fills in after missed runs
INTERVAL = 0.90
KEEP_DAYS = 28                        # each week's line is removed 4 weeks after its data was collected
ARTIFACT_DAYS = 2                     # workflow artifact lifetime (trends.yml retention-days)
RETENTION_DAYS = 30                   # YouTube API Developer Policies III.E.4: stored API data ≤ 30 days
assert KEEP_DAYS + ARTIFACT_DAYS <= RETENTION_DAYS   # no stored copy, artifact included, outlives the limit
STANCES = ("support", "oppose", "neutral")


def parse_ts(value: str | None) -> datetime | None:
    """Timezone-aware timestamp, or None when missing, unparseable or naive."""
    if not isinstance(value, str) or not value:
        return None
    try:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo is not None else None


def week_start(t: datetime) -> datetime:
    """Monday 00:00 Europe/Paris of the week containing `t` (aware, in Paris time)."""
    local = t.astimezone(PARIS)
    monday = local.date() - timedelta(days=local.weekday())
    return datetime.combine(monday, time(0), tzinfo=PARIS)


def week_end(start: datetime) -> datetime:
    """The next Monday 00:00 Paris; computed on the calendar, so DST weeks are 167 or 169 hours."""
    return datetime.combine(start.date() + timedelta(days=7), time(0), tzinfo=PARIS)


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def beta_interval(a: float, b: float, level: float = INTERVAL, draws: int = 4000) -> list[float]:
    """Central `level` interval of Beta(a, b), by deterministic sampling (seed 0)."""
    x = np.random.default_rng(0).beta(a, b, size=draws)
    lo, hi = np.quantile(x, [(1 - level) / 2, (1 + level) / 2])
    return [round(float(lo), 4), round(float(hi), 4)]


SETTLED = ("complete", "incomplete")  # collected after the week ended, gaps known: daily runs skip them
FROZEN = ("complete",)                # verified gap-free: never recounted or replaced


def coverage(start: datetime, end: datetime, window_start: datetime, as_of: datetime,
             gaps: list[str] | None) -> tuple[str, str | None]:
    """(status, partial reason). `gaps` is None when the collection's gaps are unknown."""
    if end > as_of:
        return "partial", "semaine en cours au moment de la collecte"
    if start - timedelta(days=VIDEO_LOOKBACK_DAYS) < window_start:
        return "partial", "fenêtre de collecte plus courte que la semaine et ses 7 jours de vidéos"
    if gaps is None:
        return "dates_only", None
    return ("incomplete" if gaps else "complete"), None


def default_weeks(window_start: datetime, as_of: datetime) -> list[datetime]:
    """Every week from the first whose 7-day video lookback lies inside the window to the week of
    `as_of`, so a week with no eligible comment still gets (zero) lines."""
    first = week_start(window_start + timedelta(days=VIDEO_LOOKBACK_DAYS))
    if first - timedelta(days=VIDEO_LOOKBACK_DAYS) < window_start:
        first = week_start(week_end(first) + timedelta(hours=12))
    last = week_start(as_of - timedelta(microseconds=1))
    out, w = [], first
    while w <= last:
        out.append(w)
        w = week_start(week_end(w) + timedelta(hours=12))
    return out


def weekly_totals(labels: list[dict], videos: list[dict], names: list[str], *, as_of: datetime,
                  window_start: datetime, roster: str, backend: str, run: str | None = None,
                  commit: str | None = None, computed_at: datetime | None = None,
                  weeks: list[datetime] | None = None, collection: dict | None = None) -> list[dict]:
    """History lines, one per roster candidate, for each of `weeks` (week starts; by default
    `default_weeks`), zeros included.

    `collection` reports the collection's gaps: {"channels_missing": [...], "channels_capped": [...],
    "truncated": {video id: oldest comment time reached (ISO) or None}}. A truncated video is a gap
    for a week only if it serves the week and its walk stopped after the week's Monday. Without a
    report, ended weeks are "dates_only"."""
    if as_of.tzinfo is None or window_start.tzinfo is None:
        raise ValueError("as_of and window_start must be timezone-aware")
    vids = {v["id"]: v for v in videos}
    per_author = defaultdict(Counter)                       # (week, candidate, author) -> labels
    comments, vid_sets, ch_sets = Counter(), defaultdict(set), defaultdict(set)
    wanted = {w.date().isoformat(): w for w in (weeks if weeks is not None else default_weeks(window_start, as_of))}
    weeks: dict[str, datetime] = dict(wanted)
    for r in labels:
        t, v = parse_ts(r.get("publishedAt")), vids.get(r.get("videoId"))
        if t is None or v is None or r.get("label") not in STANCES or r.get("target") not in names:
            continue
        if t >= as_of:                                        # can't be in a collection made at as_of
            continue
        ws = week_start(t)
        vt = parse_ts(v["snippet"].get("publishedAt"))
        if vt is None or not (ws - timedelta(days=VIDEO_LOOKBACK_DAYS) <= vt < week_end(ws)):
            continue                                          # video outside the week's lookback
        key = ws.date().isoformat()
        if key not in wanted:
            continue
        per_author[(key, r["target"], r["author"])][r["label"]] += 1
        comments[(key, r["target"])] += 1
        vid_sets[(key, r["target"])].add(v["id"])
        ch_sets[(key, r["target"])].add(v["snippet"].get("channelTitle"))
    counts = defaultdict(Counter)
    for (key, cand, _), cnt in per_author.items():
        top = cnt.most_common()
        counts[(key, cand)][top[0][0] if len(top) == 1 or top[0][1] > top[1][1] else "neutral"] += 1
    stamp = _iso(computed_at or datetime.now(timezone.utc))
    report = collection or {}
    missing, capped = sorted(report.get("channels_missing", [])), sorted(report.get("channels_capped", []))
    truncated = report.get("truncated", {}) or {}
    lines = []
    for key in sorted(weeks):
        ws = weeks[key]
        we = week_end(ws)
        lookback = ws - timedelta(days=VIDEO_LOOKBACK_DAYS)
        served = {v["id"] for v in videos
                  if (vt := parse_ts(v["snippet"].get("publishedAt"))) and lookback <= vt < we}
        cut = sorted(v for v in served & set(truncated)
                     if (reached := parse_ts(truncated[v])) is None or reached > ws)
        gaps = None if collection is None else \
            [g for g, hit in (("channels_missing", missing), ("channels_capped", capped), ("videos_truncated", cut)) if hit]
        state, why = coverage(ws, we, window_start, as_of, gaps)
        p0 = PRIOR_SHARE
        for n in names:
            c = counts[(key, n)]
            s, o, u = c["support"], c["oppose"], c["neutral"]
            a, b = s + PRIOR_STRENGTH * p0, o + PRIOR_STRENGTH * (1 - p0)
            lines.append({
                "schema": SCHEMA, "method": METHOD, "roster": roster, "backend": backend,
                "week_start": key, "week_end": we.date().isoformat(), "tz": "Europe/Paris",
                "candidate": n, "support": s, "oppose": o, "neutral": u, "commenters": s + o + u,
                "expressed": s + o, "comments": comments[(key, n)], "videos": len(vid_sets[(key, n)]),
                "channels": len(ch_sets[(key, n)]),
                "support_share_raw": round(s / (s + o), 4) if s + o else None,
                "support_share_shrunk": round(a / (a + b), 4),
                "interval90": beta_interval(a, b),
                "prior": {"strength": PRIOR_STRENGTH, "p0": round(p0, 4)},
                "coverage": state, "partial_reason": why, "gaps": gaps,
                "collection": {"window_start": _iso(window_start), "as_of": _iso(as_of),
                               "video_lookback_days": VIDEO_LOOKBACK_DAYS, "videos_served": len(served),
                               "videos_truncated": len(cut), "channels_missing": missing,
                               "channels_capped": capped, "gaps_known": collection is not None},
                "computed_at": stamp, "run": run, "commit": commit,
            })
    return lines


# --------------------------------------------------------------------------- the history file

def _group(line: dict) -> tuple:
    return (line["week_start"], line["roster"], line["backend"], line["method"])


def read_history(path: str) -> list[dict]:
    if not os.path.isfile(path):
        return []
    out = []
    with open(path, encoding="utf-8") as f:
        for i, raw in enumerate(f, 1):
            if raw.strip():
                try:
                    out.append(json.loads(raw))
                except ValueError as e:
                    raise ValueError(f"{path}:{i}: not JSON ({e})") from e
    return out


def merge(existing: list[dict], new: list[dict]) -> tuple[list[dict], dict]:
    """Add `new` weeks. A complete week already in the history is frozen and never replaced. An
    incomplete one is replaced only by a complete (gap-free) recount, so a transient gap can be
    repaired but never traded for another gappy count. A partial or dates_only one is replaced by
    any later count of it."""
    old = defaultdict(list)
    for line in existing:
        old[_group(line)].append(line)
    incoming = defaultdict(list)
    for line in new:
        incoming[_group(line)].append(line)
    stats = {"added": 0, "replaced": 0, "frozen": 0, "kept_incomplete": 0}
    for g, lines in incoming.items():
        if g not in old:
            stats["added"] += 1
            old[g] = lines
        elif any(l["coverage"] in FROZEN for l in old[g]):
            stats["frozen"] += 1
        elif any(l["coverage"] == "incomplete" for l in old[g]) and not all(l["coverage"] == "complete" for l in lines):
            stats["kept_incomplete"] += 1
        else:
            stats["replaced"] += 1
            old[g] = lines
    merged = [l for g in sorted(old) for l in sorted(old[g], key=lambda l: l["candidate"])]
    return merged, stats


def collected_at(line: dict) -> datetime | None:
    """When the API data behind a line was collected (its collection's as_of)."""
    return parse_ts((line.get("collection") or {}).get("as_of")) or parse_ts(line.get("computed_at"))


def prune(lines: list[dict], as_of: datetime) -> tuple[list[dict], int]:
    """Drop lines whose source data was collected KEEP_DAYS or more before `as_of` (or whose
    collection time is unknown). Returns (kept lines, number dropped)."""
    limit = as_of - timedelta(days=KEEP_DAYS)
    kept = [l for l in lines if (t := collected_at(l)) is not None and t > limit]
    return kept, len(lines) - len(kept)


def frozen_weeks(lines: list[dict], roster: str, backend: str, states=FROZEN) -> set[str]:
    return {l["week_start"] for l in lines if l["coverage"] in states and l["roster"] == roster
            and l["backend"] == backend and l["method"] == METHOD}


def write_history(path: str, lines: list[dict]):
    """Atomic write: a crash never leaves a half-written history."""
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".stance_weekly.", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        for line in lines:
            f.write(json.dumps(line, ensure_ascii=False, sort_keys=True) + "\n")
    os.replace(tmp, path)


def update(history: str, labels_doc: dict | list, videos: list[dict], *, as_of: datetime, window_start: datetime,
           roster: str | None = None, backend: str | None = None, run: str | None = None,
           commit: str | None = None, **extra) -> dict:
    import stance as st
    doc = labels_doc if isinstance(labels_doc, dict) else {"labels": labels_doc}
    roster = roster or doc.get("_candidates") or "2027"
    backend = backend or doc.get("_backend") or "lexicon"
    names = [c.name for c in st.roster(roster)]
    new = weekly_totals(doc.get("labels", []), videos, names, as_of=as_of, window_start=window_start,
                        roster=roster, backend=backend, run=run, commit=commit, **extra)
    kept, expired = prune(read_history(history), as_of)
    merged, stats = merge(kept, new)
    merged, _ = prune(merged, as_of)                          # a recount of an expired week isn't kept either
    write_history(history, merged)
    weeks = sorted({l["week_start"]: l["coverage"] for l in new}.items())
    return {**stats, "expired": expired, "weeks": weeks, "lines": len(merged)}


def weeks_to_collect(history: list[dict], as_of: datetime, weeks_back: int | None, roster: str,
                     backend: str) -> list[datetime]:
    """Week starts this run collects: the current week, plus finished weeks.

    * manual backfill (`weeks_back`): the last `weeks_back` finished weeks, skipping only complete
      ones, so incomplete weeks are revisited even when a newer week is complete
    * default (daily): every finished week since the newest settled one (complete or incomplete),
      at most MAX_CATCH_UP, so missed runs heal themselves without re-paging incomplete weeks
      every day; just last week when nothing is settled yet"""
    current = week_start(as_of)
    settled = frozen_weeks(history, roster, backend, SETTLED)
    if weeks_back is not None:
        back, skip = weeks_back, frozen_weeks(history, roster, backend, FROZEN)
    else:
        skip = settled
        if settled:
            newest = datetime.combine(datetime.fromisoformat(max(settled)).date(), time(0), tzinfo=PARIS)
            back = min(max(round((current - newest).days / 7) - 1, 0), MAX_CATCH_UP)
        else:
            back = 1
    finished = [week_start(current - timedelta(days=7 * k) + timedelta(hours=12)) for k in range(back, 0, -1)]
    return [w for w in finished if w.date().isoformat() not in skip] + [current]


def collect(history: str = DEFAULT_HISTORY, *, weeks_back: int | None = None, roster: str = "2027",
            backend: str = "lexicon", max_pages: int = 20, per_channel: int = 5000,
            as_of: datetime | None = None, log=lambda m: print(m, file=sys.stderr)) -> dict:
    """Collect the weeks `weeks_to_collect` picks from the YouTube API and add them to `history`."""
    import run_ranker as rr
    import stance as st
    from candidate_ranker import CandidateRanker
    as_of = as_of or datetime.now(timezone.utc)
    weeks = weeks_to_collect(prune(read_history(history), as_of)[0], as_of, weeks_back, roster, backend)
    window_start = weeks[0] - timedelta(days=VIDEO_LOOKBACK_DAYS)
    log(f"weeks: {', '.join(w.date().isoformat() for w in weeks)} (videos from {window_start.date()}, "
        f"comments from {weeks[0].date()})")
    cands = st.roster(roster)
    ranker = CandidateRanker(cands)
    videos, capped, missing = [], [], []
    for handle, expected in rr.CHANNELS.items():
        resolved = rr.resolve_channel(handle, expected)
        if not resolved:
            missing.append(handle)                            # a gap: the week lacks this channel
            log(f"  {handle:<20} not resolved: counted as a gap")
            continue
        title, playlist = resolved
        ids, complete = rr.video_ids_since(playlist, window_start, per_channel)
        got = [v for v in rr.fetch_videos(ids) if v["snippet"].get("channelId") not in rr.EXCLUDED_CHANNEL_IDS]
        videos += got
        if not complete:
            capped.append(title)
        log(f"  {handle:<20} {len(got):5} videos{'' if complete else '  (cap reached)'}")
    about = [v["id"] for v in videos if ranker.attribution(v["snippet"])]
    truncated, disabled = [], []
    comments = st.fetch_comments(about, max_pages, after=weeks[0], before=as_of,
                                 incomplete=truncated, disabled=disabled)
    log(f"  {len(comments)} comments on {len(about)} candidate videos"
        f"{f', {len(truncated)} truncated by the page cap' if truncated else ''}"
        f"{f', {len(disabled)} with comments disabled' if disabled else ''}")
    # newest first, so a truncated walk reached back to its oldest returned comment (or nowhere)
    oldest = {}
    for c in comments:
        t = parse_ts(c.get("publishedAt"))
        if t is not None and (c["videoId"] not in oldest or t < oldest[c["videoId"]]):
            oldest[c["videoId"]] = t
    report = {"channels_missing": missing, "channels_capped": capped,
              "truncated": {v: (_iso(oldest[v]) if v in oldest else None) for v in truncated}}
    clf = st.get_classifier(backend, candidates=cands)
    labels = st.label_records(st.label_comments(videos, comments, clf, ranker))
    return update(history, {"_candidates": roster, "_backend": clf.name, "labels": labels}, videos,
                  as_of=as_of, window_start=window_start, commit=_git_commit(), weeks=weeks,
                  collection=report)


def _git_commit() -> str | None:
    import subprocess
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                              cwd=os.path.dirname(os.path.abspath(__file__)), timeout=10).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def _aware(value: str) -> datetime:
    t = parse_ts(value)
    if t is None:
        raise argparse.ArgumentTypeError(f"{value!r}: need an ISO time with a timezone, e.g. 2026-12-07T05:00:00Z")
    return t


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Weekly per-candidate stance totals, kept as history (#32)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect", help="collect from the YouTube API: freeze finished weeks, refresh this week")
    c.add_argument("--weeks", type=int, metavar="N",
                   help="also collect the last N finished weeks (one-time backfill); default: last week if not frozen")
    c.add_argument("--history", default=DEFAULT_HISTORY)
    c.add_argument("--candidates", choices=("2027", "2022"), default="2027")
    c.add_argument("--backend", choices=("lexicon", "nli"), default="lexicon")
    c.add_argument("--max-pages", type=int, default=20, help="comment pages (100 each) per video, newest first")
    c.add_argument("--per-channel", type=int, default=5000, help="safety cap on videos per channel")
    u = sub.add_parser("update", help="add weeks from saved labels and videos (no API calls)")
    u.add_argument("--labels", required=True, help="stance.py classify --labels-out output")
    u.add_argument("--videos", required=True, help="the videos.json the labels were computed on")
    u.add_argument("--as-of", type=_aware, required=True, help="collection time (weeks ending later are partial)")
    u.add_argument("--window-start", type=_aware, required=True, help="start of the collection's video window")
    u.add_argument("--history", default=DEFAULT_HISTORY)
    u.add_argument("--run", help="run folder name, recorded on each line")
    u.add_argument("--collection", help="JSON collection report (channels_missing, channels_capped, truncated); "
                                         "without it, ended weeks are dates_only and not frozen")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "collect":
            if "YOUTUBE_API_KEY" not in os.environ:
                print("error: set YOUTUBE_API_KEY first", file=sys.stderr)
                return 2
            if args.weeks is not None and args.weeks < 0:
                print("error: --weeks must be 0 or more", file=sys.stderr)
                return 2
            res = collect(args.history, weeks_back=args.weeks, roster=args.candidates, backend=args.backend,
                          max_pages=args.max_pages, per_channel=args.per_channel)
        else:
            labels = json.load(open(args.labels, encoding="utf-8"))
            vdoc = json.load(open(args.videos, encoding="utf-8"))
            videos = vdoc["videos"] if isinstance(vdoc, dict) else vdoc
            report = json.load(open(args.collection, encoding="utf-8")) if args.collection else None
            res = update(args.history, labels, videos, as_of=args.as_of, window_start=args.window_start,
                         run=args.run, commit=_git_commit(), collection=report)
    except (ValueError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    weeks = ", ".join(f"{w} ({c})" for w, c in res["weeks"]) or "none"
    print(f"weeks: {weeks}; {res['added']} added, {res['replaced']} replaced, "
          f"{res['frozen']} already frozen, {res['kept_incomplete']} incomplete kept (recount had gaps too), "
          f"{res['expired']} expired lines dropped → {args.history}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
