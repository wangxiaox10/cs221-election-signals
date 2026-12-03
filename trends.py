"""
trends.py — the dashboard's stance trends, direction calls and track record, from stored data (#34).

Everything here is computed from stored files, with no API calls:
  * history/stance_weekly.jsonl   weekly per-candidate stance totals (trend_history.py, #32)
  * history/predictions.jsonl     direction calls, appended when a week has just been frozen
  * history/publications.jsonl    when each set of calls first reached the public dashboard
  * polls_2027.csv                published first-round polls (in the repository)

The two history/ files are never committed: the "Stance trends" workflow restores them from its
previous run's artifact and saves them again, and the Dashboard workflow downloads the same artifact
(README, "Data retention"). Like the weekly totals, each call is removed 4 weeks (trend_history.KEEP_DAYS)
after it was made, so the live track record covers the last four weeks of calls.

A call's `made_at` is when the collection job generated it. A call only counts as public once a
Dashboard deploy that showed it succeeded: the workflow then records that time in publications.jsonl
(first publication wins), and only polls whose fieldwork starts after that day can score the call.
A call not yet recorded as published is shown as going live with the current update and never scored,
so a failed or delayed deploy can't credit a call against a poll that began before anyone saw it.

Only complete weeks (collected after they ended, verified gap-free) feed the ranking and the calls.
Incomplete weeks (collection gaps), dates_only and partial ones never do, and a call always compares
two consecutive complete weeks.

The rule (thresholds, poll matching, baselines) is fixed in TREND_RULE.md; RULE is read from it.

    python trends.py predict        # after each collection: log the calls of a newly frozen week
    python trends.py show           # print this week's calls and the track record
    python trends.py dashboard --html d.html --summary s.json   # the published page, from stored data
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
HISTORY = os.path.join(ROOT, "history", "stance_weekly.jsonl")
PREDICTIONS = os.path.join(ROOT, "history", "predictions.jsonl")
PUBLICATIONS = os.path.join(ROOT, "history", "publications.jsonl")
POLLS_CSV = os.path.join(ROOT, "polls_2027.csv")

import trend_rule

RULE = trend_rule.load()                          # thresholds come only from TREND_RULE.md
WINDOW_WEEKS = {"7": 1, "14": 2, "30": 4}         # dashboard lookback → number of complete weeks


# --------------------------------------------------------------------------- weekly history

def shift(week: str, n: int) -> str:
    """The week start `n` weeks after `week` (ISO dates of Mondays)."""
    return (date.fromisoformat(week) + timedelta(days=7 * n)).isoformat()


def series(lines: list[dict], roster: str = "2027", backend: str = "lexicon") -> dict:
    """One roster and classifier's weeks, oldest first:
        weeks      every stored week          complete    verified gap-free weeks (frozen)
        finished   every week no longer running (complete, incomplete or dates_only)
        gaps       finished weeks that aren't complete: {week: coverage}
        current    the running (partial) week after the last finished one, or None
        by         {week: {candidate: line}}"""
    import trend_history as th
    by = defaultdict(dict)
    for l in lines:
        if l.get("roster") == roster and l.get("backend") == backend and l.get("method") == th.METHOD:
            by[l["week_start"]][l["candidate"]] = l
    weeks = sorted(by)
    cov = {w: ("complete" if all(x["coverage"] == "complete" for x in by[w].values())
               else "partial" if any(x["coverage"] == "partial" for x in by[w].values())
               else "incomplete" if any(x["coverage"] == "incomplete" for x in by[w].values())
               else "dates_only") for w in weeks}
    complete = [w for w in weeks if cov[w] == "complete"]
    finished = [w for w in weeks if cov[w] != "partial"]
    partial = [w for w in weeks if cov[w] == "partial"]
    current = partial[-1] if partial and (not finished or partial[-1] > finished[-1]) else None
    return {"weeks": weeks, "complete": complete, "finished": finished, "current": current,
            "gaps": {w: cov[w] for w in finished if cov[w] != "complete"}, "by": dict(by)}


def ranking(S: dict, n_weeks: int) -> dict:
    """Candidates ranked by unique commenters over the complete weeks among the last `n_weeks`
    calendar weeks ending at the latest finished week (commenter-weeks: one person commenting in two
    weeks counts twice). Weeks in that range that were never collected, had collection gaps or are
    unverified are left out and listed. Share interval: 90 % Wilson on commenters/total."""
    last = S["finished"][-1] if S["finished"] else None
    span = [shift(last, -k) for k in range(n_weeks - 1, -1, -1)] if last else []
    weeks = [w for w in span if w in S["complete"]]
    left_out = {w: S["gaps"].get(w, "missing") for w in span if w not in weeks}
    if not weeks:
        return {"weeks": [], "span": span, "state": "empty", "rows": [], "total": 0, "left_out": left_out,
                "reason": {"complete": 0, "of": n_weeks} if span else None}
    cands = sorted({c for w in weeks for c in S["by"][w]})
    totals = {c: sum(S["by"][w].get(c, {}).get("commenters", 0) for w in weeks) for c in cands}
    n = sum(totals.values())
    rows = []
    for c in cands:
        k = totals[c]
        lo, hi = _wilson(k, n, 1.645) if n else (0.0, 0.0)
        exp = sum(S["by"][w].get(c, {}).get("expressed", 0) for w in weeks)
        sup = sum(S["by"][w].get(c, {}).get("support", 0) for w in weeks)
        rows.append({"candidate": c, "commenters": k, "share": round(100 * k / n, 2) if n else 0.0,
                     "ci90": [round(100 * lo, 2), round(100 * hi, 2)], "expressed": exp,
                     "support_share": round(sup / exp, 4) if exp else None,
                     "videos": sum(S["by"][w].get(c, {}).get("videos", 0) for w in weeks)})
    rows.sort(key=lambda r: (-r["commenters"], r["candidate"]))
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    state = "complete" if len(weeks) == n_weeks else "partial"
    return {"weeks": weeks, "span": span, "state": state, "rows": rows, "total": n, "left_out": left_out,
            "reason": None if state == "complete" else {"complete": len(weeks), "of": n_weeks}}


def _wilson(k: int, n: int, z: float) -> tuple[float, float]:
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def pairs(S: dict) -> list[tuple[str, str]]:
    """Every pair of consecutive complete weeks, oldest first: a call never spans a gap."""
    return [(shift(w, -1), w) for w in S["complete"] if shift(w, -1) in S["complete"]]


def calls(S: dict, upto: str | None = None, rule: dict = RULE) -> dict | None:
    """Direction calls from the latest pair of consecutive complete weeks whose later week is at or
    before `upto` (default: any). None when there is no such pair."""
    ok = [p for p in pairs(S) if upto is None or p[1] <= upto]
    return pair_calls(S, *ok[-1], rule=rule) if ok else None


def pair_calls(S: dict, w1: str, w2: str, rule: dict = RULE) -> dict:
    """The calls comparing week `w2` with the week before it, `w1`."""
    out = []
    for c in sorted(set(S["by"][w1]) | set(S["by"][w2])):
        a, b = S["by"][w1].get(c), S["by"][w2].get(c)
        e1, e2 = (a or {}).get("expressed", 0), (b or {}).get("expressed", 0)
        row = {"candidate": c, "expressed": [e1, e2],
               "share": [a and a["support_share_shrunk"], b and b["support_share_shrunk"]]}
        if min(e1, e2) < rule["min_expressed"]:
            row.update(call="insufficient", delta=None)
        else:
            d = round(b["support_share_shrunk"] - a["support_share_shrunk"], 4)
            row.update(delta=d, call=direction(d, rule["tau_youtube"]))
        out.append(row)
    return {"based_on": [w1, w2], "rule": rule["version"], "calls": out}


def direction(delta: float, tau: float) -> str:
    return "up" if delta >= tau - 1e-12 else "down" if delta <= -tau + 1e-12 else "stable"


# --------------------------------------------------------------------------- prediction log

def read_jsonl(path: str) -> list[dict]:
    if not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def call_key(p: dict) -> str:
    """One set of calls: the week it's about, the rule version, roster and classifier."""
    return f'{p["based_on"][1]}|{p["rule"]}|{p["roster"]}|{p["backend"]}'


def read_publications(*paths: str) -> dict[str, datetime]:
    """{call set key: first successful publication time} from one or more publications files."""
    import trend_history as th
    out: dict[str, datetime] = {}
    for path in paths:
        for r in read_jsonl(path):
            t = th.parse_ts(r.get("published_at"))
            if t is not None and (r["key"] not in out or t < out[r["key"]]):
                out[r["key"]] = t
    return out


def write_publications(path: str, pubs: dict[str, datetime]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix=".publications.", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
        for k, t in sorted(pubs.items(), key=lambda kv: (kv[1], kv[0])):
            f.write(json.dumps({"key": k, "published_at": _z(t)}, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def publications(path: str = PUBLICATIONS, log: str = PREDICTIONS, merge: tuple = (),
                 record_at: datetime | None = None) -> dict:
    """Merge other publications files into `path` (earliest time wins) and, with `record_at` (the
    time a deploy succeeded), record that time for every logged call set not yet published. Records
    whose call set has left the 4-week log are dropped."""
    pubs = read_publications(path, *merge)
    live = {call_key(p) for p in read_jsonl(log)}
    recorded = []
    if record_at is not None:
        for k in sorted(live - set(pubs)):
            pubs[k] = record_at
            recorded.append(k)
    dropped = [k for k in pubs if k not in live]
    for k in dropped:
        del pubs[k]
    if pubs or os.path.isfile(path):
        write_publications(path, pubs)
    return {"recorded": recorded, "dropped": len(dropped), "known": len(pubs)}


def prune_log(log: str, now: datetime) -> int:
    """Remove calls made trend_history.KEEP_DAYS (4 weeks) or more before `now`, keeping every other
    line byte for byte. Returns the number removed."""
    import trend_history as th
    if not os.path.isfile(log):
        return 0
    limit = now - timedelta(days=th.KEEP_DAYS)
    with open(log, encoding="utf-8", newline="") as f:
        raw = [x for x in f if x.strip()]
    keep = [x for x in raw if (t := th.parse_ts(json.loads(x).get("made_at"))) is not None and t > limit]
    if len(keep) < len(raw):
        d = os.path.dirname(os.path.abspath(log))
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".predictions.", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.writelines(keep)
        os.replace(tmp, log)
    return len(raw) - len(keep)


def predict(history: str = HISTORY, log: str = PREDICTIONS, roster: str = "2027", backend: str = "lexicon",
            now: datetime | None = None) -> dict:
    """Log the calls of the week that has just ended, once, if it and the week before are complete.
    Calls are only ever made for the latest week, never backdated: a week repaired or backfilled
    later doesn't get calls. Lines are only appended, except that calls 4 weeks old are removed."""
    import trend_history as th
    now = now or datetime.now(timezone.utc)
    expired = prune_log(log, now)
    pubs = os.path.join(os.path.dirname(os.path.abspath(log)), "publications.jsonl")
    if expired and os.path.isfile(pubs):
        publications(pubs, log)                     # their publication records go with them
    last_week = th.week_start(th.week_start(now) - timedelta(hours=12)).date().isoformat()
    S = series(th.read_history(history), roster, backend)
    if last_week not in S["complete"]:
        status = "latest_week_not_complete" if last_week in S["gaps"] else "not_enough_weeks"
        return {"status": status, "appended": 0, "week": last_week, "expired": expired}
    C = calls(S, upto=last_week)
    if C is None:
        return {"status": "not_enough_weeks", "appended": 0, "week": last_week, "expired": expired}
    key = (C["based_on"][1], C["rule"], roster, backend)
    if any((p["based_on"][1], p["rule"], p["roster"], p["backend"]) == key for p in read_jsonl(log)):
        return {"status": "already_logged", "appended": 0, "week": C["based_on"][1], "expired": expired}
    made_at = now.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    os.makedirs(os.path.dirname(os.path.abspath(log)), exist_ok=True)
    with open(log, "a", encoding="utf-8", newline="\n") as f:
        for r in C["calls"]:
            f.write(json.dumps({"made_at": made_at, "based_on": C["based_on"], "rule": C["rule"], "roster": roster,
                                "backend": backend, "candidate": r["candidate"], "call": r["call"],
                                "delta": r["delta"], "share": r["share"], "expressed": r["expressed"]},
                               ensure_ascii=False, sort_keys=True) + "\n")
    return {"status": "logged", "appended": len(C["calls"]), "week": C["based_on"][1], "made_at": made_at,
            "expired": expired}


# --------------------------------------------------------------------------- polls and scoring

def load_polls(path: str = POLLS_CSV, roster_names: list[str] | None = None) -> list:
    import polls as pl
    if not os.path.isfile(path):
        return []
    out = []
    for p in pl.load_csv(path):
        if p.round == 1 and p.start is not None:
            p.shares = pl.map_names(p.shares, roster_names)
            out.append(p)
    return sorted(out, key=lambda p: (p.start, p.end, p.id, p.hypothesis or ""))


def _comparable(polls: list, poll, before: date) -> object | None:
    """The same firm's latest poll that started before `before` with the same candidate line-up."""
    import polls as pl
    same = [p for p in polls if p.institute == poll.institute and p.start < before and pl.lineup(p) == pl.lineup(poll)]
    return max(same, key=lambda p: (p.start, p.end, p.id), default=None)


def poll_target(polls: list, public_at: datetime) -> tuple | None:
    """(next poll, its comparable previous poll) for calls public since `public_at`, per TREND_RULE.md:
    the first poll whose fieldwork starts after that day (Paris time)."""
    import trend_history as th
    day = public_at.astimezone(th.PARIS).date()
    for p in polls:                                       # sorted by fieldwork start
        if p.start > day:
            prev = _comparable(polls, p, p.start)
            if prev is not None:
                return p, prev
    return None


def momentum_pair(polls: list, poll, call_day: date) -> tuple | None:
    """The target firm's latest move already published before `call_day`: its two latest polls with
    the same line-up known on an earlier day (polls.known_on: publication date, else fieldwork end + 1
    day). Strictly before: a publication date alone can't show the poll was out when a call was made
    that day (the 2022 replay calls at Monday 00:00)."""
    import polls as pl
    known = sorted((p for p in polls if p.institute == poll.institute and pl.lineup(p) == pl.lineup(poll)
                    and pl.known_on(p) < call_day), key=lambda p: (p.start, p.end, p.id))
    return (known[-1], known[-2]) if len(known) >= 2 else None


def score(call_rows: list[dict], made_at: datetime, polls: list, rule: dict = RULE,
          public_at: datetime | None = None) -> dict:
    """Score one set of calls against the first poll that starts after the calls were public
    (`public_at`, default `made_at`). Returns {"status": "pending"} until a qualifying poll exists."""
    t = poll_target(polls, public_at or made_at)
    if t is None:
        return {"status": "pending", "made_at": _z(made_at), "rows": [
            {"candidate": r["candidate"], "call": r["call"], "delta": r.get("delta")} for r in call_rows]}
    nxt, prev = t
    import trend_history as th
    mp = momentum_pair(polls, nxt, (public_at or made_at).astimezone(th.PARIS).date())
    rows = []
    for r in call_rows:
        c = r["candidate"]
        row = {"candidate": c, "call": r["call"], "delta": r.get("delta")}
        if c in nxt.shares and c in prev.shares:
            pd = round(nxt.shares[c] - prev.shares[c], 2)
            row.update(poll_delta=pd, poll_move=direction(pd, rule["tau_poll"]), poll_now=nxt.shares[c],
                       poll_before=prev.shares[c])
            mom = None                                     # momentum: only a move published by the call's day
            if mp is not None and c in mp[0].shares and c in mp[1].shares:
                mom = direction(mp[0].shares[c] - mp[1].shares[c], rule["tau_poll"])
            row["momentum_call"] = mom
            if r["call"] != "insufficient":
                row.update(scored=True, hit=r["call"] == row["poll_move"], stable_hit=row["poll_move"] == "stable",
                           momentum_hit=mom == row["poll_move"])
        else:
            row["poll_move"] = None
        row.setdefault("scored", False)
        rows.append(row)
    return {"status": "scored", "made_at": _z(made_at),
            "poll": {"id": nxt.id, "institute": nxt.institute, "start": nxt.start.isoformat(), "end": nxt.end.isoformat(),
                     "hypothesis": nxt.hypothesis, "link": nxt.link},
            "previous_poll": {"id": prev.id, "start": prev.start.isoformat(), "end": prev.end.isoformat(),
                              "hypothesis": prev.hypothesis},
            "momentum_polls": [p.id for p in mp] if mp else None,
            "rows": rows}


def _z(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def tally(scored_sets: list[dict]) -> dict:
    rows = [r for s in scored_sets if s["status"] == "scored" for r in s["rows"] if r.get("scored")]
    n = len(rows)
    rate = lambda k: round(sum(1 for r in rows if r.get(k)) / n, 3) if n else None
    return {"scored": n, "rule": rate("hit"), "stable": rate("stable_hit"), "momentum": rate("momentum_hit"),
            "pending": sum(1 for s in scored_sets if s["status"] == "pending")}


def track_record(log_lines: list[dict], polls: list, roster: str = "2027", backend: str = "lexicon",
                 published: dict[str, datetime] | None = None) -> dict:
    """Live record: every logged call set, scored against the first poll that starts after the set
    was first published. A set with no recorded publication is "unpublished" and never scored."""
    published = published or {}
    sets = defaultdict(list)
    for p in log_lines:
        if p["roster"] == roster and p["backend"] == backend:
            sets[(p["made_at"], tuple(p["based_on"]), p["rule"])].append(p)
    out = []
    for (made_at, based_on, rule_v), rows in sorted(sets.items()):
        made = datetime.fromisoformat(made_at.replace("Z", "+00:00"))
        pub = published.get(call_key(rows[0]))
        if pub is None:
            s = {"status": "unpublished", "made_at": _z(made), "rows": [
                {"candidate": r["candidate"], "call": r["call"], "delta": r.get("delta")} for r in rows]}
        else:
            s = score(rows, made, polls, public_at=pub)
        out.append({**s, "published_at": _z(pub) if pub else None, "based_on": list(based_on), "rule": rule_v})
    return {"sets": out, "summary": {**tally(out), "unpublished": sum(1 for s in out if s["status"] == "unpublished")}}


def retrospective(S: dict, polls: list) -> dict:
    """The same rule applied after the fact to every pair of consecutive complete weeks; each pair's
    calls are dated at the end of its latest week (Monday 00:00 Paris). Shown apart from the live record."""
    import trend_history as th
    out = []
    for w1, w2 in pairs(S):
        C = pair_calls(S, w1, w2)
        end = th.week_end(datetime.combine(date.fromisoformat(C["based_on"][1]), datetime.min.time(), tzinfo=th.PARIS))
        out.append({**score(C["calls"], end, polls), "based_on": C["based_on"], "rule": C["rule"]})
    return {"sets": out, "summary": tally(out)}


# --------------------------------------------------------------------------- dashboard payload

def payload(history: str = HISTORY, log: str = PREDICTIONS, polls_csv: str = POLLS_CSV,
            roster: str = "2027", backend: str = "lexicon", pubs: str | None = None) -> dict:
    import stance as st
    import trend_history as th
    S = series(th.read_history(history), roster, backend)
    names = [c.name for c in st.roster(roster)]
    polls = load_polls(polls_csv, names)
    weeks = S["weeks"]
    ser = {c: [{"week": w, **{k: S["by"][w][c].get(k) for k in ("support_share_shrunk", "interval90", "expressed",
                                                                  "commenters", "coverage")}}
               for w in weeks if c in S["by"][w]] for c in names}
    C = calls(S)
    latest = S["finished"][-1] if S["finished"] else None
    if C is None:
        calls_note = {"status": "not_enough_weeks"}
    elif latest and C["based_on"][1] != latest:     # the latest finished week isn't usable: say which week blocks it
        blocked = latest if latest in S["gaps"] else shift(latest, -1)
        calls_note = {"status": "stale", "week": latest, "blocked_by": blocked,
                      "coverage": S["gaps"].get(blocked, "missing")}
    else:
        calls_note = {"status": "ok"}
    return {
        "rule": RULE, "roster": roster, "backend": backend, "keep_days": th.KEEP_DAYS,
        "weeks": weeks, "complete_weeks": S["complete"], "current_week": S["current"], "gaps": S["gaps"],
        "rankings": {w: ranking(S, k) for w, k in WINDOW_WEEKS.items()},
        "series": ser,
        "calls": C, "calls_note": calls_note,
        "live": track_record(read_jsonl(log), polls, roster, backend,
                             read_publications(pubs if pubs is not None else os.path.join(os.path.dirname(os.path.abspath(log)),
                                                                                           "publications.jsonl"))),
        "retrospective": retrospective(S, polls),
        "polls_used": len(polls),
    }


def build(html_path: str, summary_path: str, history: str = HISTORY, log: str = PREDICTIONS,
          polls_csv: str = POLLS_CSV, backtest: str | None = None, outlook_path: str | None = None) -> dict:
    """Write the dashboard and summary.json from stored data only (no API calls)."""
    from backtest_report import load_report
    from dashboard import build_history_dashboard
    P = payload(history, log, polls_csv)
    now = datetime.now(timezone.utc)
    outlook = None
    if outlook_path:
        with open(outlook_path, encoding="utf-8") as f:
            outlook = json.load(f)
    html = build_history_dashboard(P, load_report(backtest), now.strftime("%Y-%m-%d %H:%M UTC"), outlook=outlook)
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html)
    import trend_history as th
    main_w = P["rankings"]["30"]
    span = main_w.get("span") or []
    week_t = lambda w: datetime.combine(date.fromisoformat(w), datetime.min.time(), tzinfo=th.PARIS)
    summary = {
        "generated_at": now.isoformat(timespec="seconds"), "source": "history",
        # the digest contract (digest.py): which metric the ranking is, and the dates it covers
        "ranking_metric": "commenters",
        "ranking_window": {"days": 30, "weeks": main_w["weeks"], "state": main_w["state"],
                           "start": _z(week_t(span[0])) if span else None,
                           "end": _z(th.week_end(week_t(span[-1]))) if span else None},
        "window_days": 30, "window_weeks": main_w["weeks"],
        "ranking": [{k: r[k] for k in ("rank", "candidate", "share", "ci90", "commenters")} for r in main_w["rows"]],
        "windows": {w: {"weeks": r["weeks"], "state": r["state"], "total": r["total"],
                        "ranking": [{k: x[k] for k in ("rank", "candidate", "share", "commenters")} for x in r["rows"]]}
                    for w, r in P["rankings"].items()},
        "current_week": P["current_week"], "complete_weeks": P["complete_weeks"],
        "calls": P["calls"], "live_record": P["live"]["summary"], "retrospective": P["retrospective"]["summary"],
        "rule": P["rule"]["version"],
    }
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    return summary


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Stance trends, direction calls and track record (#34)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("predict", help="log the calls of a newly frozen week (append-only)")
    p.add_argument("--history", default=HISTORY)
    p.add_argument("--log", default=PREDICTIONS)
    b = sub.add_parser("dashboard", help="write the dashboard and summary.json from stored data")
    b.add_argument("--html", required=True)
    b.add_argument("--summary", required=True)
    b.add_argument("--history", default=HISTORY)
    b.add_argument("--log", default=PREDICTIONS)
    b.add_argument("--polls-csv", default=POLLS_CSV)
    b.add_argument("--backtest", help="saved backtest report for the Historical tab")
    b.add_argument("--outlook", help="saved chart data for the 2027 outlook")
    u = sub.add_parser("publications", help="merge publication records; record a successful deploy")
    u.add_argument("--publications", default=PUBLICATIONS)
    u.add_argument("--log", default=PREDICTIONS)
    u.add_argument("--merge", nargs="*", default=[], help="other publications.jsonl files (missing ones are ignored)")
    u.add_argument("--record-at", help="ISO time a Dashboard deploy succeeded: every logged call set not yet "
                                        "published is recorded as public from then")
    s = sub.add_parser("show", help="print this week's calls and the track record")
    s.add_argument("--history", default=HISTORY)
    s.add_argument("--log", default=PREDICTIONS)
    s.add_argument("--polls-csv", default=POLLS_CSV)
    args = ap.parse_args(argv)
    if args.cmd == "predict":
        r = predict(args.history, args.log)
        print({"logged": f"logged {r['appended']} calls for the week of {r.get('week')} at {r.get('made_at')}",
               "already_logged": f"calls for the week of {r.get('week')} already logged",
               "latest_week_not_complete": f"the week of {r.get('week')} has collection gaps: no call this week",
               "not_enough_weeks": f"the week of {r.get('week')} and the one before aren't both complete: no call"}[r["status"]]
              + f"; {r['expired']} call(s) older than 4 weeks removed", file=sys.stderr)
        return 0
    if args.cmd == "publications":
        import trend_history as th
        at = th.parse_ts(args.record_at) if args.record_at else None
        if args.record_at and at is None:
            ap.error("--record-at must be an ISO time with a time zone")
        r = publications(args.publications, args.log, tuple(m for m in args.merge if os.path.isfile(m)), at)
        print(f"{len(r['recorded'])} call set(s) recorded as published"
              + (f" at {args.record_at}" if at else "") + f"; {r['known']} known, {r['dropped']} expired", file=sys.stderr)
        return 0
    if args.cmd == "dashboard":
        sm = build(args.html, args.summary, args.history, args.log, args.polls_csv, args.backtest, args.outlook)
        print(f"dashboard from {len(sm['complete_weeks'])} complete week(s) → {args.html}", file=sys.stderr)
        return 0
    P = payload(args.history, args.log, args.polls_csv)
    C = P["calls"]
    if C:
        print(f"calls from weeks {C['based_on'][0]} → {C['based_on'][1]} ({C['rule']}):")
        for r in C["calls"]:
            print(f"  {r['candidate']:<26} {r['call']:<12} {'' if r['delta'] is None else f'{100 * r['delta']:+.1f} pts'}")
    for k in ("live", "retrospective"):
        t = P[k]["summary"]
        print(f"{k}: {t['scored']} scored calls; hit rate rule {t['rule']}, stable {t['stable']}, "
              f"momentum {t['momentum']}; {t['pending']} set(s) pending")
    return 0


if __name__ == "__main__":
    sys.exit(main())
