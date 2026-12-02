"""Tests for elections.py, bloc_polls.py and evaluate_cv.py (#19), on synthetic polls and samples."""
import io
import os
import tempfile
from contextlib import redirect_stdout
from datetime import date, timedelta

import numpy as np

import backtest_2022 as bt
import bloc_polls as bp
import elections as el
import evaluate_cv as cv
from polls import Poll


# --------------------------------------------------------------------------- registry

def test_registry_is_consistent():
    assert el.check() == []
    for key in el.HISTORICAL:
        e = el.get(key)
        assert abs(sum(e.result_blocs("coarse").values()) - 100) < 0.1
        assert set(e.result_blocs("coarse")) <= set(el.COARSE)
        assert e.cutoff.date() < e.vote_date
    # 2022 matches the backtest's official figures exactly
    assert el.get("pres2022").results == bt.OFFICIAL_2022
    # 2017 shares come from the Conseil constitutionnel vote counts
    assert el.get("pres2017").results["Emmanuel Macron"] == 24.01
    assert el.get("pres2017").results["Nathalie Arthaud"] == 0.64


def test_blocs_and_levels():
    e = el.get("pres2022")
    assert e.bloc_of("Eric Zemmour") == "reconquete"          # accent-insensitive
    assert e.bloc_of(None, "« ext. gauche »") == "far_left"    # party fallback for unnamed poll rows
    assert e.bloc_of("Nobody") is None
    assert el.to_level("lfi", "coarse") == "left" and el.to_level("lfi", "fine") == "lfi"
    coarse = e.result_blocs("coarse")
    assert abs(coarse["left"] - (21.95 + 4.63 + 2.28 + 1.75 + 0.77 + 0.56)) < 1e-9
    assert abs(coarse["far_right"] - (23.15 + 7.07)) < 1e-9
    # the legislative NFP only exists at the coarse level, as the whole left
    assert el.get("leg2024").result_blocs("coarse")["left"] == 27.99
    for bad in (lambda: el.to_level("nope"), lambda: el.to_level("lfi", "medium"), lambda: el.get("pres1995")):
        try:
            bad(); raise AssertionError("accepted")
        except ValueError:
            pass


# --------------------------------------------------------------------------- bloc poll averages

def _poll(pid, institute, end, shares, hypothesis=None, sample=1000, round_=1):
    return Poll(id=pid, institute=institute, end=end, sample=sample, round=round_, hypothesis=hypothesis, shares=shares)


E22 = el.get("pres2022")


def test_publication_lag_and_window():
    t = date(2022, 3, 1)
    polls = [_poll("a", "Ifop", t - timedelta(days=1), {"Emmanuel Macron": 60, "Marine Le Pen": 40}),   # not yet published
             _poll("b", "Ipsos", t - timedelta(days=2), {"Emmanuel Macron": 50, "Marine Le Pen": 50}),  # published on t
             _poll("c", "Elabe", t - timedelta(days=30), {"Emmanuel Macron": 10, "Marine Le Pen": 90})]  # outside window
    snap = bp.bloc_average(polls, E22, t, lag_days=2, window_days=14)
    assert snap["n_polls"] == 1 and snap["polls"][0]["id"] == "b"
    assert snap["shares"] == {"centre": 50.0, "far_right": 50.0}
    assert bp.bloc_average(polls, E22, t, lag_days=0)["n_polls"] == 2
    assert bp.bloc_average(polls, E22, t - timedelta(days=60)) is None


def test_hypotheses_averaged_and_latest_per_institute():
    t = date(2022, 3, 20)
    polls = [
        # one poll, two line-ups: bloc shares are averaged, no line-up is picked
        _poll("p1", "Ifop", t - timedelta(days=3), {"Emmanuel Macron": 30, "Jean-Luc Mélenchon": 20, "Valérie Pécresse": 50}, "H1"),
        _poll("p1", "Ifop", t - timedelta(days=3), {"Emmanuel Macron": 30, "Anne Hidalgo": 30, "Xavier Bertrand": 40}, "H2"),
        _poll("old", "Ifop", t - timedelta(days=8), {"Emmanuel Macron": 90, "Marine Le Pen": 10}),   # superseded
        _poll("x", "Elabe", t - timedelta(days=3), {"Emmanuel Macron": 30, "Marine Le Pen": 30, "Mr Unknown": 40}),
    ]
    snap = bp.bloc_average(polls, E22, t, half_life_days=1e9)
    assert snap["n_polls"] == 2 and {p["id"] for p in snap["polls"]} == {"p1", "x"}
    ifop = next(p for p in snap["polls"] if p["id"] == "p1")
    assert ifop["hypotheses"] == 2
    # equal weights (same sample, no decay): left (20+30)/2=25 and 0; right (50+40)/2=45 and 0
    assert abs(snap["shares"]["left"] - 12.5) < 1e-9 and abs(snap["shares"]["right"] - 22.5) < 1e-9
    assert abs(snap["shares"]["other"] - 20.0) < 1e-9 and snap["unmapped"] == ["Mr Unknown"]
    assert abs(sum(snap["shares"].values()) - 100) < 1e-9


def test_samples_targets_and_skips():
    vote = E22.vote_date
    polls = []
    for d in range(200, 1, -3):                 # one poll every 3 days, Macron drifting up
        end = vote - timedelta(days=d)
        m = 20 + (200 - d) * 0.05
        polls.append(_poll(f"p{d}", f"Inst{d % 4}", end,
                           {"Emmanuel Macron": m, "Jean-Luc Mélenchon": 20, "Marine Le Pen": 60 - m}))
    skipped = []
    rows = bp.build_samples(E22, polls, skipped=skipped)
    assert {r["days_before"] for r in rows} == set(bp.OFFSETS) and not skipped
    centre = {r["days_before"]: r for r in rows if r["bloc"] == "centre"}
    assert abs(centre[30]["target_A"] - (27.84 - centre[30]["poll"])) < 1e-3
    assert centre[30]["target_B"] > 0 and centre[30]["momentum"] > 0       # rising series
    assert centre[7]["target_B"] is None                                     # T+14 is after the silence
    # blocs with a result but no poll still get a row (poll 0)
    assert any(r["bloc"] == "right" and r["poll"] == 0 for r in rows)
    # 2024 legislative: only 3 weeks of campaign, so T-30 and earlier are skipped, not invented
    leg = el.get("leg2024")
    leg_polls = [_poll(f"l{d}", "Ifop", leg.vote_date - timedelta(days=d), {"RN": 35, "UG": 29, "ENS": 21, "LR": 7, "REC": 8})
                 for d in range(20, 2, -2)]
    skipped = []
    rows = bp.build_samples(leg, leg_polls, skipped=skipped)
    assert {r["days_before"] for r in rows} == {7}
    assert [s["days_before"] for s in skipped] == [182, 91, 30]
    other = next(r for r in rows if r["bloc"] == "other")
    assert other["target_A"] is None and other["results_complete"] is False   # remainder isn't a bloc
    left = next(r for r in rows if r["bloc"] == "left")
    assert abs(left["target_A"] - (27.99 - 29.0)) < 1e-3


def test_samples_cli_roundtrip():
    import csv
    vote = E22.vote_date
    d = tempfile.mkdtemp()
    path, out = os.path.join(d, "polls.csv"), os.path.join(d, "samples.csv")
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["poll_id", "institute", "fieldwork_start", "fieldwork_end", "sample", "rolling", "round",
                    "hypothesis", "candidate", "pct", "link"])
        for i in range(0, 40, 4):
            end = (vote - timedelta(days=5 + i)).isoformat()
            for c, v in (("Emmanuel Macron", 28), ("Marine Le Pen", 30), ("Jean-Luc Mélenchon", 17), ("Valérie Pécresse", 25)):
                w.writerow([f"q{i}", "Ifop", "", end, 1000, "", 1, "", c, v, ""])
    from contextlib import redirect_stderr
    with redirect_stderr(io.StringIO()):
        bp.main(["samples", "--election", "pres2022", "--csv", path, "--out", out])
        bp.main(["samples", "--election", "pres2022", "--csv", path, "--out", out, "--append", "--offsets", "30"])
    rows = list(csv.DictReader(open(out, encoding="utf-8")))
    assert rows and set(rows[0]) == set(bp.SAMPLE_FIELDS)
    assert sum(r["days_before"] == "30" for r in rows) == 2 * sum(r["days_before"] == "7" for r in rows)


def test_snapshot_dates_are_bounded_by_the_last_poll_day():
    """PR #21 review: T itself must not fall after the last poll day, or a poll fielded during the
    silence (here, the Saturday after the 2022 cutoff) leaks into a vote-day snapshot."""
    import io
    from contextlib import redirect_stderr
    last = bp.last_poll_day(E22)
    assert last == date(2022, 4, 8)                                    # Friday; silence from Saturday 00:00 Paris
    saturday = date(2022, 4, 9)
    leak = _poll("sat", "Ifop", saturday, {"Emmanuel Macron": 10, "Marine Le Pen": 90})
    ok = _poll("fri", "Ipsos", last, {"Emmanuel Macron": 50, "Marine Le Pen": 50})
    skipped = []
    rows = bp.build_samples(E22, [leak, ok], offsets=(0, 1), lag_days=0, skipped=skipped)
    assert rows == []
    assert [s["days_before"] for s in skipped] == [0, 1]
    assert all("after the last poll day" in s["reason"] for s in skipped)
    # the last poll day itself is allowed, and only sees the Friday poll
    rows = bp.build_samples(E22, [leak, ok], offsets=(2,), lag_days=0)
    assert {r["bloc"]: r["poll"] for r in rows if r["poll"]} == {"centre": 50.0, "far_right": 50.0}
    for bad in (dict(as_of=saturday), dict(as_of=E22.vote_date), dict(as_of=last, lag_days=-1)):
        try:
            bp.bloc_average([leak, ok], E22, **{"lag_days": 0, **bad})
            raise AssertionError(f"accepted {bad}")
        except ValueError:
            pass
    # the CLI refuses the same dates
    d = tempfile.mkdtemp()
    path = os.path.join(d, "p.csv")
    with open(path, "w", encoding="utf-8") as f:
        f.write("poll_id,institute,fieldwork_start,fieldwork_end,sample,rolling,round,hypothesis,candidate,pct,link\n"
                "sat,Ifop,,2022-04-09,1000,,1,,Emmanuel Macron,10,\nsat,Ifop,,2022-04-09,1000,,1,,Marine Le Pen,90,\n")
    for as_of in ("2022-04-09", "2022-04-10"):
        try:
            with redirect_stderr(io.StringIO()):
                bp.main(["snapshot", "--election", "pres2022", "--csv", path, "--as-of", as_of, "--lag", "0"])
            raise AssertionError(f"CLI accepted --as-of {as_of}")
        except SystemExit as e:
            assert "last poll day" in str(e.code)


# --------------------------------------------------------------------------- leave-one-election-out

def _synthetic(seed=0, n_elections=3, beta_feature=2.0, k_momentum=0.5):
    """Samples where target B = k·momentum + β·feature + noise, identical across elections."""
    rng = np.random.default_rng(seed)
    rows = []
    for e in range(n_elections):
        for i in range(30):
            m, f = rng.normal(), rng.normal()
            y = k_momentum * m + beta_feature * f + rng.normal(scale=0.1)
            rows.append({"election": f"e{e}", "level": "coarse", "bloc": "b", "momentum": str(m),
                         "yt_dev": str(f), "target_A": "", "target_B": str(y)})
    return rows


def test_loeo_needs_two_elections():
    rows = [r for r in _synthetic() if r["election"] == "e0"]
    ev = cv.evaluate(rows, "B")
    assert ev["status"] == "insufficient_elections" and "at least 2" in ev["note"]
    out = io.StringIO()
    with redirect_stdout(out):
        cv.print_report(ev)
    assert "NOT EVALUATED" in out.getvalue()
    ev = cv.evaluate(_synthetic(), "A")            # no row has target A
    assert ev["status"] == "insufficient_elections" and ev["n_samples"] == 0


def test_loeo_models_and_baselines():
    rows = _synthetic()
    ev = cv.evaluate(rows, "B", ["yt_dev"])
    m = ev["models"]
    assert ev["status"] == "ok" and ev["elections"] == ["e0", "e1", "e2"]
    assert m["ridge"]["mae"] < m["momentum"]["mae"] < m["polls"]["mae"]
    assert m["ridge"]["mae"] < 0.2 and m["ridge"]["direction_accuracy"] > 0.95
    assert m["polls"]["direction_accuracy"] is None
    assert all(abs(f["k"] - 0.5) < 0.5 for f in m["momentum"]["fits"])
    # without the feature, there is no ridge model
    assert "ridge" not in cv.evaluate(rows, "B")["models"]


def test_held_out_election_never_trains_its_own_prediction():
    """Changing one election's targets must not change that election's predictions."""
    rows = _synthetic()
    base = cv.evaluate(rows, "B", ["yt_dev"])
    shifted = [dict(r, target_B=str(float(r["target_B"]) + 50)) if r["election"] == "e1" else r for r in rows]
    ev = cv.evaluate(shifted, "B", ["yt_dev"])
    # e1's error grows by exactly the shift for every model, because its predictions are unchanged
    for model in ("polls", "momentum", "ridge"):
        assert abs(ev["models"][model]["mae_by_election"]["e1"] - base["models"][model]["mae_by_election"]["e1"]) > 40
    assert ev["models"]["momentum"]["fits"][1] == base["models"]["momentum"]["fits"][1]   # fit without e1


def test_mixed_levels_rejected_and_cli():
    rows = _synthetic()
    rows[0] = dict(rows[0], level="fine")
    try:
        cv.evaluate(rows, "B")
        raise AssertionError("mixed levels accepted")
    except ValueError as e:
        assert "mix bloc levels" in str(e)
    import csv
    d = tempfile.mkdtemp()
    path, out = os.path.join(d, "s.csv"), os.path.join(d, "ev.json")
    rows = _synthetic()
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    with redirect_stdout(io.StringIO()):
        cv.main(["--samples", path, "--target", "B", "--features", "yt_dev", "--json", out])
    import json
    assert json.load(open(out, encoding="utf-8"))["status"] == "ok"
    try:
        cv.load_samples(path, ["nope"])
        raise AssertionError("missing feature accepted")
    except ValueError:
        pass


if __name__ == "__main__":
    test_registry_is_consistent(); test_blocs_and_levels()
    test_publication_lag_and_window(); test_hypotheses_averaged_and_latest_per_institute()
    test_samples_targets_and_skips(); test_samples_cli_roundtrip()
    test_snapshot_dates_are_bounded_by_the_last_poll_day()
    test_loeo_needs_two_elections(); test_loeo_models_and_baselines()
    test_held_out_election_never_trains_its_own_prediction(); test_mixed_levels_rejected_and_cli()
    print("all election tests passed")
