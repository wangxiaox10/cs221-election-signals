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


if __name__ == "__main__":
    test_matching(); test_split_attention(); test_title_decides_attribution(); test_dedup_and_ranking(); test_load_polls_and_dashboard(); print("\nall tests passed")
