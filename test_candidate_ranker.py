"""Synthetic sanity tests — numbers are made up, not real YouTube data or polls."""
from datetime import datetime, timedelta, timezone

from candidate_ranker import CandidateRanker, Candidate, RankerConfig, calibrate, normalize, print_report

NOW = datetime(2026, 11, 27, tzinfo=timezone.utc)


def vid(i, title, ch, days_ago, views, likes=0, comments=0, tags=None, desc=""):
    return {"id": f"v{i}", "snippet": {"title": title, "channelTitle": ch, "tags": tags or [],
            "description": desc, "publishedAt": (NOW - timedelta(days=days_ago)).isoformat()},
            "statistics": {"viewCount": str(views), "likeCount": str(likes), "commentCount": str(comments)}}


def test_matching():
    r = CandidateRanker()
    assert r.attribution({"title": "Jean-Marie Le Pen : retour sur sa vie"}) == {}
    assert "Marine Le Pen" in r.attribution({"title": "Marine LE PEN en meeting"})
    a = r.attribution({"title": "Jordan Bardella sur BFMTV"})
    assert 0 < a["Marine Le Pen"] <= 1                       # proxy counted
    assert r.attribution({"title": "Philippe Martinez"}) == {}  # no false Édouard Philippe
    assert "Nicolas Dupont-Aignan" in r.attribution({"title": "Dupont Aignan candidat"})
    assert normalize("Mélenchon") == "melenchon"


def test_split_attention():
    r = CandidateRanker()
    a = r.attribution({"title": "Débat : Attal, Retailleau, Glucksmann, Mélenchon"})
    assert len(a) == 4 and abs(sum(a.values()) - 1) < 1e-9


def test_dedup_and_ranking():
    vids = [
        vid(1, "Mélenchon au Bourget", "franceinfo", 2, 400_000, 9000, 3000),
        vid(2, "Mélenchon au Bourget", "BFMTV", 2, 100_000, 1000, 200),   # duplicate clip
        vid(3, "Marine Le Pen : le programme", "franceinfo", 1, 300_000, 8000, 2500),
        vid(4, "Édouard Philippe interview", "LCI", 5, 120_000, 2000, 400),
        vid(5, "Attal face aux jeunes", "hugodecrypte", 3, 900_000, 60000, 9000),
        vid(6, "Retailleau : la sécurité", "CNEWS", 40, 800_000, 5000, 1000),  # old → decayed
    ]
    # a spammy channel posting many small Le Pen clips shouldn't swamp everything
    vids += [vid(100 + k, f"Le Pen extrait {k}", "spamchannel", 1, 5_000, 10, 2) for k in range(30)]
    ranking = CandidateRanker(config=RankerConfig(n_bootstrap=200)).rank(vids, now=NOW)
    names = [x["candidate"] for x in ranking]
    assert names.index("Gabriel Attal") < names.index("Bruno Retailleau")
    assert abs(sum(x["share"] for x in ranking) - 1) < 1e-9
    fake_poll = {"Marine Le Pen": 33, "Jean-Luc Mélenchon": 13, "Édouard Philippe": 16,
                 "Gabriel Attal": 8, "Bruno Retailleau": 9}
    cal = calibrate(ranking, fake_poll)
    assert 0.2 <= cal["alpha"] <= 3.0
    print_report(ranking, cal)

def test_title_decides_attribution():
    r = CandidateRanker()
    # description names someone else in passing: ignored because the title names a candidate
    a = r.attribution({"title": "Bruno Retailleau face à ses dossiers",
                       "description": "Avec David Lisnard et Gabriel Attal en plateau"})
    assert list(a) == ["Bruno Retailleau"]
    # SEO tags don't attribute candidates by default
    assert r.attribution({"title": "48h à l'INSEP", "tags": ["jean luc mélenchon"]}) == {}
    # no candidate in the title: the description head is used, proxies are not
    assert list(r.attribution({"title": "Le grand débat", "description": "Avec Marine Tondelier"})) == ["Marine Tondelier"]
    assert r.attribution({"title": "Le grand débat", "description": "Le RN et LFI s'opposent"}) == {}


def test_load_polls_and_dashboard(tmp=None):
    import json, os, tempfile
    from run_ranker import load_polls, coverage
    from dashboard import build_dashboard
    d = tempfile.mkdtemp()
    zero = os.path.join(d, "zero.json"); json.dump({"Marine Le Pen": 0, "_source": "x"}, open(zero, "w"))
    assert load_polls(zero) is None
    full = os.path.join(d, "full.json"); json.dump({"_source": "x", "Marine Le Pen": 30, "Gabriel Attal": 10}, open(full, "w"))
    assert load_polls(full) == {"Marine Le Pen": 30.0, "Gabriel Attal": 10.0}
    vids = [vid(i, t, ch, days, views, views // 50, views // 200) for i, (t, ch, days, views) in enumerate([
        ("Marine Le Pen en meeting", "franceinfo", 1, 300_000), ("Mélenchon au Bourget", "BFMTV", 9, 200_000),
        ("Attal face aux jeunes", "LCI", 15, 100_000), ("Retailleau : la sécurité", "franceinfo", 3, 50_000)])]
    r = CandidateRanker(config=RankerConfig(n_bootstrap=50))
    rows = r.video_table(vids, now=NOW)
    ranking = r.rank(vids, now=NOW, rows=rows)
    html = build_dashboard(rows, ranking, None, {"coverage": coverage(vids, 30), "title": "t</script>"})
    assert html.startswith("<!DOCTYPE html>") and "<\\/script>" in html and "Marine Le Pen" in html


def _pages(*pages):
    """Mock playlistItems pages: each page is a list of (video_id, days_ago); all but the last get a token."""
    out = []
    for i, items in enumerate(pages):
        page = {"items": [{"contentDetails": {"videoId": v, "videoPublishedAt":
                           (NOW - timedelta(days=d)).isoformat().replace("+00:00", "Z")}} for v, d in items]}
        if i < len(pages) - 1:
            page["nextPageToken"] = f"p{i + 1}"
        out.append(page)
    return out


def _walk(pages, limit, since_days=30):
    import run_ranker
    it, calls = iter(pages), []
    original = run_ranker.get
    run_ranker.get = lambda endpoint, **params: (calls.append(params.get("pageToken")), next(it))[1]
    try:
        ids, complete = run_ranker.video_ids_since("PL", NOW - timedelta(days=since_days), limit)
    finally:
        run_ranker.get = original
    return ids, complete, len(calls)


def test_video_ids_since_cap():
    # overflowing final page: 4 in-window videos, limit 3 -> capped and incomplete
    assert _walk(_pages([("a", 1), ("b", 2), ("c", 3), ("d", 4)]), 3)[:2] == (["a", "b", "c"], False)
    # overflow on a later page
    assert _walk(_pages([("a", 1), ("b", 2)], [("c", 3), ("d", 4)]), 3)[:2] == (["a", "b", "c"], False)
    # exact fit, playlist ends
    assert _walk(_pages([("a", 1), ("b", 2), ("c", 3)]), 3)[:2] == (["a", "b", "c"], True)
    # exact fit, next item on the same page is outside the window
    assert _walk(_pages([("a", 1), ("b", 2), ("c", 3), ("old", 40)]), 3)[:2] == (["a", "b", "c"], True)
    # exact fit at a page boundary: one extra page confirms the window ends
    ids, complete, calls = _walk(_pages([("a", 1), ("b", 2), ("c", 3)], [("old", 40)]), 3)
    assert (ids, complete, calls) == (["a", "b", "c"], True, 2)
    # exact fit at a page boundary, but more in-window videos follow
    assert _walk(_pages([("a", 1), ("b", 2), ("c", 3)], [("d", 4)]), 3)[:2] == (["a", "b", "c"], False)
    # under the cap
    assert _walk(_pages([("a", 1), ("old", 40)]), 3)[:2] == (["a"], True)


def test_channel_ids_are_looked_up_by_id():
    # LCP has no usable handle, so it is listed by channel ID; an ID must never be sent as a handle.
    import run_ranker
    calls, original = [], run_ranker.get
    channel = {"id": "UCHGFbA0KWBgf6gMbyUCZeCQ", "snippet": {"title": "LCP - Assemblée nationale", "country": "FR"},
               "contentDetails": {"relatedPlaylists": {"uploads": "UUlcp"}}}
    run_ranker.get = lambda endpoint, **params: (calls.append(params), {"items": [channel]})[1]
    try:
        assert run_ranker.resolve_channel("UCHGFbA0KWBgf6gMbyUCZeCQ", "lcp") == ("LCP - Assemblée nationale", "UUlcp")
        assert run_ranker.resolve_channel("@rtl_france", "rtl") is None   # resolved title is not RTL: skipped
    finally:
        run_ranker.get = original
    assert calls[0].get("id") == "UCHGFbA0KWBgf6gMbyUCZeCQ" and "forHandle" not in calls[0]
    assert calls[1].get("forHandle") == "rtl_france" and "id" not in calls[1]
    # the handles that did not resolve in the November 2026 runs are gone from the panel
    assert "@RTLFrance" not in run_ranker.CHANNELS and "@LCP" not in run_ranker.CHANNELS
    assert run_ranker.CHANNELS["@rtl_france"] == "rtl" and run_ranker.CHANNELS["UCHGFbA0KWBgf6gMbyUCZeCQ"] == "lcp"


if __name__ == "__main__":
    test_matching(); test_split_attention(); test_title_decides_attribution(); test_dedup_and_ranking(); test_load_polls_and_dashboard(); test_video_ids_since_cap(); test_channel_ids_are_looked_up_by_id(); print("\nall tests passed")
