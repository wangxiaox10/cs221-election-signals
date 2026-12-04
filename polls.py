"""
polls.py — build a poll reference (polls.json) from published voting-intention polls.

Sources
  * NSPPolls: open JSON of the 2022 presidential polls, one entry per poll with its rounds,
    hypotheses and a link to the Commission des sondages notice.
    https://github.com/nsppolls/nsppolls  (presidentielle.json)
  * A hand-maintained CSV for 2027 (see polls_2027.csv for the columns), one row per
    poll × hypothesis × candidate, filled from the Commission des sondages notices.

Method
  1. Keep one round (first round by default) and polls whose fieldwork ended in
     [before - window_days, before].
  2. A poll can test several hypotheses (different candidate line-ups). Keep, per poll, the
     hypothesis whose candidates best match the field being modelled (Jaccard overlap), then keep
     only the polls whose hypothesis has that same line-up: shares from different line-ups
     can't be averaged (A 60 / B 40 and A 60 / C 40 would sum to 140 %).
  3. Then keep the latest poll per institute: rolling series publish overlapping daily waves, and
     one institute shouldn't count several times (house effects).
  4. Weighted average per candidate, weight = 0.5 ** (age / half_life) * sqrt(sample),
     over the polls that include the candidate.

When a poll became known (#17): a poll counts as known on its publication date when the source
gives one (CSV column "published"), else on the date in its Commission des sondages notice link
when the file name states one unambiguously ("…-le-6-avril.pdf", "…-30-novembre.pdf",
"…-le-08-04.pdf"), else on fieldwork end + a publication lag. `--as-of DATE` builds a snapshot
from polls known by DATE only; `--before` keeps the older rule (fieldwork ended by DATE), which is
right for the final pre-silence reference, when every poll fielded by Friday is out by Friday night.

Usage
    python polls.py --nsppolls --round 1 --as-of 2022-04-07 --window 7 --require-published --out polls_2022.json   # backtest
    python polls.py --csv polls_2027.csv --round 1 --before 2026-11-30 --out polls.json
    python polls.py --nsppolls --round 1 --as-of 2022-03-10 --publication-lag 1 --out snapshot.json

The output keeps metadata under keys starting with "_", which run_ranker.load_polls ignores.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta

from candidate_ranker import normalize

NSPPOLLS_URL = "https://raw.githubusercontent.com/nsppolls/nsppolls/master/presidentielle.json"
ROUNDS = {"premier tour": 1, "deuxieme tour": 2, "1": 1, "2": 2}


@dataclass
class Poll:
    id: str
    institute: str
    end: date
    sample: float
    round: int
    hypothesis: str | None
    shares: dict[str, float]               # candidate -> % of expressed votes
    start: date | None = None
    rolling: bool = False
    link: str = ""
    extra: dict = field(default_factory=dict)
    published: date | None = None           # publication date, when the source or the notice link gives it


MONTHS_FR = {m: i for i, m in enumerate(["janvier", "fevrier", "mars", "avril", "mai", "juin", "juillet", "aout",
                                         "septembre", "octobre", "novembre", "decembre"], 1)}
MAX_PUBLICATION_DELAY = 21              # a parsed date this long after fieldwork is more likely something else


def publication_from_link(link: str, end: date) -> date | None:
    """The publication date a Commission des sondages notice file name states, or None.

    Only file names that end with a date are read: "…-le-6-avril.pdf", "…-30-novembre.pdf",
    "…-1er-mars.pdf", "…-le-08-04.pdf". The year comes from the notice folder (…/notices/2022/avril/).
    Names that give fieldwork dates ("dates-du-08-04-2022"), a wave number or a time of day are
    ambiguous and give None. A date before the fieldwork end, or weeks after it, is rejected.
    """
    m = re.search(r"/notices/(\d{4})/[^/]+/([^/?#]+)\.pdf$", link or "", re.I)
    if not m:
        return None
    year, name = int(m.group(1)), normalize(m.group(2)).replace(" ", "-")
    if "dates" in name:
        return None
    day = month = None
    hit = re.search(r"-(?:le-)?(\d{1,2}|1er)-([a-z]+)$", name)
    if hit and hit.group(2) in MONTHS_FR:
        day, month = (1 if hit.group(1) == "1er" else int(hit.group(1))), MONTHS_FR[hit.group(2)]
    else:
        hit = re.search(r"-le-(\d{1,2})-(\d{1,2})$", name)
        if hit:
            day, month = int(hit.group(1)), int(hit.group(2))
    if not day:
        return None
    try:
        pub = date(year, month, day)
    except ValueError:
        return None
    return pub if end <= pub <= end + timedelta(days=MAX_PUBLICATION_DELAY) else None


def consistent_publication(published: date | None, end: date) -> date | None:
    """A source's publication date, or None when it can't be right: a poll can't be published
    before its fieldwork ends, so such a date is treated as unknown (PR #45 review)."""
    return published if published is not None and published >= end else None


def known_on(p: Poll, lag_days: int = 1) -> date:
    """The first day a poll could be read: its publication date, else fieldwork end + lag_days.
    A publication date before fieldwork end is inconsistent and ignored, so the lag applies."""
    if lag_days < 0:
        raise ValueError("lag_days must be >= 0")
    return consistent_publication(p.published, p.end) or (p.end + timedelta(days=lag_days))


def _round(value) -> int | None:
    return ROUNDS.get(normalize(str(value)))


# --------------------------------------------------------------------------- loaders

def load_nsppolls(source: str = NSPPOLLS_URL) -> list[Poll]:
    """One Poll per (poll, round, hypothesis) from an NSPPolls presidentielle.json path or URL."""
    if source.startswith("http"):
        with urllib.request.urlopen(source, timeout=60) as r:
            raw = json.load(r)
    else:
        raw = json.load(open(source, encoding="utf-8"))
    polls = []
    for p in raw:
        for t in p.get("tours", []):
            rnd = _round(t.get("tour"))
            for h in t.get("hypotheses", []):
                shares = {c["candidat"]: float(c["intentions"]) for c in h.get("candidats", [])
                          if c.get("candidat") and c.get("intentions") is not None}
                if not shares:
                    continue
                end = date.fromisoformat(p["fin_enquete"])
                pub = p.get("date_publication") or p.get("publication")
                polls.append(Poll(
                    id=p["id"], institute=p["nom_institut"], end=end,
                    start=date.fromisoformat(p["debut_enquete"]) if p.get("debut_enquete") else None,
                    sample=float(h.get("sous_echantillon") or p.get("echantillon") or 0),
                    round=rnd, hypothesis=h.get("hypothese"), shares=shares,
                    rolling=bool(p.get("rolling")), link=p.get("lien") or "",
                    published=(consistent_publication(date.fromisoformat(pub[:10]), end) if pub
                               else publication_from_link(p.get("lien") or "", end))))
    return polls


CSV_COLUMNS = ["poll_id", "institute", "fieldwork_start", "fieldwork_end", "sample", "rolling",
               "round", "hypothesis", "candidate", "pct", "link"]     # optional: "published" (YYYY-MM-DD)


def load_csv(path: str) -> list[Poll]:
    """Long-format CSV: one row per poll × hypothesis × candidate (columns in CSV_COLUMNS)."""
    groups: dict[tuple, Poll] = {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            if not (row.get("poll_id") and row.get("candidate") and row.get("pct")):
                continue
            key = (row["poll_id"], row.get("round", "1"), row.get("hypothesis") or "")
            if key not in groups:
                end = date.fromisoformat(row["fieldwork_end"])
                groups[key] = Poll(
                    id=row["poll_id"], institute=row["institute"], end=end,
                    published=(consistent_publication(date.fromisoformat(row["published"]), end)
                               if row.get("published") else publication_from_link(row.get("link", ""), end)),
                    start=date.fromisoformat(row["fieldwork_start"]) if row.get("fieldwork_start") else None,
                    sample=float(row.get("sample") or 0), round=_round(row.get("round", "1")),
                    hypothesis=row.get("hypothesis") or None, shares={},
                    rolling=normalize(row.get("rolling", "")) in ("1", "true", "oui", "yes"),
                    link=row.get("link", ""))
            groups[key].shares[row["candidate"]] = float(row["pct"].replace(",", "."))
    return list(groups.values())


# --------------------------------------------------------------------------- aggregation

def map_names(shares: dict[str, float], targets: list[str] | None) -> dict[str, float]:
    """Rename poll candidates to the target spelling (accent/case-insensitive); keep others as-is."""
    if not targets:
        return dict(shares)
    by_norm = {normalize(t): t for t in targets}
    return {by_norm.get(normalize(k), k): v for k, v in shares.items()}


def _overlap(names, field_names) -> float:
    a, b = {normalize(n) for n in names}, {normalize(n) for n in field_names}
    return len(a & b) / len(a | b) if a | b else 0.0


def lineup(p: Poll) -> frozenset:
    """The set of candidates a poll's hypothesis tested (accent/case-insensitive)."""
    return frozenset(normalize(n) for n in p.shares)


def select(polls: list[Poll], round_: int = 1, before: date | None = None, window_days: int = 14,
           field_names: list[str] | None = None, per_institute: str = "latest",
           excluded: list | None = None, as_of: date | None = None, lag_days: int = 1,
           require_published: bool = False) -> list[Poll]:
    """Filter by round and fieldwork window, pick one hypothesis per poll, keep only polls that
    tested the same candidate line-up, then one poll per institute.

    Averaging shares across different line-ups is meaningless (A 60 / B 40 and A 60 / C 40 would
    add up to 140 %), so a single line-up is kept: the one closest to the field, then the one
    covered by the most institutes, then the most recent (without a field, the most widely polled
    line-up comes first). Polls dropped for another line-up are
    appended to `excluded` when a list is given.

    With `as_of`, only polls known by that day count (known_on: publication date, else fieldwork
    end + `lag_days`), and the fieldwork window ends at `as_of` unless `before` says otherwise (#17).
    With `require_published`, a poll without a recorded publication date is left out instead of being
    dated by the lag, for references that must show every poll was public in time (the 2022 backtest).
    """
    if require_published:
        polls = [p for p in polls if consistent_publication(p.published, p.end) is not None]
        if not polls:
            return []
    if as_of is not None:
        polls = [p for p in polls if known_on(p, lag_days) <= as_of]
        before = before or as_of
        if not polls:
            return []
    before = before or max(p.end for p in polls)
    since = before - timedelta(days=window_days)
    kept = [p for p in polls if p.round == round_ and since <= p.end <= before]
    if not kept:
        return []
    # field to match hypotheses against: given, else the most recent poll's largest hypothesis
    given = bool(field_names)
    if not given:
        latest = max(kept, key=lambda p: (p.end, len(p.shares)))
        field_names = list(latest.shares)
    best: dict[str, Poll] = {}
    for p in kept:
        score = (_overlap(p.shares, field_names), p.hypothesis is None)
        if p.id not in best or score > best[p.id].extra["score"]:
            p.extra["score"] = score
            best[p.id] = p
    groups: dict[frozenset, list[Poll]] = {}
    for p in best.values():
        groups.setdefault(lineup(p), []).append(p)
    def institutes(lu):
        return len({normalize(p.institute) for p in groups[lu]})

    def closeness(lu):
        return _overlap(lu, field_names)
    # a field given by the user wins; without one, the most widely polled line-up does
    order = (closeness, institutes) if given else (institutes, closeness)
    target = max(groups, key=lambda lu: (order[0](lu), order[1](lu), max(p.end for p in groups[lu]), sorted(lu)))
    chosen = groups[target]
    if excluded is not None:
        excluded.extend(p for lu, ps in groups.items() if lu != target for p in ps)
    if per_institute == "latest":
        latest_by: dict[str, Poll] = {}
        for p in sorted(chosen, key=lambda p: (p.end, p.sample)):
            latest_by[normalize(p.institute)] = p
        chosen = list(latest_by.values())
    return sorted(chosen, key=lambda p: (p.end, p.institute))


def display_names(polls: list[Poll], targets: list[str] | None = None) -> dict[str, str]:
    """One display name per normalized candidate key: the target spelling when one matches, else the
    spelling most polls use, ties going to the accented form (Éric over Eric), then alphabetical."""
    by_target = {normalize(t): t for t in targets or []}
    spellings: dict[str, Counter] = {}
    for p in polls:
        for name in p.shares:
            spellings.setdefault(normalize(name), Counter())[name] += 1
    out = {}
    for key, counts in spellings.items():
        out[key] = by_target.get(key) or max(
            counts, key=lambda n: (counts[n], sum(not c.isascii() for c in n), [-ord(c) for c in n]))
    return out


def aggregate(polls: list[Poll], as_of: date, half_life_days: float = 5.0,
              targets: list[str] | None = None) -> dict:
    """Weighted average per candidate over polls that all tested the same line-up;
    returns {"shares", "spread", "weights"}.

    Shares and ranges are accumulated by the same normalized key as lineup(), so spellings such as
    "Éric Zemmour" and "Eric Zemmour" are one candidate, shown under a single display name.
    """
    if len({lineup(p) for p in polls}) > 1:
        raise ValueError("polls test different candidate line-ups; select() keeps a single one")
    num, den, values = {}, {}, {}
    weights = {}
    for p in polls:
        age = max((as_of - p.end).days, 0)
        w = 0.5 ** (age / half_life_days) * math.sqrt(max(p.sample, 1.0))
        weights[p.id] = w
        seen = set()
        for name, pct in p.shares.items():
            key = normalize(name)
            if key in seen:
                raise ValueError(f"poll {p.id} lists {name!r} twice under different spellings")
            seen.add(key)
            num[key] = num.get(key, 0.0) + w * pct
            den[key] = den.get(key, 0.0) + w
            values.setdefault(key, []).append(pct)
    names = display_names(polls, targets)
    shares = {names[k]: num[k] / den[k] for k in num}
    spread = {names[k]: (min(v), max(v)) for k, v in values.items()}
    return {"shares": dict(sorted(shares.items(), key=lambda kv: -kv[1])), "spread": spread, "weights": weights}


def build_reference(polls: list[Poll], round_: int = 1, before: date | None = None, window_days: int = 14,
                    half_life_days: float = 5.0, field_names: list[str] | None = None,
                    targets: list[str] | None = None, per_institute: str = "latest", source: str = "",
                    known_by: date | None = None, lag_days: int = 1, require_published: bool = False) -> dict:
    excluded: list[Poll] = []
    chosen = select(polls, round_, before, window_days, field_names, per_institute, excluded,
                    as_of=known_by, lag_days=lag_days, require_published=require_published)
    if not chosen:
        raise ValueError("no poll matches the round and date window"
                         + (f" among polls known by {known_by}" if known_by else ""))
    as_of = known_by or before or max(p.end for p in chosen)
    agg = aggregate(chosen, as_of, half_life_days, targets or field_names)
    names = display_names(chosen, targets or field_names)
    out = {
        "_source": source,
        "_round": round_,
        "_as_of": as_of.isoformat(),
        "_method": (f"round {round_}; fieldwork ending {window_days} days before {as_of}; best-matching "
                    f"hypothesis per poll; only polls with that same candidate line-up; {per_institute} poll per "
                    f"institute; weight 0.5^(age/{half_life_days}d)"
                    f" x sqrt(sample)")
                   + (f"; only polls known by {known_by}: publication date from the source or the notice link "
                      f"({sum(p.published is not None for p in chosen)} of {len(chosen)} polls), else fieldwork end "
                      f"+ {lag_days} d" if known_by else "; polls selected by fieldwork end")
                   + ("; only polls with a recorded publication date (none dated by the lag)" if require_published else ""),
        "_polls": [{"id": p.id, "institute": p.institute, "end": p.end.isoformat(),
                    "published": p.published.isoformat() if p.published else None, "sample": round(p.sample),
                    "round": p.round, "hypothesis": p.hypothesis, "rolling": p.rolling, "link": p.link,
                    "weight": round(agg["weights"][p.id], 2),
                    "shares": {names[normalize(n)]: v for n, v in p.shares.items()}} for p in chosen],
        "_spread": {n: [round(lo, 2), round(hi, 2)] for n, (lo, hi) in agg["spread"].items()},
        "_excluded": [{"id": p.id, "institute": p.institute, "end": p.end.isoformat(),
                       "hypothesis": p.hypothesis, "reason": "different candidate line-up"} for p in excluded],
    }
    out.update({n: round(v, 2) for n, v in agg["shares"].items()})
    return out


# Long-established national pollsters that publish regular voting-intention waves.
MAINSTREAM_INSTITUTES = ("ifop", "ipsos", "elabe", "odoxa", "harris interactive", "opinion way", "opinionway",
                         "bva", "kantar", "verian", "viavoice")


def is_mainstream(institute: str) -> bool:
    name = normalize(institute)
    return any(m in name for m in MAINSTREAM_INSTITUTES)


def reference_polls(reference: dict, n: int = 3) -> list[dict]:
    """The `n` most recent polls of a polls.json, one per institute, mainstream institutes first.
    Each poll carries its institute, fieldwork end, sample, notice link and shares."""
    polls = [p for p in reference.get("_polls", []) if p.get("shares")]
    newest = {}
    for p in sorted(polls, key=lambda p: (p["end"], p.get("sample", 0))):
        newest[normalize(p["institute"])] = p
    ordered = sorted(newest.values(), key=lambda p: (not is_mainstream(p["institute"]), [-ord(c) for c in p["end"]],
                                                     -p.get("sample", 0)))
    return ordered[:n]


def main(argv=None):
    ap = argparse.ArgumentParser(description="Aggregate published polls into polls.json")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--nsppolls", nargs="?", const=NSPPOLLS_URL, metavar="PATH_OR_URL",
                     help="NSPPolls presidentielle.json (default: download from GitHub)")
    src.add_argument("--csv", help="long-format CSV of polls (see polls_2027.csv)")
    ap.add_argument("--round", type=int, default=1, choices=(1, 2))
    when = ap.add_mutually_exclusive_group()
    when.add_argument("--before", type=date.fromisoformat, help="last fieldwork date to include (default: latest)")
    when.add_argument("--as-of", type=date.fromisoformat,
                      help="snapshot as known on this day: only polls published by then (#17)")
    ap.add_argument("--publication-lag", type=int, default=1, choices=range(0, 31), metavar="0-30",
                    help="with --as-of, days from fieldwork end to publication when no date is known (default 1)")
    ap.add_argument("--require-published", action="store_true",
                    help="leave out polls without a recorded publication date instead of dating them by the lag "
                         "(the 2022 backtest's reference)")
    window = ap.add_mutually_exclusive_group()
    window.add_argument("--window-weeks", type=int, choices=range(1, 13), metavar="1-12",
                        help="lookback in whole weeks (default: 2)")
    window.add_argument("--window", type=int, metavar="DAYS",
                        help="lookback in days (default: 14)")
    ap.add_argument("--half-life", type=float, default=5.0, help="recency half-life in days (default 5)")
    ap.add_argument("--field", help="comma-separated candidate names to match hypotheses and spelling")
    ap.add_argument("--all-waves", action="store_true", help="keep every poll instead of the latest per institute")
    ap.add_argument("--out", default="polls.json")
    args = ap.parse_args(argv)
    if args.window is not None and args.window < 1:
        ap.error("--window must be at least 1 day")

    polls = load_nsppolls(args.nsppolls) if args.nsppolls else load_csv(args.csv)
    field_names = [s.strip() for s in args.field.split(",")] if args.field else None
    window_days = args.window if args.window is not None else 7 * (args.window_weeks or 2)
    ref = build_reference(polls, args.round, args.before, window_days, args.half_life, field_names,
                          per_institute="all" if args.all_waves else "latest",
                          source="NSPPolls (github.com/nsppolls/nsppolls)" if args.nsppolls else args.csv,
                          known_by=args.as_of, lag_days=args.publication_lag,
                          require_published=args.require_published)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(ref, f, ensure_ascii=False, indent=2)
    print(f"{len(ref['_polls'])} polls, as of {ref['_as_of']} → {args.out}", file=sys.stderr)
    for k, v in ref.items():
        if not k.startswith("_"):
            lo, hi = ref["_spread"][k]
            print(f"  {k:<26} {v:5.1f} %   [{lo:g} – {hi:g}]")


if __name__ == "__main__":
    main()
