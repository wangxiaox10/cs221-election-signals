"""Tests for backtest_2022.py on a synthetic fixture (made-up videos; the polls are the real polls_2022.json)."""
import json
import random
from datetime import timedelta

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


if __name__ == "__main__":
    test_candidates_cover_the_field(); test_uses_precutoff_comments_not_views()
    test_count_comments_before(); test_cli_evaluate(); print("\nall backtest tests passed")
