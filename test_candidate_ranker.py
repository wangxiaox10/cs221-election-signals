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


if __name__ == "__main__":
    test_matching(); test_split_attention(); test_dedup_and_ranking(); print("\nall tests passed")
