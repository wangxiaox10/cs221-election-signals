"""
trend_history.py — keep weekly per-candidate stance totals after the comments are deleted (#32).

The YouTube API terms require collected data to be refreshed or deleted within 30 days, so the
comments behind a stance trend can't be kept. Their weekly *aggregates* can: counts of commenters
per candidate and stance, with no text and nothing that identifies a person. Each pipeline run
adds its weeks to an append-only JSON Lines file, and the trend charts and direction calls (#33,
#34) read that file.

What a week counts (method "stance-weekly-v1")
  * week        Monday 00:00 to the next Monday 00:00, Europe/Paris, by the comment's publishedAt
  * comments    those published in the week on videos published in the week or the 7 days before
                it, so every week is counted from the same kind of video set, whatever the run's
                collection window
  * commenters  one stance per (commenter, candidate, week): the majority of their comments that
                week, ties → neutral (as stance.aggregate)
  * shrunk share  (support + k·p0) / (support + oppose + k), k = 20 pseudo-commenters, p0 = the
                pooled support share of all candidates that week; interval = 90 % of the matching
                Beta posterior. Raw counts are stored too, so any other rule can be recomputed.
  * coverage    "complete" when the collection window covers the week and its video lookback, and
                the week has ended at collection time; otherwise "partial", with the reason

Updating the file
  * one line per (week, candidate, roster, backend, method); every roster candidate gets a line,
    zeros included, so "no commenters" is explicit
  * a rerun of a week replaces that week's lines; a complete week is never replaced by a partial
    count of it (a later run's window may cut it)

    python trend_history.py update --labels stance_labels.json --videos videos.json \\
        --as-of 2026-12-07T05:00:00Z --window-start 2026-11-07T05:00:00Z \\
        --history history/stance_weekly.jsonl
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
METHOD = "stance-weekly-v1"
SCHEMA = 1
PRIOR_STRENGTH = 20.0
VIDEO_LOOKBACK_DAYS = 7
INTERVAL = 0.90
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


def coverage(start: datetime, end: datetime, window_start: datetime, as_of: datetime) -> tuple[str, str | None]:
    if end > as_of:
        return "partial", "semaine en cours au moment de la collecte"
    if start - timedelta(days=VIDEO_LOOKBACK_DAYS) < window_start:
        return "partial", "fenêtre de collecte plus courte que la semaine et ses 7 jours de vidéos"
    return "complete", None


def weekly_totals(labels: list[dict], videos: list[dict], names: list[str], *, as_of: datetime,
                  window_start: datetime, roster: str, backend: str, run: str | None = None,
                  commit: str | None = None, computed_at: datetime | None = None) -> list[dict]:
    """History lines for every week that has a labelled comment, one per roster candidate."""
    if as_of.tzinfo is None or window_start.tzinfo is None:
        raise ValueError("as_of and window_start must be timezone-aware")
    vids = {v["id"]: v for v in videos}
    per_author = defaultdict(Counter)                       # (week, candidate, author) -> labels
    comments, vid_sets, ch_sets = Counter(), defaultdict(set), defaultdict(set)
    weeks: dict[str, datetime] = {}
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
        weeks[key] = ws
        per_author[(key, r["target"], r["author"])][r["label"]] += 1
        comments[(key, r["target"])] += 1
        vid_sets[(key, r["target"])].add(v["id"])
        ch_sets[(key, r["target"])].add(v["snippet"].get("channelTitle"))
    counts = defaultdict(Counter)
    for (key, cand, _), cnt in per_author.items():
        top = cnt.most_common()
        counts[(key, cand)][top[0][0] if len(top) == 1 or top[0][1] > top[1][1] else "neutral"] += 1
    stamp = _iso(computed_at or datetime.now(timezone.utc))
    lines = []
    for key in sorted(weeks):
        ws = weeks[key]
        we = week_end(ws)
        state, why = coverage(ws, we, window_start, as_of)
        tot_s = sum(counts[(key, n)]["support"] for n in names)
        tot_o = sum(counts[(key, n)]["oppose"] for n in names)
        p0 = min(max(tot_s / (tot_s + tot_o), 0.01), 0.99) if tot_s + tot_o else 0.5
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
                "coverage": state, "partial_reason": why,
                "collection": {"window_start": _iso(window_start), "as_of": _iso(as_of),
                               "video_lookback_days": VIDEO_LOOKBACK_DAYS},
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
    """Replace the weeks `new` recounts, except that a complete week is never replaced by a partial one."""
    old = defaultdict(list)
    for line in existing:
        old[_group(line)].append(line)
    incoming = defaultdict(list)
    for line in new:
        incoming[_group(line)].append(line)
    stats = {"added": 0, "replaced": 0, "kept_complete": 0}
    for g, lines in incoming.items():
        if g not in old:
            stats["added"] += 1
            old[g] = lines
        elif lines[0]["coverage"] == "partial" and any(l["coverage"] == "complete" for l in old[g]):
            stats["kept_complete"] += 1
        else:
            stats["replaced"] += 1
            old[g] = lines
    merged = [l for g in sorted(old) for l in sorted(old[g], key=lambda l: l["candidate"])]
    return merged, stats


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
           commit: str | None = None) -> dict:
    import stance as st
    doc = labels_doc if isinstance(labels_doc, dict) else {"labels": labels_doc}
    roster = roster or doc.get("_candidates") or "2027"
    backend = backend or doc.get("_backend") or "lexicon"
    names = [c.name for c in st.roster(roster)]
    new = weekly_totals(doc.get("labels", []), videos, names, as_of=as_of, window_start=window_start,
                        roster=roster, backend=backend, run=run, commit=commit)
    merged, stats = merge(read_history(history), new)
    write_history(history, merged)
    weeks = sorted({l["week_start"]: l["coverage"] for l in new}.items())
    return {**stats, "weeks": weeks, "lines": len(merged)}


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
    u = sub.add_parser("update", help="add this run's weeks to the history file")
    u.add_argument("--labels", required=True, help="stance.py classify --labels-out output")
    u.add_argument("--videos", required=True, help="the videos.json the labels were computed on")
    u.add_argument("--as-of", type=_aware, required=True, help="collection time (weeks ending later are partial)")
    u.add_argument("--window-start", type=_aware, required=True, help="start of the collection's video window")
    u.add_argument("--history", default=os.path.join("history", "stance_weekly.jsonl"))
    u.add_argument("--run", help="run folder name, recorded on each line")
    args = ap.parse_args(argv)
    labels = json.load(open(args.labels, encoding="utf-8"))
    vdoc = json.load(open(args.videos, encoding="utf-8"))
    videos = vdoc["videos"] if isinstance(vdoc, dict) else vdoc
    try:
        res = update(args.history, labels, videos, as_of=args.as_of, window_start=args.window_start,
                     run=args.run, commit=_git_commit())
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    weeks = ", ".join(f"{w} ({c})" for w, c in res["weeks"]) or "none"
    print(f"weeks: {weeks}; {res['added']} added, {res['replaced']} replaced, "
          f"{res['kept_complete']} complete kept over a partial recount → {args.history}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
