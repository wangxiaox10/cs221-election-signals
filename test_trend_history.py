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


def test_shrinkage_and_interval():
    mon = datetime(2026, 11, 30, 12, tzinfo=UTC)
    vids = [_video("v1", mon)]
    labels = ([_label("v1", f"s{i}", mon) for i in range(3)]
              + [_label("v1", f"o{i}", mon, target="Jean-Luc Mélenchon", label="oppose") for i in range(3)])
    lines = _totals(labels, vids, as_of=mon + timedelta(days=30), window_start=mon - timedelta(days=30))
    lp = _line(lines, "2026-11-30")
    p0 = lp["prior"]["p0"]
    assert p0 == 0.5                                         # 3 supporters, 3 critics overall
    assert abs(lp["support_share_shrunk"] - (3 + 20 * p0) / (3 + 20)) < 1e-4    # pulled from 1.0 towards p0
    lo, hi = lp["interval90"]
    assert lo < lp["support_share_shrunk"] < hi and hi - lo > 0.1
    assert lines == _totals(labels, vids, as_of=mon + timedelta(days=30), window_start=mon - timedelta(days=30))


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


def test_rerun_replaces_a_week_but_never_downgrades_a_complete_one():
    d = tempfile.mkdtemp()
    path = os.path.join(d, "history", "stance_weekly.jsonl")
    mon = datetime(2026, 11, 30, 12, tzinfo=UTC)
    vids = [_video("v1", mon)]
    doc = {"_candidates": "2027", "_backend": "lexicon", "labels": [_label("v1", "a", mon)]}
    full = dict(as_of=mon + timedelta(days=10), window_start=mon - timedelta(days=30))
    r1 = th.update(path, doc, vids, **full)
    lines1 = th.read_history(path)
    assert r1["added"] == 1 and r1["weeks"] == [("2026-11-30", "complete")]
    assert len(lines1) == len([c for c in __import__("stance").roster("2027")])     # one line per candidate
    # the same week again, with one more commenter: replaced, not duplicated
    doc2 = dict(doc, labels=doc["labels"] + [_label("v1", "b", mon)])
    r2 = th.update(path, doc2, vids, **full)
    lines2 = th.read_history(path)
    assert r2["replaced"] == 1 and len(lines2) == len(lines1)
    assert next(l for l in lines2 if l["candidate"] == "Marine Le Pen")["support"] == 2
    # a later run whose window cuts the week gives a partial count: the complete one stays
    r3 = th.update(path, dict(doc, labels=doc["labels"]), vids, as_of=mon + timedelta(days=30),
                   window_start=mon + timedelta(days=1))
    assert r3["kept_complete"] == 1 and th.read_history(path) == lines2
    # a partial week can be replaced by a complete count later
    p2 = os.path.join(d, "p.jsonl")
    th.update(p2, doc, vids, as_of=mon + timedelta(hours=1), window_start=mon - timedelta(days=30))
    th.update(p2, doc2, vids, **full)
    assert {l["coverage"] for l in th.read_history(p2)} == {"complete"}
    # another backend is a separate series, side by side
    th.update(path, dict(doc, _backend="nli"), vids, **full)
    assert {l["backend"] for l in th.read_history(path)} == {"lexicon", "nli"}
    assert not [f for f in os.listdir(os.path.dirname(path)) if f.endswith(".tmp")]   # atomic write left nothing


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


def test_cli_and_pipeline_hook():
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
    # end to end: pipeline.py --stance --history against the local fake API writes the current week
    srv, env, _ = tp._fake_api()
    caller = tempfile.mkdtemp()
    here = os.getcwd()
    try:
        runs = tp._runs()
        os.chdir(caller)
        code, out = tp._run(["--runs-dir", str(runs), "--stance", "--history", "hist/stance_weekly.jsonl"], env=env)
    finally:
        os.chdir(here)
        srv.shutdown()
    assert code == 0, out
    hist = os.path.join(caller, "hist", "stance_weekly.jsonl")            # relative to the caller
    lines = th.read_history(hist)
    le_pen = [l for l in lines if l["candidate"] == "Marine Le Pen"]
    assert le_pen and le_pen[-1]["commenters"] == 2 and le_pen[-1]["coverage"] == "partial"
    s = json.loads((tp._only_run(runs) / "summary.json").read_text(encoding="utf-8"))
    assert next(x for x in s["run"]["steps"] if x["step"] == "history")["ok"]
    # without a fresh collection the history is left alone
    code, out = tp._run(["--runs-dir", str(runs), "--no-collect", "--stance", "--history", hist],
                        env={"YOUTUBE_API_KEY": "k", "YOUTUBE_API_BASE": "http://127.0.0.1:9/"})
    assert th.read_history(hist) == lines


if __name__ == "__main__":
    test_week_boundaries_follow_paris_time_and_dst()
    test_one_stance_per_commenter_per_week_and_explicit_zeros()
    test_shrinkage_and_interval()
    test_video_lookback_and_partial_weeks()
    test_rerun_replaces_a_week_but_never_downgrades_a_complete_one()
    test_history_holds_no_personal_data()
    test_cli_and_pipeline_hook()
    print("all trend history tests passed")
