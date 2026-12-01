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
    assert "neutres compris" in html and "% pour · ${fmt(po,0)} % contre" in html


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
    data = json.loads(html.split("const D = ", 1)[1].split(";\n", 1)[0])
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
    test_split_debate_has_no_fallback_target()
    test_lexicon_scores_only_the_target_clauses()
    test_support_ranking_flags_sparse_samples()
    test_dashboard_shows_support_rank()
    test_support_ranking_threshold_validation()
    print("\nall stance tests passed")
