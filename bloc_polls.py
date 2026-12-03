"""
bloc_polls.py — poll averages per political bloc, as known at a date, and the forecast samples (#19).

A snapshot "as of T" may only use polls that had been published by T. Sources give the end of
fieldwork, not the publication date, so a poll counts as known at `end + lag_days` (default 2 days),
the conservative rule proposed in #17.

Bloc averages also sidestep the line-up problem in polls.py: two polls testing different line-ups
can't be averaged candidate by candidate (A 60 / B 40 and A 60 / C 40), but each still gives a share
per bloc. Within one poll, the bloc shares of its hypotheses are averaged, so no hypothesis is chosen
by looking at who finally ran.

Samples, one row per (election, bloc, snapshot date T):
    poll        bloc average as of T
    momentum    poll(T) - poll(T - horizon)
    target_A    result - poll(T)                 poll error (needs the official result)
    target_B    poll(T + horizon) - poll(T)      poll change (needs T + horizon before the cutoff)

    python bloc_polls.py snapshot --election pres2022 --nsppolls --as-of 2022-03-10
    python bloc_polls.py samples  --election pres2022 --nsppolls --out samples.csv
    python bloc_polls.py samples  --election eu2024 --csv polls_eu2024.csv --out samples.csv --append
"""
from __future__ import annotations

import argparse
import csv
import math
import os
import sys
from datetime import date, timedelta

import elections as el
from polls import NSPPOLLS_URL, Poll, known_on, load_csv, load_nsppolls

OFFSETS = (182, 91, 30, 7)          # snapshot dates, in days before the vote (T-6 months … T-1 week)
HORIZON = 14                        # days, for momentum and target B
SAMPLE_FIELDS = ["election", "kind", "level", "bloc", "as_of", "days_before", "poll", "poll_prev", "momentum",
                 "poll_next", "result", "target_A", "target_B", "n_polls", "institutes", "results_complete"]


def last_poll_day(election: el.Election) -> date:
    """Last day whose polls can be published: the day before the silence starts (Paris time)."""
    return (election.cutoff + timedelta(hours=2)).date() - timedelta(days=1)


def known(p: Poll, as_of: date, lag_days: int) -> bool:
    """Published by `as_of`: publication date when known, else fieldwork end + lag (#17)."""
    return known_on(p, lag_days) <= as_of


def hypothesis_blocs(p: Poll, election: el.Election, level: str) -> tuple[dict[str, float], set[str]]:
    """Bloc shares of one hypothesis, renormalised to 100; names without a bloc go to "other" and are returned."""
    total = sum(p.shares.values())
    out, unmapped = {}, set()
    if total <= 0:
        return out, unmapped
    for name, pct in p.shares.items():
        b = election.bloc_of(name)
        if b is None:
            unmapped.add(name)
            b = "other"
        b = el.to_level(b, level)
        out[b] = out.get(b, 0.0) + pct / total * 100
    return out, unmapped


def bloc_average(polls: list[Poll], election: el.Election, as_of: date, window_days: int = 14,
                 lag_days: int = 2, half_life_days: float = 5.0, level: str = "coarse") -> dict | None:
    """Weighted bloc average over first-round polls known at `as_of` with fieldwork ending in the window.

    One value per poll (mean over its hypotheses), then the latest poll per institute, weighted by
    0.5 ** (age / half_life) * sqrt(sample). Returns None when no poll qualifies.

    `as_of` must not be after `last_poll_day(election)`: a snapshot dated during the silence or after
    the vote could count polls fielded after the cutoff (PR #21 review). `lag_days` can't be negative.
    """
    if as_of > last_poll_day(election):
        raise ValueError(f"{election.key}: as_of {as_of} is after the last day polls can be published "
                         f"({last_poll_day(election)}); the silence starts {election.cutoff:%Y-%m-%d %H:%M} UTC")
    if lag_days < 0:
        raise ValueError("lag_days must be >= 0")
    since = as_of - timedelta(days=window_days)
    by_poll: dict[str, list[Poll]] = {}
    for p in polls:
        # fielded inside the window and by the snapshot day, and published by then
        if p.round == 1 and since <= p.end <= as_of and known(p, as_of, lag_days):
            by_poll.setdefault(p.id, []).append(p)
    if not by_poll:
        return None
    unmapped: set[str] = set()
    per_poll = []
    for pid, hyps in by_poll.items():
        acc: dict[str, float] = {}
        for h in hyps:
            shares, missing = hypothesis_blocs(h, election, level)
            unmapped |= missing
            for b, v in shares.items():
                acc[b] = acc.get(b, 0.0) + v / len(hyps)
        sample = sum(h.sample for h in hyps) / len(hyps)
        per_poll.append({"id": pid, "institute": hyps[0].institute, "end": hyps[0].end,
                         "published": hyps[0].published, "sample": sample,
                         "blocs": acc, "hypotheses": len(hyps)})
    latest: dict[str, dict] = {}
    for r in sorted(per_poll, key=lambda r: (r["end"], r["sample"], r["id"])):
        latest[el.normalize(r["institute"])] = r
    chosen = list(latest.values())
    num: dict[str, float] = {}
    wsum = 0.0
    for r in chosen:
        w = 0.5 ** (max((as_of - r["end"]).days, 0) / half_life_days) * math.sqrt(max(r["sample"], 1.0))
        r["weight"] = w
        wsum += w
        for b, v in r["blocs"].items():
            num[b] = num.get(b, 0.0) + w * v
    shares = {b: v / wsum for b, v in sorted(num.items(), key=lambda kv: -kv[1])}
    return {"as_of": as_of.isoformat(), "shares": shares, "n_polls": len(chosen),
            "institutes": sorted(r["institute"] for r in chosen), "unmapped": sorted(unmapped),
            "polls": [{"id": r["id"], "institute": r["institute"], "end": r["end"].isoformat(),
                       "published": r["published"].isoformat() if r["published"] else None,
                       "hypotheses": r["hypotheses"], "weight": round(r["weight"], 2)} for r in chosen],
            "method": f"round 1; known on the publication date when the source or notice link gives it "
                      f"({sum(r['published'] is not None for r in chosen)} of {len(chosen)} polls), else fieldwork "
                      f"end + {lag_days} d; fieldwork ending within {window_days} d; "
                      f"mean over each poll's hypotheses; latest poll per institute; "
                      f"weight 0.5^(age/{half_life_days}d) x sqrt(sample); level {level}"}


def build_samples(election: el.Election, polls: list[Poll], offsets=OFFSETS, horizon_days: int = HORIZON,
                  level: str = "coarse", skipped: list | None = None, **avg_kw) -> list[dict]:
    """Forecast samples for one election. Snapshots before the campaign, after the last poll day (the
    day before the silence) or without polls are skipped and listed in `skipped`. target_B exists only
    when T + horizon is still on or before the last poll day."""
    rows = []
    last = last_poll_day(election)
    result = election.result_blocs(level) if election.results else {}
    for offset in offsets:
        t = election.vote_date - timedelta(days=offset)
        if t < election.campaign_start:
            if skipped is not None:
                skipped.append({"days_before": offset, "as_of": t.isoformat(), "reason": "before the campaign"})
            continue
        if t > last:
            if skipped is not None:
                skipped.append({"days_before": offset, "as_of": t.isoformat(),
                                "reason": f"after the last poll day ({last.isoformat()})"})
            continue
        now = bloc_average(polls, election, t, level=level, **avg_kw)
        if now is None:
            if skipped is not None:
                skipped.append({"days_before": offset, "as_of": t.isoformat(), "reason": "no poll known"})
            continue
        prev = bloc_average(polls, election, t - timedelta(days=horizon_days), level=level, **avg_kw)
        t_next = t + timedelta(days=horizon_days)
        nxt = bloc_average(polls, election, t_next, level=level, **avg_kw) if t_next <= last else None
        for bloc in sorted(set(now["shares"]) | set(result)):
            poll = now["shares"].get(bloc, 0.0)
            p_prev = prev["shares"].get(bloc, 0.0) if prev else None
            p_next = nxt["shares"].get(bloc, 0.0) if nxt else None
            res = result.get(bloc) if result else None
            # with partial results, "other" holds the unentered lists: not a real bloc result
            if res is not None and bloc == "other" and not election.results_complete:
                res = None
            rows.append({
                "election": election.key, "kind": election.kind, "level": level, "bloc": bloc,
                "as_of": t.isoformat(), "days_before": offset, "poll": round(poll, 3),
                "poll_prev": None if p_prev is None else round(p_prev, 3),
                "momentum": None if p_prev is None else round(poll - p_prev, 3),
                "poll_next": None if p_next is None else round(p_next, 3),
                "result": None if res is None else round(res, 3),
                "target_A": None if res is None else round(res - poll, 3),
                "target_B": None if p_next is None else round(p_next - poll, 3),
                "n_polls": now["n_polls"], "institutes": len(now["institutes"]),
                "results_complete": election.results_complete,
            })
    return rows


def write_samples(rows: list[dict], path: str, append: bool = False):
    exists = append and os.path.isfile(path)
    with open(path, "a" if exists else "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=SAMPLE_FIELDS)
        if not exists:
            w.writeheader()
        for r in rows:
            w.writerow({k: "" if r.get(k) is None else r[k] for k in SAMPLE_FIELDS})


def _load(args) -> list[Poll]:
    if args.nsppolls:
        return load_nsppolls(args.nsppolls)
    return load_csv(args.csv)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Bloc poll averages and forecast samples")
    sub = ap.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--election", required=True, choices=el.ELECTIONS)
    src = common.add_mutually_exclusive_group(required=True)
    src.add_argument("--nsppolls", nargs="?", const=NSPPOLLS_URL, metavar="PATH_OR_URL")
    src.add_argument("--csv", help="long-format poll CSV (polls.py CSV_COLUMNS)")
    common.add_argument("--level", choices=el.LEVELS, default="coarse")
    common.add_argument("--window", type=int, default=14, help="fieldwork lookback in days (default 14)")
    common.add_argument("--lag", type=int, default=2, choices=range(0, 31), metavar="0-30",
                        help="days from fieldwork end to publication when no publication date is known (default 2)")
    common.add_argument("--half-life", type=float, default=5.0)
    s = sub.add_parser("snapshot", parents=[common]); s.add_argument("--as-of", type=date.fromisoformat, required=True)
    m = sub.add_parser("samples", parents=[common])
    m.add_argument("--offsets", default=",".join(map(str, OFFSETS)), help="days before the vote, comma-separated")
    m.add_argument("--horizon", type=int, default=HORIZON)
    m.add_argument("--out", required=True); m.add_argument("--append", action="store_true")
    args = ap.parse_args(argv)

    election = el.get(args.election)
    polls = _load(args)
    kw = dict(window_days=args.window, lag_days=args.lag, half_life_days=args.half_life)
    if args.cmd == "snapshot":
        if args.as_of > last_poll_day(election):
            sys.exit(f"--as-of {args.as_of} is after {election.key}'s last poll day "
                     f"({last_poll_day(election)}): polls can't be published during the silence")
        snap = bloc_average(polls, election, args.as_of, level=args.level, **kw)
        if snap is None:
            sys.exit(f"no poll known on {args.as_of} with fieldwork in the last {args.window} days")
        result = election.result_blocs(args.level) if election.results else {}
        print(f"{election.key} as of {args.as_of}: {snap['n_polls']} polls ({', '.join(snap['institutes'])})")
        for b, v in snap["shares"].items():
            r = result.get(b)
            print(f"  {b:<16} {v:6.2f} %" + ("" if r is None else f"   result {r:6.2f}   error {r - v:+6.2f}"))
        if snap["unmapped"]:
            print(f"  unmapped names counted as other: {', '.join(snap['unmapped'])}", file=sys.stderr)
        return
    skipped: list[dict] = []
    offsets = [int(x) for x in args.offsets.split(",") if x.strip()]
    rows = build_samples(election, polls, offsets, args.horizon, args.level, skipped, **kw)
    write_samples(rows, args.out, args.append)
    print(f"{len(rows)} rows for {election.key} → {args.out}", file=sys.stderr)
    for s in skipped:
        print(f"  skipped T-{s['days_before']} ({s['as_of']}): {s['reason']}", file=sys.stderr)


if __name__ == "__main__":
    main()
