"""
trends.py — the dashboard's stance trends, direction calls and track record, from stored data (#34).

Everything here is computed from files in the repository, with no API calls:
  * history/stance_weekly.jsonl   weekly per-candidate stance totals (trend_history.py, #32)
  * history/predictions.jsonl     direction calls, appended when a week is frozen (append-only)
  * polls_2027.csv                published first-round polls

The rule (thresholds, poll matching, baselines) is fixed in TREND_RULE.md; RULE below must match it.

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
from collections import defaultdict
from datetime import date, datetime, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
HISTORY = os.path.join(ROOT, "history", "stance_weekly.jsonl")
PREDICTIONS = os.path.join(ROOT, "history", "predictions.jsonl")
POLLS_CSV = os.path.join(ROOT, "polls_2027.csv")

RULE = {"version": "trend-rule-v1", "tau_youtube": 0.03, "min_expressed": 20, "tau_poll": 1.0}
WINDOW_WEEKS = {"7": 1, "14": 2, "30": 4}         # dashboard lookback → number of complete weeks


# --------------------------------------------------------------------------- weekly history

def series(lines: list[dict], roster: str = "2027", backend: str = "lexicon") -> dict:
    """{"weeks": [week_start, ...] oldest first, "complete": [...], "current": week or None,
        "by": {week: {candidate: line}}} for one roster and classifier."""
    import trend_history as th
    by = defaultdict(dict)
    for l in lines:
        if l.get("roster") == roster and l.get("backend") == backend and l.get("method") == th.METHOD:
            by[l["week_start"]][l["candidate"]] = l
    weeks = sorted(by)
    complete = [w for w in weeks if all(x["coverage"] == "complete" for x in by[w].values())]
    partial = [w for w in weeks if w not in complete]
    current = partial[-1] if partial and (not complete or partial[-1] > complete[-1]) else None
    return {"weeks": weeks, "complete": complete, "current": current, "by": dict(by)}


def ranking(S: dict, n_weeks: int) -> dict:
    """Candidates ranked by unique commenters over the last `n_weeks` complete weeks (commenter-weeks:
    one person commenting in two weeks counts twice). Share interval: 90 % Wilson on commenters/total."""
    weeks = S["complete"][-n_weeks:]
    if not weeks:
        return {"weeks": [], "state": "empty", "rows": [], "total": 0}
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
    return {"weeks": weeks, "state": state, "rows": rows, "total": n,
            "reason": None if state == "complete" else f"{len(weeks)} semaine(s) complète(s) sur {n_weeks}"}


def _wilson(k: int, n: int, z: float) -> tuple[float, float]:
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def calls(S: dict, upto: str | None = None, rule: dict = RULE) -> dict | None:
    """Direction calls from the two complete weeks ending at `upto` (default: the latest)."""
    comp = [w for w in S["complete"] if upto is None or w <= upto]
    if len(comp) < 2:
        return None
    w1, w2 = comp[-2], comp[-1]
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


def predict(history: str = HISTORY, log: str = PREDICTIONS, roster: str = "2027", backend: str = "lexicon",
            now: datetime | None = None) -> dict:
    """Append the calls of the newest frozen week pair to the log, once. Never rewrites the file:
    existing lines are left byte for byte, new ones are appended."""
    import trend_history as th
    S = series(th.read_history(history), roster, backend)
    C = calls(S)
    if C is None:
        return {"status": "not_enough_weeks", "appended": 0}
    key = (C["based_on"][1], C["rule"], roster, backend)
    if any((p["based_on"][1], p["rule"], p["roster"], p["backend"]) == key for p in read_jsonl(log)):
        return {"status": "already_logged", "appended": 0, "week": C["based_on"][1]}
    made_at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    os.makedirs(os.path.dirname(os.path.abspath(log)), exist_ok=True)
    with open(log, "a", encoding="utf-8", newline="\n") as f:
        for r in C["calls"]:
            f.write(json.dumps({"made_at": made_at, "based_on": C["based_on"], "rule": C["rule"], "roster": roster,
                                "backend": backend, "candidate": r["candidate"], "call": r["call"],
                                "delta": r["delta"], "share": r["share"], "expressed": r["expressed"]},
                               ensure_ascii=False, sort_keys=True) + "\n")
    return {"status": "logged", "appended": len(C["calls"]), "week": C["based_on"][1], "made_at": made_at}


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


def poll_target(polls: list, made_at: datetime) -> tuple | None:
    """(next poll, its comparable previous poll) for calls made at `made_at`, per TREND_RULE.md."""
    day = made_at.astimezone(timezone.utc).date()
    for p in polls:                                       # sorted by fieldwork start
        if p.start > day:
            prev = _comparable(polls, p, p.start)
            if prev is not None:
                return p, prev
    return None


def score(call_rows: list[dict], made_at: datetime, polls: list, rule: dict = RULE) -> dict:
    """Score one set of calls against the poll that follows it. Returns {"status": "pending"} until
    a qualifying poll exists."""
    t = poll_target(polls, made_at)
    if t is None:
        return {"status": "pending", "made_at": _z(made_at), "rows": [
            {"candidate": r["candidate"], "call": r["call"], "delta": r.get("delta")} for r in call_rows]}
    nxt, prev = t
    before_prev = _comparable(polls, prev, prev.start)
    rows = []
    for r in call_rows:
        c = r["candidate"]
        row = {"candidate": c, "call": r["call"], "delta": r.get("delta")}
        if c in nxt.shares and c in prev.shares:
            pd = round(nxt.shares[c] - prev.shares[c], 2)
            row.update(poll_delta=pd, poll_move=direction(pd, rule["tau_poll"]), poll_now=nxt.shares[c],
                       poll_before=prev.shares[c])
            mom = None
            if before_prev is not None and c in before_prev.shares:
                mom = direction(prev.shares[c] - before_prev.shares[c], rule["tau_poll"])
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
            "rows": rows}


def _z(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def tally(scored_sets: list[dict]) -> dict:
    rows = [r for s in scored_sets if s["status"] == "scored" for r in s["rows"] if r.get("scored")]
    n = len(rows)
    rate = lambda k: round(sum(1 for r in rows if r.get(k)) / n, 3) if n else None
    return {"scored": n, "rule": rate("hit"), "stable": rate("stable_hit"), "momentum": rate("momentum_hit"),
            "pending": sum(1 for s in scored_sets if s["status"] == "pending")}


def track_record(log_lines: list[dict], polls: list, roster: str = "2027", backend: str = "lexicon") -> dict:
    """Live record: every logged call set, scored against the poll that followed it."""
    sets = defaultdict(list)
    for p in log_lines:
        if p["roster"] == roster and p["backend"] == backend:
            sets[(p["made_at"], tuple(p["based_on"]), p["rule"])].append(p)
    out = []
    for (made_at, based_on, rule_v), rows in sorted(sets.items()):
        s = score(rows, datetime.fromisoformat(made_at.replace("Z", "+00:00")), polls)
        out.append({**s, "based_on": list(based_on), "rule": rule_v})
    return {"sets": out, "summary": tally(out)}


def retrospective(S: dict, polls: list) -> dict:
    """The same rule applied after the fact to earlier frozen week pairs; each pair's calls are dated
    at the end of its latest week (Monday 00:00 Paris). Shown separately from the live record."""
    import trend_history as th
    out = []
    for i in range(1, len(S["complete"])):
        C = calls(S, upto=S["complete"][i])
        end = th.week_end(datetime.combine(date.fromisoformat(C["based_on"][1]), datetime.min.time(), tzinfo=th.PARIS))
        out.append({**score(C["calls"], end, polls), "based_on": C["based_on"], "rule": C["rule"]})
    return {"sets": out, "summary": tally(out)}


# --------------------------------------------------------------------------- dashboard payload

def payload(history: str = HISTORY, log: str = PREDICTIONS, polls_csv: str = POLLS_CSV,
            roster: str = "2027", backend: str = "lexicon") -> dict:
    import stance as st
    import trend_history as th
    S = series(th.read_history(history), roster, backend)
    names = [c.name for c in st.roster(roster)]
    polls = load_polls(polls_csv, names)
    weeks = S["weeks"]
    ser = {c: [{"week": w, **{k: S["by"][w][c].get(k) for k in ("support_share_shrunk", "interval90", "expressed",
                                                                  "commenters", "coverage")}}
               for w in weeks if c in S["by"][w]] for c in names}
    return {
        "rule": RULE, "roster": roster, "backend": backend,
        "weeks": weeks, "complete_weeks": S["complete"], "current_week": S["current"],
        "rankings": {w: ranking(S, k) for w, k in WINDOW_WEEKS.items()},
        "series": ser,
        "calls": calls(S),
        "live": track_record(read_jsonl(log), polls, roster, backend),
        "retrospective": retrospective(S, polls),
        "polls_used": len(polls),
    }


def build(html_path: str, summary_path: str, history: str = HISTORY, log: str = PREDICTIONS,
          polls_csv: str = POLLS_CSV, backtest: str | None = None) -> dict:
    """Write the dashboard and summary.json from stored data only (no API calls)."""
    from backtest_report import load_report
    from dashboard import build_history_dashboard
    P = payload(history, log, polls_csv)
    now = datetime.now(timezone.utc)
    html = build_history_dashboard(P, load_report(backtest), now.strftime("%Y-%m-%d %H:%M UTC"))
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html)
    main_w = P["rankings"]["30"]
    summary = {
        "generated_at": now.isoformat(timespec="seconds"), "source": "history",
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
    s = sub.add_parser("show", help="print this week's calls and the track record")
    s.add_argument("--history", default=HISTORY)
    s.add_argument("--log", default=PREDICTIONS)
    s.add_argument("--polls-csv", default=POLLS_CSV)
    args = ap.parse_args(argv)
    if args.cmd == "predict":
        r = predict(args.history, args.log)
        print({"logged": f"logged {r['appended']} calls for the week of {r.get('week')} at {r.get('made_at')}",
               "already_logged": f"calls for the week of {r.get('week')} already logged",
               "not_enough_weeks": "fewer than 2 complete weeks: no call yet"}[r["status"]], file=sys.stderr)
        return 0
    if args.cmd == "dashboard":
        sm = build(args.html, args.summary, args.history, args.log, args.polls_csv, args.backtest)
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
