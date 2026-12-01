"""Tests for backtest_2022.py on a synthetic fixture (made-up videos; the polls are the real polls_2022.json)."""
import json
import random
from datetime import datetime, timedelta, timezone

import backtest_2022 as bt
import run_ranker


def _fixture(seed=3):
    """Videos whose pre-vote comments follow the official result, plus views that don't (today's counts)."""
    rnd = random.Random(seed)
    vids, i = [], 0
    for ch in ["franceinfo", "BFMTV", "Le Monde", "HugoDécrypte"]:
        for name, pct in bt.OFFICIAL_2022.items():
            for _ in range(3):
                i += 1
                t = bt.CUTOFF - timedelta(days=rnd.uniform(0.5, 25))
                vids.append({"id": f"v{i:04d}", "snippet": {
                    "title": f"{name} en meeting, épisode {i}", "channelTitle": ch, "tags": [], "description": "",
                    "publishedAt": t.isoformat().replace("+00:00", "Z")},
                    "statistics": {"viewCount": str(rnd.randint(1_000, 2_000_000)),       # post-hoc noise
                                   "likeCount": "0", "commentCount": "0",
                                   bt.REACH_FIELD: int(pct * 40 * rnd.uniform(0.7, 1.3)),
                                   "preCutoffAuthors": 1, "preCutoffComplete": True}})
    return vids


def test_candidates_cover_the_field():
    r = bt.CandidateRanker(bt.CANDIDATES_2022, bt.backtest_config())
    assert set(c.name for c in bt.CANDIDATES_2022) == set(bt.OFFICIAL_2022)
    assert abs(sum(bt.OFFICIAL_2022.values()) - 100) < 0.05
    assert list(r.attribution({"title": "Brigitte Macron à Paris"})) == []
    assert list(r.attribution({"title": "Eric Zemmour au Trocadéro"})) == ["Éric Zemmour"]


def test_uses_precutoff_comments_not_views():
    vids = _fixture()
    polls = run_ranker.load_polls("polls_2022.json")
    ev = bt.evaluate(vids, polls, n_bootstrap=30)
    assert ev["n_videos"] == len(vids)
    # reach follows the result by construction, so YouTube should track it closely
    assert ev["rank_corr_with_result"]["youtube"] > 0.9
    assert ev["mae"]["youtube"] < ev["mae"]["uniform"]
    # alpha comes from the polls: changing the result must not change it
    other = dict(bt.OFFICIAL_2022, **{"Emmanuel Macron": 40.0, "Marine Le Pen": 10.0})
    assert bt.evaluate(vids, polls, official=other, n_bootstrap=30)["alpha_fitted_on_polls"] == ev["alpha_fitted_on_polls"]
    bt.print_evaluation(ev)


def test_count_comments_before(monkeypatch=None):
    pages = [
        {"items": [{"snippet": {"topLevelComment": {"snippet": {"publishedAt": "2023-01-01T00:00:00Z",
                                                                "authorChannelId": {"value": "late"}}}}}],
         "nextPageToken": "p2"},
        {"items": [{"snippet": {"topLevelComment": {"snippet": {"publishedAt": "2022-04-01T00:00:00Z",
                                                                "authorChannelId": {"value": "a"}}}}},
                   {"snippet": {"topLevelComment": {"snippet": {"publishedAt": "2022-04-02T00:00:00Z",
                                                                "authorChannelId": {"value": "a"}}}}}]},
    ]
    calls = iter(pages)
    original = run_ranker.get
    run_ranker.get = lambda endpoint, **params: next(calls)
    try:
        assert bt.count_comments_before("x", bt.CUTOFF, 10) == (2, 1, True, 2)
    finally:
        run_ranker.get = original


def test_cli_evaluate(tmp_path=None):
    import os, tempfile
    d = tempfile.mkdtemp()
    data = os.path.join(d, "v.json"); out = os.path.join(d, "ev.json")
    json.dump({"videos": _fixture()}, open(data, "w", encoding="utf-8"))
    bt.main(["evaluate", "--load", data, "--polls", "polls_2022.json", "--json", out])
    assert set(json.load(open(out, encoding="utf-8"))["mae"]) == {"polls", "youtube", "blend", "uniform"}


def test_field_is_fixed_when_a_candidate_has_no_videos():
    # regression: dropping every Macron video removed him from the table and renormalised the
    # official shares (Le Pen 23.15 % -> 32.09 %)
    polls = run_ranker.load_polls("polls_2022.json")
    full = bt.evaluate(_fixture(), polls, n_bootstrap=20)
    vids = [v for v in _fixture() if "Macron" not in v["snippet"]["title"]]
    ev = bt.evaluate(vids, polls, n_bootstrap=20)
    table = {r["candidate"]: r for r in ev["table"]}
    assert set(table) == set(bt.OFFICIAL_2022) == {r["candidate"] for r in full["table"]}
    assert table["Emmanuel Macron"]["youtube"] == 0 and table["Emmanuel Macron"]["videos"] == 0
    assert abs(table["Marine Le Pen"]["result"] - 23.15) < 0.02          # renormalised over the 12: 23.16
    assert {r["candidate"]: r["result"] for r in ev["table"]} == {r["candidate"]: r["result"] for r in full["table"]}
    assert {r["candidate"]: r["polls"] for r in ev["table"]} == {r["candidate"]: r["polls"] for r in full["table"]}
    assert ev["candidates_without_videos"] == ["Emmanuel Macron"]
    assert abs(sum(r["youtube"] for r in ev["table"]) - 100) < 0.05


def test_evaluate_enforces_publication_window():
    polls = run_ranker.load_polls("polls_2022.json")
    base = bt.evaluate(_fixture(), polls, n_bootstrap=20)

    def video(i, when):
        return {"id": f"w{i}", "snippet": {"title": f"Marine Le Pen, extrait {i}", "channelTitle": "BFMTV",
                "tags": [], "description": "", "publishedAt": when.isoformat().replace("+00:00", "Z")},
                "statistics": {"viewCount": "10", "likeCount": "0", "commentCount": "0", bt.REACH_FIELD: 5000}}
    at_cutoff = video(1, bt.CUTOFF)                                   # excluded: window is [START, CUTOFF)
    after = video(2, datetime(2022, 4, 11, 12, tzinfo=timezone.utc))  # after the vote
    before_start = video(3, bt.START - timedelta(seconds=1))
    at_start = video(4, bt.START)                                     # included
    ev = bt.evaluate(_fixture() + [at_cutoff, after, before_start], polls, n_bootstrap=20)
    assert ev["n_videos"] == base["n_videos"] and ev["dropped_outside_window"] == 3
    assert ev["table"] == base["table"]
    assert bt.in_window(at_start) and not bt.in_window(at_cutoff) and not bt.in_window(after)
    assert bt.evaluate(_fixture() + [at_start], polls, n_bootstrap=20)["n_videos"] == base["n_videos"] + 1


def _http_error(reason, code=403):
    import io
    from urllib.error import HTTPError
    body = json.dumps({"error": {"code": code, "errors": [{"reason": reason, "domain": "youtube.commentThread"}]}})
    return HTTPError("https://www.googleapis.com/youtube/v3/commentThreads", code, "Forbidden", {}, io.BytesIO(body.encode()))


def test_comments_disabled_vs_api_failures():
    original = run_ranker.get

    def raising(reason):
        def get(endpoint, **params):
            raise _http_error(reason)
        return get
    try:
        run_ranker.get = raising("commentsDisabled")
        assert bt.count_comments_before("x", bt.CUTOFF, 10) == (0, 0, True, 1)
        for reason in ("quotaExceeded", "forbidden", "insufficientPermissions"):
            run_ranker.get = raising(reason)
            try:
                bt.count_comments_before("x", bt.CUTOFF, 10)
                raise AssertionError(f"{reason} was treated as zero comments")
            except RuntimeError as e:
                assert reason in str(e)
        # an error raised after some pages also propagates instead of returning a partial count
        pages = iter([{"items": [], "nextPageToken": "p2"}])

        def flaky(endpoint, **params):
            try:
                return next(pages)
            except StopIteration:
                raise _http_error("quotaExceeded")
        run_ranker.get = flaky
        try:
            bt.count_comments_before("x", bt.CUTOFF, 10)
            raise AssertionError("quotaExceeded on page 2 was swallowed")
        except RuntimeError:
            pass
    finally:
        run_ranker.get = original


def test_zero_precutoff_comments_is_insufficient_data():
    # regression: with in-window candidate videos but zero pre-cutoff comments (e.g. the page budget ran
    # out before reaching 2022), the evaluator divided by zero and reported YouTube shares totalling 0 %
    # and a blend totalling ~50 %, with MAEs for both
    import io, os, tempfile, warnings
    from contextlib import redirect_stdout
    polls = run_ranker.load_polls("polls_2022.json")
    full = bt.evaluate(_fixture(), polls, n_bootstrap=20)
    vids = _fixture()
    for v in vids:
        v["statistics"][bt.REACH_FIELD] = 0
        v["statistics"]["preCutoffComplete"] = False
    with warnings.catch_warnings():
        warnings.simplefilter("error")                       # no divide-by-zero RuntimeWarning
        ev = bt.evaluate(vids, polls, n_bootstrap=20, include_capped=True)
    assert ev["youtube_status"] == "insufficient_data" and "page cap" in ev["youtube_note"]
    assert ev["mae"]["youtube"] is None and ev["mae"]["blend"] is None
    assert ev["rank_corr_with_result"]["youtube"] is None and ev["youtube_points_at_poll_error"] is None
    assert ev["alpha_fitted_on_polls"] is None
    assert all(r["youtube"] is None and r["blend"] is None for r in ev["table"])
    # the poll baseline is still reported, identical to a run with data
    assert ev["mae"]["polls"] == full["mae"]["polls"] and ev["mae"]["uniform"] == full["mae"]["uniform"]
    assert [(r["candidate"], r["result"], r["polls"]) for r in ev["table"]] == \
           [(r["candidate"], r["result"], r["polls"]) for r in full["table"]]
    assert ev["n_videos"] == len(vids) and ev["incomplete_comment_counts"] == len(vids)
    out = io.StringIO()
    with redirect_stdout(out):
        bt.print_evaluation(ev)
    assert "INSUFFICIENT YOUTUBE DATA" in out.getvalue() and "youtube n/a" in out.getvalue()
    # CLI writes valid JSON with nulls, not NaN
    d = tempfile.mkdtemp()
    data, res = os.path.join(d, "v.json"), os.path.join(d, "ev.json")
    json.dump({"videos": vids}, open(data, "w", encoding="utf-8"))
    with redirect_stdout(io.StringIO()):
        bt.main(["evaluate", "--load", data, "--polls", "polls_2022.json", "--json", res, "--include-capped"])
    written = json.load(open(res, encoding="utf-8"), parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
    assert written["youtube_status"] == "insufficient_data" and written["mae"]["blend"] is None
    # some comments on some videos is enough: the forecast is produced
    vids[0]["statistics"][bt.REACH_FIELD] = 3
    assert bt.evaluate(vids, polls, n_bootstrap=20, include_capped=True)["youtube_status"] == "ok"
    # by default capped counts are excluded (#15): every video here is capped, so nothing is scored
    default = bt.evaluate(vids, polls, n_bootstrap=20)
    assert default["youtube_status"] == "insufficient_data" and default["excluded_capped"] == len(vids)
    assert "--include-capped" in default["youtube_note"]


def test_capped_counts_are_excluded_by_default():
    """#15: a lower-bound count must not be scored as exact unless asked, and both choices are reported."""
    import io
    from contextlib import redirect_stdout
    polls = run_ranker.load_polls("polls_2022.json")
    vids = _fixture()
    clean = bt.evaluate(vids, polls, n_bootstrap=20)
    assert clean["excluded_capped"] == 0 and clean["sensitivity"] is None
    capped_ids = set()
    for v in vids:
        if "Mélenchon" in v["snippet"]["title"] and len(capped_ids) < 4:
            v["statistics"]["preCutoffComplete"] = False
            v["statistics"][bt.REACH_FIELD] = 1             # truncated: far below its real count
            capped_ids.add(v["id"])
    ev = bt.evaluate(vids, polls, n_bootstrap=20)
    assert ev["capped_policy"] == "excluded" and ev["excluded_capped"] == 4
    assert ev["excluded_capped_by_candidate"] == {"Jean-Luc Mélenchon": 4}
    assert ev["n_videos"] == len(vids) - 4
    assert ev["incomplete_comment_counts"] == 4
    # the sensitivity run includes them, and the policies differ
    assert ev["sensitivity"]["include_capped"] is True and ev["sensitivity"]["n_videos"] == len(vids)
    inc = bt.evaluate(vids, polls, n_bootstrap=20, include_capped=True)
    assert inc["capped_policy"] == "included" and inc["excluded_capped"] == 0 and inc["n_videos"] == len(vids)
    assert inc["sensitivity"]["include_capped"] is False
    assert inc["mae"]["youtube"] == ev["sensitivity"]["mae"]["youtube"]
    # neither choice is neutral: excluding drops Mélenchon videos from his summed attention, including
    # scores truncated counts. The two results differ, which is why both are reported.
    mel = lambda e: next(r for r in e["table"] if r["candidate"] == "Jean-Luc Mélenchon")["youtube"]
    assert mel(inc) != mel(ev)
    out = io.StringIO()
    with redirect_stdout(out):
        bt.print_evaluation(ev)
    assert "were excluded" in out.getvalue() and "sensitivity, including capped videos" in out.getvalue()


def test_dedup_uses_time_correct_reach():
    """#14: of two copies of a clip, keep the one with more pre-cutoff comments, not more views today."""
    ranker = bt.CandidateRanker(bt.CANDIDATES_2022, bt.backtest_config())
    t = (bt.CUTOFF - timedelta(days=2)).isoformat().replace("+00:00", "Z")

    def copy(i, views, comments):
        return {"id": i, "snippet": {"title": "Zemmour au Trocadéro", "channelTitle": "BFMTV", "tags": [],
                                     "description": "", "publishedAt": t},
                "statistics": {"viewCount": str(views), bt.REACH_FIELD: comments}}
    viral_later = copy("later", 5_000_000, 10)     # most views today, few comments before the vote
    big_then = copy("then", 20_000, 900)
    assert [v["id"] for v in ranker.dedup([viral_later, big_then])] == ["then"]
    assert [v["id"] for v in ranker.dedup([big_then, viral_later])] == ["then"]
    # the live ranker still uses views
    live = bt.CandidateRanker(bt.CANDIDATES_2022)
    assert [v["id"] for v in live.dedup([big_then, viral_later])] == ["later"]
    # ties: earliest upload, then id, independent of input order
    a, b = copy("b", 1, 5), copy("a", 1, 5)
    assert [v["id"] for v in ranker.dedup([a, b])] == [v["id"] for v in ranker.dedup([b, a])] == ["a"]


def test_search_video_ids_uses_historical_window():
    calls = []
    pages = iter([
        {"items": [{"id": {"videoId": "one"}}], "nextPageToken": "next"},
        {"items": [{"id": {"videoId": "one"}}, {"id": {"videoId": "two"}}], "nextPageToken": "more"},
    ])

    def get(endpoint, **params):
        calls.append((endpoint, params))
        return next(pages)

    original = run_ranker.get
    run_ranker.get = get
    try:
        assert bt.search_video_ids("UCsample", 2) == (["one", "two"], False, 2)
        assert calls[0] == ("search", dict(part="snippet", type="video", channelId="UCsample",
                                          q="présidentielle", publishedAfter=bt.START.isoformat(),
                                          publishedBefore=bt.CUTOFF.isoformat(), maxResults=50))
        assert calls[1][1]["pageToken"] == "next"
        run_ranker.get = lambda *_args, **_kwargs: {"items": []}
        assert bt.search_video_ids("UCsample", 2) == ([], True, 1)
    finally:
        run_ranker.get = original


if __name__ == "__main__":
    test_search_video_ids_uses_historical_window()
    test_candidates_cover_the_field(); test_uses_precutoff_comments_not_views()
    test_count_comments_before(); test_cli_evaluate()
    test_field_is_fixed_when_a_candidate_has_no_videos(); test_evaluate_enforces_publication_window()
    test_comments_disabled_vs_api_failures(); test_zero_precutoff_comments_is_insufficient_data()
    test_capped_counts_are_excluded_by_default(); test_dedup_uses_time_correct_reach(); print("\nall backtest tests passed")
