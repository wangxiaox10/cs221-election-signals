"""Tests for the 2022 replay of the stance-trend rule (#33): python test_trend_backtest.py"""
import json
import os
import re
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import trend_backtest as tb
import trend_history as th
import trend_rule
import trends as tr

UTC = timezone.utc
ROOT = Path(__file__).resolve().parent
CUTOFF, FIRST, VSTART, PREDS = tb.window()
P1, P2 = PREDS                                   # Monday 28 March and Monday 4 April 2022
WEEKS = [FIRST + timedelta(days=7 * k) for k in range(3)]       # 14, 21, 28 March
ALL = ["Emmanuel Macron", "Marine Le Pen", "Jean-Luc Mélenchon", "Éric Zemmour", "Valérie Pécresse", "Yannick Jadot",
       "Jean Lassalle", "Fabien Roussel", "Nicolas Dupont-Aignan", "Anne Hidalgo", "Philippe Poutou", "Nathalie Arthaud"]
# (supportive, critical) commenters per week: Pécresse up, Zemmour down, Jadot flat, Roussel too few
PLAN = {"Valérie Pécresse": [(20, 40), (30, 30), (45, 15)], "Éric Zemmour": [(45, 15), (30, 30), (15, 45)],
        "Yannick Jadot": [(30, 30), (30, 30), (31, 29)], "Fabien Roussel": [(5, 3), (6, 2), (8, 1)]}
NAME = {"Valérie Pécresse": "Pécresse", "Éric Zemmour": "Zemmour", "Yannick Jadot": "Jadot", "Fabien Roussel": "Fabien Roussel"}


def _iso(t):
    return t.astimezone(UTC).isoformat().replace("+00:00", "Z")


def collection(plan=None, **over) -> dict:
    """A synthetic 2022 collection: one video per candidate and week, labelled comments in that week."""
    videos, comments, k = [], [], 0
    for cand, weeks in (plan or PLAN).items():
        for wi, (sup, opp) in enumerate(weeks):
            ws = WEEKS[wi]
            vid = f"v{wi}{NAME[cand][:3]}"
            videos.append({"id": vid, "snippet": {"title": f"{NAME[cand]} en meeting", "description": "", "tags": [],
                                                   "channelTitle": "franceinfo", "channelId": "UCx",
                                                   "publishedAt": _iso(ws + timedelta(hours=10))}, "statistics": {}})
            for i in range(sup + opp):
                k += 1
                text = f"{NAME[cand]} présidente, je vote pour" if i < sup else f"{NAME[cand]} est nul, honte"
                t = ws + timedelta(days=1, minutes=i)
                comments.append({"videoId": vid, "commentId": f"c{k}", "author": f"UCauthor{cand[:2]}{wi}{i}",
                                 "text": text, "publishedAt": _iso(t), "updatedAt": _iso(t)})
    doc = {"collected_at": "2026-12-03T00:00:00+00:00", "cutoff": CUTOFF.isoformat(), "first_week": FIRST.isoformat(),
           "video_start": VSTART.isoformat(), "channels": ["@franceinfo"], "channels_missing": [], "channels_capped": [],
           "truncated_videos": [], "comments_disabled": 0, "edited_after_cutoff": 0, "max_comment_pages": 50,
           "videos": videos, "comments": comments}
    doc.update(over)
    return doc


def nsppolls(path: str, polls: list[tuple]) -> str:
    """Polls in NSPPolls' presidentielle.json shape: (id, firm, start, end, published|None, {name: %})."""
    raw = [{"id": pid, "nom_institut": firm, "debut_enquete": s, "fin_enquete": e, "rolling": False, "lien": "",
            "echantillon": 1000, **({"date_publication": pub} if pub else {}),
            "tours": [{"tour": "Premier tour", "hypotheses": [{"hypothese": None, "candidats": [
                {"candidat": n, "intentions": v} for n, v in shares.items()]}]}]}
           for pid, firm, s, e, pub, shares in polls]
    with open(path, "w", encoding="utf-8") as f:
        json.dump(raw, f, ensure_ascii=False)
    return path


def _sh(pec, zem, jad=6.0, rou=3.0):
    base = {n: 5.0 for n in ALL}
    base.update({"Valérie Pécresse": pec, "Éric Zemmour": zem, "Yannick Jadot": jad, "Fabien Roussel": rou})
    return base


POLLS = [
    ("ifop-0", "Ifop", "2022-03-14", "2022-03-16", "2022-03-17", _sh(10, 13)),
    ("ifop-1", "Ifop", "2022-03-21", "2022-03-23", "2022-03-24", _sh(10, 12)),
    # in the field on P1's day (started Monday 28): never P1's target, though it's the next to end
    ("elabe-0", "Elabe", "2022-03-20", "2022-03-21", "2022-03-22", _sh(9, 14)),
    ("elabe-1", "Elabe", "2022-03-28", "2022-03-29", "2022-03-29", _sh(30, 1)),
    ("ifop-2", "Ifop", "2022-03-29", "2022-03-31", "2022-04-01", _sh(12, 10, 6.2)),      # P1's target
    # fielded before P2 but published after it: momentum at P2 must not see this move
    ("ifop-3", "Ifop", "2022-04-01", "2022-04-03", "2022-04-05", _sh(20, 2, 6.0)),
    ("ifop-4", "Ifop", "2022-04-05", "2022-04-07", "2022-04-08", _sh(14, 8, 6.0)),       # P2's target
]


def run(doc=None, polls=POLLS, rule_path=None):
    d = tempfile.mkdtemp()
    cp = os.path.join(d, "collection.json")
    json.dump(doc or collection(), open(cp, "w", encoding="utf-8"))
    out = os.path.join(d, "trend2022.json")
    rep = tb.evaluate(cp, out, nsppolls(os.path.join(d, "polls.json"), polls), rule_path)
    return rep, out


def _rows(rep, P):
    e = next(x for x in rep["predictions"] if x["made_at"] == tr._z(P))
    return e, {r["candidate"]: r for r in e["rows"]}


def test_window_and_prediction_times():
    assert FIRST.isoformat() == "2022-03-14T00:00:00+01:00" and VSTART.isoformat() == "2022-03-07T00:00:00+01:00"
    assert [p.isoformat() for p in PREDS] == ["2022-03-28T00:00:00+02:00", "2022-04-04T00:00:00+02:00"]
    assert CUTOFF.isoformat() == "2022-04-08T22:00:00+00:00"


def test_replay_calls_and_targets():
    rep, _ = run()
    e1, r1 = _rows(rep, P1)
    assert e1["status"] == "scored" and e1["based_on"] == ["2022-03-14", "2022-03-21"]
    assert (r1["Valérie Pécresse"]["call"], r1["Éric Zemmour"]["call"], r1["Yannick Jadot"]["call"]) == ("up", "down", "stable")
    # a poll in the field when the call was made (Elabe, from Monday 28) is never the target
    assert e1["poll"]["id"] == "ifop-2" and e1["previous_poll"]["id"] == "ifop-1"
    for e in rep["predictions"]:
        if e["status"] == "scored":
            assert date.fromisoformat(e["poll"]["start"]) > datetime.fromisoformat(e["made_at"].replace("Z", "+00:00")).astimezone(th.PARIS).date()
    assert r1["Valérie Pécresse"]["poll_move"] == "up" and r1["Éric Zemmour"]["poll_move"] == "down"
    assert r1["Valérie Pécresse"]["hit"] and r1["Éric Zemmour"]["hit"]
    # P2: target ifop-4 against ifop-3 (fielded before P2); momentum only knows moves published by 4 April
    e2, r2 = _rows(rep, P2)
    assert e2["poll"]["id"] == "ifop-4" and e2["previous_poll"]["id"] == "ifop-3"
    assert e2["momentum_polls"] == ["ifop-2", "ifop-1"]            # ifop-3 came out on 5 April
    assert r2["Valérie Pécresse"]["momentum_call"] == "up"        # ifop-1 → ifop-2, not ifop-2 → ifop-3


def test_momentum_ignores_polls_published_on_the_prediction_day():
    # an Ifop poll fielded 25–27 March and published on Monday 28 March, the day of the 00:00 call:
    # its date alone can't show it was out at midnight, so 28 March's momentum doesn't use it
    same_day = ("ifop-sameday", "Ifop", "2022-03-25", "2022-03-27", "2022-03-28", _sh(11, 11))
    rep, _ = run(polls=POLLS + [same_day])
    e1, _ = _rows(rep, P1)
    assert e1["momentum_polls"] == ["ifop-1", "ifop-0"]
    assert e1["previous_poll"]["id"] == "ifop-sameday"           # the target comparison is about fieldwork, not news
    # published the day before, it was public at midnight and is used
    rep, _ = run(polls=POLLS + [same_day[:4] + ("2022-03-27",) + same_day[5:]])
    assert _rows(rep, P1)[0]["momentum_polls"] == ["ifop-sameday", "ifop-1"]
    # the helper itself: strictly before the call's day
    import polls as pl
    ps = tb.load_polls(nsppolls(os.path.join(tempfile.mkdtemp(), "p.json"), POLLS + [same_day]))
    target = next(p for p in ps if p.id == "ifop-2")
    assert [p.id for p in tr.momentum_pair(ps, target, date(2022, 3, 28))] == ["ifop-1", "ifop-0"]
    assert [p.id for p in tr.momentum_pair(ps, target, date(2022, 3, 29))] == ["ifop-sameday", "ifop-1"]
    assert pl.known_on(next(p for p in ps if p.id == "ifop-sameday")) == date(2022, 3, 28)


def test_weeks_count_only_if_a_call_was_scored():
    # every candidate abstains (too few commenters taking a side), though both weeks have target polls
    rep, out = run(collection(plan={c: [(3, 2), (4, 1), (5, 2)] for c in PLAN}))
    s = rep["summary"]
    assert [e["status"] for e in rep["predictions"]] == ["scored", "scored"]       # targets existed
    assert s["scored"] == 0 and s["insufficient"] == s["candidate_weeks"] == 24 and s["abstention_rate"] == 1.0
    assert s["weeks_scored"] == 0 and s["bootstrap_over_weeks"]["weeks"] == 0
    assert s["hit_rate"] == {"rule": None, "stable": None, "momentum": None} and s["beats_baseline"] is None
    md = tb.summary_markdown(rep)
    assert "prediction weeks with at least one scored call: 0 of 2" in md and "calls scored: 0;" in md
    # the workflow writes exactly this, through the CLI
    import contextlib
    import io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert tb.main(["summary", "--report", out]) == 0
    assert buf.getvalue() == md
    # a collection gap in the week of 28 March leaves one of the two weeks scored
    doc = collection()
    doc["truncated_videos"] = [next(v["id"] for v in doc["videos"] if v["id"].startswith("v2"))]
    rep, _ = run(doc)
    assert rep["summary"]["weeks_scored"] == 1 and "1 of 2" in tb.summary_markdown(rep)


def test_the_cutoff_guard_applies_at_each_prediction_time():
    doc = collection()
    # a week-of-21-March comment edited on 30 March: after P1, before P2
    c = next(x for x in doc["comments"] if x["videoId"].startswith("v1"))
    c["updatedAt"] = _iso(datetime(2022, 3, 30, 9, tzinfo=UTC))
    rep, _ = run(doc)
    e1, _ = _rows(rep, P1)
    e2, _ = _rows(rep, P2)
    assert e1["edited_after_prediction"] == 1 and e2["edited_after_prediction"] == 0
    # comments posted after a prediction time never feed it
    assert e1["comments"] < e2["comments"]


def test_insufficient_data_is_excluded_from_scoring_and_counted():
    rep, _ = run()
    s = rep["summary"]
    for P in PREDS:
        e, r = _rows(rep, P)
        assert r["Fabien Roussel"]["call"] == "insufficient" and not r["Fabien Roussel"]["scored"]
        assert r["Fabien Roussel"]["hit"] is None and r["Fabien Roussel"]["stable_hit"] is None
    # like the live weekly totals, every 2022 roster candidate has a line each week (zeros included):
    # the eight without comments abstain too. 2 weeks × 12 candidates; 3 called per week.
    assert s["candidate_weeks"] == 24 and s["insufficient"] == 18 and s["abstention_rate"] == 0.75
    assert s["scored"] == 6 and s["scored"] + s["insufficient"] + s["not_in_target_poll"] == s["candidate_weeks"]


def test_baselines_are_scored_on_exactly_the_same_pairs():
    rep, _ = run()
    s = rep["summary"]
    totals = {k: sum(sum(v.values()) for v in m.values()) for k, m in s["confusion"].items()}
    assert totals == {"rule": s["scored"], "stable": s["scored"], "momentum": s["scored"]}
    scored = [(e["made_at"], r["candidate"]) for e in rep["predictions"] for r in e["rows"] if r["scored"]]
    assert len(scored) == s["scored"] == len(set(scored))
    for e in rep["predictions"]:
        for r in e["rows"]:
            if r["scored"]:
                assert r["hit"] is not None and r["stable_hit"] is not None and r["momentum_hit"] is not None
    # a pair without a published earlier move has no momentum call: it's a miss, not dropped
    rows = [r for e in rep["predictions"] for r in e["rows"] if r["scored"] and r["momentum_call"] is None]
    assert all(r["momentum_hit"] is False for r in rows)
    for k in ("rule", "stable", "momentum"):
        n_hit = sum(m[a] for p, m in s["confusion"][k].items() for a in m if p == a)
        assert round(n_hit / s["scored"], 3) == s["hit_rate"][k]


def test_thresholds_come_only_from_trend_rule_md():
    rule = trend_rule.load()
    assert tr.RULE == rule and th.PRIOR_STRENGTH == rule["prior_strength"] and th.PRIOR_SHARE == rule["prior_share"]
    # no threshold is written in the code
    for f in ("trends.py", "trend_history.py", "trend_backtest.py"):
        src = (ROOT / f).read_text(encoding="utf-8")
        assert not re.search(r'"(tau_youtube|tau_poll|min_expressed|prior_strength|prior_share)"\s*:\s*[\d.]', src), f
        assert not re.search(r"PRIOR_(STRENGTH|SHARE)\s*=\s*[\d.]", src), f
    # the prose of TREND_RULE.md states the same values as its block
    md = (ROOT / "TREND_RULE.md").read_text(encoding="utf-8")
    assert f"Δ ≥ +{rule['tau_youtube']:.2f}" in md and f"Δ ≤ −{rule['tau_youtube']:.2f}" in md
    assert f"fewer than **{rule['min_expressed']}** commenters" in md
    assert f"Δ ≥ +{rule['tau_poll']:.1f} point" in md and f"strength **{rule['prior_strength']:g}** at **{rule['prior_share']:g}**" in md
    # changing the file changes the replay: with a huge threshold, every sufficient call is stable
    d = tempfile.mkdtemp()
    alt = os.path.join(d, "TREND_RULE.md")
    Path(alt).write_text(md.replace('"tau_youtube": 0.03', '"tau_youtube": 0.9').replace('"version": "trend-rule-v1"',
                                                                                         '"version": "trend-rule-test"'), encoding="utf-8")
    rep, _ = run(rule_path=alt)
    assert rep["rule"]["tau_youtube"] == 0.9 and rep["rule"]["version"] == "trend-rule-test"
    calls = {r["call"] for e in rep["predictions"] for r in e["rows"]}
    assert calls <= {"stable", "insufficient"}
    # a missing or duplicated block is refused
    Path(alt).write_text("no block here\n", encoding="utf-8")
    try:
        trend_rule.load(alt)
        raise AssertionError("expected ValueError")
    except ValueError:
        pass


def test_incomplete_weeks_give_no_call():
    rep, _ = run(collection(channels_missing=["@LCI"]))
    assert {e["status"] for e in rep["predictions"]} == {"no_call"}
    assert rep["summary"]["scored"] == 0 and rep["summary"]["hit_rate"] == {"rule": None, "stable": None, "momentum": None}
    assert rep["summary"]["beats_baseline"] is None
    # a comment walk cut by the page cap is a gap only for the weeks it didn't reach back to
    def truncated(prefix):
        doc = collection()
        vid = next(v["id"] for v in doc["videos"] if v["id"].startswith(prefix))
        doc["truncated_videos"] = [vid]                  # its oldest comment is a day after its week's Monday
        return doc
    rep, _ = run(truncated("v2"))                         # week of 28 March: only the 4 April call
    assert [e["status"] for e in rep["predictions"]] == ["scored", "no_call"]
    assert rep["predictions"][1]["coverage"]["2022-03-28"] == "incomplete"
    rep, _ = run(truncated("v0"))                         # week of 14 March: only the 28 March call
    assert [e["status"] for e in rep["predictions"]] == ["no_call", "scored"]


def test_bootstrap_resamples_whole_weeks():
    w1 = [{"hit": True, "stable_hit": False, "momentum_hit": False}] * 3
    w2 = [{"hit": False, "stable_hit": True, "momentum_hit": False}] * 3
    b = tb.bootstrap([w1, w2], draws=500)
    assert b["weeks"] == 2 and b["draws"] == 500
    lo, hi = b["ci90"]["rule"]
    assert lo == 0.0 and hi == 1.0                                    # both weeks drawn twice happen
    assert b["ci90"]["rule_minus_stable"][0] == -1.0 and b["ci90"]["rule_minus_stable"][1] == 1.0
    assert tb.bootstrap([w1, w2], draws=500) == b                     # seeded
    assert tb.bootstrap([[], []])["weeks"] == 0
    rep, _ = run()
    assert rep["summary"]["bootstrap_over_weeks"]["weeks"] == 2


def test_report_holds_aggregates_only():
    rep, out = run()
    raw = open(out, encoding="utf-8").read()
    for leak in ("UCauthor", "commentId", "présidente", "honte", "videoId", "\"author\"", "\"text\""):
        assert leak not in raw, leak
    assert not re.search(r'"v[012][A-Z]', raw)                        # no video ids
    s = rep["summary"]
    assert set(s) >= {"hit_rate", "confusion", "abstention_rate", "bootstrap_over_weeks", "beats_baseline", "scored"}
    assert rep["rule"] == trend_rule.load() and rep["polls"]["records"] == len(POLLS)


def test_cli_evaluate():
    d = tempfile.mkdtemp()
    cp = os.path.join(d, "c.json")
    json.dump(collection(), open(cp, "w", encoding="utf-8"))
    out = os.path.join(d, "r.json")
    assert tb.main(["evaluate", "--collection", cp, "--out", out, "--polls", nsppolls(os.path.join(d, "p.json"), POLLS)]) == 0
    assert json.load(open(out, encoding="utf-8"))["summary"]["scored"] == 6


def test_collect_against_a_fake_api():
    """The collection step against an in-process fake of the Data API, with 2022 dates."""
    import contextlib
    import io
    import run_ranker as rr
    at = lambda y, m, d, h=12: _iso(datetime(y, m, d, h, tzinfo=UTC))
    uploads = [("new", at(2022, 4, 20)), ("pec", at(2022, 3, 16)), ("zem", at(2022, 3, 23)), ("meteo", at(2022, 3, 24)),
               ("early", at(2022, 3, 8)), ("old", at(2022, 3, 1))]
    titles = {"new": "Après le premier tour", "pec": "Pécresse en meeting", "zem": "Zemmour à Paris",
              "meteo": "Météo du jour", "early": "Pécresse à Lyon", "old": "Pécresse en février"}
    thread = lambda vid, i, t: {"id": f"{vid}-{i}", "snippet": {"topLevelComment": {"snippet": {
        "textOriginal": "Pécresse présidente" if vid != "zem" else "Zemmour est nul", "authorChannelId": {"value": f"a{i}"},
        "publishedAt": t, "updatedAt": t, "likeCount": 0}}}}
    comments = {"pec": [at(2022, 4, 9), at(2022, 3, 20), at(2022, 3, 15), at(2022, 3, 13)],     # newest first
                "zem": [at(2022, 3, 25), at(2022, 3, 24)], "early": [at(2022, 3, 14, 9), at(2022, 3, 9)]}
    seen = []

    def fake_get(endpoint, **q):
        seen.append((endpoint, q))
        if endpoint == "channels":
            return {"items": [{"snippet": {"title": "franceinfo", "country": "FR"},
                               "contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}]} if q.get("forHandle") == "franceinfo" else {"items": []}
        if endpoint == "playlistItems":
            return {"items": [{"contentDetails": {"videoId": v, "videoPublishedAt": t}} for v, t in uploads]}
        if endpoint == "videos":
            return {"items": [{"id": v, "snippet": {"title": titles[v], "channelTitle": "franceinfo", "channelId": "UCfi",
                                                    "publishedAt": dict(uploads)[v], "description": "", "tags": []},
                               "statistics": {}} for v in q["id"].split(",")]}
        if endpoint == "commentThreads":
            return {"items": [thread(q["videoId"], i, t) for i, t in enumerate(comments.get(q["videoId"], []))]}
        raise AssertionError(endpoint)
    saved = rr.get
    rr.get = fake_get
    try:
        d = tempfile.mkdtemp()
        out = os.path.join(d, "c.json")
        with contextlib.redirect_stderr(io.StringIO()):
            doc = tb.collect(out, channels=["@franceinfo", "@LCI"], max_comment_pages=5)
    finally:
        rr.get = saved
    assert doc["channels_missing"] == ["@LCI"] and doc["channels_capped"] == []
    # videos from 7 March (the first week's lookback) to the cutoff; comments from 14 March to the cutoff
    assert sorted(v["id"] for v in doc["videos"]) == ["early", "meteo", "pec", "zem"]
    assert {c["videoId"] for c in doc["comments"]} == {"pec", "zem", "early"}
    times = sorted(c["publishedAt"] for c in doc["comments"])
    assert times[0] >= _iso(FIRST) and times[-1] < _iso(CUTOFF)
    assert len(doc["comments"]) == 5                                  # 13 March, 9 March and 9 April are out
    calls = [q for e, q in seen if e == "commentThreads"]
    assert {q["videoId"] for q in calls} == {"pec", "zem", "early"}      # only videos about a candidate
    assert all(q["order"] == "time" for q in calls)
    assert json.load(open(out, encoding="utf-8"))["first_week"] == FIRST.isoformat()


def test_workflow_is_manual_and_keeps_only_the_report():
    wf = (ROOT / ".github" / "workflows" / "trend-backtest.yml").read_text(encoding="utf-8")
    on = wf.split("on:", 1)[1].split("permissions:", 1)[0]
    assert "workflow_dispatch" in on and "schedule" not in on and "push" not in on and "workflow_run" not in on
    assert "permissions:\n  contents: read\n" in wf and "git push" not in wf and "wrangler" not in wf
    assert '"$RUNNER_TEMP/trend2022-collection.json"' in wf                    # raw data stays on the runner
    uploads = re.findall(r"uses: actions/upload-artifact@v4\n\s+with:\n((?:\s+\S.*\n)+)", wf)
    assert len(uploads) == 1 and "path: backtests/trend2022.json" in uploads[0]
    assert f"retention-days: {th.KEEP_DAYS}" in uploads[0]
    assert 'python trend_backtest.py summary --report backtests/trend2022.json >> "$GITHUB_STEP_SUMMARY"' in wf
    assert "secrets.YOUTUBE_API_KEY" in wf.split("Replay the rule", 1)[0]         # only the collection uses the key
    assert "YOUTUBE_API_KEY" not in wf.split("Replay the rule", 1)[1]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("all trend backtest tests passed")
