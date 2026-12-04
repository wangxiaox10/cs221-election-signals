"""Tests for the Historical Backtests tab and the lookback selector (#24), offline on synthetic data."""
import io
import json
import os
import shutil
import subprocess
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone

import backtest_2022 as bt
import backtest_report as br
import run_ranker
import stance as st
import test_backtest as tb
import test_pipeline as tp

ROOT = os.path.dirname(os.path.abspath(__file__))


def _quiet(fn, *a, **kw):
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        return fn(*a, **kw)


def _iso(t):
    return t.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _comments(videos, cutoff, per_video=3):
    """Pre-cutoff comments that the lexicon labels: support for the video's candidate, plus criticism."""
    out, k = [], 0
    for v in videos:
        name = v["snippet"]["title"].split(" en meeting")[0].split(" : ")[0]
        t = min(datetime.fromisoformat(v["snippet"]["publishedAt"].replace("Z", "+00:00")) + timedelta(hours=1),
                cutoff - timedelta(seconds=1))
        for j in range(per_video):
            k += 1
            text = f"Bravo {name}, excellent" if j % 3 else f"{name} est une catastrophe"
            out.append({"videoId": v["id"], "commentId": f"c{k}", "author": f"a{k % 97}", "text": text,
                        "publishedAt": _iso(t)})
    return out


# --------------------------------------------------------------------------- backtest report

def test_report_scores_the_official_result_for_each_window():
    videos = tb._fixture()
    doc = {"videos": videos, "start": _iso(bt.START), "coverage": [{"channel": "@LCI", "status": "upload_page_cap"}]}
    rep = br.build_report(doc, _comments(videos, bt.CUTOFF))
    assert rep["status"] == "ok" and rep["parameters"]["fit"] is False and list(rep["windows"]) == ["7", "14", "30"]
    names = list(bt.OFFICIAL_2022)
    for w, r in rep["windows"].items():
        assert r["state"] == "complete" and r["cutoff"] == "2022-04-08T22:00:00Z"
        assert r["start"] == _iso(bt.CUTOFF - timedelta(days=int(w)))
        assert set(r["methods"]) == {"uniform", "attention", "attention_stance"}
        assert r["unavailable"] == {m: "aucun sondage antérieur au seuil fourni (--polls)" for m in br.POLL_METHODS}
        for m in r["methods"].values():                      # MAE recomputed from the stored shares
            assert abs(sum(m["shares"].values()) - 100) < 0.01
            mae = sum(abs(m["shares"][n] - bt.OFFICIAL_2022[n]) for n in names) / len(names)
            assert abs(m["mae"] - mae) < 0.01
        assert r["methods"]["uniform"]["spearman"] is None   # a constant prediction has no order
        assert r["official_ranks"]["Emmanuel Macron"] == 1 and r["official_ranks"]["Nathalie Arthaud"] == 12
        eff = r["methods"]["attention_stance"]["stance_effect"]
        assert all(abs(eff[n] - (r["methods"]["attention_stance"]["shares"][n] - r["methods"]["attention"]["shares"][n])) < 0.01
                   for n in names)
        assert r["coverage"]["collection_gaps"] == [{"channel": "@LCI", "status": "upload_page_cap"}]
        assert r["coverage"]["stance_commenters_expressed"] > 0
    # the uniform baseline and the official result don't depend on the window
    assert len({rep["windows"][w]["methods"]["uniform"]["mae"] for w in rep["windows"]}) == 1
    # windows really differ: the 7-day window sees fewer videos
    assert rep["windows"]["7"]["coverage"]["videos"] < rep["windows"]["30"]["coverage"]["videos"]
    json.dumps(rep)                                          # serialisable, aggregates only
    assert "text" not in json.dumps(rep)


def test_report_window_boundaries_and_partial_coverage():
    def vid(i, t, name="Emmanuel Macron"):
        return {"id": f"b{i}", "snippet": {"title": f"{name} en meeting", "channelTitle": "ch", "tags": [],
                                           "description": "", "publishedAt": _iso(t)},
                "statistics": {bt.REACH_FIELD: 10, "preCutoffComplete": True}}
    seven = bt.CUTOFF - timedelta(days=7)
    vids = [vid(1, seven), vid(2, seven - timedelta(seconds=1)), vid(3, bt.CUTOFF), vid(4, bt.CUTOFF - timedelta(seconds=1))]
    rep = br.build_report({"videos": vids, "start": "2022-03-11T00:00:00Z"})     # an older 28-day collection
    w7, w14, w30 = (rep["windows"][k] for k in ("7", "14", "30"))
    assert w7["coverage"]["videos"] == 2                     # [cutoff − 7 d, cutoff): b1 and b4
    assert w14["coverage"]["videos"] == 3                    # b2 joins; b3 (at the cutoff) never counts
    assert w7["state"] == w14["state"] == "complete"
    assert w30["state"] == "partial" and w30["covered_from"] == "2022-03-11T00:00:00Z"
    # one covered candidate: everyone else stays visible with a share of 0
    att = w7["methods"]["attention"]
    assert att["shares"]["Emmanuel Macron"] == 100 and att["shares"]["Marine Le Pen"] == 0
    assert "Marine Le Pen" in w7["coverage"]["candidates_without_videos"]
    assert w7["unavailable"]["attention_stance"] == "commentaires non collectés (stance.py fetch --before)"
    assert set(w7["unavailable"]) == {"attention_stance", *br.POLL_METHODS}


def test_report_missing_inputs_keep_official_and_uniform():
    empty = br.build_report({"videos": [], "start": _iso(bt.START)}, comments=[])
    for r in empty["windows"].values():
        assert r["state"] == "empty" and set(r["methods"]) == {"uniform"}
        assert set(r["unavailable"]) == {"attention", "attention_stance", *br.POLL_METHODS}
        assert r["official"] == bt.OFFICIAL_2022
    missing = br.empty_report()
    assert missing["status"] == "missing" and all(r["state"] == "missing" for r in missing["windows"].values())
    # without YouTube data the polls-only baseline is still reported (it needs no YouTube input)
    for r in missing["windows"].values():
        assert set(r["methods"]) == {"uniform", "polls"} and r["methods"]["polls"]["mae"] > 0
        assert {"combined", "combined_attention", "attention", "attention_stance"} <= set(r["unavailable"])
    assert missing["inputs"]["polls"]["as_of"] == "2022-04-07"
    no_polls = br.empty_report(polls_path=None)
    assert set(no_polls["windows"]["30"]["methods"]) == {"uniform"}
    assert br.load_report(None)["status"] == "missing"
    assert br.load_report("/nonexistent/pres2022.json")["status"] == "missing"
    d = tempfile.mkdtemp()
    bad = os.path.join(d, "bad.json")
    open(bad, "w").write("{not json")
    assert "illisible" in br.load_report(bad)["reason"]
    # comments where nobody takes a side: the combined method is unavailable, attention still scored
    videos = tb._fixture()
    neutral = [dict(c, text="Macron parle ce soir") for c in _comments(videos, bt.CUTOFF, 1)]
    r = br.build_report({"videos": videos, "start": _iso(bt.START)}, neutral)["windows"]["30"]
    assert "attention" in r["methods"] and "attention_stance" in r["unavailable"]


def test_report_cli_scores_polls_and_refuses_late_polls():
    d = tempfile.mkdtemp()
    videos = tb._fixture()
    paths = {k: os.path.join(d, f"{k}.json") for k in ("v", "c", "p", "late")}
    json.dump({"videos": videos, "start": _iso(bt.START), "coverage": []}, open(paths["v"], "w", encoding="utf-8"))
    json.dump({"before": _iso(bt.CUTOFF), "comments": _comments(videos, bt.CUTOFF)}, open(paths["c"], "w", encoding="utf-8"))
    # the poll file spells "Eric Zemmour" without the accent, as NSPPolls does: it must still match
    polls = {("Eric Zemmour" if n == "Éric Zemmour" else n): v for n, v in bt.OFFICIAL_2022.items()}
    ok_poll = {"institute": "Ifop", "end": "2022-04-06", "published": "2022-04-07"}
    json.dump({"_source": "t", "_as_of": "2022-04-07", "_polls": [ok_poll], **polls}, open(paths["p"], "w", encoding="utf-8"))
    out = os.path.join(d, "backtests", "pres2022.json")
    assert _quiet(br.main, ["--videos", paths["v"], "--comments", paths["c"], "--polls", paths["p"], "--out", out]) == 0
    rep = json.load(open(out, encoding="utf-8"))
    w = rep["windows"]["30"]
    assert w["methods"]["polls"]["mae"] < 0.01 and w["methods"]["polls"]["shares"]["Éric Zemmour"] > 7
    assert rep["inputs"]["polls"]["file"] == "p.json" and "poll_reference" not in w
    assert _quiet(br.main, ["--videos", paths["v"], "--polls", os.path.join(d, "nope.json"), "--out", out]) == 2

    def refused(doc):
        json.dump(doc, open(paths["late"], "w", encoding="utf-8"))
        return _quiet(br.main, ["--videos", paths["v"], "--polls", paths["late"], "--out", out]) == 2
    # dated after the cutoff, undated, or not listing the polls behind the average: refused
    assert refused({"_as_of": "2022-04-11", "_polls": [ok_poll], **polls})
    assert refused({"_polls": [ok_poll], **polls})
    assert refused({"_as_of": "2022-04-07", **polls})
    # one listed poll not verifiably public before the cutoff refuses the whole file, which names it
    json.dump({"_as_of": "2022-04-07", "_polls": [ok_poll, {"institute": "Late", "end": "2022-04-07", "published": "2022-04-11"}],
               **polls}, open(paths["late"], "w", encoding="utf-8"))
    try:
        br.load_polls(paths["late"])
        raise AssertionError("a poll published after the cutoff was accepted")
    except ValueError as e:
        assert "Late (fieldwork end 2022-04-07, public on 2022-04-11)" in str(e) and "--as-of 2022-04-07" in str(e)
    # --no-polls: the YouTube-only methods, poll methods marked unavailable
    assert _quiet(br.main, ["--videos", paths["v"], "--comments", paths["c"], "--no-polls", "--out", out]) == 0
    w = json.load(open(out, encoding="utf-8"))["windows"]["30"]
    assert set(w["methods"]) == {"uniform", "attention", "attention_stance"} and set(br.POLL_METHODS) <= set(w["unavailable"])


def test_poll_publication_is_checked_against_the_cutoff_instant():
    """PR #54 review: the cutoff is 22:00 UTC on 8 April 2022, not the calendar day."""
    ok = br.published_before_cutoff
    cut = {"institute": "X", "end": "2022-04-08"}
    assert ok({**cut, "published": "2022-04-08T21:59:00Z"})                  # a minute before: accepted
    assert not ok({**cut, "published": "2022-04-08T22:01:00Z"})              # a minute after: refused
    assert not ok({**cut, "published": "2022-04-08T22:00:00Z"})              # at the cutoff: refused
    assert ok({**cut, "published": "2022-04-08T23:30:00+02:00"})             # 21:30 UTC, Paris time: accepted
    assert not ok({**cut, "published": "2022-04-09T00:01:00+02:00"})         # 22:01 UTC: refused
    assert not ok({**cut, "published": "2022-04-08T20:00:00"})               # a time without a zone: ambiguous
    # a cutoff-day poll without a verified publication time can't be placed before 22:00
    assert not ok({**cut, "published": "2022-04-08"})
    # no recorded publication: fieldwork end + 1 day is a guess, so it never verifies anything (2nd review)
    assert not ok(cut)
    assert not ok({"institute": "X", "end": "2022-04-06"})                   # would be 7 April, but unrecorded
    assert not ok({"institute": "X", "end": "2022-03-20", "published": None})
    assert br.poll_known_at({"institute": "X", "end": "2022-04-06"}) == ("inferred", __import__("datetime").date(2022, 4, 7))
    assert ok({"institute": "X", "end": "2022-04-07", "published": "2022-04-07"})
    # a publication before fieldwork end can't be right: treated as missing, so the lag applies
    assert not ok({"institute": "X", "end": "2022-04-08", "published": "2022-04-01"})
    # the bundled average: every poll has a recorded publication date by 7 April, none inferred from fieldwork
    polls, meta = br.load_polls()
    assert meta["as_of"] == "2022-04-07" and meta["n_polls"] > 0
    raw = json.load(open(br.DEFAULT_POLLS, encoding="utf-8"))
    assert all(ok(q) for q in raw["_polls"]) and max(q["end"] for q in raw["_polls"]) < "2022-04-08"
    assert all(q.get("published") and br.poll_known_at(q)[0] == "day" for q in raw["_polls"])
    assert "only polls with a recorded publication date" in raw["_method"]
    # the earlier 11-poll file passed on two inferred dates (YouGov, AtlasIntel): refused, naming them
    inferred = dict(raw, _polls=raw["_polls"] + [{"institute": "YouGov", "end": "2022-03-31", "published": None},
                                                 {"institute": "Atlasintel", "end": "2022-04-06", "published": None}])
    path = os.path.join(tempfile.mkdtemp(), "inferred.json")
    json.dump(inferred, open(path, "w", encoding="utf-8"))
    try:
        br.load_polls(path)
        raise AssertionError("a poll with only an inferred publication date was accepted")
    except ValueError as e:
        assert "YouGov (fieldwork end 2022-03-31, no recorded publication date)" in str(e)
        assert "Atlasintel (fieldwork end 2022-04-06, no recorded publication date)" in str(e)
    old = dict(raw, _as_of="2022-04-08", _polls=raw["_polls"] + [{"institute": "Ifop", "end": "2022-04-08", "published": None}])
    path = os.path.join(tempfile.mkdtemp(), "old.json")
    json.dump(old, open(path, "w", encoding="utf-8"))
    try:
        br.load_polls(path)
        raise AssertionError("a cutoff-day poll without a publication time was accepted")
    except ValueError as e:
        assert "Ifop (fieldwork end 2022-04-08, no recorded publication date)" in str(e)


def test_replay_uses_the_live_model_fitted_on_pre_cutoff_polls():
    """#12: the 2022 tab replays the live estimate (α, β fitted on polls) next to the polls-only
    baseline, with an attention-only ablation, all on the 12 official candidates."""
    from estimate import combine, ALPHAS, BETAS
    videos = tb._fixture()
    doc = {"videos": videos, "start": _iso(bt.START), "coverage": []}
    polls, meta = br.load_polls()                         # the real pre-cutoff average, polls_2022.json
    assert meta["as_of"] <= "2022-04-08" and meta["n_polls"] > 0
    rep = br.build_report(doc, _comments(videos, bt.CUTOFF), polls=polls, polls_meta=meta)
    names = list(bt.OFFICIAL_2022)
    assert rep["parameters"]["combined_fit"] == "polls" and rep["parameters"]["fit"] is False
    for r in rep["windows"].values():
        Mt = r["methods"]
        assert set(Mt) == set(br.METHODS) and not r["unavailable"]
        for m in Mt.values():                             # same field everywhere, renormalised
            assert sorted(m["shares"]) == sorted(names) and abs(sum(m["shares"].values()) - 100) < 0.01
        fit, abl = Mt["combined"]["fit"], Mt["combined_attention"]["fit"]
        assert fit["fitted_on"] == abl["fitted_on"] == "polls" and fit["alpha"] in ALPHAS and fit["beta"] in BETAS
        assert abl["beta"] == 0.0 and fit["n_fit"] >= br.MIN_FIT
        eff = Mt["combined"]["stance_effect"]
        assert all(abs(eff[n] - (Mt["combined"]["shares"][n] - Mt["combined_attention"]["shares"][n])) < 0.01 for n in names)
    # the same α, β as the live tab's estimate.combine on the same inputs
    w30 = rep["windows"]["30"]
    scored = [v for v in videos if bt.in_window(v, bt.CUTOFF - timedelta(days=30), bt.CUTOFF) and not bt.is_capped(v)]
    from candidate_ranker import CandidateRanker
    ranker = CandidateRanker(bt.CANDIDATES_2022, bt.backtest_config())
    ranking = ranker.rank(scored, now=bt.CUTOFF, rows=ranker.video_table(scored, now=bt.CUTOFF))
    labels = br.label_once(videos, br.pre_cutoff_comments(_comments(videos, bt.CUTOFF))[0])
    live = combine(ranking, st.aggregate_labels(labels, {v["id"] for v in scored}),
                   br.map_names(polls, names), prior_strength=br.PRIOR_STRENGTH, draws=200)["fit"]
    assert (live["alpha"], live["beta"]) == (w30["methods"]["combined"]["fit"]["alpha"], w30["methods"]["combined"]["fit"]["beta"])
    # holdout: the official result only scores. Another result changes the errors, never the estimates
    other = {n: v + (3 if i % 2 else -3) for i, (n, v) in enumerate(bt.OFFICIAL_2022.items())}
    other = {n: v / sum(other.values()) * 100 for n, v in other.items()}
    rep2 = br.build_report(doc, _comments(videos, bt.CUTOFF), polls=polls, official=other)
    for m in br.METHODS:
        assert rep2["windows"]["30"]["methods"][m]["shares"] == w30["methods"][m]["shares"], m
    assert rep2["windows"]["30"]["methods"]["polls"]["mae"] != w30["methods"]["polls"]["mae"]


def test_report_saved_before_the_replay_gets_the_polls_baseline():
    # CI reuses the last saved report until a refresh: an older one still shows the polls-only baseline
    videos = tb._fixture()
    old = br.build_report({"videos": videos, "start": _iso(bt.START)}, _comments(videos, bt.CUTOFF))
    for w in old["windows"].values():                      # strip what the replay added, as in an old file
        for m in br.POLL_METHODS:
            w["unavailable"].pop(m, None)
        w["poll_reference"] = {"mae": 1.0}
    path = os.path.join(tempfile.mkdtemp(), "old.json")
    json.dump(old, open(path, "w", encoding="utf-8"))
    rep = br.load_report(path)
    for w in rep["windows"].values():
        assert "polls" in w["methods"] and "poll_reference" not in w
        assert w["unavailable"]["combined"] == "rapport enregistré avant l'estimation du direct (relancer backtest_report.py)"
        assert "attention_stance" in w["methods"]          # the saved methods are kept as they were
    assert rep["inputs"]["polls"]["as_of"] == "2022-04-07"
    # a current report is left alone
    cur = br.build_report({"videos": videos, "start": _iso(bt.START)}, _comments(videos, bt.CUTOFF), polls=br.load_polls()[0])
    json.dump(cur, open(path, "w", encoding="utf-8"))
    assert br.load_report(path)["windows"] == json.loads(json.dumps(cur))["windows"]


def test_replay_reports_why_poll_methods_are_unavailable():
    videos = tb._fixture()
    doc = {"videos": videos, "start": _iso(bt.START), "coverage": []}
    polls, _ = br.load_polls()
    # a candidate missing from the polls: no poll-based method, never a silently shrunk field
    partial = {k: v for k, v in polls.items() if k != "Nathalie Arthaud"}
    r = br.build_report(doc, _comments(videos, bt.CUTOFF), polls=partial)["windows"]["30"]
    assert all(r["unavailable"][m] == "sondages incomplets : Nathalie Arthaud absent(s)" for m in br.POLL_METHODS)
    # no comments: the ablation still runs, the combined estimate says why it can't
    r = br.build_report(doc, None, polls=polls)["windows"]["30"]
    assert "combined_attention" in r["methods"] and "polls" in r["methods"]
    assert r["unavailable"]["combined"] == "commentaires non collectés (stance.py fetch --before)"
    # fewer than MIN_FIT polled candidates on YouTube: α and β can't be fitted
    few = [v for v in videos if v["snippet"]["title"].startswith(("Emmanuel Macron", "Marine Le Pen"))]
    r = br.build_report({"videos": few, "start": _iso(bt.START)}, _comments(few, bt.CUTOFF), polls=polls)["windows"]["30"]
    assert "polls" in r["methods"] and r["unavailable"]["combined"].startswith(f"moins de {br.MIN_FIT} candidats sondés")


def test_report_never_counts_post_cutoff_comments():
    # regression (PR #25 review): a plain or mismatched comment file must never feed post-cutoff text
    def vid(i, name):
        return {"id": f"p{i}", "snippet": {"title": f"{name} en meeting", "channelTitle": "ch", "tags": [],
                                           "description": "", "publishedAt": _iso(bt.CUTOFF - timedelta(days=2))},
                "statistics": {bt.REACH_FIELD: 10, "preCutoffComplete": True}}
    doc = {"videos": [vid(1, "Emmanuel Macron"), vid(2, "Marine Le Pen")], "start": _iso(bt.START)}
    late = {"videoId": "p1", "commentId": "late", "author": "x", "text": "Bravo Macron, excellent",
            "publishedAt": "2022-04-10T12:00:00Z"}
    # the only comment is published after the cutoff: no stance, the combined method is unavailable
    rep = br.build_report(doc, [late])
    assert rep["inputs"]["comments"] == 1 and rep["inputs"]["comments_used"] == 0
    assert rep["inputs"]["comments_excluded"]["published_at_or_after_cutoff"] == 1
    for r in rep["windows"].values():
        assert "attention" in r["methods"] and "attention_stance" not in r["methods"]
        assert "après le seuil" in r["unavailable"]["attention_stance"]
    # exactly at the cutoff is already too late; edited after it carries post-cutoff text; undated is unknown
    at_cutoff = dict(late, commentId="at", publishedAt=_iso(bt.CUTOFF))
    edited = dict(late, commentId="ed", publishedAt="2022-04-07T10:00:00Z", updatedAt="2022-04-09T10:00:00Z")
    undated = dict(late, commentId="nd", publishedAt=None)
    naive = dict(late, commentId="nv", publishedAt="2022-04-07T10:00:00")
    ok = dict(late, commentId="ok", publishedAt="2022-04-07T10:00:00Z", updatedAt="2022-04-07T11:00:00Z")
    kept, ex = br.pre_cutoff_comments([late, at_cutoff, edited, undated, naive, ok])
    assert [c["commentId"] for c in kept] == ["ok"]
    assert ex == {"published_at_or_after_cutoff": 2, "edited_at_or_after_cutoff": 1, "no_timestamp": 2}
    # mixing one late supporter into valid comments changes nothing
    pre = _comments(doc["videos"], bt.CUTOFF)
    base = br.build_report(doc, pre)["windows"]["7"]["methods"]["attention_stance"]
    mixed = br.build_report(doc, pre + [dict(late, commentId=f"l{i}", author=f"l{i}") for i in range(50)])
    assert mixed["windows"]["7"]["methods"]["attention_stance"]["shares"] == base["shares"]
    # the CLI: a fetch file with another cutoff or roster is rejected, nothing is written
    d = tempfile.mkdtemp()
    vpath, out = os.path.join(d, "v.json"), os.path.join(d, "out.json")
    json.dump(doc, open(vpath, "w", encoding="utf-8"))
    for meta, needle in (({"before": "2022-04-11T00:00:00Z"}, "--before"), ({"before": _iso(bt.CUTOFF), "candidates": "2027"}, "--candidates"),
                         ({"before": "2022-04-08T22:00:00"}, "timezone")):
        cpath = os.path.join(d, "c.json")
        json.dump({**meta, "comments": [late]}, open(cpath, "w", encoding="utf-8"))
        err = io.StringIO()
        with redirect_stderr(err), redirect_stdout(io.StringIO()):
            code = br.main(["--videos", vpath, "--comments", cpath, "--out", out])
        assert code == 2 and needle in err.getvalue() and not os.path.exists(out), (meta, err.getvalue())
    # a plain list is accepted but still filtered, and the report says where the comments came from
    cpath = os.path.join(d, "plain.json")
    json.dump([late], open(cpath, "w", encoding="utf-8"))
    assert _quiet(br.main, ["--videos", vpath, "--comments", cpath, "--out", out]) == 0
    rep = json.load(open(out, encoding="utf-8"))
    assert rep["inputs"]["comments_used"] == 0 and "liste simple" in rep["inputs"]["comment_file"]["source"]
    assert "attention_stance" in rep["windows"]["7"]["unavailable"]


# --------------------------------------------------------------------------- live lookback windows

def _live_run(days=30, extra=(), videos=None, stance_files=False):
    d = tempfile.mkdtemp()
    vpath = os.path.join(d, "videos.json")
    if videos is None:
        tp.fixture_videos(__import__("pathlib").Path(vpath))
    else:
        json.dump(videos, open(vpath, "w", encoding="utf-8"))
    args = ["--load", vpath, "--days", str(days), "--html", os.path.join(d, "d.html"),
            "--summary", os.path.join(d, "s.json"), *extra]
    if stance_files:
        vids = json.load(open(vpath, encoding="utf-8"))
        comments = os.path.join(d, "c.json")
        json.dump([{"videoId": v["id"], "commentId": f"c{i}", "author": f"a{i}",
                    "text": f"Bravo {v['snippet']['title'].split(' :')[0]}, excellent",
                    "publishedAt": v["snippet"]["publishedAt"]} for i, v in enumerate(vids)],
                  open(comments, "w", encoding="utf-8"))
        stance_path, labels = os.path.join(d, "st.json"), os.path.join(d, "labels.json")
        _quiet(st.main, ["classify", "--videos", vpath, "--comments", comments, "--out", stance_path,
                         "--labels-out", labels])
        args += ["--stance", stance_path] + (["--stance-labels", labels] if stance_files == "labels" else [])
    _quiet(run_ranker.main, args)
    html = open(os.path.join(d, "d.html"), encoding="utf-8").read()
    payload = json.loads(html.split("const ALL = ", 1)[1].split(";\n", 1)[0])
    return d, html, payload, json.load(open(os.path.join(d, "s.json"), encoding="utf-8"))


def test_live_windows_are_precomputed_and_bounded():
    d, html, payload, summary = _live_run()
    W = summary["windows"]
    assert list(W) == ["7", "14", "30"] and payload["default_window"] == "30"
    assert W["7"]["videos"] < W["14"]["videos"] < W["30"]["videos"]
    anchor = max(datetime.fromisoformat(v["snippet"]["publishedAt"].replace("Z", "+00:00"))
                 for v in json.load(open(os.path.join(d, "videos.json"), encoding="utf-8")))
    for w, r in W.items():
        assert r["end"] == run_ranker._iso(anchor) and r["start"] == run_ranker._iso(anchor - timedelta(days=int(w)))
        assert payload["windows"][w]["start"] == r["start"] and payload["windows"][w]["ranking"]
    # exact boundary: a video at anchor − 7 days is in the 7-day window, one second earlier is not
    end = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
    vids = [{"id": f"x{i}", "snippet": {"title": "Marine Le Pen en meeting", "channelTitle": "ch", "tags": [],
                                        "description": "", "publishedAt": _iso(t)},
             "statistics": {"viewCount": "1000", "likeCount": "1", "commentCount": "1"}}
            for i, t in enumerate([end, end - timedelta(days=7), end - timedelta(days=7, seconds=1)])]
    _, _, _, s2 = _live_run(videos=vids)
    assert s2["windows"]["7"]["videos"] == 2 and s2["windows"]["14"]["videos"] == 3
    assert "Rétrospectives (backtests)" in html and 'id="lookback"' in html and 'id="tab-hist"' in html


def test_windows_longer_than_the_collection_are_not_filled_in():
    _, html, payload, summary = _live_run(days=7)
    assert summary["window_days"] == 7 and payload["default_window"] == "7"
    for w in ("14", "30"):
        assert summary["windows"][w]["state"] == "not_collected"
        assert "ranking" not in payload["windows"][w] and "--days" in payload["windows"][w]["reason"]
    assert payload["windows"]["7"]["ranking"]


def test_comment_stance_follows_the_window():
    _, _, payload, _ = _live_run(stance_files="labels")
    counts = {w: sum(c["authors"] for c in payload["windows"][w]["meta"]["stance"]["candidates"].values())
              for w in ("7", "14", "30")}
    vids = {w: payload["windows"][w]["n_videos"] for w in counts}
    assert counts["7"] < counts["14"] < counts["30"]
    assert counts == vids                                    # one supportive commenter per window video here
    # with only stance.json (whole collection), shorter windows say stance is unavailable rather than reuse it
    _, _, p2, _ = _live_run(stance_files=True)
    assert "stance" in p2["windows"]["30"]["meta"]
    for w in ("7", "14"):
        assert "stance" not in p2["windows"][w]["meta"] and "--stance-labels" in p2["windows"][w]["meta"]["stance_unavailable"]


def test_historical_tab_reads_the_saved_report():
    d = tempfile.mkdtemp()
    rep_path = os.path.join(d, "pres2022.json")
    json.dump(br.build_report({"videos": tb._fixture(), "start": _iso(bt.START)}), open(rep_path, "w", encoding="utf-8"))
    _, _, payload, _ = _live_run(extra=["--backtest", rep_path])
    assert payload["backtest"]["status"] == "ok" and set(payload["backtest"]["windows"]) == {"7", "14", "30"}
    _, _, p2, _ = _live_run()                                # no saved report: official results only
    assert p2["backtest"]["status"] == "missing"
    assert set(p2["backtest"]["windows"]["30"]["methods"]) == {"uniform", "polls"}   # polls need no YouTube


# --------------------------------------------------------------------------- navigation (node + jsdom, optional)

def _node_with_jsdom():
    node = shutil.which("node")
    if not node:
        return None
    ok = subprocess.run([node, "-e", "require('jsdom')"], capture_output=True, cwd=ROOT).returncode == 0
    return node if ok else None


def _navigate(html_path):
    node = _node_with_jsdom()
    out = subprocess.run([node, os.path.join(ROOT, "tools", "dashboard_nav.js"), html_path],
                         capture_output=True, text=True, cwd=ROOT, timeout=120)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_navigation_between_tabs_and_windows():
    if not _node_with_jsdom():
        print("  (skipped: node with jsdom not available; npm install jsdom to run the navigation check)")
        return
    d = tempfile.mkdtemp()
    rep_path = os.path.join(d, "pres2022.json")
    json.dump(br.build_report({"videos": tb._fixture(), "start": "2022-03-11T00:00:00Z"},
                              _comments(tb._fixture(), bt.CUTOFF), polls=br.load_polls()[0], polls_meta=br.load_polls()[1]),
              open(rep_path, "w", encoding="utf-8"))
    polls = os.path.join(d, "p.json")
    json.dump({"_source": "t", "Marine Le Pen": 33, "Jean-Luc Mélenchon": 14, "Éric Zemmour": 6}, open(polls, "w", encoding="utf-8"))
    run_dir, _, payload, _ = _live_run(extra=["--backtest", rep_path, "--polls", polls], stance_files="labels")
    nav = _navigate(os.path.join(run_dir, "d.html"))
    assert nav["errors"] == [] and nav["hash"] == "#perspectives"
    steps = {s["tag"]: s for s in nav["steps"]}
    assert steps["load"]["tab"] == "live" and steps["load"]["window"] == "30" and steps["load"]["options"] == ["7", "14", "30"]
    for w in ("7", "14", "30"):
        live, hist = steps[f"live-{w}"], steps[f"hist-{w}"]
        assert live["tab"] == "live" and live["live"]["share"] and live["live"]["pollCard"] and live["live"]["stanceCard"]
        assert live["startIso"] == payload["windows"][w]["start"] and live["lang"] == "en"
        assert hist["tab"] == "hist" and hist["hist"]["rows"] == 12 and hist["hist"]["how"]
        assert hist["startIso"] == _iso(bt.CUTOFF - timedelta(days=int(w)))
        assert hist["endIso"] == "2022-04-08T22:00:00Z" and hist["end"] == "Apr 8, 2022, 22:00 UTC"   # English by default (#38)
    # the 30-day historical window is partial with this 28-day collection, and says so
    assert steps["hist-30"]["hist"]["partial"] and not steps["hist-7"]["hist"]["partial"]
    assert steps["hist-7"]["hist"]["maeStance"] not in (None, "—")
    # #12: the replayed live model, its attention-only ablation and the polls-only baseline are shown
    for k in ("maePolls", "maeCombined", "maeCombinedAttention"):
        assert steps["hist-7"]["hist"][k] not in (None, "—"), k
    assert "Against polls alone" in steps["hist-7"]["hist"]["vsPolls"] and steps["hist-7"]["hist"]["howCombined"]
    assert steps["live-again-7"]["tab"] == "live" and steps["live-again-7"]["window"] == "7"
    # a short collection: the 30-day live window shows its not-collected state, nothing else
    short_dir, _, _, _ = _live_run(days=7)
    nav = _navigate(os.path.join(short_dir, "d.html"))
    steps = {s["tag"]: s for s in nav["steps"]}
    assert nav["errors"] == [] and steps["load"]["window"] == "7"
    assert steps["live-30"]["live"]["notCollected"] and not steps["live-30"]["live"]["share"]
    assert steps["hist-30"]["hist"]["missing"] and steps["hist-30"]["hist"]["rows"] == 12   # official results remain
    assert steps["hist-30"]["hist"]["maeAttention"] == "—" and steps["hist-30"]["hist"]["maeUniform"] != "—"
    assert steps["hist-30"]["hist"]["maePolls"] not in (None, "—")          # polls baseline needs no YouTube data
    assert steps["hist-30"]["hist"]["maeCombined"] == "—"


if __name__ == "__main__":
    test_report_scores_the_official_result_for_each_window()
    test_report_window_boundaries_and_partial_coverage()
    test_report_missing_inputs_keep_official_and_uniform()
    test_report_cli_scores_polls_and_refuses_late_polls()
    test_poll_publication_is_checked_against_the_cutoff_instant()
    test_replay_uses_the_live_model_fitted_on_pre_cutoff_polls()
    test_replay_reports_why_poll_methods_are_unavailable()
    test_report_saved_before_the_replay_gets_the_polls_baseline()
    test_report_never_counts_post_cutoff_comments()
    test_live_windows_are_precomputed_and_bounded()
    test_windows_longer_than_the_collection_are_not_filled_in()
    test_comment_stance_follows_the_window()
    test_historical_tab_reads_the_saved_report()
    test_navigation_between_tabs_and_windows()
    print("all lookback/backtest tests passed")
