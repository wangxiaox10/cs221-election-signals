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


if __name__ == "__main__":
    test_targets(); test_lexicon(); test_aggregate_unique_authors(); test_labelling_roundtrip(); test_cli_and_dashboard()
    test_fetch_comments_disabled_vs_api_failures()
    print("\nall stance tests passed")
