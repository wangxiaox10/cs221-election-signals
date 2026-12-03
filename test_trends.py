"""Tests for trends.py (#34): commenter ranking, direction calls, the prediction log, poll scoring,
and the dashboard built from stored data only."""
import json
import os
import re
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import trend_history as th
import trends as tr
import stance as st

UTC = timezone.utc
ROOT = os.path.dirname(os.path.abspath(__file__))
WEEKS = ["2026-11-02", "2026-11-09", "2026-11-16", "2026-11-23"]
CURRENT = "2026-11-30"


def _line(week, cand, s, o, u=0, coverage="complete"):
    a, b = s + th.PRIOR_STRENGTH * th.PRIOR_SHARE, o + th.PRIOR_STRENGTH * (1 - th.PRIOR_SHARE)
    return {"schema": th.SCHEMA, "method": th.METHOD, "roster": "2027", "backend": "lexicon", "week_start": week,
            "candidate": cand, "support": s, "oppose": o, "neutral": u, "commenters": s + o + u, "expressed": s + o,
            "videos": 3, "support_share_shrunk": round(a / (a + b), 4), "interval90": th.beta_interval(a, b),
            "coverage": coverage}


def _history(path, extra=()):
    # Le Pen rises, Mélenchon falls, Zemmour flat, Roussel too few commenters taking a side
    counts = {"Marine Le Pen": [(20, 20), (25, 15), (30, 10), (40, 5)],
              "Jean-Luc Mélenchon": [(20, 20), (30, 10), (25, 15), (10, 30)],
              "Éric Zemmour": [(20, 20), (20, 20), (20, 20), (21, 20)],
              "Fabien Roussel": [(1, 1), (2, 1), (3, 2), (2, 2)]}
    lines = [_line(w, c, *counts[c][i], u=5) for i, w in enumerate(WEEKS) for c in counts]
    lines += [_line(CURRENT, c, 4, 1, coverage="partial") for c in counts]
    lines += list(extra)
    th.write_history(path, sorted(lines, key=lambda l: (l["week_start"], l["candidate"])))
    return path


POLLS_HEADER = "poll_id,institute,fieldwork_start,fieldwork_end,sample,rolling,round,hypothesis,candidate,pct,link\n"


def _polls(path, rows):
    with open(path, "w", encoding="utf-8") as f:
        f.write(POLLS_HEADER)
        for pid, inst, start, end, hyp, shares in rows:
            for c, v in shares.items():
                f.write(f"{pid},{inst},{start},{end},1000,0,1,{hyp},{c},{v},https://example.org/{pid}\n")
    return path


IFOP = [("ifop-0", "Ifop", "2026-11-02", "2026-11-04", "H1", {"Marine Le Pen": 30, "Jean-Luc Mélenchon": 15, "Éric Zemmour": 10}),
        ("ifop-1", "Ifop", "2026-11-16", "2026-11-18", "H1", {"Marine Le Pen": 31, "Jean-Luc Mélenchon": 14, "Éric Zemmour": 10}),
        ("ifop-2", "Ifop", "2026-12-01", "2026-12-03", "H1", {"Marine Le Pen": 33, "Jean-Luc Mélenchon": 12, "Éric Zemmour": 10.5})]
# a poll in the field on the day the calls are made, with a comparable earlier poll: must never be the target
ELABE = [("elabe-0", "Elabe", "2026-11-10", "2026-11-11", "A", {"Marine Le Pen": 29, "Jean-Luc Mélenchon": 16, "Éric Zemmour": 9}),
         ("elabe-1", "Elabe", "2026-11-30", "2026-12-01", "A", {"Marine Le Pen": 20, "Jean-Luc Mélenchon": 25, "Éric Zemmour": 9})]


def test_series_ranking_and_windows():
    d = tempfile.mkdtemp()
    S = tr.series(th.read_history(_history(os.path.join(d, "h.jsonl"))))
    assert S["complete"] == WEEKS and S["current"] == CURRENT
    one, four = tr.ranking(S, 1), tr.ranking(S, 4)
    assert one["weeks"] == WEEKS[-1:] and four["weeks"] == WEEKS and one["state"] == four["state"] == "complete"
    lp = next(r for r in one["rows"] if r["candidate"] == "Marine Le Pen")
    assert lp["commenters"] == 50 and lp["rank"] == 1                       # 40 + 5 + 5 neutral, current week excluded
    assert abs(sum(r["share"] for r in four["rows"]) - 100) < 0.05
    assert all(r["ci90"][0] <= r["share"] <= r["ci90"][1] for r in four["rows"])
    # fewer complete weeks than asked: partial, with the reason
    S2 = tr.series([l for l in th.read_history(os.path.join(d, "h.jsonl")) if l["week_start"] >= WEEKS[2]])
    r = tr.ranking(S2, 4)
    assert r["state"] == "partial" and r["weeks"] == WEEKS[2:] and r["reason"] == {"complete": 2, "of": 4}
    assert r["span"] == WEEKS and r["left_out"] == {WEEKS[0]: "missing", WEEKS[1]: "missing"}
    assert tr.ranking(tr.series([]), 4)["state"] == "empty"


def test_weeks_with_collection_gaps_are_left_out():
    d = tempfile.mkdtemp()
    h = _history(os.path.join(d, "h.jsonl"))
    lines = th.read_history(h)
    for l in lines:                                           # the third week had a missing channel
        if l["week_start"] == WEEKS[2]:
            l["coverage"], l["gaps"] = "incomplete", ["channels_missing"]
    S = tr.series(lines)
    assert S["complete"] == [WEEKS[0], WEEKS[1], WEEKS[3]] and S["gaps"] == {WEEKS[2]: "incomplete"}
    assert S["finished"] == WEEKS and S["current"] == CURRENT
    r = tr.ranking(S, 4)
    assert r["weeks"] == [WEEKS[0], WEEKS[1], WEEKS[3]] and r["state"] == "partial"
    assert r["left_out"] == {WEEKS[2]: "incomplete"} and r["reason"] == {"complete": 3, "of": 4}
    assert tr.ranking(S, 1)["weeks"] == [WEEKS[3]] and tr.ranking(S, 1)["state"] == "complete"
    # no call ever spans the gap: 16 → 23 and 9 → 23 are not pairs, so the latest comparison is 2 → 9
    assert tr.pairs(S) == [tuple(WEEKS[:2])]
    assert tr.calls(S)["based_on"] == WEEKS[:2] and tr.calls(S, upto=WEEKS[3])["based_on"] == WEEKS[:2]
    assert [s["based_on"] for s in tr.retrospective(S, [])["sets"]] == [WEEKS[:2]]          # each pair once
    # the page says why there is no fresh comparison
    th.write_history(h, lines)
    P = tr.payload(h, os.path.join(d, "none.jsonl"), os.path.join(d, "none.csv"))
    assert P["calls"]["based_on"] == WEEKS[:2] and P["calls_note"] == {"status": "stale", "week": WEEKS[3], "blocked_by": WEEKS[2], "coverage": "incomplete"}
    assert P["gaps"] == {WEEKS[2]: "incomplete"}
    # dates_only (unverified) weeks are treated the same way
    for l in lines:
        if l["week_start"] == WEEKS[2]:
            l["coverage"], l["gaps"] = "dates_only", None
    assert tr.series(lines)["gaps"] == {WEEKS[2]: "dates_only"}


def test_calls_follow_the_fixed_rule():
    d = tempfile.mkdtemp()
    S = tr.series(th.read_history(_history(os.path.join(d, "h.jsonl"))))
    C = tr.calls(S)
    assert C["based_on"] == WEEKS[-2:] and C["rule"] == "trend-rule-v1"
    got = {r["candidate"]: r["call"] for r in C["calls"]}
    assert got == {"Marine Le Pen": "up", "Jean-Luc Mélenchon": "down", "Éric Zemmour": "stable",
                   "Fabien Roussel": "insufficient"}
    assert next(r for r in C["calls"] if r["candidate"] == "Fabien Roussel")["delta"] is None
    # thresholds are inclusive at exactly ±3 points, and the rule matches TREND_RULE.md
    assert tr.direction(0.03, 0.03) == "up" and tr.direction(-0.03, 0.03) == "down" and tr.direction(0.0299, 0.03) == "stable"
    rule_md = open(os.path.join(ROOT, "TREND_RULE.md"), encoding="utf-8").read()
    assert tr.RULE["version"] in rule_md and "0.03" in rule_md and "**20**" in rule_md and "1.0 point" in rule_md
    assert tr.calls(S, upto=WEEKS[1])["based_on"] == WEEKS[:2]
    assert tr.calls(tr.series([l for l in th.read_history(os.path.join(d, "h.jsonl")) if l["week_start"] == WEEKS[0]])) is None


def test_calls_are_only_made_for_the_week_that_just_ended():
    d = tempfile.mkdtemp()
    h, log = _history(os.path.join(d, "h.jsonl")), os.path.join(d, "pred.jsonl")
    lines = th.read_history(h)
    for l in lines:                                           # last week had gaps
        if l["week_start"] == WEEKS[3]:
            l["coverage"], l["gaps"] = "incomplete", ["videos_truncated"]
    th.write_history(h, lines)
    r = tr.predict(h, log, now=datetime(2026, 11, 30, 5, 0, tzinfo=UTC))
    assert r["status"] == "latest_week_not_complete" and r["week"] == WEEKS[3] and not os.path.exists(log)
    # the older complete pair (9 → 16) is never logged late, even a day later
    assert tr.predict(h, log, now=datetime(2026, 12, 1, 5, 0, tzinfo=UTC))["status"] == "latest_week_not_complete"
    # a run a week late finds the latest finished week (30 Nov) missing: no call either
    assert tr.predict(h, log, now=datetime(2026, 12, 8, 5, 0, tzinfo=UTC))["status"] == "not_enough_weeks"
    # last week repaired by a backfill on Tuesday: its call is made then, stamped with that time
    for l in lines:
        if l["week_start"] == WEEKS[3]:
            l["coverage"], l["gaps"] = "complete", []
    th.write_history(h, lines)
    r = tr.predict(h, log, now=datetime(2026, 12, 1, 9, 0, tzinfo=UTC))
    assert r["status"] == "logged" and r["made_at"] == "2026-12-01T09:00:00Z"


def test_prediction_log_is_append_only_and_kept_four_weeks():
    d = tempfile.mkdtemp()
    h, log = _history(os.path.join(d, "h.jsonl")), os.path.join(d, "history", "predictions.jsonl")
    r = tr.predict(h, log, now=datetime(2026, 11, 30, 5, 0, tzinfo=UTC))
    assert r["status"] == "logged" and r["appended"] == 4 and r["week"] == WEEKS[-1]
    before = open(log, "rb").read()
    assert tr.predict(h, log, now=datetime(2026, 12, 1, 5, 0, tzinfo=UTC))["status"] == "already_logged"
    assert open(log, "rb").read() == before                                 # nothing rewritten, nothing added
    # a newly frozen week appends its calls after the existing lines, which stay byte for byte
    th.write_history(h, th.read_history(h) + [_line("2026-11-30", c, 10, 30) for c in
                                              ("Marine Le Pen", "Jean-Luc Mélenchon", "Éric Zemmour", "Fabien Roussel")])
    S = tr.series([l for l in th.read_history(h) if not (l["week_start"] == CURRENT and l["coverage"] == "partial")])
    th.write_history(h, [S["by"][w][c] for w in S["weeks"] for c in sorted(S["by"][w])])
    r = tr.predict(h, log, now=datetime(2026, 12, 7, 5, 0, tzinfo=UTC))
    after = open(log, "rb").read()
    assert r["status"] == "logged" and after.startswith(before) and len(after) > len(before)
    lines = tr.read_jsonl(log)
    assert [l["made_at"] for l in lines] == ["2026-11-30T05:00:00Z"] * 4 + ["2026-12-07T05:00:00Z"] * 4
    assert all(set(l) >= {"made_at", "based_on", "rule", "candidate", "call", "delta"} for l in lines)
    assert tr.predict(os.path.join(d, "none.jsonl"), log, now=datetime(2026, 12, 7, 6, tzinfo=UTC))["status"] == "not_enough_weeks"
    # calls are removed 4 weeks (28 days) after they were made; the others stay byte for byte
    assert th.KEEP_DAYS == 28
    r = tr.predict(os.path.join(d, "none.jsonl"), log, now=datetime(2026, 12, 28, 4, 59, tzinfo=UTC))
    assert r["expired"] == 0 and open(log, "rb").read() == after
    r = tr.predict(os.path.join(d, "none.jsonl"), log, now=datetime(2026, 12, 28, 5, 0, tzinfo=UTC))
    assert r["expired"] == 4 and open(log, "rb").read() == after[len(before):]
    assert tr.prune_log(log, datetime(2027, 1, 4, 5, 0, tzinfo=UTC)) == 4 and tr.read_jsonl(log) == []


def test_scoring_against_the_next_poll():
    d = tempfile.mkdtemp()
    names = ["Marine Le Pen", "Jean-Luc Mélenchon", "Éric Zemmour", "Fabien Roussel"]
    polls = tr.load_polls(_polls(os.path.join(d, "p.csv"), IFOP + ELABE), names)
    S = tr.series(th.read_history(_history(os.path.join(d, "h.jsonl"))))
    made = datetime(2026, 11, 30, 5, 0, tzinfo=UTC)
    s = tr.score(tr.calls(S)["calls"], made, polls)
    # Elabe's poll started on the day of the calls: skipped; Ifop's next poll vs Ifop's previous one
    assert s["status"] == "scored" and s["poll"]["id"] == "ifop-2" and s["previous_poll"]["id"] == "ifop-1"
    rows = {r["candidate"]: r for r in s["rows"]}
    assert rows["Marine Le Pen"]["poll_move"] == "up" and rows["Marine Le Pen"]["hit"]
    assert rows["Jean-Luc Mélenchon"]["poll_move"] == "down" and rows["Jean-Luc Mélenchon"]["hit"]
    assert rows["Éric Zemmour"]["poll_move"] == "stable" and rows["Éric Zemmour"]["hit"]
    assert not rows["Fabien Roussel"]["scored"] and rows["Fabien Roussel"]["poll_move"] is None   # not polled, no call
    assert rows["Marine Le Pen"]["momentum_call"] == "up" and rows["Éric Zemmour"]["momentum_call"] == "stable"
    t = tr.tally([s])
    assert t == {"scored": 3, "rule": 1.0, "stable": round(1 / 3, 3), "momentum": 1.0, "pending": 0}
    # no later poll yet: pending
    assert tr.score(tr.calls(S)["calls"], datetime(2026, 12, 2, tzinfo=UTC), polls)["status"] == "pending"
    # a firm without an earlier comparable poll is skipped for the next one; a different line-up isn't comparable
    other = [("odoxa-1", "Odoxa", "2026-12-01", "2026-12-02", "X", {"Marine Le Pen": 50, "Éric Zemmour": 5})]
    polls2 = tr.load_polls(_polls(os.path.join(d, "p2.csv"), other + IFOP), names)
    assert tr.score(tr.calls(S)["calls"], made, polls2)["poll"]["id"] == "ifop-2"
    relined = [IFOP[1], ("ifop-3", "Ifop", "2026-12-01", "2026-12-03", "H2", {"Marine Le Pen": 33, "Éric Zemmour": 10})]
    assert tr.score(tr.calls(S)["calls"], made, tr.load_polls(_polls(os.path.join(d, "p3.csv"), relined), names))["status"] == "pending"


def _deployed(log, at):
    """What the Dashboard workflow does after a successful deploy."""
    return tr.publications(os.path.join(os.path.dirname(log), "publications.jsonl"), log, record_at=at)


def test_track_record_and_retrospective():
    d = tempfile.mkdtemp()
    h, log = _history(os.path.join(d, "h.jsonl")), os.path.join(d, "pred.jsonl")
    pcsv = _polls(os.path.join(d, "p.csv"), IFOP + ELABE)
    tr.predict(h, log, now=datetime(2026, 11, 30, 5, 0, tzinfo=UTC))
    _deployed(log, datetime(2026, 11, 30, 5, 40, tzinfo=UTC))
    P = tr.payload(h, log, pcsv)
    assert P["live"]["summary"]["scored"] == 3 and P["live"]["summary"]["rule"] == 1.0
    assert P["live"]["sets"][0]["made_at"] == "2026-11-30T05:00:00Z"
    assert P["live"]["sets"][0]["published_at"] == "2026-11-30T05:40:00Z"
    # retrospective calls are dated at the end of their latest week (Monday 00:00 Paris = Sunday 23:00 UTC)
    R = P["retrospective"]["sets"]
    assert [s["based_on"] for s in R] == [WEEKS[:2], WEEKS[1:3], WEEKS[2:]]
    assert R[-1]["made_at"] == "2026-11-29T23:00:00Z" and R[-1]["status"] == "scored"
    # dated Monday 16 Nov 00:00 Paris: ifop-1's fieldwork starts that same Paris day, so it can't score them
    assert R[0]["made_at"] == "2026-11-15T23:00:00Z" and R[0]["poll"]["id"] == "elabe-1"
    assert set(P["rankings"]) == {"7", "14", "30"} and P["current_week"] == CURRENT
    assert P["series"]["Marine Le Pen"][-1]["coverage"] == "partial"


def test_calls_are_scored_from_their_first_successful_publication():
    d = tempfile.mkdtemp()
    h, log = _history(os.path.join(d, "h.jsonl")), os.path.join(d, "pred.jsonl")
    names = [c.name for c in st.roster("2027")]
    pcsv = _polls(os.path.join(d, "p.csv"), IFOP + ELABE)
    made = datetime(2026, 11, 30, 5, 0, tzinfo=UTC)
    tr.predict(h, log, now=made)
    pubs = os.path.join(d, "publications.jsonl")
    # generated but no deploy has succeeded yet: never scored, even though ifop-2 (1 Dec) exists
    S = tr.payload(h, log, pcsv)["live"]
    assert S["sets"][0]["status"] == "unpublished" and S["sets"][0]["published_at"] is None
    assert S["summary"]["scored"] == 0 and S["summary"]["unpublished"] == 1
    # Monday's deploy failed; the next one succeeded on Wednesday 2 Dec. ifop-2's fieldwork began on
    # Tuesday 1 Dec, in the gap, so it can't score the calls: they wait for a poll starting after 2 Dec
    r = _deployed(log, datetime(2026, 12, 2, 6, 30, tzinfo=UTC))
    assert len(r["recorded"]) == 1
    S = tr.payload(h, log, pcsv)["live"]
    assert S["sets"][0]["made_at"] == "2026-11-30T05:00:00Z"                    # the generation time is kept
    assert S["sets"][0]["published_at"] == "2026-12-02T06:30:00Z" and S["sets"][0]["status"] == "pending"
    later = IFOP + ELABE + [("ifop-3", "Ifop", "2026-12-03", "2026-12-04", "H1",
                             {"Marine Le Pen": 34, "Jean-Luc Mélenchon": 11, "Éric Zemmour": 10.5})]
    S = tr.payload(h, log, _polls(os.path.join(d, "p3.csv"), later))["live"]
    assert S["sets"][0]["status"] == "scored" and S["sets"][0]["poll"]["id"] == "ifop-3"
    assert S["sets"][0]["previous_poll"]["id"] == "ifop-2"
    # the first publication wins: later deploys and merged records never move it, earlier ones do
    assert _deployed(log, datetime(2026, 12, 9, tzinfo=UTC))["recorded"] == []
    other = os.path.join(d, "other.jsonl")
    tr.write_publications(other, {tr.call_key(tr.read_jsonl(log)[0]): datetime(2026, 12, 5, tzinfo=UTC)})
    tr.publications(pubs, log, merge=(other,))
    assert tr.read_publications(pubs) == {tr.call_key(tr.read_jsonl(log)[0]): datetime(2026, 12, 2, 6, 30, tzinfo=UTC)}
    tr.write_publications(other, {tr.call_key(tr.read_jsonl(log)[0]): datetime(2026, 12, 1, 7, tzinfo=UTC)})
    tr.publications(pubs, log, merge=(other,))
    assert list(tr.read_publications(pubs).values()) == [datetime(2026, 12, 1, 7, tzinfo=UTC)]
    # publication day is a Paris day: a deploy at 23:30 UTC on 30 Nov is already 1 Dec in Paris
    assert tr.poll_target(tr.load_polls(pcsv, names), datetime(2026, 11, 30, 23, 30, tzinfo=UTC)) is None
    # a call's publication record leaves with the call, 4 weeks after it was made
    tr.predict(os.path.join(d, "none.jsonl"), log, now=made + timedelta(days=28))
    assert tr.read_jsonl(log) == [] and tr.read_publications(pubs) == {}
    # the CLI the workflow runs: missing merge files are ignored, the time must carry a zone
    tr.predict(h, log, now=made)
    assert tr.main(["publications", "--publications", pubs, "--log", log, "--merge", os.path.join(d, "nope.jsonl"),
                    "--record-at", "2026-11-30T06:00:00Z"]) == 0
    assert list(tr.read_publications(pubs).values()) == [datetime(2026, 11, 30, 6, tzinfo=UTC)]


def test_stored_history_pipeline_publish_digest_end_to_end():
    """What the Dashboard workflow runs: pipeline --from-history → publish.py → digest.py (#29 × #34)."""
    import digest
    import publish
    import test_pipeline as tp
    d = Path(tempfile.mkdtemp())
    hist = d / "history"
    hist.mkdir()
    h, log = _history(str(hist / "stance_weekly.jsonl")), str(hist / "predictions.jsonl")
    tr.predict(h, log, now=datetime(2026, 11, 30, 5, 0, tzinfo=UTC))
    _deployed(log, datetime(2026, 11, 30, 5, 40, tzinfo=UTC))
    runs = tp._runs()
    code, out = tp._run(["--from-history", "--history-dir", str(hist), "--runs-dir", str(runs),
                         "--backtest", str(d / "none.json")])
    assert code == 0, out
    run = tp._only_run(runs)
    s = json.loads((run / "summary.json").read_text(encoding="utf-8"))
    # the contract the digest reads: the metric and the window, explicitly
    assert s["ranking_metric"] == "commenters" and s["ranking_window"]["days"] == 30
    assert s["ranking_window"]["start"] == "2026-11-01T23:00:00Z" and s["ranking_window"]["end"] == "2026-11-29T23:00:00Z"
    assert s["ranking"] and all({"commenters", "ci90"} <= set(r) and "videos" not in r for r in s["ranking"])
    site = d / "site"
    info = publish.assemble(run, site, now=datetime(2026, 11, 30, 7, 30, tzinfo=th.PARIS))
    assert info["status"] == "ready" and info["published_at"] == "2026-11-30T06:30:00Z"
    assert info["data_cutoff"] == "2026-11-29T23:00:00Z"
    page = (site / "index.html").read_text(encoding="utf-8")
    assert 'id="signup-form"' in page and 'action="/api/subscribe"' in page
    assert "__SIGNUP__" not in page
    # the digest step, as the workflow calls it
    gh = d / "gh.txt"
    rc = digest.main(["--summary", str(run / "summary.json"), "--release", str(site / "release.json"),
                      "--publish-status", "ready", "--out", str(d / "digest"), "--github-output", str(gh)])
    assert rc == 0 and "edition=ready\nedition_id=2026-11-30\n" in gh.read_text()
    meta = json.loads((d / "digest" / "edition.json").read_text(encoding="utf-8"))
    assert meta["ranking_metric"] == "commenters" and meta["phase"] == "before" and meta["published"] == "2026-11-30"
    en = (d / "digest" / "edition.en.txt").read_text(encoding="utf-8")
    top = s["ranking"][0]
    assert "Commenters on YouTube" in en and "Attention on YouTube" not in en and top["candidate"] in en
    assert "YouTube data from 2 November 2026 to 30 November 2026" in en and "not from YouTube" in en
    for leak in ("author", "commentId", "textOriginal"):
        assert leak not in (d / "digest" / "edition.json").read_text(encoding="utf-8")


def test_saved_outlook_survives_when_no_trend_data_has_arrived():
    import digest
    import publish
    import test_pipeline as tp

    runs = tp._runs()
    code, out = tp._run(["--videos", str(tp.fixture_videos()), "--polls", "polls_2022.json", "--runs-dir", str(runs)])
    assert code == 0, out
    _, _, original = publish.validate_run(tp._only_run(runs))
    history = runs / "history"
    history.mkdir()
    (history / "outlook.json").write_text(json.dumps({"windows": original["windows"]}), encoding="utf-8")

    combined_runs = tp._runs()
    code, out = tp._run(["--from-history", "--history-dir", str(history), "--runs-dir", str(combined_runs)])
    assert code == 0, out
    run = tp._only_run(combined_runs)
    html, summary, data = publish.validate_run(run)
    assert data["windows"] == original["windows"]
    assert data["windows"]["30"]["ranking"] and data["windows"]["30"]["videos"]
    assert data["trend_windows"]["30"]["state"] == "empty"
    assert 'id="poll-reference"' in html
    assert 'id="signup-form"' in html
    node = _node()
    if node:
        nav = subprocess.run([node, str(Path(ROOT) / "tools" / "dashboard_nav.js"), str(run / "dashboard.html")],
                             capture_output=True, text=True, cwd=ROOT, timeout=120, check=True)
        page = json.loads(nav.stdout)
        assert not page["errors"], page["errors"]
        for step in (s for s in page["steps"] if s["tab"] == "live"):
            assert step["live"]["share"] and step["trends"]["how"]
    release = publish.assemble(run, runs / "public", now=datetime(2026, 12, 3, 10, tzinfo=UTC))
    assert release["data_cutoff"] == data["windows"]["30"]["end"]
    try:
        digest.build(summary, release, None, publish.load_config())
    except digest.NoDigest as exc:
        assert "no data cutoff" in str(exc)
    else:
        raise AssertionError("an outlook date must not generate a digest without a finished week")


def _node():
    import shutil
    node = shutil.which("node")
    ok = node and subprocess.run([node, "-e", "require('jsdom')"], capture_output=True, cwd=ROOT).returncode == 0
    return node if ok else None


def test_dashboard_from_history_end_to_end():
    import io
    import publish
    import test_pipeline as tp
    d = tempfile.mkdtemp()
    h, log = _history(os.path.join(d, "h.jsonl")), os.path.join(d, "pred.jsonl")
    pcsv = _polls(os.path.join(d, "p.csv"), IFOP + ELABE)
    tr.predict(h, log, now=datetime(2026, 11, 30, 5, 0, tzinfo=UTC))
    _deployed(log, datetime(2026, 11, 30, 5, 40, tzinfo=UTC))
    html, summ = os.path.join(d, "d.html"), os.path.join(d, "s.json")
    sm = tr.build(html, summ, h, log, pcsv)
    assert sm["source"] == "history" and sm["ranking"][0]["candidate"] == "Marine Le Pen"
    assert sm["live_record"]["scored"] == 3 and sm["calls"]["based_on"] == WEEKS[-2:]
    page = open(html, encoding="utf-8").read()
    assert 'id="tab-live"' in page and 'id="tab-hist"' in page and 'id="lookback"' in page
    assert '<html lang="en">' in page and "<title>French presidential election 2027 — YouTube signals</title>" in page
    assert "TREND_RULE.md" in page and '"window_keys"' in page
    data = json.dumps(publish._payload(page), ensure_ascii=False)          # the embedded data, not the page code
    for leak in ('"author"', "commentId", "textOriginal", "videoId"):
        assert leak not in data
    # the pipeline's --from-history mode: no API key, no collection, a run publish.py accepts
    runs = tp._runs()
    saved = {k: getattr(tr, k) for k in ("HISTORY", "PREDICTIONS", "POLLS_CSV")}
    code, out = tp._run(["--from-history", "--runs-dir", str(runs), "--backtest", os.path.join(d, "none.json")])
    assert code == 0, out
    run = tp._only_run(runs)
    s = json.loads((run / "summary.json").read_text(encoding="utf-8"))
    assert s["run"]["status"] == "ok" and s["run"]["collected"] is False and s["run"]["source"] == "history"
    assert [x["step"] for x in s["run"]["steps"]] == ["collect", "trends"] and not (run / "videos.json").exists()
    publish.validate_run(run)
    assert {k: getattr(tr, k) for k in saved} == saved
    code, out = tp._run(["--from-history", "--stance", "--runs-dir", str(tp._runs())])
    assert code == 2 and "stored data only" in out
    # in a browser: every window shows the commenter ranking and the trend cards, without errors
    node = _node()
    if not node:
        print("  (skipped jsdom check: node with jsdom not available)")
        return
    nav = subprocess.run([node, os.path.join(ROOT, "tools", "dashboard_nav.js"), html], capture_output=True,
                         text=True, cwd=ROOT, timeout=120)
    assert nav.returncode == 0, nav.stderr
    nav = json.loads(nav.stdout)
    assert nav["errors"] == [], nav["errors"]
    steps = {x["tag"]: x for x in nav["steps"]}
    assert steps["load"]["window"] == "30" and steps["load"]["options"] == ["7", "14", "30"]
    assert steps["load"]["optionLabels"] == ["Last week", "Last 2 weeks", "Last 4 weeks"]
    for w in ("7", "14", "30"):
        T = steps[f"live-{w}"]["trends"]
        assert T["cshare"] == 8 and T["movers"] == 3 and "Fabien Roussel" in T["insufficient"]
        assert T["spark"] == 4 and T["callsRows"] == 3 and T["hitRule"] == "100%" and T["hitStable"] == "33%"
        assert T["hitMomentum"] == "100%" and T["retro"] and T["how"] and T["lead"] == "Marine Le Pen"
        assert T["currentWeek"] == "20" and not T["pending"] and not T["none"]
        assert "not from YouTube" in T["disclosure"]
    assert steps["live-7"]["startIso"] == "2026-11-22T23:00:00Z" and steps["live-30"]["startIso"] == "2026-11-01T23:00:00Z"
    assert steps["live-30"]["endIso"] == "2026-11-29T23:00:00Z"
    assert steps["hist-30"]["tab"] == "hist" and steps["hist-30"]["hist"]["rows"] == 12
    # before any call is logged, and with calls waiting for a poll
    empty_log = os.path.join(d, "empty.jsonl")
    tr.build(html, summ, h, empty_log, pcsv)
    nav = json.loads(subprocess.run([node, os.path.join(ROOT, "tools", "dashboard_nav.js"), html], capture_output=True,
                                    text=True, cwd=ROOT, timeout=120).stdout)
    assert nav["errors"] == [] and nav["steps"][0]["trends"]["none"] and nav["steps"][0]["trends"]["hitRule"] == "—"
    tr.build(html, summ, h, log, _polls(os.path.join(d, "p0.csv"), IFOP[:2]))
    nav = json.loads(subprocess.run([node, os.path.join(ROOT, "tools", "dashboard_nav.js"), html], capture_output=True,
                                    text=True, cwd=ROOT, timeout=120).stdout)
    assert nav["errors"] == [] and nav["steps"][0]["trends"]["pending"] and nav["steps"][0]["trends"]["callsRows"] == 0
    # calls generated but not yet on a successfully deployed page: shown as going live now, never scored
    os.remove(os.path.join(d, "publications.jsonl"))
    tr.build(html, summ, h, log, pcsv)
    nav = json.loads(subprocess.run([node, os.path.join(ROOT, "tools", "dashboard_nav.js"), html], capture_output=True,
                                    text=True, cwd=ROOT, timeout=120).stdout)
    T = nav["steps"][0]["trends"]
    assert nav["errors"] == [] and T["unpublished"] and not T["pending"] and T["callsRows"] == 0 and T["hitRule"] == "—"
    _deployed(log, datetime(2026, 11, 30, 5, 40, tzinfo=UTC))
    # a week with collection gaps: left out of the 4-week ranking, named, and the line broken
    lines = th.read_history(h)
    for l in lines:
        if l["week_start"] == WEEKS[2]:
            l["coverage"], l["gaps"] = "incomplete", ["channels_missing"]
    gh = os.path.join(d, "gaps.jsonl")
    th.write_history(gh, lines)
    tr.build(html, summ, gh, log, pcsv)
    nav = json.loads(subprocess.run([node, os.path.join(ROOT, "tools", "dashboard_nav.js"), html], capture_output=True,
                                    text=True, cwd=ROOT, timeout=120).stdout)
    assert nav["errors"] == [], nav["errors"]
    T = next(x for x in nav["steps"] if x["tag"] == "live-30")["trends"]
    assert "3 of 4 weeks complete" in T["partial"] and "collection had gaps" in T["partial"]
    assert "No call for the week of" in T["stale"] and "collection had gaps" in T["sparkGaps"]


def test_history_page_in_each_language():
    import test_i18n as ti
    node = _node()
    if not node:
        print("  (skipped jsdom check: node with jsdom not available)")
        return
    d = tempfile.mkdtemp()
    h, log = _history(os.path.join(d, "h.jsonl")), os.path.join(d, "pred.jsonl")
    pcsv = _polls(os.path.join(d, "p.csv"), IFOP + ELABE)
    tr.predict(h, log, now=datetime(2026, 11, 30, 5, 0, tzinfo=UTC))
    _deployed(log, datetime(2026, 11, 30, 5, 40, tzinfo=UTC))
    html = os.path.join(d, "d.html")
    tr.build(html, os.path.join(d, "s.json"), h, log, pcsv)
    (v,) = ti._drive(html, [{"url": ti.BASE, "actions": [{"window": "7"}, {"lang": "fr"}, {"window": "14"},
                                                          {"lang": "zh-CN"}, {"hover": "#cshare"}, {"tab": "hist"}]}])
    load, w7, fr, fr14, zh, tip, hist = v["steps"]
    for step, lang in ((load, "en"), (w7, "en"), (fr, "fr"), (fr14, "fr"), (zh, "zh-CN"), (tip, "zh-CN"), (hist, "zh-CN")):
        ti._assert_in_language(step, lang)
    assert "Who is going up" in load["app"] and "Qui monte, qui baisse" in fr["app"] and "谁在上升" in zh["app"]
    assert "not from YouTube" in load["app"] and "ne proviennent pas de YouTube" in fr["app"] and "并非来自 YouTube" in zh["app"]
    assert "Last 4 weeks" in load["dates"] and "2 dernières semaines" in fr14["dates"] and "最近" in zh["dates"]
    assert fr14["window"] == "14" and zh["window"] == "14"


def test_workflows_publish_from_stored_data():
    wf = (Path(ROOT) / ".github" / "workflows" / "trends.yml").read_text(encoding="utf-8")
    assert "python trends.py predict" in wf
    history_upload = wf.index("- name: Keep the history and calls")
    outlook_collect = wf.index("- name: Collect and save the 2027 outlook")
    upload = wf[history_upload:outlook_collect]
    assert "history/stance_weekly.jsonl" in upload and "history/predictions.jsonl" in upload   # both, in the artifact
    assert "git push" not in wf and "git commit" not in wf and "contents: write" not in wf
    dash = (Path(ROOT) / ".github" / "workflows" / "dashboard.yml").read_text(encoding="utf-8")
    assert "pipeline.py --from-history" in dash and "pipeline.py --stance" not in dash
    build = dash[dash.index("Build the dashboard from the stored"):dash.index("Validate and assemble")]
    assert "YOUTUBE_API_KEY" not in build                                      # publishing never calls the API
    assert dash.count("secrets.YOUTUBE_API_KEY") == 1 and "if: inputs.refresh_2022_backtest == true" in dash
    rollback = re.search(r"name: site-production-.*\n\s+path: site/public\n\s+retention-days: (\d+)", dash)
    assert int(rollback.group(1)) == th.ARTIFACT_DAYS                         # the site embeds the weekly totals
    assert "github.event.workflow_run.conclusion == 'success'" in dash
    assert re.search(r'cron: "\d+ \d+ \* \* \*"', dash)                       # daily
    assert "workflow_run" in dash and "Stance trends" in dash                  # after each collection
    assert "actions: read" in dash and "--name stance-history" in dash and "github.event.workflow_run.id" in dash
    # publication: recorded only after a successful deploy, merged into the next collection
    rec = dash[dash.index("Record when the calls on this page first went public"):]
    assert rec.index("if: steps.deploy.outcome == 'success'") < rec.index("python trends.py publications --record-at")
    assert dash.index("- name: Deploy to Cloudflare") < dash.index("Record when the calls on this page first went public")
    pub_up = re.search(r"name: call-publications\n\s+path: history/publications\.jsonl\n\s+retention-days: (\d+)", dash)
    assert pub_up and int(pub_up.group(1)) == th.ARTIFACT_DAYS
    assert "--name call-publications" in dash and dash.index("trends.py publications --merge") < dash.index("pipeline.py --from-history")
    assert "--name call-publications" in wf and wf.index("trends.py publications --merge") < wf.index("python trends.py predict")
    assert "history/publications.jsonl" in upload and "outlook.json" not in upload
    outlook_upload = wf.index("- name: Keep the new outlook snapshot")
    assert history_upload < outlook_collect < outlook_upload
    collect_step = wf[outlook_collect:outlook_upload]
    assert "continue-on-error: true" in collect_step and "publish.scan" in collect_step
    assert 'python pipeline.py --stance --runs-dir "$RUNNER_TEMP/outlook-runs"' in collect_step
    assert 'Path(os.environ["RUNNER_TEMP"]) / "outlook.json"' in collect_step
    upload_step = wf[outlook_upload:wf.index("- name: Report when the outlook")]
    assert "if: steps.outlook.outcome == 'success'" in upload_step and "continue-on-error: true" in upload_step
    assert "name: outlook-snapshot" in upload_step and "retention-days: 2" in upload_step
    outlook_download = dash[dash.index("- name: Download the latest unexpired outlook"):dash.index("Build the dashboard from the stored")]
    assert ".expired == false" in outlook_download and "--name outlook-snapshot --dir history" in outlook_download
    assert "No saved 2027 outlook" in build
    # the digest step is kept, after a ready publish, and its artifact follows the 4-week retention
    assert "python digest.py --summary runs/latest/summary.json" in dash
    assert dash.index("Validate and assemble") < dash.index("Build the weekly digest edition") < dash.index("Deploy to Cloudflare")
    dg = re.search(r"name: digest-.*\n\s+path: site/digest\n\s+retention-days: (\d+)", dash)
    assert int(dg.group(1)) == th.ARTIFACT_DAYS
    assert "git push" not in dash and "contents: write" not in dash
    # nothing under history/ is ever committed
    assert "history/" in (Path(ROOT) / ".gitignore").read_text(encoding="utf-8").split()


if __name__ == "__main__":
    test_series_ranking_and_windows()
    test_weeks_with_collection_gaps_are_left_out()
    test_calls_follow_the_fixed_rule()
    test_calls_are_only_made_for_the_week_that_just_ended()
    test_prediction_log_is_append_only_and_kept_four_weeks()
    test_scoring_against_the_next_poll()
    test_track_record_and_retrospective()
    test_calls_are_scored_from_their_first_successful_publication()
    test_dashboard_from_history_end_to_end()
    test_stored_history_pipeline_publish_digest_end_to_end()
    test_saved_outlook_survives_when_no_trend_data_has_arrived()
    test_history_page_in_each_language()
    test_workflows_publish_from_stored_data()
    print("all trends tests passed")
