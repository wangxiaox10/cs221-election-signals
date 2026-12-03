"""Tests for polls.py on small synthetic fixtures (made-up numbers)."""
import json
import os
import tempfile
from datetime import date

from datetime import timedelta

import bloc_polls
import elections
from polls import (Poll, aggregate, build_reference, known_on, load_csv, load_nsppolls, main,
                   publication_from_link, select)


def _nsp_fixture():
    def poll(pid, inst, end, sample, rolling, hyps, tour="Premier tour"):
        return {"id": pid, "nom_institut": inst, "debut_enquete": end, "fin_enquete": end, "rolling": rolling,
                "echantillon": sample, "lien": f"https://example.org/{pid}.pdf",
                "tours": [{"tour": tour, "hypotheses": [
                    {"hypothese": h, "sous_echantillon": sample * 0.8,
                     "candidats": [{"candidat": c, "intentions": v} for c, v in cands.items()]}
                    for h, cands in hyps]}]}
    return [
        # rolling series: two waves, only the latest should be kept
        poll("ifop1", "Ifop", "2022-04-05", 2000, True, [(None, {"Emmanuel Macron": 30, "Eric Zemmour": 10, "Anne Hidalgo": 2})]),
        poll("ifop2", "Ifop", "2022-04-07", 2000, True, [(None, {"Emmanuel Macron": 26, "Eric Zemmour": 9, "Anne Hidalgo": 2})]),
        # two hypotheses: the one with the modelled field should be chosen
        poll("elb", "Elabe", "2022-04-07", 1000, False, [
            ("Hypothèse Bertrand", {"Emmanuel Macron": 24, "Xavier Bertrand": 14, "Eric Zemmour": 12}),
            (None, {"Emmanuel Macron": 28, "Eric Zemmour": 8, "Anne Hidalgo": 3})]),
        # too old for the window
        poll("old", "BVA", "2022-02-01", 1000, False, [(None, {"Emmanuel Macron": 40, "Eric Zemmour": 20, "Anne Hidalgo": 5})]),
        # second round, ignored
        poll("t2", "Ipsos", "2022-04-07", 1000, False, [(None, {"Emmanuel Macron": 55, "Marine Le Pen": 45})], tour="Deuxième tour"),
    ]


def _write(obj, suffix=".json"):
    fd, path = tempfile.mkstemp(suffix=suffix)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(obj if isinstance(obj, str) else json.dumps(obj))
    return path


def test_select_and_aggregate():
    polls = load_nsppolls(_write(_nsp_fixture()))
    assert len(polls) == 6                                   # 5 polls, Elabe has 2 hypotheses
    field = ["Emmanuel Macron", "Éric Zemmour", "Anne Hidalgo"]
    chosen = select(polls, 1, date(2022, 4, 8), 14, field)
    assert sorted(p.id for p in chosen) == ["elb", "ifop2"]  # latest Ifop wave, no old/2nd-round poll
    assert next(p for p in chosen if p.id == "elb").hypothesis is None
    ref = build_reference(polls, 1, date(2022, 4, 8), 14, 5.0, field)
    assert ref["_round"] == 1 and {p["round"] for p in ref["_polls"]} == {1}   # each poll says its round (#29)
    # same end date and sample-weighted: Ifop (sample 1600) outweighs Elabe (800)
    assert 26 < ref["Emmanuel Macron"] < 28
    assert "Éric Zemmour" in ref and "Eric Zemmour" not in ref  # renamed to the field's spelling
    assert ref["_as_of"] == "2022-04-08" and len(ref["_polls"]) == 2
    assert ref["_spread"]["Emmanuel Macron"] == [26.0, 28.0]


def test_all_waves_keeps_rolling():
    polls = load_nsppolls(_write(_nsp_fixture()))
    chosen = select(polls, 1, date(2022, 4, 8), 14, None, per_institute="all")
    assert {"ifop1", "ifop2", "elb"} <= {p.id for p in chosen}


def test_csv_and_cli():
    rows = ("poll_id,institute,fieldwork_start,fieldwork_end,sample,rolling,round,hypothesis,candidate,pct,link\n"
            "a,Ifop,2026-11-18,2026-11-20,1000,0,1,,Marine Le Pen,33,https://x\n"
            "a,Ifop,2026-11-18,2026-11-20,1000,0,1,,Édouard Philippe,\"17,5\",https://x\n"
            "b,Elabe,2026-11-19,2026-11-21,1000,0,1,,Marine Le Pen,31,https://y\n"
            "b,Elabe,2026-11-19,2026-11-21,1000,0,1,,Édouard Philippe,16,https://y\n")
    path = _write(rows, ".csv")
    polls = load_csv(path)
    assert len(polls) == 2 and polls[0].shares["Édouard Philippe"] == 17.5
    out = _write("", ".json")
    main(["--csv", path, "--before", "2026-11-22", "--out", out])
    ref = json.load(open(out, encoding="utf-8"))
    assert 31 < ref["Marine Le Pen"] < 33 and len(ref["_polls"]) == 2
    from run_ranker import load_polls
    assert set(load_polls(out)) == {"Marine Le Pen", "Édouard Philippe"}   # metadata keys ignored



def test_window_weeks():
    path = _write(_nsp_fixture())
    out = _write("")
    args = ["--nsppolls", path, "--before", "2022-04-08", "--out", out]
    for flags, expected_days, expected_ids in [
        ([], 14, {"elb", "ifop2"}),
        (["--window-weeks", "1"], 7, {"elb", "ifop2"}),
        (["--window-weeks", "12"], 84, {"elb", "ifop2", "old"}),
        (["--window", "7"], 7, {"elb", "ifop2"}),
    ]:
        main(args + flags)
        with open(out, encoding="utf-8") as stream:
            reference = json.load(stream)
        assert f"ending {expected_days} days before" in reference["_method"]
        assert {poll["id"] for poll in reference["_polls"]} == expected_ids

    for flags in (["--window-weeks", "0"], ["--window-weeks", "13"],
                  ["--window-weeks", "2", "--window", "7"]):
        try:
            main(args + flags)
        except SystemExit as error:
            assert error.code == 2
        else:
            raise AssertionError(f"Accepted invalid window options: {flags}")


def _poll(pid, inst, shares, end=date(2022, 4, 7), sample=1000):
    return Poll(id=pid, institute=inst, end=end, sample=sample, round=1, hypothesis=None, shares=shares)


def test_incompatible_lineups_are_not_mixed():
    # regression: two equal-weight polls with different line-ups used to average to A 60, B 40, C 40 (140 %)
    polls = [_poll("p1", "Ifop", {"A": 60, "B": 40}), _poll("p2", "Elabe", {"A": 60, "C": 40})]
    for field in (None, ["A", "B"], ["A", "C"]):
        ref = build_reference(polls, 1, date(2022, 4, 8), 14, 5.0, field)
        shares = {k: v for k, v in ref.items() if not k.startswith("_")}
        assert abs(sum(shares.values()) - 100) < 1e-9, (field, shares)
        assert len(shares) == 2 and len(ref["_polls"]) == 1 and len(ref["_excluded"]) == 1
    assert "B" in build_reference(polls, 1, date(2022, 4, 8), 14, 5.0, ["A", "B"])
    assert "C" in build_reference(polls, 1, date(2022, 4, 8), 14, 5.0, ["A", "C"])
    # aggregate() itself refuses mixed line-ups
    try:
        aggregate(polls, date(2022, 4, 8))
        assert False, "aggregate accepted mixed line-ups"
    except ValueError:
        pass


def test_lineup_choice_and_institute_dedup_order():
    # the line-up covered by more institutes wins when both match the field equally
    polls = [_poll("i1", "Ifop", {"A": 50, "B": 30, "C": 20}), _poll("e1", "Elabe", {"A": 52, "B": 28, "C": 20}),
             _poll("h1", "Harris", {"A": 55, "B": 45, "D": 0.0001})]
    ref = build_reference(polls, 1, date(2022, 4, 8), 14, 5.0, ["A", "B", "C", "D"])
    assert {p["id"] for p in ref["_polls"]} == {"i1", "e1"} and [x["id"] for x in ref["_excluded"]] == ["h1"]
    # an institute's newer poll with another line-up must not knock out its comparable older poll
    polls = [_poll("ifop-old", "Ifop", {"A": 50, "B": 50}, end=date(2022, 4, 5)),
             _poll("ifop-new", "Ifop", {"A": 50, "C": 50}, end=date(2022, 4, 7)),
             _poll("elabe", "Elabe", {"A": 40, "B": 60}, end=date(2022, 4, 6))]
    chosen = select(polls, 1, date(2022, 4, 8), 14, ["A", "B"])
    assert sorted(p.id for p in chosen) == ["elabe", "ifop-old"]


def test_equivalent_spellings_are_one_candidate():
    # regression: without --field, "Éric Zemmour" and "Eric Zemmour" passed the line-up check but were
    # averaged as two rows (Macron 60 + Zemmour 40 + Zemmour 40 = 140 %)
    polls = [_poll("p1", "Ifop", {"Emmanuel Macron": 60, "Éric Zemmour": 40}),
             _poll("p2", "Elabe", {"Emmanuel Macron": 60, "Eric Zemmour": 40})]
    ref = build_reference(polls, 1, date(2022, 4, 8))
    shares = {k: v for k, v in ref.items() if not k.startswith("_")}
    assert {p["id"] for p in ref["_polls"]} == {"p1", "p2"} and ref["_excluded"] == []
    assert shares == {"Emmanuel Macron": 60.0, "Éric Zemmour": 40.0}       # one Zemmour row, accented
    assert abs(sum(shares.values()) - 100) < 1e-9
    assert ref["_spread"] == {"Emmanuel Macron": [60.0, 60.0], "Éric Zemmour": [40.0, 40.0]}
    # same through the default CLI run (no --field)
    rows = ("poll_id,institute,fieldwork_start,fieldwork_end,sample,rolling,round,hypothesis,candidate,pct,link\n"
            "p1,Ifop,2022-04-06,2022-04-07,1000,0,1,,Emmanuel Macron,60,\n"
            "p1,Ifop,2022-04-06,2022-04-07,1000,0,1,,Éric Zemmour,40,\n"
            "p2,Elabe,2022-04-06,2022-04-07,1000,0,1,,Emmanuel Macron,60,\n"
            "p2,Elabe,2022-04-06,2022-04-07,1000,0,1,,Eric Zemmour,40,\n")
    out = _write("", ".json")
    main(["--csv", _write(rows, ".csv"), "--before", "2022-04-08", "--out", out])
    cli = json.load(open(out, encoding="utf-8"))
    assert len(cli["_polls"]) == 2
    assert {k: v for k, v in cli.items() if not k.startswith("_")} == {"Emmanuel Macron": 60.0, "Éric Zemmour": 40.0}
    # a --field spelling still wins for display
    ref = build_reference(polls, 1, date(2022, 4, 8), field_names=["Emmanuel Macron", "Eric Zemmour"])
    assert "Eric Zemmour" in ref and "Éric Zemmour" not in ref
    # one poll listing the same candidate twice is a data error
    try:
        aggregate([_poll("bad", "BVA", {"Eric Zemmour": 20, "Éric Zemmour": 20, "Emmanuel Macron": 60})], date(2022, 4, 8))
        assert False, "aggregate accepted a duplicated candidate"
    except ValueError:
        pass


# --------------------------------------------------------------------------- #17: when a poll was known
N = "https://www.commission-des-sondages.fr/notices/files/notices/"


def test_publication_date_from_notice_links():
    e = date(2022, 4, 5)
    ok = {N + "2022/avril/9550-kantar-vague-4-le-6-avril.pdf": date(2022, 4, 6),
          N + "2022/avril/9558-odoxa-l-obs-le-mascaret-7-avril.pdf": date(2022, 4, 7),
          N + "2022/avril/9564-elabe-bfmtv-le-08-04.pdf": date(2022, 4, 8),
          N + "2022/avril/1-x-le-5-avril.pdf": date(2022, 4, 5)}              # same day counts
    for link, want in ok.items():
        assert publication_from_link(link, e) == want, link
    assert publication_from_link(N + "2022/mars/1-x-1er-mars.pdf", date(2022, 2, 27)) == date(2022, 3, 1)
    assert publication_from_link(N + "2027/janvier/1-x-le-3-janvier.pdf", date(2026, 12, 30)) == date(2027, 1, 3)
    assert publication_from_link(N + "2022/fevrier/1-x-12-février.pdf", date(2022, 2, 10)) == date(2022, 2, 12)
    for link in (N + "2022/avril/9562-ifop-dates-du-08-04-2022.pdf",               # fieldwork dates
                 N + "2022/avril/9561-harris-interactive-challenges-v41.pdf",     # no date
                 N + "2022/avril/1-x-le-8-avril-11h-du-soir.pdf",                 # date not at the end
                 "https://cdn.example.org/20220408_notice.pdf", "",               # not a notice
                 N + "2022/avril/1-x-le-4-avril.pdf",                             # before fieldwork ended
                 N + "2022/mai/1-x-le-30-mai.pdf",                                # weeks later: something else
                 N + "2022/fevrier/1-x-le-31-fevrier.pdf"):                       # no such day
        assert publication_from_link(link, e) is None, link


def test_known_on_prefers_the_publication_date():
    p = _poll("a", "Ifop", {"A": 50, "B": 50}, end=date(2022, 3, 1))
    assert known_on(p) == date(2022, 3, 2) and known_on(p, 0) == date(2022, 3, 1) and known_on(p, 3) == date(2022, 3, 4)
    p.published = date(2022, 3, 6)
    assert known_on(p, 0) == known_on(p, 3) == date(2022, 3, 6)
    try:
        known_on(p, -1)
        raise AssertionError("negative lag accepted")
    except ValueError:
        pass


def test_snapshot_as_of_only_uses_polls_known_then():
    T = date(2022, 3, 10)
    shares = {"A": 40, "B": 35, "C": 25}
    late = _poll("late", "Ifop", shares, end=T - timedelta(days=2))
    late.published = T + timedelta(days=1)            # fielded before T, read after T: a leak
    on_t = _poll("ont", "Elabe", shares, end=T - timedelta(days=1))
    on_t.published = T                                # published on T: known
    lagged = _poll("lag", "BVA", shares, end=T - timedelta(days=1))      # no date: end + lag
    old = _poll("old", "Odoxa", shares, end=T - timedelta(days=6))
    polls = [late, on_t, lagged, old]
    ids = lambda ps: sorted(p.id for p in ps)
    assert ids(select(polls, 1, as_of=T, lag_days=1, window_days=14)) == ["lag", "old", "ont"]
    assert ids(select(polls, 1, as_of=T, lag_days=2, window_days=14)) == ["old", "ont"]
    assert ids(select(polls, 1, as_of=T - timedelta(days=7), lag_days=1)) == []
    # the older rule (fieldwork ended by `before`) still takes everything fielded by then
    assert ids(select(polls, 1, before=T, window_days=14)) == ["lag", "late", "old", "ont"]
    ref = build_reference(polls, 1, window_days=14, known_by=T, lag_days=1)
    assert ref["_as_of"] == T.isoformat() and "late" not in {p["id"] for p in ref["_polls"]}
    assert "only polls known by 2022-03-10" in ref["_method"] and "(1 of 3 polls)" in ref["_method"]
    assert {p["id"]: p["published"] for p in ref["_polls"]}["ont"] == "2022-03-10"
    assert "polls selected by fieldwork end" in build_reference(polls, 1, before=T)["_method"]


def test_csv_published_column_and_cli_as_of():
    rows = ["poll_id,institute,fieldwork_start,fieldwork_end,sample,rolling,round,hypothesis,candidate,pct,link,published"]
    for pid, inst, end, pub, link in (("p1", "Ifop", "2022-03-07", "2022-03-11", ""),
                                      ("p2", "Elabe", "2022-03-08", "", N + "2022/mars/1-elabe-le-9-mars.pdf"),
                                      ("p3", "BVA", "2022-03-09", "", "")):
        rows += [f"{pid},{inst},{end},{end},1000,0,1,,{c},{v},{link},{pub}" for c, v in (("A", 50), ("B", 30), ("C", 20))]
    path = _write("\n".join(rows) + "\n", ".csv")
    polls = {p.id: p for p in load_csv(path)}
    assert polls["p1"].published == date(2022, 3, 11) and polls["p2"].published == date(2022, 3, 9)
    assert polls["p3"].published is None
    out = _write("{}")
    main(["--csv", path, "--as-of", "2022-03-10", "--publication-lag", "1", "--out", out])
    ref = json.load(open(out, encoding="utf-8"))
    assert sorted(p["id"] for p in ref["_polls"]) == ["p2", "p3"]       # p1 was published on the 11th
    try:
        main(["--csv", path, "--as-of", "2022-03-10", "--before", "2022-03-10", "--out", out])
        raise AssertionError("--as-of and --before together")
    except SystemExit:
        pass


def test_bloc_snapshots_use_publication_dates():
    e = elections.get("pres2022")
    T = date(2022, 3, 10)
    p = _poll("x", "Ifop", {"Emmanuel Macron": 30, "Marine Le Pen": 20, "Jean-Luc Mélenchon": 15}, end=T - timedelta(days=5))
    assert bloc_polls.known(p, T, 2)                   # end + 2 days is before T
    p.published = T + timedelta(days=1)
    assert not bloc_polls.known(p, T, 2)               # but it came out after T
    assert bloc_polls.bloc_average([p], e, T, lag_days=2) is None
    snap = bloc_polls.bloc_average([p], e, T + timedelta(days=1), lag_days=2)
    assert snap["polls"][0]["published"] == "2022-03-11" and "(1 of 1 polls)" in snap["method"]


def test_inconsistent_publication_dates_and_late_fieldwork_are_excluded():
    e = elections.get("pres2022")
    shares = {"Emmanuel Macron": 30, "Marine Le Pen": 20, "Jean-Luc Mélenchon": 15}
    # the reviewer's case: marked published on the 1st, fieldwork ending on the 4th
    p = _poll("bad", "Ifop", shares, end=date(2022, 3, 4))
    p.published = date(2022, 3, 1)
    assert known_on(p, 1) == date(2022, 3, 5)                         # ignored: fieldwork end + lag
    assert not bloc_polls.known(p, date(2022, 3, 2), 1)
    assert bloc_polls.bloc_average([p], e, date(2022, 3, 2), lag_days=1) is None
    # even with a consistent publication date, fieldwork ending after the snapshot is excluded
    q = _poll("q", "Elabe", shares, end=date(2022, 3, 4))
    q.published = date(2022, 3, 4)
    good = _poll("ok", "BVA", shares, end=date(2022, 2, 28))
    good.published = date(2022, 3, 1)
    snap = bloc_polls.bloc_average([p, q, good], e, date(2022, 3, 2), lag_days=1)
    assert [x["id"] for x in snap["polls"]] == ["ok"]
    # by the 5th all three are fielded and readable (bad via fieldwork end + lag)
    later = bloc_polls.bloc_average([p, q, good], e, date(2022, 3, 5), lag_days=1)
    assert sorted(x["id"] for x in later["polls"]) == ["bad", "ok", "q"]
    # the poll snapshot (select) too: the inconsistent date doesn't make it known early
    assert [x.id for x in select([p, good], 1, as_of=date(2022, 3, 2), lag_days=1)] == ["ok"]
    # loaders drop an inconsistent explicit date (the notice-link parser already rejects them)
    rows = ["poll_id,institute,fieldwork_start,fieldwork_end,sample,rolling,round,hypothesis,candidate,pct,link,published",
            "b,Ifop,2022-03-02,2022-03-04,1000,0,1,,A,60,,2022-03-01", "b,Ifop,2022-03-02,2022-03-04,1000,0,1,,B,40,,2022-03-01",
            "g,BVA,2022-03-02,2022-03-04,1000,0,1,,A,55,,2022-03-04", "g,BVA,2022-03-02,2022-03-04,1000,0,1,,B,45,,2022-03-04"]
    loaded = {x.id: x for x in load_csv(_write("\n".join(rows) + "\n", ".csv"))}
    assert loaded["b"].published is None and loaded["g"].published == date(2022, 3, 4)



def test_require_published_leaves_out_polls_dated_by_the_lag():
    """2022 backtest reference (PR #54 review): with require_published, a poll without a recorded
    publication date is left out rather than dated by fieldwork end + lag."""
    from datetime import date
    dated = Poll(id="a", institute="A", end=date(2022, 4, 5), sample=1000, round=1, hypothesis=None,
                 shares={"X": 60, "Y": 40}, published=date(2022, 4, 6))
    undated = Poll(id="b", institute="B", end=date(2022, 4, 4), sample=1000, round=1, hypothesis=None,
                   shares={"X": 50, "Y": 50})
    assert {p.id for p in select([dated, undated], as_of=date(2022, 4, 7), window_days=7)} == {"a", "b"}
    assert [p.id for p in select([dated, undated], as_of=date(2022, 4, 7), window_days=7, require_published=True)] == ["a"]
    ref = build_reference([dated, undated], known_by=date(2022, 4, 7), window_days=7, require_published=True)
    assert [q["id"] for q in ref["_polls"]] == ["a"] and ref["X"] == 60
    assert "only polls with a recorded publication date" in ref["_method"]

if __name__ == "__main__":
    test_select_and_aggregate()
    test_all_waves_keeps_rolling()
    test_csv_and_cli()
    test_window_weeks()
    test_incompatible_lineups_are_not_mixed()
    test_lineup_choice_and_institute_dedup_order()
    test_equivalent_spellings_are_one_candidate()
    test_publication_date_from_notice_links()
    test_known_on_prefers_the_publication_date()
    test_snapshot_as_of_only_uses_polls_known_then()
    test_csv_published_column_and_cli_as_of()
    test_bloc_snapshots_use_publication_dates()
    test_inconsistent_publication_dates_and_late_fieldwork_are_excluded()
    test_require_published_leaves_out_polls_dated_by_the_lag()
    print("all poll tests passed")
