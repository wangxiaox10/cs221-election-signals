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
    kw.setdefault("collection", {})                           # a verified collection with no gaps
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
    lines = _totals(labels, vids, as_of=mon + timedelta(days=20), window_start=mon - timedelta(days=2),
                    weeks=[th.week_start(mon)])
    assert _line(lines, "2026-11-30")["coverage"] == "partial" and "fenêtre" in _line(lines, "2026-11-30")["partial_reason"]
    lines = _totals(labels, vids, as_of=mon + timedelta(days=20), window_start=mon - timedelta(days=14))
    assert _line(lines, "2026-11-30")["coverage"] == "complete" and _line(lines, "2026-11-30")["partial_reason"] is None
    assert _line(lines, "2026-11-30")["gaps"] == []
    # without a collection report the same ended week is only dates_only: its gaps are unknown
    lines = _totals(labels, vids, as_of=mon + timedelta(days=20), window_start=mon - timedelta(days=14), collection=None)
    assert _line(lines, "2026-11-30")["coverage"] == "dates_only" and _line(lines, "2026-11-30")["gaps"] is None


def test_collection_gaps_make_an_ended_week_incomplete():
    mon = datetime(2026, 11, 30, 12, tzinfo=UTC)
    vids = [_video("v1", mon), _video("v0", mon - timedelta(days=8))]          # v0 serves only the week before
    labels = [_label("v1", "a", mon)]
    kw = dict(as_of=mon + timedelta(days=20), window_start=mon - timedelta(days=30))
    for report, gap in (({"channels_missing": ["@bfmtv"]}, "channels_missing"),
                        ({"channels_capped": ["franceinfo"]}, "channels_capped")):
        lp = _line(_totals(labels, vids, collection=report, **kw), "2026-11-30")
        assert lp["coverage"] == "incomplete" and lp["gaps"] == [gap] and lp["support"] == 1
    # a truncated walk is a gap only for the weeks it didn't reach back to
    reached = _iso(mon + timedelta(days=2))                   # v1's walk stopped on Wednesday of its own week
    lines = _totals(labels, vids, collection={"truncated": {"v1": reached}}, **kw)
    assert _line(lines, "2026-11-30")["coverage"] == "incomplete" and _line(lines, "2026-11-30")["gaps"] == ["videos_truncated"]
    assert _line(lines, "2026-11-30")["collection"]["videos_truncated"] == 1
    lines = _totals(labels, vids, collection={"truncated": {"v1": _iso(mon - timedelta(days=1))}}, **kw)
    assert _line(lines, "2026-11-30")["coverage"] == "complete"            # reached past Monday: fine
    lines = _totals(labels, vids, collection={"truncated": {"v0": _iso(mon - timedelta(days=3))}}, **kw)
    assert _line(lines, "2026-11-23")["coverage"] == "incomplete"           # v0 stopped after the 23rd's Monday
    assert _line(lines, "2026-11-30")["coverage"] == "complete"             # v0 doesn't serve the 30th
    lines = _totals(labels, vids, collection={"truncated": {"v1": None}}, **kw)   # walk returned nothing
    assert _line(lines, "2026-11-30")["gaps"] == ["videos_truncated"]


def test_verified_empty_weeks_are_distinct_from_unavailable_ones():
    mon = datetime(2026, 11, 30, 12, tzinfo=UTC)
    kw = dict(as_of=mon + timedelta(days=20), window_start=mon - timedelta(days=14))
    # no eligible label at all: every week in the window still gets zero lines, marked complete
    lines = _totals([], [_video("v1", mon)], **kw)
    weeks = sorted({l["week_start"] for l in lines})
    assert weeks == ["2026-11-30", "2026-12-07", "2026-12-14"]          # from the first fully covered week
    assert len(lines) == len(weeks) * len(NAMES) and all(l["commenters"] == 0 for l in lines)
    assert {l["coverage"] for l in lines if l["week_start"] != "2026-12-14"} == {"complete"}   # verified zeros
    assert _line(lines, "2026-12-14")["coverage"] == "partial"                 # still running at as_of
    # the same empty weeks after a collection with a gap are not verified zeros
    lines = _totals([], [_video("v1", mon)], collection={"channels_missing": ["@bfmtv"]}, **kw)
    assert _line(lines, "2026-11-30")["coverage"] == "incomplete" and _line(lines, "2026-11-30")["commenters"] == 0


def test_complete_weeks_are_frozen_and_the_current_week_is_replaced():
    d = tempfile.mkdtemp()
    path = os.path.join(d, "history", "stance_weekly.jsonl")
    mon = datetime(2026, 11, 30, 12, tzinfo=UTC)
    vids = [_video("v1", mon)]
    doc = {"_candidates": "2027", "_backend": "lexicon", "labels": [_label("v1", "a", mon)]}
    doc2 = dict(doc, labels=doc["labels"] + [_label("v1", "b", mon)])
    win = mon - timedelta(days=30)
    # during the week: partial, and each later run replaces it
    ok = dict(collection={})
    r = th.update(path, doc, vids, as_of=mon + timedelta(hours=1), window_start=win, weeks=[th.week_start(mon)], **ok)
    assert r["added"] == 1 and r["weeks"] == [("2026-11-30", "partial")]
    r = th.update(path, doc2, vids, as_of=mon + timedelta(hours=2), window_start=win, weeks=[th.week_start(mon)], **ok)
    assert r["replaced"] == 1
    lp = lambda: next(l for l in th.read_history(path) if l["candidate"] == "Marine Le Pen")
    assert lp()["support"] == 2 and lp()["coverage"] == "partial"
    wk = dict(weeks=[th.week_start(mon)])
    # after the week, a count from saved files without a collection report is dates_only: not frozen
    r = th.update(path, doc2, vids, as_of=mon + timedelta(days=8), window_start=win, **wk)
    assert r["replaced"] == 1 and lp()["coverage"] == "dates_only"
    # the verified count replaces it, and is then frozen
    r = th.update(path, doc, vids, as_of=mon + timedelta(days=8), window_start=win, **wk, **ok)
    assert r["replaced"] == 1 and lp()["coverage"] == "complete" and lp()["support"] == 1
    frozen = th.read_history(path)
    for later in (doc2, doc):          # neither a fuller recount nor a partial one changes a frozen week
        for as_of, ws in ((mon + timedelta(days=9), win), (mon + timedelta(days=30), mon + timedelta(days=1))):
            r = th.update(path, later, vids, as_of=as_of, window_start=ws, **wk, **ok)
            assert r["frozen"] == 1 and th.read_history(path) == frozen
    assert len(frozen) == len(__import__("stance").roster("2027"))            # one line per candidate
    # another backend is a separate series, side by side
    th.update(path, dict(doc, _backend="nli"), vids, as_of=mon + timedelta(days=8), window_start=win, **wk,
              collection={"channels_missing": ["@bfmtv"]})
    assert {l["backend"] for l in th.read_history(path)} == {"lexicon", "nli"}
    # an incomplete week is kept against another gappy, partial or unverified recount ...
    nli = lambda: [l for l in th.read_history(path) if l["backend"] == "nli"]
    before = nli()
    assert before[0]["coverage"] == "incomplete"
    for recount in (dict(collection={"channels_capped": ["franceinfo"]}), dict(collection=None)):
        r = th.update(path, dict(doc2, _backend="nli"), vids, as_of=mon + timedelta(days=9), window_start=win,
                      **wk, **recount)
        assert r["kept_incomplete"] == 1 and nli() == before
    # ... but a gap-free recount replaces it, and that complete week is then frozen
    r = th.update(path, dict(doc2, _backend="nli"), vids, as_of=mon + timedelta(days=9), window_start=win, **wk, **ok)
    assert r["replaced"] == 1 and {l["coverage"] for l in nli()} == {"complete"}
    assert next(l for l in nli() if l["candidate"] == "Marine Le Pen")["support"] == 2
    repaired = nli()
    r = th.update(path, dict(doc, _backend="nli"), vids, as_of=mon + timedelta(days=10), window_start=win, **wk, **ok)
    assert r["frozen"] == 1 and nli() == repaired
    assert not [f for f in os.listdir(os.path.dirname(path)) if f.endswith(".tmp")]   # atomic write left nothing


def test_lines_expire_within_30_days_of_collection():
    assert th.KEEP_DAYS == 28 and th.KEEP_DAYS + th.ARTIFACT_DAYS <= th.RETENTION_DAYS == 30
    d = tempfile.mkdtemp()
    path = os.path.join(d, "h.jsonl")
    mon = datetime(2026, 11, 2, 12, tzinfo=UTC)
    vids = [_video("v1", mon)]
    doc = {"_candidates": "2027", "_backend": "lexicon", "labels": [_label("v1", "a", mon)]}
    first = mon + timedelta(days=7)                          # Monday after: the week is collected and frozen
    th.update(path, doc, vids, as_of=first, window_start=mon - timedelta(days=8), weeks=[th.week_start(mon)],
              collection={})
    assert {l["coverage"] for l in th.read_history(path)} == {"complete"}
    # a run just under KEEP_DAYS later keeps it (and it stays frozen) ...
    r = th.update(path, doc, vids, as_of=first + timedelta(days=th.KEEP_DAYS, seconds=-1),
                  window_start=first, weeks=[], collection={})
    assert r["expired"] == 0 and th.read_history(path)
    # ... the run at KEEP_DAYS drops it, so with the artifact's lifetime no copy reaches 30 days
    r = th.update(path, doc, vids, as_of=first + timedelta(days=th.KEEP_DAYS), window_start=first, weeks=[],
                  collection={})
    assert r["expired"] == len(NAMES_2027()) and th.read_history(path) == []
    # an expired week can be collected afresh (a refresh, which the terms allow) instead of staying frozen
    hist = [{"week_start": "2026-11-23", "coverage": "complete", "roster": "2027", "backend": "lexicon",
             "method": th.METHOD, "collection": {"as_of": "2026-11-30T05:00:00Z"}}]
    later = datetime(2026, 12, 29, 9, tzinfo=UTC)
    assert th.prune(hist, later)[0] == []
    assert th.prune(hist, datetime(2026, 12, 28, 4, 59, tzinfo=UTC))[0] == hist   # 4 weeks minus a minute
    assert th.prune(hist, datetime(2026, 12, 28, 5, 0, tzinfo=UTC))[0] == []      # exactly 4 weeks: removed
    assert th.prune([{"week_start": "x"}], later) == ([], 1)                    # unknown collection time: dropped


def NAMES_2027():
    return __import__("stance").roster("2027")


def test_which_weeks_a_run_collects():
    as_of = datetime(2026, 12, 3, 9, tzinfo=UTC)                            # a Thursday
    pick = lambda hist, back=None: [w.date().isoformat() for w in th.weeks_to_collect(hist, as_of, back, "2027", "lexicon")]
    frozen = lambda *weeks, cov="complete": [{"week_start": w, "coverage": cov, "roster": "2027",
                                              "backend": "lexicon", "method": th.METHOD} for w in weeks]
    assert pick([]) == ["2026-11-23", "2026-11-30"]                          # first run: last week + this week
    assert pick(frozen("2026-11-23")) == ["2026-11-30"]                      # daily: only this week
    assert pick(frozen("2026-11-02")) == ["2026-11-09", "2026-11-16", "2026-11-23", "2026-11-30"]   # missed runs
    assert pick(frozen("2026-09-07")) == ["2026-11-02", "2026-11-09", "2026-11-16", "2026-11-23", "2026-11-30"]  # capped at 4
    assert pick(frozen("2026-11-16"), back=4) == ["2026-11-02", "2026-11-09", "2026-11-23", "2026-11-30"]  # backfill skips frozen
    assert pick([], back=0) == ["2026-11-30"]
    assert pick(frozen("2026-11-23", cov="incomplete")) == ["2026-11-30"]   # daily: gaps aren't re-paged every day
    # a manual backfill revisits incomplete weeks, even when a newer week is complete
    assert pick(frozen("2026-11-23", cov="incomplete"), back=1) == ["2026-11-23", "2026-11-30"]
    hist = frozen("2026-11-09", cov="incomplete") + frozen("2026-11-16", "2026-11-23")
    assert pick(hist) == ["2026-11-30"]
    assert pick(hist, back=3) == ["2026-11-09", "2026-11-30"]
    assert pick(frozen("2026-11-23", cov="dates_only")) == ["2026-11-23", "2026-11-30"]   # unverified: collected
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
    assert "2026-11-30 (dates_only)" in err.getvalue() and th.read_history(hp)   # no collection report
    rp = os.path.join(d, "collection.json")
    json.dump({"channels_missing": [], "channels_capped": [], "truncated": {}}, open(rp, "w"))
    err = io.StringIO()
    with redirect_stderr(err):
        assert th.main(["update", "--labels", lp, "--videos", vp, "--history", hp, "--collection", rp,
                        "--as-of", "2026-12-10T00:00:00Z", "--window-start", "2026-11-01T00:00:00Z"]) == 0
    assert "2026-11-30 (complete)" in err.getvalue()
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
        # the fake API knows only franceinfo: the other channels are gaps, so the week is incomplete
        gap_hist = os.path.join(d, "gaps.jsonl")
        with redirect_stderr(io.StringIO()): r = th.collect(gap_hist, weeks_back=1, as_of=monday, log=quiet)
        gl = next(l for l in th.read_history(gap_hist) if l["candidate"] == "Marine Le Pen" and l["week_start"] == this_week)
        assert gl["coverage"] == "incomplete" and gl["gaps"] == ["channels_missing"]
        assert "@franceinfo" not in gl["collection"]["channels_missing"] and gl["collection"]["channels_missing"]
        saved_channels, rr.CHANNELS = rr.CHANNELS, {h: e for h, e in rr.CHANNELS.items() if "franceinfo" in h}
        try:
            with redirect_stderr(io.StringIO()): r = th.collect(hist, as_of=monday, log=quiet)
            # the reviewer's case: a daily run leaves the incomplete week alone, a gap-free backfill repairs it
            with redirect_stderr(io.StringIO()): d1 = th.collect(gap_hist, as_of=monday + timedelta(hours=1), log=quiet)
            assert this_week not in [w for w, _ in d1["weeks"]]
            with redirect_stderr(io.StringIO()): b1 = th.collect(gap_hist, weeks_back=1, as_of=monday + timedelta(hours=2), log=quiet)
            assert b1["weeks"][0] == (this_week, "complete") and b1["replaced"] >= 1
            fixed = next(l for l in th.read_history(gap_hist) if l["candidate"] == "Marine Le Pen" and l["week_start"] == this_week)
            assert fixed["coverage"] == "complete" and fixed["gaps"] == [] and fixed["commenters"] == 2
        finally:
            rr.CHANNELS = saved_channels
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


def test_daily_workflow_keeps_the_history_only_as_a_short_lived_artifact():
    from pathlib import Path
    root = Path(th.__file__).resolve().parent
    wf = (root / ".github" / "workflows" / "trends.yml").read_text(encoding="utf-8")
    assert re.search(r'cron: "\d+ \d+ \* \* \*"', wf)                       # daily
    assert "workflow_dispatch" in wf and "--weeks" in wf                      # manual backfill
    assert "permissions:\n  contents: read\n  actions: read" in wf             # never pushes
    assert "git push" not in wf and "git commit" not in wf and "contents: write" not in wf
    assert "name=stance-history" in wf and "--name stance-history" in wf    # restores the previous run's file
    assert "python trend_history.py collect" in wf
    uploads = re.findall(r"uses: actions/upload-artifact@v4\n\s+with:\n((?:\s+\S.*\n)+)", wf)
    assert len(uploads) == 1                                                  # nothing else leaves the runner
    assert "name: stance-history" in uploads[0] and re.search(r"path: (\|\n\s+)?history/stance_weekly\.jsonl", uploads[0])
    assert f"retention-days: {th.ARTIFACT_DAYS}" in uploads[0]
    assert "history/" in (root / ".gitignore").read_text(encoding="utf-8").split()


if __name__ == "__main__":
    test_week_boundaries_follow_paris_time_and_dst()
    test_one_stance_per_commenter_per_week_and_explicit_zeros()
    test_shrinkage_uses_a_fixed_prior()
    test_video_lookback_and_partial_weeks()
    test_collection_gaps_make_an_ended_week_incomplete()
    test_verified_empty_weeks_are_distinct_from_unavailable_ones()
    test_complete_weeks_are_frozen_and_the_current_week_is_replaced()
    test_lines_expire_within_30_days_of_collection()
    test_which_weeks_a_run_collects()
    test_comment_paging_stops_at_the_earliest_week()
    test_history_holds_no_personal_data()
    test_cli_update_and_collect_end_to_end()
    test_daily_workflow_keeps_the_history_only_as_a_short_lived_artifact()
    print("all trend history tests passed")
