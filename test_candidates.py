"""Tests for the candidate reference card (#12), offline on synthetic videos and the repo's data file."""
import csv
import json
import os
import shutil
import subprocess
import tempfile
from datetime import date

import candidate_ranker
import dashboard
import i18n
import test_lookback_backtest as tl

ROOT = os.path.dirname(os.path.abspath(__file__))


def _ref():
    return json.load(open(dashboard.CANDIDATES_FILE, encoding="utf-8"))


def test_reference_file_is_valid_and_covers_every_tracked_and_polled_candidate():
    ref = dashboard.load_candidate_reference()
    names = {c["name"] for c in ref["candidates"]}
    assert date.fromisoformat(ref["verified"]) <= date.today()
    tracked = {c.name for c in candidate_ranker.DEFAULT_CANDIDATES}
    polled = {r["candidate"] for r in csv.DictReader(open(os.path.join(ROOT, "polls_2027.csv"), encoding="utf-8"))}
    assert tracked <= names, tracked - names                 # nobody the dashboard tracks is left unlisted
    assert polled <= names, polled - names
    for c in ref["candidates"]:
        assert c["status_sources"] and all(s["url"].startswith("https://") for s in c["status_sources"]), c["name"]
        assert c["position_source"]["url"].startswith("https://"), c["name"]
        if c["declared"]:
            assert date.fromisoformat(c["declared"]) <= date.fromisoformat(ref["verified"]), c["name"]
    # every label the data can use is translated in all three languages
    keys = ([f"cand.pos.{p}" for p in dashboard.CANDIDATE_POSITIONS]
            + [f"cand.status.{s}{x}" for s in dashboard.CANDIDATE_STATUSES for x in ("", "_nodate")]
            + [f"cand.note.{n}" for n in dashboard.CANDIDATE_NOTES]
            + [f"cand.caveat.{c}" for c in dashboard.CANDIDATE_CAVEATS])
    for k in keys:
        m = i18n.MESSAGES[k]
        assert m["en"] and m["fr"] and m["zh-CN"], k


def test_loader_refuses_bad_entries():
    good = _ref()
    d = tempfile.mkdtemp()

    def load(mutate):
        doc = json.loads(json.dumps(good))
        mutate(doc)
        path = os.path.join(d, "c.json")
        json.dump(doc, open(path, "w", encoding="utf-8"))
        return dashboard.load_candidate_reference(path)

    def refused(mutate):
        try:
            load(mutate)
        except ValueError:
            return True
        return False

    first = lambda doc: doc["candidates"][0]
    assert refused(lambda doc: first(doc).update(position="centrist-ish"))           # not a known label
    assert refused(lambda doc: first(doc).update(status="rumoured"))
    assert refused(lambda doc: first(doc).update(status_sources=[]))                 # a status needs a source
    assert refused(lambda doc: first(doc).update(position_source={"url": "http://x.example/"}))   # https only
    assert refused(lambda doc: first(doc).update(position_source={"url": "javascript:alert(1)"}))
    assert refused(lambda doc: first(doc).update(note="free text"))
    assert refused(lambda doc: first(doc).update(declared="3 May 2026"))
    assert refused(lambda doc: doc["candidates"].append(dict(first(doc))))           # listed twice
    assert refused(lambda doc: doc.update(_verified="yesterday"))
    assert dashboard.load_candidate_reference(os.path.join(d, "missing.json")) is None   # no file: no card


def _card(html_path):
    node = shutil.which("node")
    if not node or subprocess.run([node, "-e", "require('jsdom')"], capture_output=True, cwd=ROOT).returncode:
        return None
    out = subprocess.run([node, os.path.join(ROOT, "tools", "candidate_card.js"), html_path],
                         capture_output=True, text=True, encoding="utf-8", cwd=ROOT, timeout=180)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_live_page_card_tracks_the_scenario_and_youtube_coverage_per_window():
    d = tempfile.mkdtemp()
    polls = os.path.join(d, "p.json")
    # a line-up with a polled name missing from the reference list, spelled without its accent for one entry
    json.dump({"_source": "t", "_as_of": "2026-11-30", "Marine Le Pen": 30, "Jean-Luc Melenchon": 15,
               "Zoé Inconnue": 1}, open(polls, "w", encoding="utf-8"))
    run_dir, _, payload, _ = tl._live_run(extra=["--polls", polls])
    assert payload["candidates"]["verified"] == _ref()["_verified"]
    res = _card(os.path.join(run_dir, "d.html"))
    if res is None:
        print("  (skipped jsdom check: node with jsdom not available)")
        return
    assert res["errors"] == []
    by = {(v["lang"], v["window"]): v for v in res["views"]}
    en = by[("en", "30")]
    rows = {r["name"]: r for r in en["rows"]}
    assert en["present"] and en["heading"] == "Candidates" and "last verified" in en["sub"]
    # everyone in the reference list stays, plus the polled outsider marked as unlisted
    assert set(rows) == {c["name"] for c in _ref()["candidates"]} | {"Zoé Inconnue"}
    assert rows["Zoé Inconnue"]["scenario"] and "Not in the reference list" in rows["Zoé Inconnue"]["cells"][3]
    # accent-insensitive match: "Jean-Luc Melenchon" in the poll is the reference's "Jean-Luc Mélenchon"
    assert rows["Jean-Luc Mélenchon"]["scenario"] and "Jean-Luc Melenchon" not in rows
    # the scenario comes first, by poll average
    assert [r["name"] for r in en["rows"]][:3] == ["Marine Le Pen", "Jean-Luc Mélenchon", "Zoé Inconnue"]
    assert not rows["Gabriel Attal"]["scenario"]
    # YouTube coverage: candidates without videos are kept and flagged, never dropped
    assert rows["Teddy Riner"]["noYoutube"] and "no videos (kept)" in rows["Teddy Riner"]["cells"][5]
    covered = [r for r in en["rows"] if not r["noYoutube"]]
    assert covered and all("videos" in r["cells"][5] for r in covered)
    # the caveat and the source links (new tab, no opener, https)
    assert "Court of Cassation" in rows["Marine Le Pen"]["cells"][3]
    links = [a for r in en["rows"] for a in r["links"]]
    assert links and all(a["href"].startswith("https://") and a["rel"] == "noopener" and a["target"] == "_blank" for a in links)
    # every window has the card; French and Chinese translate labels, not names
    assert all(v["present"] for v in res["views"])
    fr = {r["name"]: r for r in by[("fr", "30")]["rows"]}
    zh = {r["name"]: r for r in by[("zh-CN", "30")]["rows"]}
    assert by[("fr", "30")]["heading"] == "Candidats" and fr["Marine Le Pen"]["cells"][2] == "Extrême droite"
    assert by[("zh-CN", "30")]["heading"] == "候选人" and zh["Marine Le Pen"]["cells"][2] == "极右"


def test_card_on_a_window_that_was_not_collected_and_on_the_weekly_page():
    with tempfile.TemporaryDirectory() as d:
        polls = os.path.join(d, "p.json")
        with open(polls, "w", encoding="utf-8") as f:
            json.dump({"Marine Le Pen": 30, "Zoé Inconnue": 1}, f)
        short_dir, live_html, outlook, _ = tl._live_run(days=7, extra=["--polls", polls])
        trends = _empty_trends()
        saved_html = dashboard.build_history_dashboard(trends, outlook=outlook)
        saved_path = os.path.join(d, "saved.html")
        with open(saved_path, "w", encoding="utf-8") as f:
            f.write(saved_html)
        assert "meta" not in outlook["windows"]["30"]
        for page, path in ((live_html, os.path.join(short_dir, "d.html")), (saved_html, saved_path)):
            assert 'id="poll-reference"' in page
            payload = json.loads(page.split("const ALL = ", 1)[1].split(";\n", 1)[0])
            assert payload["poll_reference"]["average"] == {"Marine Le Pen": 30, "Zoé Inconnue": 1}
            res = _card(path)
            if res is None:
                continue
            assert res["errors"] == []
            by = {(v["lang"], v["window"]): v for v in res["views"]}
            def poll_cells(view):
                return {r["name"]: r["cells"][4] for r in view["rows"] if r["scenario"]}

            for lang in ("en", "fr", "zh-CN"):
                v7, v30 = by[(lang, "7")], by[(lang, "30")]
                assert v30["present"]
                assert all(r["cells"][5] == "—" and not r["noYoutube"] for r in v30["rows"])
                assert set(poll_cells(v30)) == {"Marine Le Pen", "Zoé Inconnue"}
                assert poll_cells(v30) == poll_cells(v7)
            assert "30.0%" in poll_cells(by[("en", "30")])["Marine Le Pen"]
            assert "isn't available" in by[("en", "30")]["sub"]

        # The weekly-only page has no saved poll lineup or YouTube coverage.
        path = os.path.join(d, "weekly.html")
        with open(path, "w", encoding="utf-8") as f:
            f.write(dashboard.build_history_dashboard(trends))
        res = _card(path)
        if res is None:
            print("  (skipped jsdom check: node with jsdom not available)")
            return
        assert res["errors"] == [] and all(v["present"] for v in res["views"])
        assert all(r["cells"][5] == "—" and not r["scenario"] for v in res["views"] for r in v["rows"])


def _empty_trends():
    import trends
    d = tempfile.mkdtemp()                                   # no stored weeks yet
    return trends.payload(os.path.join(d, "stance_weekly.jsonl"), os.path.join(d, "predictions.jsonl"))


if __name__ == "__main__":
    test_reference_file_is_valid_and_covers_every_tracked_and_polled_candidate()
    test_loader_refuses_bad_entries()
    test_live_page_card_tracks_the_scenario_and_youtube_coverage_per_window()
    test_card_on_a_window_that_was_not_collected_and_on_the_weekly_page()
    print("all tests passed")
