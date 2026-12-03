"""Tests for stance.py on synthetic comments (written for the tests, not real users)."""
import csv
import json
import os
import tempfile

import stance
from candidate_ranker import CandidateRanker

R = CandidateRanker()
VIDEOS = [
    {"id": "lp", "snippet": {"title": "Marine Le Pen en meeting à Perpignan", "channelTitle": "BFMTV",
                             "publishedAt": "2026-11-20T10:00:00Z", "tags": [], "description": ""},
     "statistics": {"viewCount": "100000", "likeCount": "100", "commentCount": "10"}},
    {"id": "deb", "snippet": {"title": "Débat : Attal, Retailleau, Glucksmann, Mélenchon", "channelTitle": "LCI",
                              "publishedAt": "2026-11-21T10:00:00Z", "tags": [], "description": ""},
     "statistics": {"viewCount": "100000", "likeCount": "100", "commentCount": "10"}},
]


def c(i, vid, author, text):
    return {"videoId": vid, "commentId": f"c{i}", "author": author, "text": text, "publishedAt": "2026-11-21T12:00:00Z"}


COMMENTS = [
    c(1, "lp", "a1", "Bravo, enfin quelqu'un qui parle vrai 👏"),
    c(2, "lp", "a1", "Courage, on est avec vous"),                  # same author: counted once
    c(3, "lp", "a2", "Quelle honte, je ne voterai jamais pour elle"),
    c(4, "lp", "a3", "Le journaliste était bien préparé"),           # neutral towards the target
    c(5, "deb", "a4", "Débat intéressant"),                           # debate, names nobody → no target
    c(6, "deb", "a5", "Retailleau était brillant ce soir"),           # names a candidate → that target
    c(7, "lp", "a6", "Mélenchon est un menteur"),                     # names another candidate
]


def test_targets():
    attr = {v["id"]: R.attribution(v["snippet"]) for v in VIDEOS}
    assert stance.targets("Bravo", attr["lp"], R) == ["Marine Le Pen"]
    assert stance.targets("Débat intéressant", attr["deb"], R) == []
    assert stance.targets("Retailleau était brillant", attr["deb"], R) == ["Bruno Retailleau"]
    assert stance.targets("Mélenchon est un menteur", attr["lp"], R) == ["Jean-Luc Mélenchon"]


def test_lexicon():
    clf = stance.LexiconClassifier()
    cases = {
        "Bravo Marine, enfin quelqu'un qui parle vrai": "support",
        "Je ne voterai jamais pour lui": "oppose",
        "Je ne voterai pas pour Attal": "oppose",
        "Il n'est pas compétent": "oppose",
        "Je ne sais pas, mais bravo": "support",          # negation in another clause
        "Le plus brillant de tous": "support",           # "plus" is not a negation here
        "pas nul ce discours": "support",
        "Débat intéressant hier soir": "neutral",
        "🤡🤡🤡": "oppose",
    }
    for text, want in cases.items():
        assert clf.classify(text, "X")[0] == want, text


def test_aggregate_unique_authors():
    res = stance.aggregate(stance.label_comments(VIDEOS, COMMENTS, stance.LexiconClassifier(), R))
    lp = res["Marine Le Pen"]
    assert (lp["authors"], lp["comments"]) == (3, 4)
    assert (lp["support"], lp["oppose"], lp["neutral"]) == (1, 1, 1)
    assert lp["support_share"] == 0.5 and 0 < lp["support_share_ci95"][0] < 0.5 < lp["support_share_ci95"][1] < 1
    assert res["Bruno Retailleau"]["support"] == 1 and res["Jean-Luc Mélenchon"]["oppose"] == 1
    assert stance.wilson(0, 0) == (0.0, 1.0)


def test_labelling_roundtrip():
    d = tempfile.mkdtemp()
    path = os.path.join(d, "label.csv")
    n = stance.export_sample(VIDEOS, COMMENTS, 100, path, ranker=R)
    assert n == 6                                     # the untargeted debate comment is left out
    rows = list(csv.DictReader(open(path, encoding="utf-8-sig")))
    gold = {"c1": "support", "c2": "support", "c3": "oppose", "c4": "neutral", "c6": "support", "c7": "oppose"}
    for r in rows:
        r["label"] = gold[r["comment_id"]]
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader(); w.writerows(rows)
    ev = stance.evaluate_labels(path, stance.LexiconClassifier())
    assert ev["n"] == 6 and ev["accuracy"] == 1.0 and ev["macro_f1"] == 1.0


def test_cli_and_dashboard():
    d = tempfile.mkdtemp()
    vp, cp, sp, hp = (os.path.join(d, x) for x in ("v.json", "c.json", "s.json", "d.html"))
    json.dump(VIDEOS, open(vp, "w", encoding="utf-8"), ensure_ascii=False)
    json.dump(COMMENTS, open(cp, "w", encoding="utf-8"), ensure_ascii=False)
    stance.main(["classify", "--videos", vp, "--comments", cp, "--out", sp])
    out = json.load(open(sp, encoding="utf-8"))
    assert out["_backend"] == "lexicon" and "Marine Le Pen" in out["candidates"]
    import run_ranker, sys
    argv = sys.argv
    sys.argv = ["run_ranker.py", "--load", vp, "--stance", sp, "--html", hp]
    try:
        run_ranker.main()
    finally:
        sys.argv = argv
    html = open(hp, encoding="utf-8").read()
    assert "Soutien ou critique" in html and '"support_share"' in html
    # the bar labels are shares of all commenters, like the bars; the old note described another metric
    assert "Le pourcentage à droite est la part de soutien" not in html
    assert "neutrals included" in html and "t('stance.label', {s: pct(ps,0), o: pct(po,0)})" in html


def _http_error(reason, code=403):
    import io
    from urllib.error import HTTPError
    body = json.dumps({"error": {"code": code, "errors": [{"reason": reason}]}})
    return HTTPError("https://www.googleapis.com/youtube/v3/commentThreads", code, "Forbidden", {}, io.BytesIO(body.encode()))


def test_fetch_comments_disabled_vs_api_failures():
    import run_ranker
    original = run_ranker.get
    page = {"items": [{"id": "t1", "snippet": {"topLevelComment": {"snippet": {
        "textOriginal": "Bravo", "authorChannelId": {"value": "a"}, "publishedAt": "2026-11-21T12:00:00Z"}}}}]}

    def get(endpoint, **params):
        if params["videoId"] == "off":
            raise _http_error("commentsDisabled")
        return page
    try:
        run_ranker.get = get
        disabled = []
        out = stance.fetch_comments(["ok", "off"], disabled=disabled)
        assert [c["videoId"] for c in out] == ["ok"] and disabled == ["off"]
        for reason in ("quotaExceeded", "forbidden"):
            run_ranker.get = lambda endpoint, reason=reason, **params: (_ for _ in ()).throw(_http_error(reason))
            try:
                stance.fetch_comments(["ok"])
                raise AssertionError(f"{reason} was treated as no comments")
            except RuntimeError as e:
                assert reason in str(e)
    finally:
        run_ranker.get = original


def test_fetch_comments_before_cutoff():
    """#16: with a cutoff, only earlier comments, time ordering, and capped walks are flagged."""
    import os, tempfile
    from datetime import datetime, timezone
    import run_ranker
    cutoff = datetime(2022, 4, 8, 22, tzinfo=timezone.utc)

    def item(i, ts):
        return {"id": f"t{i}", "snippet": {"topLevelComment": {"snippet": {
            "textOriginal": f"Bravo Mélenchon {i}", "authorChannelId": {"value": f"a{i}"}, "publishedAt": ts}}}}
    pages = {   # newest first, like order=time
        "long": [{"items": [item(1, "2024-01-01T00:00:00Z"), item(2, "2022-04-08T22:00:00Z")], "nextPageToken": "p2"},
                 {"items": [item(3, "2022-04-08T21:59:59Z"), item(4, "2022-03-20T10:00:00Z")], "nextPageToken": "p3"},
                 {"items": [item(5, "2022-03-12T10:00:00Z")]}],
        "short": [{"items": [item(6, "2023-05-01T00:00:00Z"), item(7, "2022-04-01T00:00:00Z")]}],
    }
    calls = []

    def get(endpoint, **params):
        calls.append(params)
        return pages[params["videoId"]][{None: 0, "p2": 1, "p3": 2}[params.get("pageToken")]]
    original = run_ranker.get
    try:
        run_ranker.get = get
        incomplete = []
        out = stance.fetch_comments(["long", "short"], max_pages=2, before=cutoff, incomplete=incomplete)
        assert [c["commentId"] for c in out] == ["t3", "t4", "t7"]          # t2 is exactly at the cutoff
        assert all(p["order"] == "time" for p in calls)                      # relevance would use today's likes
        assert incomplete == ["long"]                                        # page cap hit before the end
        calls.clear(); incomplete = []
        out = stance.fetch_comments(["long"], max_pages=5, before=cutoff, incomplete=incomplete)
        assert [c["commentId"] for c in out] == ["t3", "t4", "t5"] and incomplete == []
        # without a cutoff, nothing changes: relevance order, every comment kept
        calls.clear()
        out = stance.fetch_comments(["short"], max_pages=3)
        assert len(out) == 2 and calls[0]["order"] == "relevance"
        try:
            stance.fetch_comments(["short"], before=datetime(2022, 4, 8))
            raise AssertionError("naive cutoff accepted")
        except ValueError:
            pass
        # CLI: --before writes the cutoff and incomplete videos; classify reads that format
        d = tempfile.mkdtemp()
        vids = os.path.join(d, "v.json"); comments = os.path.join(d, "c.json"); res = os.path.join(d, "s.json")
        json.dump([{"id": "long", "snippet": {"title": "Mélenchon à Marseille", "publishedAt": "2022-03-01T00:00:00Z"}}],
                  open(vids, "w", encoding="utf-8"))
        had_key = "YOUTUBE_API_KEY" in os.environ
        os.environ.setdefault("YOUTUBE_API_KEY", "test")
        stance.main(["fetch", "--videos", vids, "--out", comments, "--max-pages", "2", "--before", "2022-04-08T22:00:00Z"])
        saved = json.load(open(comments, encoding="utf-8"))
        assert saved["before"] == cutoff.isoformat() and saved["incomplete_videos"] == ["long"]
        assert [c["commentId"] for c in saved["comments"]] == ["t3", "t4"]
        stance.main(["classify", "--videos", vids, "--comments", comments, "--out", res])
        assert json.load(open(res, encoding="utf-8"))["candidates"]["Jean-Luc Mélenchon"]["comments"] == 2
        if not had_key:
            del os.environ["YOUTUBE_API_KEY"]
    finally:
        run_ranker.get = original


def test_fetch_before_drops_comments_edited_after_cutoff():
    """PR #20 review: a comment posted before the cutoff but edited after it has post-cutoff text."""
    from datetime import datetime, timezone
    import run_ranker
    cutoff = datetime(2022, 4, 8, 22, tzinfo=timezone.utc)

    def item(i, published, updated):
        return {"id": f"t{i}", "snippet": {"topLevelComment": {"snippet": {
            "textOriginal": f"texte {i}", "authorChannelId": {"value": f"a{i}"},
            "publishedAt": published, "updatedAt": updated}}}}
    page = {"items": [
        item(1, "2022-04-08T10:00:00Z", "2022-04-10T09:00:00Z"),   # edited two days after the cutoff
        item(2, "2022-04-08T10:00:00Z", "2022-04-08T22:00:00Z"),   # edited exactly at the cutoff
        item(3, "2022-04-08T10:00:00Z", "2022-04-08T21:00:00Z"),   # edited before the cutoff: kept
        item(4, "2022-04-01T10:00:00Z", "2022-04-01T10:00:00Z"),   # never edited: kept
    ]}
    original = run_ranker.get
    try:
        run_ranker.get = lambda endpoint, **params: page
        edited = []
        out = stance.fetch_comments(["v"], before=cutoff, edited=edited)
        assert [c["commentId"] for c in out] == ["t3", "t4"]
        assert [e["commentId"] for e in edited] == ["t1", "t2"]
        assert edited[0] == {"videoId": "v", "commentId": "t1", "publishedAt": "2022-04-08T10:00:00Z",
                             "updatedAt": "2022-04-10T09:00:00Z"}
        # live fetches (no cutoff) keep edited comments, as before
        assert len(stance.fetch_comments(["v"])) == 4
    finally:
        run_ranker.get = original


def test_historical_roster_survives_the_whole_workflow():
    """PR #20 review: a 2022-only candidate (Pécresse) must survive fetch, classify and export-sample."""
    import io
    from contextlib import redirect_stderr, redirect_stdout
    import run_ranker
    d = tempfile.mkdtemp()
    vids = os.path.join(d, "v.json"); comments = os.path.join(d, "c.json")
    res = os.path.join(d, "s.json"); sample = os.path.join(d, "label.csv")
    json.dump([{"id": "vp", "snippet": {"title": "Valérie Pécresse en meeting", "publishedAt": "2022-03-20T18:00:00Z"}}],
              open(vids, "w", encoding="utf-8"))
    page = {"items": [{"id": f"t{i}", "snippet": {"topLevelComment": {"snippet": {
        "textOriginal": text, "authorChannelId": {"value": f"a{i}"},
        "publishedAt": "2022-03-21T10:00:00Z", "updatedAt": "2022-03-21T10:00:00Z"}}}}
        for i, text in enumerate(["Bravo Pécresse, excellente", "Pécresse est une catastrophe, Zemmour bravo"])]}
    requested = []

    def get(endpoint, **params):
        requested.append(params["videoId"])
        return page
    original, had_key = run_ranker.get, "YOUTUBE_API_KEY" in os.environ
    os.environ.setdefault("YOUTUBE_API_KEY", "test")
    try:
        run_ranker.get = get
        cutoff = ["--before", "2022-04-08T22:00:00Z"]
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            # the live roster has no Pécresse: her video isn't even fetched
            stance.main(["fetch", "--videos", vids, "--out", comments] + cutoff)
            assert requested == [] and json.load(open(comments, encoding="utf-8"))["comments"] == []
            # the 2022 roster carries her through every step
            stance.main(["fetch", "--videos", vids, "--out", comments, "--candidates", "2022"] + cutoff)
            assert requested == ["vp"]
            assert json.load(open(comments, encoding="utf-8"))["candidates"] == "2022"
            stance.main(["classify", "--videos", vids, "--comments", comments, "--candidates", "2022", "--out", res])
            stance.main(["export-sample", "--videos", vids, "--comments", comments, "--candidates", "2022",
                         "--n", "10", "--out", sample])
        out = json.load(open(res, encoding="utf-8"))
        assert out["_candidates"] == "2022"
        pecresse = out["candidates"]["Valérie Pécresse"]
        # the lexicon splits clauses with the 2022 roster: support from a0, opposition from a1
        assert (pecresse["support"], pecresse["oppose"]) == (1, 1)
        assert out["candidates"]["Éric Zemmour"]["support"] == 1
        rows = list(csv.DictReader(open(sample, encoding="utf-8-sig")))
        assert {r["target"] for r in rows} == {"Valérie Pécresse", "Éric Zemmour"}
        # evaluate uses the same roster for the lexicon's target clauses
        for r in rows:
            r["label"] = "oppose" if r["target"] == "Valérie Pécresse" and "catastrophe" in r["text"] else "support"
        with open(sample, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
        buf = io.StringIO()
        with redirect_stdout(buf):
            stance.main(["evaluate", "--labels", sample, "--candidates", "2022"])
        assert json.loads(buf.getvalue())["accuracy"] == 1.0
        assert stance.roster("2022") is not stance.roster("2027")
        try:
            stance.roster("2017")
            raise AssertionError("unknown roster accepted")
        except ValueError:
            pass
    finally:
        run_ranker.get = original
        if not had_key:
            del os.environ["YOUTUBE_API_KEY"]


def test_split_debate_has_no_fallback_target():
    # regression: an unnamed comment under an evenly split debate went to whichever candidate came first
    for attr in ({"Dominique de Villepin": 0.5, "Jean-Luc Mélenchon": 0.5},
                 {"Jean-Luc Mélenchon": 0.5, "Dominique de Villepin": 0.5}):
        assert stance.targets("Bravo !", attr, R) == []
    three = {"Marine Le Pen": 0.4, "Gabriel Attal": 0.4, "Bruno Retailleau": 0.2}
    assert stance.targets("Bravo !", three, R) == []                  # tied leaders, below the share bar too
    assert stance.targets("Bravo !", {"Marine Le Pen": 0.6, "Jean-Luc Mélenchon": 0.4}, R) == ["Marine Le Pen"]
    assert stance.targets("Bravo !", {"Marine Le Pen": 0.45, "Gabriel Attal": 0.3, "Bruno Retailleau": 0.25}, R) == []


def test_lexicon_scores_only_the_target_clauses():
    # regression: "Bravo Villepin, Mélenchon est un menteur et un danger." was "oppose" for both
    clf = stance.LexiconClassifier()
    V, M = "Dominique de Villepin", "Jean-Luc Mélenchon"
    for text in ("Bravo Villepin, Mélenchon est un menteur et un danger.",
                 "Mélenchon est un menteur et un danger, bravo Villepin !",
                 "Villepin brillant mais Mélenchon nul",
                 "Bravo Villepin ! Mélenchon : quelle honte 🤡"):
        assert clf.classify(text, V)[0] == "support", text      # the praise is never opposition to Villepin
        assert clf.classify(text, M)[0] == "oppose", text
    # a cue before any name, or in a clause naming both, counts for nobody
    for text in ("Bravo, Villepin et Mélenchon débattent ce soir", "Honte : Villepin contre Mélenchon"):
        assert clf.classify(text, V)[0] == "neutral" and clf.classify(text, M)[0] == "neutral", text
    # a single named candidate still uses the whole comment
    assert clf.classify("Bravo, enfin quelqu'un de sérieux : Villepin", V)[0] == "support"
    # end to end: the mixed comment counts as support for Villepin and opposition for Mélenchon
    video = {"id": "d", "snippet": {"title": "Débat : Villepin face à Mélenchon", "channelTitle": "LCI",
             "publishedAt": "2026-11-21T10:00:00Z", "tags": [], "description": ""},
             "statistics": {"viewCount": "1000", "likeCount": "0", "commentCount": "1"}}
    res = stance.aggregate(stance.label_comments(
        [video], [c(1, "d", "a1", "Bravo Villepin, Mélenchon est un menteur et un danger.")], clf, R))
    assert (res[V]["support"], res[V]["oppose"]) == (1, 0) and (res[M]["support"], res[M]["oppose"]) == (0, 1)


def _stats(s, o, n):
    return {"authors": s + o + n, "comments": s + o + n, "support": s, "oppose": o, "neutral": n}


def test_support_ranking_flags_sparse_samples():
    cands = {"Marine Le Pen": _stats(180, 240, 90), "David Lisnard": _stats(70, 40, 30),
             "Teddy Riner": _stats(1, 0, 2),              # a single supportive comment
             "Jean-Luc Mélenchon": _stats(150, 120, 60), "Bruno Retailleau": _stats(0, 0, 4),
             "Dominique de Villepin": _stats(40, 10, 8)}
    attention = ["Marine Le Pen", "David Lisnard", "Teddy Riner", "Jean-Luc Mélenchon", "Dominique de Villepin",
                 "Bruno Retailleau"]
    rows = stance.support_ranking(cands, attention, min_expressed=30)
    by = {r["candidate"]: r for r in rows}
    ranked = [r["candidate"] for r in rows if r["support_rank"]]
    assert ranked == ["Dominique de Villepin", "David Lisnard", "Jean-Luc Mélenchon", "Marine Le Pen"]
    assert [by[n]["support_rank"] for n in ranked] == [1, 2, 3, 4]
    # 100 % support from one commenter is not evidence: listed, flagged, unranked, with a wide interval
    r = by["Teddy Riner"]
    assert r["support_share"] == 1.0 and r["sample"] == "sparse" and r["support_rank"] is None
    assert r["expressed"] == 1 and r["ci95"][0] < 0.3 and r["attention_rank"] == 3
    assert by["Bruno Retailleau"]["sample"] == "none" and by["Bruno Retailleau"]["support_share"] is None
    assert [r["candidate"] for r in rows[-2:]] == ["Teddy Riner", "Bruno Retailleau"]   # sparse, then none
    assert by["Marine Le Pen"]["attention_rank"] == 1 and by["Marine Le Pen"]["expressed"] == 420
    # the denominator excludes neutral commenters
    assert by["David Lisnard"]["support_share"] == 70 / 110
    # the threshold is configurable
    assert stance.support_ranking(cands, attention, min_expressed=1)[0]["candidate"] == "Teddy Riner"


def test_dashboard_shows_support_rank():
    import run_ranker, sys
    d = tempfile.mkdtemp()
    vp, sp, hp = (os.path.join(d, x) for x in ("v.json", "s.json", "d.html"))
    json.dump(VIDEOS, open(vp, "w", encoding="utf-8"), ensure_ascii=False)
    json.dump({"_backend": "lexicon", "candidates": {"Marine Le Pen": _stats(40, 10, 5), "Gabriel Attal": _stats(1, 0, 0)}},
              open(sp, "w", encoding="utf-8"), ensure_ascii=False)
    argv = sys.argv
    sys.argv = ["run_ranker.py", "--load", vp, "--stance", sp, "--stance-min-expressed", "20", "--html", hp]
    try:
        run_ranker.main()
    finally:
        sys.argv = argv
    html = open(hp, encoding="utf-8").read()
    assert "Classement par soutien des commentateurs" in html and "pas intention de vote" in html
    data = json.loads(html.split("const ALL = ", 1)[1].split(";\n", 1)[0])
    data = data["windows"][data["default_window"]]
    sr = {r["candidate"]: r for r in data["meta"]["stance_rank"]}
    assert sr["Marine Le Pen"]["support_rank"] == 1 and sr["Gabriel Attal"]["sample"] == "sparse"
    assert data["meta"]["stance_min_expressed"] == 20


def test_support_ranking_threshold_validation():
    # regression: min_expressed=0 made a neutral-only candidate "ok" with support_share None, and the sort
    # crashed with TypeError: bad operand type for unary -: 'NoneType'
    neutral_only = {"Candidate": {"support": 0, "oppose": 0, "neutral": 5, "authors": 5}}
    for bad in (0, -1, -30, 1.5, "30", True, None):
        try:
            stance.support_ranking(neutral_only, min_expressed=bad)
            raise AssertionError(f"accepted min_expressed={bad!r}")
        except ValueError:
            pass
    for ok in (1, 30):
        (row,) = stance.support_ranking(neutral_only, min_expressed=ok)
        assert row["sample"] == "none" and row["support_rank"] is None and row["support_share"] is None
    mixed = dict(neutral_only, Other={"support": 3, "oppose": 1, "neutral": 0, "authors": 4})
    rows = stance.support_ranking(mixed, min_expressed=1)
    assert [(r["candidate"], r["support_rank"], r["sample"]) for r in rows] == [("Other", 1, "ok"), ("Candidate", None, "none")]
    # the CLI rejects values below 1 before doing any work
    import run_ranker, sys, io
    from contextlib import redirect_stderr
    for bad in ("0", "-2", "abc"):
        argv = sys.argv
        sys.argv = ["run_ranker.py", "--load", "missing.json", "--stance", "missing.json", "--stance-min-expressed", bad]
        try:
            with redirect_stderr(io.StringIO()) as err:
                run_ranker.main()
            raise AssertionError(f"CLI accepted --stance-min-expressed {bad}")
        except SystemExit as e:
            assert e.code == 2 and "--stance-min-expressed" in err.getvalue()
        finally:
            sys.argv = argv


if __name__ == "__main__":
    test_targets(); test_lexicon(); test_aggregate_unique_authors(); test_labelling_roundtrip(); test_cli_and_dashboard()
    test_fetch_comments_disabled_vs_api_failures()
    test_fetch_comments_before_cutoff()
    test_fetch_before_drops_comments_edited_after_cutoff()
    test_historical_roster_survives_the_whole_workflow()
    test_split_debate_has_no_fallback_target()
    test_lexicon_scores_only_the_target_clauses()
    test_support_ranking_flags_sparse_samples()
    test_dashboard_shows_support_rank()
    test_support_ranking_threshold_validation()
    print("\nall stance tests passed")
