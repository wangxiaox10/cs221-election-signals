"""Tests for trend_history.py (#32): weekly stance totals kept after the comments are deleted."""
import json
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone

import trend_history as th

UTC = timezone.utc
NAMES = ["Marine Le Pen", "Jean-Luc Mélenchon", "Éric Zemmour"]


def _iso(t):
    return t.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _video(vid, t, channel="ch"):
    return {"id": vid, "snippet": {"title": "x", "channelTitle": channel, "publishedAt": _iso(t)}}


def _label(vid, author, t, target="Marine Le Pen", label="support"):
    return {"videoId": vid, "author": author, "publishedAt": _iso(t), "target": target, "label": label}


def _totals(labels, videos, as_of, window_start, **kw):
    return th.weekly_totals(labels, videos, NAMES, as_of=as_of, window_start=window_start, roster="2027",
                            backend="lexicon", computed_at=datetime(2026, 1, 1, tzinfo=UTC), **kw)


def _line(lines, week, cand="Marine Le Pen"):
    return next(l for l in lines if l["week_start"] == week and l["candidate"] == cand)


def test_week_boundaries_follow_paris_time_and_dst():
    # Monday 30 Nov 2026 00:00 Paris = Sunday 29 Nov 23:00 UTC
    assert th.week_start(datetime(2026, 11, 29, 22, 59, tzinfo=UTC)).date().isoformat() == "2026-11-23"
    assert th.week_start(datetime(2026, 11, 29, 23, 0, tzinfo=UTC)).date().isoformat() == "2026-11-30"
    # the week holding the March 2027 clock change (Sun 28 Mar) is 167 hours long, October's is 169
    spring = th.week_start(datetime(2027, 3, 24, tzinfo=UTC))
    hours = lambda ws: (th.week_end(ws).astimezone(UTC) - ws.astimezone(UTC)) / timedelta(hours=1)
    assert hours(spring) == 167
    autumn = th.week_start(datetime(2026, 10, 21, tzinfo=UTC))
    assert hours(autumn) == 169
    # the end of a week is the start of the next, in Paris time
    assert th.week_end(spring).astimezone(th.PARIS).hour == 0 and th.week_end(spring).weekday() == 0


def test_one_stance_per_commenter_per_week_and_explicit_zeros():
    mon = datetime(2026, 11, 30, 12, tzinfo=UTC)
    vids = [_video("v1", mon), _video("v2", mon, "other")]
    labels = [_label("v1", "a", mon), _label("v1", "a", mon + timedelta(hours=1)),     # a: support ×2
              _label("v2", "a", mon, label="oppose"),                                  # a: 2 vs 1 → support
              _label("v1", "b", mon, label="oppose"), _label("v1", "b", mon, label="support"),   # tie → neutral
              _label("v1", "c", mon, label="oppose"),
              _label("v1", "a", mon + timedelta(days=7)),                              # next week: a again
              _label("v1", "z", mon, target="Unknown")]                               # not on the roster
    lines = _totals(labels, vids, as_of=mon + timedelta(days=30), window_start=mon - timedelta(days=30))
    le_pen = _line(lines, "2026-11-30")
    assert (le_pen["support"], le_pen["oppose"], le_pen["neutral"], le_pen["commenters"]) == (1, 1, 1, 3)
    assert le_pen["comments"] == 6 and le_pen["videos"] == 2 and le_pen["channels"] == 2
    assert le_pen["support_share_raw"] == 0.5
    # every roster candidate gets a line, zeros included
    assert {l["candidate"] for l in lines if l["week_start"] == "2026-11-30"} == set(NAMES)
    z = _line(lines, "2026-11-30", "Éric Zemmour")
    assert z["commenters"] == 0 and z["support_share_raw"] is None and z["support_share_shrunk"] == z["prior"]["p0"]
    # the next week counts a's comment on the week-old video (within the 7-day lookback)
    assert _line(lines, "2026-12-07")["support"] == 1


def test_shrinkage_uses_a_fixed_prior():
    mon = datetime(2026, 11, 30, 12, tzinfo=UTC)
    vids = [_video("v1", mon)]
    base = [_label("v1", f"s{i}", mon) for i in range(3)]
    crowd = [_label("v1", f"o{i}", mon, target="Jean-Luc Mélenchon", label="oppose") for i in range(200)]
    kw = dict(as_of=mon + timedelta(days=30), window_start=mon - timedelta(days=30))
    alone, with_crowd = _line(_totals(base, vids, **kw), "2026-11-30"), _line(_totals(base + crowd, vids, **kw), "2026-11-30")
    # Le Pen's share doesn't move when other candidates' commenters change
    assert alone["support_share_shrunk"] == with_crowd["support_share_shrunk"]
    assert alone["prior"] == {"strength": 20.0, "p0": 0.5}
    assert abs(alone["support_share_shrunk"] - (3 + 10) / (3 + 20)) < 1e-4
    lo, hi = alone["interval90"]
    assert lo < alone["support_share_shrunk"] < hi and hi - lo > 0.1
    assert _totals(base, vids, **kw) == _totals(base, vids, **kw)            # deterministic


def test_video_lookback_and_partial_weeks():
    mon = datetime(2026, 11, 30, 12, tzinfo=UTC)
    vids = [_video("new", mon), _video("lastweek", mon - timedelta(days=6)), _video("old", mon - timedelta(days=20))]
    labels = [_label("new", "a", mon), _label("lastweek", "b", mon), _label("old", "c", mon),   # old video: excluded
              _label("new", "late", mon + timedelta(days=3))]
    as_of = mon + timedelta(days=3, hours=2)                  # Thursday: the week is still running
    lines = _totals(labels + [_label("new", "future", as_of + timedelta(hours=1))], vids,
                    as_of=as_of, window_start=mon - timedelta(days=30))
    lp = _line(lines, "2026-11-30")
    assert lp["commenters"] == 3 and lp["coverage"] == "partial" and "en cours" in lp["partial_reason"]
    # an ended week whose 7-day video lookback starts before the collection window is partial too
    lines = _totals(labels, vids, as_of=mon + timedelta(days=20), window_start=mon - timedelta(days=2))
    assert _line(lines, "2026-11-30")["coverage"] == "partial" and "fenêtre" in _line(lines, "2026-11-30")["partial_reason"]
    lines = _totals(labels, vids, as_of=mon + timedelta(days=20), window_start=mon - timedelta(days=14))
    assert _line(lines, "2026-11-30")["coverage"] == "complete" and _line(lines, "2026-11-30")["partial_reason"] is None


def test_complete_weeks_are_frozen_and_the_current_week_is_replaced():
    d = tempfile.mkdtemp()
    path = os.path.join(d, "history", "stance_weekly.jsonl")
    mon = datetime(2026, 11, 30, 12, tzinfo=UTC)
    vids = [_video("v1", mon)]
    doc = {"_candidates": "2027", "_backend": "lexicon", "labels": [_label("v1", "a", mon)]}
    doc2 = dict(doc, labels=doc["labels"] + [_label("v1", "b", mon)])
    win = mon - timedelta(days=30)
    # during the week: partial, and each later run replaces it
    r = th.update(path, doc, vids, as_of=mon + timedelta(hours=1), window_start=win)
    assert r["added"] == 1 and r["weeks"] == [("2026-11-30", "partial")]
    r = th.update(path, doc2, vids, as_of=mon + timedelta(hours=2), window_start=win)
    assert r["replaced"] == 1
    lp = lambda: next(l for l in th.read_history(path) if l["candidate"] == "Marine Le Pen")
    assert lp()["support"] == 2 and lp()["coverage"] == "partial"
    # after the week: the complete count replaces the partial one, and is then frozen
    r = th.update(path, doc, vids, as_of=mon + timedelta(days=8), window_start=win)
    assert r["replaced"] == 1 and lp()["coverage"] == "complete" and lp()["support"] == 1
    frozen = th.read_history(path)
    for later in (doc2, doc):          # neither a fuller recount nor a partial one changes a frozen week
        for as_of, ws in ((mon + timedelta(days=9), win), (mon + timedelta(days=30), mon + timedelta(days=1))):
            r = th.update(path, later, vids, as_of=as_of, window_start=ws)
            assert r["frozen"] == 1 and th.read_history(path) == frozen
    assert len(frozen) == len(__import__("stance").roster("2027"))            # one line per candidate
    # another backend is a separate series, side by side
    th.update(path, dict(doc, _backend="nli"), vids, as_of=mon + timedelta(days=8), window_start=win)
    assert {l["backend"] for l in th.read_history(path)} == {"lexicon", "nli"}
    assert not [f for f in os.listdir(os.path.dirname(path)) if f.endswith(".tmp")]   # atomic write left nothing


def test_which_weeks_a_run_collects():
    as_of = datetime(2026, 12, 3, 9, tzinfo=UTC)                            # a Thursday
    pick = lambda hist, back=None: [w.date().isoformat() for w in th.weeks_to_collect(hist, as_of, back, "2027", "lexicon")]
    frozen = lambda *weeks: [{"week_start": w, "coverage": "complete", "roster": "2027", "backend": "lexicon",
                              "method": th.METHOD} for w in weeks]
    assert pick([]) == ["2026-11-23", "2026-11-30"]                          # first run: last week + this week
    assert pick(frozen("2026-11-23")) == ["2026-11-30"]                      # daily: only this week
    assert pick(frozen("2026-11-02")) == ["2026-11-09", "2026-11-16", "2026-11-23", "2026-11-30"]   # missed runs
    assert pick(frozen("2026-09-07")) == ["2026-11-02", "2026-11-09", "2026-11-16", "2026-11-23", "2026-11-30"]  # capped at 4
    assert pick(frozen("2026-11-16"), back=4) == ["2026-11-02", "2026-11-09", "2026-11-23", "2026-11-30"]  # backfill skips frozen
    assert pick([], back=0) == ["2026-11-30"]
    # another backend's frozen weeks don't count
    other = [dict(l, backend="nli") for l in frozen("2026-11-23")]
    assert pick(other) == ["2026-11-23", "2026-11-30"]
    # on Monday morning the week that just ended is collected and the new one starts
    monday = datetime(2026, 12, 7, 5, 30, tzinfo=UTC)
    assert [w.date().isoformat() for w in th.weeks_to_collect(frozen("2026-11-23"), monday, None, "2027", "lexicon")] \
        == ["2026-11-30", "2026-12-07"]


def test_comment_paging_stops_at_the_earliest_week():
    import run_ranker as rr
    import stance as st
    after = datetime(2026, 11, 30, tzinfo=UTC)
    def c(i, t):
        return {"id": f"c{i}", "snippet": {"topLevelComment": {"snippet": {
            "textOriginal": "x", "authorChannelId": {"value": f"a{i}"}, "publishedAt": _iso(t)}}}}
    pages = {None: {"items": [c(1, after + timedelta(days=2)), c(2, after + timedelta(days=1))], "nextPageToken": "p2"},
             "p2": {"items": [c(3, after + timedelta(hours=1)), {"id": "nd", "snippet": {"topLevelComment": {"snippet": {
                 "textOriginal": "undated"}}}}, c(4, after - timedelta(hours=1))], "nextPageToken": "p3"},
             "p3": {"items": [c(5, after - timedelta(days=1))]}}
    calls = []
    def fake_get(endpoint, **q):
        calls.append(q)
        return pages[q.get("pageToken")]
    saved = rr.get
    rr.get = fake_get
    try:
        got = st.fetch_comments(["v"], max_pages=10, after=after)
        assert [x["commentId"] for x in got] == ["c1", "c2", "c3"]          # older and undated dropped
        assert len(calls) == 2 and all(q["order"] == "time" for q in calls)  # stopped once older comments appeared
        calls.clear()
        truncated = []
        st.fetch_comments(["v"], max_pages=1, after=after, incomplete=truncated)
        assert truncated == ["v"] and len(calls) == 1                        # cap ran out before reaching `after`
    finally:
        rr.get = saved


def test_history_holds_no_personal_data():
    mon = datetime(2026, 11, 30, 12, tzinfo=UTC)
    vids = [_video("vidSECRET1", mon)]
    labels = [_label("vidSECRET1", "UCauthorSECRET", mon)]
    d = tempfile.mkdtemp()
    path = os.path.join(d, "h.jsonl")
    th.update(path, {"_candidates": "2027", "labels": labels}, vids, as_of=mon + timedelta(days=10),
              window_start=mon - timedelta(days=30))
    raw = open(path, encoding="utf-8").read()
    assert "SECRET" not in raw and "author" not in raw and "text" not in raw
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", raw)
    for line in th.read_history(path):
        assert set(line) >= {"week_start", "candidate", "support", "oppose", "neutral", "coverage", "computed_at"}


def test_cli_update_and_collect_end_to_end():
    import io
    from contextlib import redirect_stderr
    import test_pipeline as tp
    d = tempfile.mkdtemp()
    mon = datetime(2026, 11, 30, 12, tzinfo=UTC)
    lp, vp, hp = (os.path.join(d, f) for f in ("labels.json", "videos.json", "h.jsonl"))
    json.dump({"_candidates": "2027", "_backend": "lexicon", "labels": [_label("v1", "a", mon)]}, open(lp, "w"))
    json.dump([_video("v1", mon)], open(vp, "w"))
    err = io.StringIO()
    with redirect_stderr(err):
        assert th.main(["update", "--labels", lp, "--videos", vp, "--history", hp,
                        "--as-of", "2026-12-10T00:00:00Z", "--window-start", "2026-11-01T00:00:00Z"]) == 0
    assert "2026-11-30 (complete)" in err.getvalue() and th.read_history(hp)
    try:                                                      # a timezone-less time is refused
        with redirect_stderr(io.StringIO()):
            th.main(["update", "--labels", lp, "--videos", vp, "--history", hp,
                     "--as-of", "2026-12-10T00:00:00", "--window-start", "2026-11-01T00:00:00Z"])
        raise AssertionError("expected a usage error")
    except SystemExit as e:
        assert e.code == 2
    saved = dict(os.environ)
    os.environ.pop("YOUTUBE_API_KEY", None)
    try:
        with redirect_stderr(io.StringIO()):
            assert th.main(["collect", "--history", os.path.join(d, "x.jsonl")]) == 2   # no key: nothing written
        assert not os.path.exists(os.path.join(d, "x.jsonl"))
        # collect against the local fake YouTube API: two videos about candidates, comments posted "now"
        import run_ranker as rr
        srv, env, seen = tp._fake_api()
        os.environ.update(env)
        saved_api, rr.API = rr.API, env["YOUTUBE_API_BASE"]          # read once at import time
        hist = os.path.join(d, "history", "stance_weekly.jsonl")
        quiet = lambda m: None
        now = datetime.now(UTC)
        with redirect_stderr(io.StringIO()): r = th.collect(hist, weeks_back=0, as_of=now + timedelta(minutes=1), log=quiet)
        this_week = th.week_start(now).date().isoformat()
        assert r["weeks"] == [(this_week, "partial")]
        le_pen = lambda: next(l for l in th.read_history(hist) if l["candidate"] == "Marine Le Pen")
        assert le_pen()["commenters"] == 2 and le_pen()["support"] == 1 and le_pen()["oppose"] == 1
        comment_calls = [q for e, q in seen if e == "commentThreads"]
        assert comment_calls and all(q["order"] == "time" for q in comment_calls)
        assert {q["videoId"] for q in comment_calls} == {"v1", "v2"}           # only videos about a candidate
        # the Monday after: the finished week is frozen, the new week starts
        monday = th.week_end(th.week_start(now)).astimezone(UTC) + timedelta(hours=1)
        with redirect_stderr(io.StringIO()): r = th.collect(hist, as_of=monday, log=quiet)
        assert r["weeks"][0] == (this_week, "complete") and le_pen()["coverage"] == "complete"
        frozen = [l for l in th.read_history(hist) if l["week_start"] == this_week]
        # a later run never touches it again
        with redirect_stderr(io.StringIO()): r = th.collect(hist, as_of=monday + timedelta(days=1), log=quiet)
        assert this_week not in [w for w, _ in r["weeks"]]
        assert [l for l in th.read_history(hist) if l["week_start"] == this_week] == frozen
        srv.shutdown()
        rr.API = saved_api
    finally:
        os.environ.clear()
        os.environ.update(saved)


def test_daily_workflow_commits_only_the_history():
    from pathlib import Path
    wf = (Path(th.__file__).resolve().parent / ".github" / "workflows" / "trends.yml").read_text(encoding="utf-8")
    assert re.search(r'cron: "\d+ \d+ \* \* \*"', wf)                       # daily
    assert "workflow_dispatch" in wf and "--weeks" in wf                      # manual backfill
    assert "permissions:\n  contents: write" in wf
    assert "git add history/stance_weekly.jsonl" in wf and "git add -A" not in wf and "git add ." not in wf
    assert "upload-artifact" not in wf and "runs/" not in wf                  # nothing else leaves the runner
    assert "python trend_history.py collect" in wf


if __name__ == "__main__":
    test_week_boundaries_follow_paris_time_and_dst()
    test_one_stance_per_commenter_per_week_and_explicit_zeros()
    test_shrinkage_uses_a_fixed_prior()
    test_video_lookback_and_partial_weeks()
    test_complete_weeks_are_frozen_and_the_current_week_is_replaced()
    test_which_weeks_a_run_collects()
    test_comment_paging_stops_at_the_earliest_week()
    test_history_holds_no_personal_data()
    test_cli_update_and_collect_end_to_end()
    test_daily_workflow_commits_only_the_history()
    print("all trend history tests passed")
