"""Tests for polls.py on small synthetic fixtures (made-up numbers)."""
import json
import os
import tempfile
from datetime import date

from polls import build_reference, load_csv, load_nsppolls, main, select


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


if __name__ == "__main__":
    test_select_and_aggregate()
    test_all_waves_keeps_rolling()
    test_csv_and_cli()
    test_window_weeks()
    print("all poll tests passed")
