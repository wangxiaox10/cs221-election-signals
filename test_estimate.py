"""Tests for estimate.py and the reference-poll selection (synthetic numbers, not real data)."""
import json
import os
import sys
import tempfile

import numpy as np

import estimate
from polls import reference_polls


def _ranking(shares, width=0.04):
    return [{"candidate": n, "share": s, "ci90": [max(0, s - width), s + width]} for n, s in shares.items()]


def _stance(**sop):
    return {n: {"support": s, "oppose": o, "neutral": 0, "authors": s + o} for n, (s, o) in sop.items()}


def test_shrinkage_and_missing_stance():
    rk = _ranking({"A": 0.5, "B": 0.3, "C": 0.2})
    st = _stance(A=(500, 500), B=(1, 0))                  # C has no stance data
    out = estimate.combine(rk, st, prior_strength=20, draws=200)
    by = {r["candidate"]: r for r in out["table"]}
    p0 = out["fit"]["pooled_support"]
    assert abs(p0 - 501 / 1001) < 1e-9
    assert abs(by["B"]["support_shrunk"] - p0) < 0.03           # one supportive comment barely moves it
    assert by["B"]["support_raw"] == 1.0
    assert abs(by["A"]["support_shrunk"] - 0.5) < 0.01          # a large sample keeps its own value
    assert by["C"]["has_stance"] is False and abs(by["C"]["support_shrunk"] - p0) < 1e-4
    assert abs(sum(r["estimate"] for r in out["table"]) - 100) < 0.05
    assert out["fit"]["calibrated"] is False and (out["fit"]["alpha"], out["fit"]["beta"]) == (1.0, 1.0)
    for r in out["table"]:
        assert r["interval90"][0] <= r["estimate"] <= r["interval90"][1] + 1e-9


def test_beta_zero_is_attention_only():
    att = np.array([0.5, 0.3, 0.2])
    rel = np.array([0.5, 1.5, 1.0])
    assert np.allclose(estimate._model(att, rel, 1.0, 0.0), att / att.sum() * 100)
    assert estimate._model(np.array([0.0, 0.5]), np.array([2.0, 1.0]), 1.0, 1.0)[0] == 0.0   # no attention, no share


def _synthetic(alpha, beta, n=10, seed=1):
    rng = np.random.default_rng(seed)
    names = [f"C{i}" for i in range(n)]
    att = rng.dirichlet(np.ones(n))
    sup = rng.uniform(0.25, 0.75, n)
    st = {nm: {"support": int(s * 2000), "oppose": int((1 - s) * 2000), "neutral": 0, "authors": 2000}
          for nm, s in zip(names, sup)}
    _, p0, _ = estimate.shrunk_support(st, names, 20)
    shr = np.array([(st[n]["support"] + 20 * p0) / (st[n]["support"] + st[n]["oppose"] + 20) for n in names])
    polls = dict(zip(names, estimate._model(att, shr / p0, alpha, beta)))
    return _ranking(dict(zip(names, att)), width=0.005), st, polls


def test_calibration_recovers_parameters_and_judges_support():
    rk, st, polls = _synthetic(0.8, 1.5)
    fit = estimate.combine(rk, st, polls, draws=100)["fit"]
    assert fit["calibrated"] and abs(fit["alpha"] - 0.8) <= 0.1 and abs(fit["beta"] - 1.5) <= 0.1
    assert fit["within_poll_loo_mae"] < fit["attention_only"]["within_poll_loo_mae"]
    assert fit["verdict"] == "beats_uniform_and_attention_only" and fit["verdict_scope"] == "within_poll_diagnostic"
    # polls that follow attention only: support should get beta ~ 0 and add nothing
    rk, st, polls = _synthetic(0.8, 0.0)
    fit = estimate.combine(rk, st, polls, draws=100)["fit"]
    assert fit["beta"] <= 0.1 and fit["verdict"] in ("support_adds_nothing", "beats_uniform_and_attention_only")
    assert fit["within_poll_loo_mae"] >= fit["attention_only"]["within_poll_loo_mae"] - 0.05


def test_poll_comparison_uses_the_polls_scale():
    rk = _ranking({"A": 0.4, "B": 0.3, "C": 0.2, "D": 0.1, "E": 0.05})
    st = _stance(A=(60, 40), B=(50, 50), C=(40, 60), D=(30, 30))
    polls = {"_source": "x", "A": 30, "B": 25, "C": 15, "D": 10}           # E not polled; polls sum to 80
    out = estimate.combine(rk, st, polls, draws=100)
    polled = [r for r in out["table"] if "poll" in r]
    assert {r["candidate"] for r in polled} == {"A", "B", "C", "D"}
    assert abs(sum(r["estimate_on_poll_field"] for r in polled) - 80) < 0.05
    assert {r["candidate"]: r["poll"] for r in polled} == {"A": 30, "B": 25, "C": 15, "D": 10}
    for r in polled:
        lo, hi = r["interval90_on_poll_field"]
        assert lo <= r["estimate_on_poll_field"] <= hi + 1e-9
        assert abs(r["error"] - (r["estimate_on_poll_field"] - r["poll"])) < 0.02
    assert "uniform_mae" in out["fit"] and out["fit"]["n_common"] == 4
    assert estimate.combine(rk, st, {"A": 30, "B": 25}, draws=50)["fit"]["calibrated"] is False   # too few to fit


def test_reference_polls_picks_recent_mainstream_one_per_institute():
    ref = {"_polls": [
        {"id": "i1", "institute": "Ifop", "end": "2026-11-20", "sample": 1000, "shares": {"A": 1}},
        {"id": "i2", "institute": "Ifop", "end": "2026-11-27", "sample": 1000, "shares": {"A": 2}},   # latest Ifop wave
        {"id": "c1", "institute": "Cluster17", "end": "2026-11-28", "sample": 3000, "shares": {"A": 3}},  # not mainstream
        {"id": "e1", "institute": "Elabe", "end": "2026-11-26", "sample": 1000, "shares": {"A": 4}},
        {"id": "o1", "institute": "Opinion Way", "end": "2026-11-25", "sample": 1000, "shares": {"A": 5}},
        {"id": "h1", "institute": "Harris Interactive", "end": "2026-11-24", "sample": 1000, "shares": {"A": 6}},
        {"id": "x1", "institute": "Ipsos", "end": "2026-11-26", "sample": 1000}]}                    # no shares: skipped
    assert [p["id"] for p in reference_polls(ref)] == ["i2", "e1", "o1"]
    assert [p["id"] for p in reference_polls(ref, 10)][-1] == "c1"          # non-mainstream only after the rest
    assert reference_polls({"_polls": []}) == []


def test_dashboard_and_summary_include_estimate_and_reference_polls():
    import run_ranker
    d = tempfile.mkdtemp()
    vids = []
    for i, (title, views) in enumerate([("Marine Le Pen en meeting", 300000), ("Mélenchon au Bourget", 200000),
                                        ("Édouard Philippe interview", 150000), ("Retailleau : la sécurité", 90000),
                                        ("Attal face aux jeunes", 80000)]):
        vids.append({"id": f"v{i}", "snippet": {"title": title, "channelTitle": f"ch{i % 2}", "tags": [],
                     "description": "", "publishedAt": f"2026-11-2{i}T10:00:00Z"},
                     "statistics": {"viewCount": str(views), "likeCount": "100", "commentCount": "10"}})
    stance = {"_backend": "lexicon", "candidates": {
        "Marine Le Pen": {"support": 40, "oppose": 60, "neutral": 5, "authors": 105, "comments": 120},
        "Jean-Luc Mélenchon": {"support": 55, "oppose": 45, "neutral": 5, "authors": 105, "comments": 110}}}
    polls = {"_source": "test", "_as_of": "2026-11-28", "_polls": [
        {"id": "p1", "institute": "Ifop", "end": "2026-11-27", "sample": 1000, "link": "https://example.org/n.pdf",
         "shares": {"Marine Le Pen": 32, "Jean-Luc Mélenchon": 13, "Édouard Philippe": 17, "Bruno Retailleau": 9,
                    "Gabriel Attal": 7}}],
        "Marine Le Pen": 32, "Jean-Luc Mélenchon": 13, "Édouard Philippe": 17, "Bruno Retailleau": 9, "Gabriel Attal": 7}
    paths = {k: os.path.join(d, f"{k}.json") for k in ("v", "s", "p", "sum")}
    for k, obj in (("v", vids), ("s", stance), ("p", polls)):
        json.dump(obj, open(paths[k], "w", encoding="utf-8"), ensure_ascii=False)
    html_path = os.path.join(d, "d.html")
    run_ranker.main(["--load", paths["v"], "--polls", paths["p"], "--stance", paths["s"],
                     "--html", html_path, "--summary", paths["sum"]])
    html = open(html_path, encoding="utf-8").read()
    assert "Score YouTube exploratoire" in html and "Sondages publiés de référence" in html
    assert "hors échantillon" not in html and "diagnostic intra-sondage" in html and "\\\\r" not in html
    summary = json.load(open(paths["sum"], encoding="utf-8"))
    assert summary["vote_estimate"]["fit"]["calibrated"] is True
    assert [p["id"] for p in summary["poll_reference"]["polls"]] == ["p1"]
    assert summary["poll_reference"]["average"]["Marine Le Pen"] == 32


def test_unmatched_frontrunner_stays_in_the_evaluation():
    """PR #10 review: A–D at 10 % each plus an unmatched candidate at 60 % must not become a 25 % target."""
    rk = _ranking({"A": 0.25, "B": 0.25, "C": 0.25, "D": 0.25}, width=0.01)
    st = _stance(A=(10, 10), B=(10, 10), C=(10, 10), D=(10, 10))
    out = estimate.combine(rk, st, {"A": 10, "B": 10, "C": 10, "D": 10, "E": 60}, draws=50)
    fit, by = out["fit"], {r["candidate"]: r for r in out["table"]}
    assert fit["n_poll_field"] == 5 and fit["n_common"] == 4 and fit["missing_youtube"] == ["E"]
    assert fit["verdict"] == "incomplete_field"                     # no verdict on an incomplete field
    assert by["E"]["has_youtube"] is False and by["E"]["poll"] == 60
    assert by["E"]["estimate_on_poll_field"] == 0 and by["E"]["error"] == -60
    assert fit["mae_in_sample"] >= 20                               # E's miss counts (it was 0 before)
    assert abs(sum(r["estimate_on_poll_field"] for r in out["table"] if "poll" in r) - 100) < 0.05
    # with E covered, the same field gets a verdict again
    rk2 = _ranking({"A": 0.1, "B": 0.1, "C": 0.1, "D": 0.1, "E": 0.6}, width=0.01)
    st2 = _stance(A=(10, 10), B=(10, 10), C=(10, 10), D=(10, 10), E=(10, 10))
    fit2 = estimate.combine(rk2, st2, {"A": 10, "B": 10, "C": 10, "D": 10, "E": 60}, draws=50)["fit"]
    assert fit2["missing_youtube"] == [] and fit2["verdict"] != "incomplete_field"


def test_empty_inputs_are_insufficient_data_not_a_crash():
    """PR #10 review: combine([], {}) reached np.stack([])."""
    out = estimate.combine([], {})
    assert out["table"] == [] and out["fit"]["status"] == "insufficient_data" and out["fit"]["verdict"] is None
    out = estimate.combine([], {}, {"A": 60, "B": 40})              # polls but no YouTube at all
    assert out["fit"]["status"] == "insufficient_data" and out["fit"]["missing_youtube"] == ["A", "B"]
    assert [(r["candidate"], r["poll"], r["estimate"]) for r in out["table"]] == [("A", 60, None), ("B", 40, None)]
    # a stance file naming candidates that no video covers is also insufficient
    assert estimate.combine([], _stance(A=(5, 5)))["fit"]["status"] == "insufficient_data"


def test_dashboard_renders_the_insufficient_state():
    import run_ranker
    d = tempfile.mkdtemp()
    vids = [{"id": "v0", "snippet": {"title": "Météo du jour", "channelTitle": "ch", "tags": [], "description": "",
             "publishedAt": "2026-11-25T10:00:00Z"}, "statistics": {"viewCount": "10", "likeCount": "0", "commentCount": "0"}},
            {"id": "v1", "snippet": {"title": "Marine Le Pen en meeting", "channelTitle": "ch", "tags": [], "description": "",
             "publishedAt": "2026-11-26T10:00:00Z"}, "statistics": {"viewCount": "1000", "likeCount": "0", "commentCount": "0"}}]
    stance = {"_backend": "lexicon", "candidates": {}}
    paths = {k: os.path.join(d, f"{k}.json") for k in ("v", "s")}
    json.dump(vids, open(paths["v"], "w", encoding="utf-8"))
    json.dump(stance, open(paths["s"], "w", encoding="utf-8"))
    html_path = os.path.join(d, "d.html")
    import io
    from contextlib import redirect_stdout
    with redirect_stdout(io.StringIO()):
        run_ranker.main(["--load", paths["v"], "--stance", paths["s"], "--html", html_path])
    assert "Score YouTube exploratoire" in open(html_path, encoding="utf-8").read()
    # and the estimate itself copes with a single covered candidate and no stance
    out = estimate.combine([{"candidate": "X", "share": 1.0, "ci90": [0.9, 1.0]}], {}, draws=20)
    assert out["fit"]["status"] == "ok" and out["table"][0]["estimate"] == 100


def _cli_run(videos, tmp):
    """run_ranker with --polls --stance --html --summary on a 3-candidate poll and an empty stance file."""
    import io
    from contextlib import redirect_stderr, redirect_stdout
    import run_ranker
    polls = {"_source": "test", "_as_of": "2026-11-28", "_polls": [
        {"id": "p1", "institute": "Ifop", "end": "2026-11-27", "sample": 1000, "link": "https://example.org/n.pdf",
         "shares": {"Marine Le Pen": 33, "Jean-Luc Mélenchon": 14, "Éric Zemmour": 6}}],
        "Marine Le Pen": 33, "Jean-Luc Mélenchon": 14, "Éric Zemmour": 6}
    paths = {k: os.path.join(tmp, f"{k}.json") for k in ("v", "p", "s", "sum")}
    for k, obj in (("v", videos), ("p", polls), ("s", {"_backend": "lexicon", "candidates": {}})):
        json.dump(obj, open(paths[k], "w", encoding="utf-8"), ensure_ascii=False)
    html = os.path.join(tmp, "d.html")
    err = io.StringIO()
    with redirect_stdout(io.StringIO()), redirect_stderr(err):
        run_ranker.main(["--load", paths["v"], "--polls", paths["p"], "--stance", paths["s"],
                         "--html", html, "--summary", paths["sum"]])
    return open(html, encoding="utf-8").read(), json.load(open(paths["sum"], encoding="utf-8")), err.getvalue()


def test_cli_with_polls_and_fewer_than_three_shared_candidates():
    """PR #10 review: the legacy calibrate() raised before the dashboard was written when YouTube and
    the poll shared < 3 candidates. Both 0 and 2 shared must succeed, keep every poll row, and mark the
    calibration unavailable."""
    from datetime import datetime, timedelta, timezone
    recent = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    two = [{"id": f"v{i}", "snippet": {"title": t, "channelTitle": "franceinfo", "tags": [], "description": "",
                                       "publishedAt": recent},
            "statistics": {"viewCount": str(v), "likeCount": "10", "commentCount": "5"}}
           for i, (t, v) in enumerate([("Marine Le Pen en meeting", 50000), ("Mélenchon au Bourget", 30000)])]
    for videos, shared in (([], 0), (two, 2)):
        html, summary, err = _cli_run(videos, tempfile.mkdtemp())
        cal = summary["poll_calibration"]
        assert cal["available"] is False and cal["shared"] == shared and cal["needed"] == 3
        assert summary["poll_comparison"] is None and "calibration unavailable" in err
        assert set(summary["poll_reference"]["average"]) == {"Marine Le Pen", "Jean-Luc Mélenchon", "Éric Zemmour"}
        for name in ("Marine Le Pen", "Jean-Luc Mélenchon", "Éric Zemmour"):
            assert name in html                                       # every published poll row is on the page
        assert "Attention-vs-poll calibration unavailable" in _markup(html)       # English by default (#38)
        assert set(_poll_table_rows(html)) == {"Marine Le Pen", "Jean-Luc Mélenchon", "Éric Zemmour"}
        ve = summary["vote_estimate"]
        if shared == 0:
            assert ve["fit"]["status"] == "insufficient_data"
            assert ve["fit"]["missing_youtube"] == ["Marine Le Pen", "Jean-Luc Mélenchon", "Éric Zemmour"]
        else:
            assert ve["fit"]["status"] == "ok" and ve["fit"]["calibrated"] is False
            assert ve["fit"]["missing_youtube"] == ["Éric Zemmour"] and ve["fit"]["verdict"] is None
            by = {r["candidate"]: r for r in ve["table"]}
            assert by["Éric Zemmour"]["has_youtube"] is False and by["Éric Zemmour"]["poll"] == 6
            assert by["Marine Le Pen"]["has_youtube"] and by["Marine Le Pen"]["attention"] > 0
            assert [r["candidate"] for r in summary["ranking"]] == ["Marine Le Pen", "Jean-Luc Mélenchon"]


def _markup(html: str) -> str:
    """The page without its <script> blocks: what renders even if no JSON is read."""
    import re
    return re.sub(r"<script>.*?</script>", "", html, flags=re.S)


def _poll_table_rows(html: str) -> dict:
    """{candidate: [cell texts]} of the rendered reference-poll table (outside any script)."""
    import re
    m = _markup(html)
    card = re.search(r'<div class="card" id="poll-reference">(.*?)</table>', m, re.S)
    assert card, "reference-poll card not rendered"
    rows = {}
    for tr in re.findall(r"<tr><td>(.*?)</tr>", card.group(1), re.S):
        cells = re.findall(r"<td[^>]*>(?:<b>)?(.*?)(?:</b>)?</td>", "<td>" + tr)
        rows[cells[0]] = cells[1:]
    return rows


def test_flat_polls_file_renders_an_average_only_table():
    """PR #10 review: a flat {candidate: %} polls file has averages but no per-poll rows; the card was
    skipped, hiding every poll figure and the calibration note when YouTube shares no candidate."""
    import io
    from contextlib import redirect_stderr, redirect_stdout
    import run_ranker
    d = tempfile.mkdtemp()
    flat = {"Marine Le Pen": 33, "Jean-Luc Mélenchon": 14, "Éric Zemmour": 6}
    paths = {k: os.path.join(d, f"{k}.json") for k in ("v", "p", "s", "sum")}
    for k, obj in (("v", []), ("p", flat), ("s", {"_backend": "lexicon", "candidates": {}})):
        json.dump(obj, open(paths[k], "w", encoding="utf-8"), ensure_ascii=False)
    html_path = os.path.join(d, "d.html")
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        run_ranker.main(["--load", paths["v"], "--polls", paths["p"], "--stance", paths["s"],
                         "--html", html_path, "--summary", paths["sum"]])
    html = open(html_path, encoding="utf-8").read()
    rows = _poll_table_rows(html)
    assert rows == {"Marine Le Pen": ["33.0%"], "Jean-Luc Mélenchon": ["14.0%"], "Éric Zemmour": ["6.0%"]}
    m = _markup(html)
    assert "Attention-vs-poll calibration unavailable" in m and "which has no per-poll detail" in m
    assert 'data-i18n="pollref.calib_missing"' in m              # re-rendered in French or Chinese by the page
    assert "getElementById('poll-reference')" in html            # the script moves the card, never drops it
    assert json.load(open(paths["sum"], encoding="utf-8"))["poll_reference"]["polls"] == []
    # with detailed rows, the same card gains one column per poll
    from dashboard import render_poll_reference
    meta = {"poll_reference": {"source": "s", "average": flat, "polls": [
        {"institute": "Ifop", "end": "2026-11-27", "sample": 1000, "link": "javascript:alert(1)",
         "shares": {"Marine Le Pen": 32, "Éric Zemmour": 7}}]}}
    card = render_poll_reference(meta)
    rows = _poll_table_rows(f"<html>{card}</html>")
    assert rows["Marine Le Pen"] == ["32.0%", "33.0%"] and rows["Jean-Luc Mélenchon"] == ["—", "14.0%"]
    assert "javascript:" not in card                             # only http(s) notice links
    # no average values, no card
    assert render_poll_reference({"poll_reference": {"average": {}, "polls": []}}) == ""
    assert render_poll_reference({}) == ""


if __name__ == "__main__":
    test_shrinkage_and_missing_stance(); test_beta_zero_is_attention_only()
    test_calibration_recovers_parameters_and_judges_support(); test_poll_comparison_uses_the_polls_scale()
    test_reference_polls_picks_recent_mainstream_one_per_institute()
    test_dashboard_and_summary_include_estimate_and_reference_polls()
    test_unmatched_frontrunner_stays_in_the_evaluation(); test_empty_inputs_are_insufficient_data_not_a_crash()
    test_dashboard_renders_the_insufficient_state(); test_cli_with_polls_and_fewer_than_three_shared_candidates()
    test_flat_polls_file_renders_an_average_only_table()
    print("all estimate tests passed")
