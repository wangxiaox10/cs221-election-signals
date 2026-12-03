"""Tests for the weekly digest edition (#29)."""
import copy
import json
import re
import tempfile
from pathlib import Path

import digest
import publish

CFG = publish.load_config()


def summary(week=1, **over):
    """A fixture summary: four candidates; week 2 swaps the top two and adds a poll."""
    shares = {1: [("Marine Le Pen", 31.2), ("Jean-Luc Mélenchon", 24.0), ("Édouard Philippe", 18.5), ("Gabriel Attal", 9.0)],
              2: [("Jean-Luc Mélenchon", 29.9), ("Marine Le Pen", 28.0), ("Édouard Philippe", 18.6), ("Bruno Retailleau", 6.0)]}[week]
    polls = [{"id": "20261201_ifop", "institute": "Ifop", "end": "2026-12-01", "sample": 1004,
              "link": "https://www.commission-des-sondages.fr/notices/x.pdf",
              "shares": {"Marine Le Pen": 33.0, "Jean-Luc Mélenchon": 14.0, "Édouard Philippe": 19.0}}]
    if week == 2:
        polls.append({"id": "20261208_elabe", "institute": "Elabe", "end": "2026-12-08", "sample": 1502,
                      "shares": {"Marine Le Pen": 32.0, "Jean-Luc Mélenchon": 15.0}})
    end = {1: "2026-12-07T05:00:00+00:00", 2: "2026-12-14T05:00:00+00:00"}[week]
    s = {
        "generated_at": end, "window_days": 30, "window_start": {1: "2026-11-07T05:00:00+00:00",
                                                                  2: "2026-11-14T05:00:00+00:00"}[week],
        "window_end": end,
        "ranking": [{"rank": i, "candidate": c, "share": v, "ci90": [round(v - 3, 2), round(v + 3, 2)],
                     "p_top1": 0.5, "videos": 0 if c == "Gabriel Attal" else 40} for i, (c, v) in enumerate(shares, 1)],
        "truncated_channels": ["BFMTV"] if week == 2 else [],
        "windows": {"7": {"state": "complete"}, "30": {"state": "complete"},
                    "90": {"state": "not_collected", "days": 90}},
        "poll_reference": {"source": "fixture", "as_of": end[:10], "polls": polls},
        "poll_calibration": {"available": False, "missing_youtube": ["Bruno Retailleau"] if week == 1 else []},
        "comment_support_rank": [
            {"candidate": "Marine Le Pen", "support_rank": 1, "support_share": 0.61, "expressed": 400},
            {"candidate": "Jean-Luc Mélenchon", "support_rank": 2 if week == 1 else 1,
             "support_share": 0.55 if week == 1 else 0.66, "expressed": 300},
            {"candidate": "Gabriel Attal", "support_rank": None, "support_share": 0.5, "expressed": 4}],
        "run": {"status": "ok", "steps": [{"step": "collect", "ok": True},
                                          {"step": "stance", "ok": True, "skipped": "no key"}]},
    }
    if week == 2:
        s["comment_support_rank"][0]["support_rank"] = 2
    s.update(over)
    return s


def release(week=1, status="ready"):
    return {"status": status, "data_cutoff": {1: "2026-12-07T05:00:00+00:00", 2: "2026-12-14T05:00:00+00:00"}[week]}


def write(s, r, prev=None, env=None):
    out = Path(tempfile.mkdtemp())
    meta = digest.write_edition(s, r, prev, CFG, out, env or {})
    return meta, {p.name: p.read_text(encoding="utf-8") for p in out.iterdir()}


def test_first_edition_and_files():
    meta, files = write(summary(1), release(1))
    assert meta["edition_id"] == "2026-12-07" and meta["baseline"] is None
    assert sorted(files) == ["edition.en.html", "edition.en.txt", "edition.fr.html", "edition.fr.txt",
                             "edition.json", "edition.zh-CN.html", "edition.zh-CN.txt"]
    fr = files["edition.fr.txt"]
    assert "Première édition" in fr and "Estimation expérimentale" in fr
    assert "https://election.xiaowang.dev/?lang=fr" in fr
    assert " 1. Marine Le Pen\u00a0: 31,2 % [28,2 % – 34,2 %]  –" in fr
    assert "Sans vidéo attribuée : Bruno Retailleau, Gabriel Attal." in fr
    assert "Étapes non exécutées : stance." in fr and "Fenêtre de 90 jours : non collectée." in fr
    assert "Ifop, terrain achevé le 1 décembre 2026, 1 004 personnes" in fr
    assert meta["subjects"]["en"] == "French presidential election 2027 · weekly digest (data to 7 December 2026)"
    assert "2026年12月7日" in meta["subjects"]["zh-CN"]
    # per-recipient links are placeholders; no address anywhere
    for name, text in files.items():
        if name != "edition.json":
            assert "{{UNSUBSCRIBE_URL}}" in text and "{{PRIVACY_URL}}" in text, name
        assert not publish.scan(name, text, {})


def test_week_over_week_changes():
    meta1, _ = write(summary(1), release(1))
    meta2, files = write(summary(2), release(2), prev=meta1)
    assert meta2["edition_id"] == "2026-12-14" and meta2["baseline"]["edition_id"] == "2026-12-07"
    en = files["edition.en.txt"]
    assert "Changes since the 7 December 2026 edition." in en
    assert " 1. Jean-Luc Mélenchon: 29.9% [26.9% – 32.9%]  ↑1 +5.9 pt" in en
    assert " 2. Marine Le Pen: 28.0% [25.0% – 31.0%]  ↓1 -3.2 pt" in en
    assert " 3. Édouard Philippe: 18.6% [15.6% – 21.6%]  steady" in en       # +0.1 pt is below the threshold
    assert " 4. Bruno Retailleau: 6.0% [3.0% – 9.0%]  new" in en
    # support: Mélenchon overtakes; the sparse candidate is not ranked
    assert " 1. Jean-Luc Mélenchon: 66.0%  ↑1 +11.0 pt\n 2. Marine Le Pen: 61.0%  ↓1" in en
    assert "Gabriel Attal: 50" not in en
    # only the poll that wasn't in the previous edition
    assert "Elabe, fieldwork ended 8 December 2026" in en and "Ifop" not in en
    assert "Incomplete channels (under-weighted): BFMTV." in en
    html = files["edition.fr.html"]
    assert "<td style=\"padding:6px 8px;border-bottom:1px solid #e5e5e5;text-align:right\">↑1 +5,9 pt</td>" in html


def test_same_input_same_edition_and_reruns_keep_their_baseline():
    meta1, _ = write(summary(1), release(1))
    a = write(summary(2), release(2), prev=meta1)
    b = write(copy.deepcopy(summary(2)), release(2), prev=copy.deepcopy(meta1))
    assert a == b
    # rerunning week 2 when the live edition is already week 2: same comparison, same output
    c = write(summary(2), release(2), prev=a[0])
    assert c == a
    # an older or unreadable previous edition: first edition, not an error
    assert write(summary(1), release(1), prev=a[0])[0]["baseline"] is None
    assert digest.load_previous("/nonexistent/edition.json") is None
    assert digest.load_previous(None) is None


def test_no_digest_for_failed_paused_archived_or_invalid():
    cases = [(summary(1, run={"status": "failed", "steps": []}), release(1), "invalid"),
             (summary(1), release(1, "paused"), "paused"),
             (summary(1), release(1, "archived"), "archived"),
             (summary(1), release(1, "invalid"), "invalid")]
    for s, r, status in cases:
        out = Path(tempfile.mkdtemp())
        try:
            digest.write_edition(s, r, None, CFG, out, {})
            raise AssertionError(f"digest written for {status}")
        except digest.NoDigest as e:
            assert e.status == status
        assert not list(out.iterdir())


def test_leak_scan_blocks_comment_text_and_addresses():
    leaky = [summary(1, truncated_channels=["contact" + "@" + "example.org"]),
             summary(1, truncated_channels=['{"textDisplay": "a comment"}']),
             summary(1, truncated_channels=["AIza" + "x" * 35])]
    for s in leaky:
        try:
            write(s, release(1))
            raise AssertionError("leaky digest written")
        except digest.NoDigest as e:
            assert e.status == "invalid" and "unsendable content" in str(e)
    try:
        write(summary(1, truncated_channels=["re_SECRETSECRET"]), release(1), env={"RESEND_API_KEY": "re_SECRETSECRET"})
        raise AssertionError("secret value written")
    except digest.NoDigest as e:
        assert "RESEND_API_KEY" in str(e)


def _between_polls():
    """A first-round poll and a run-off poll from the same survey, plus a poll with no round."""
    shares1 = {"Marine Le Pen": 33.0, "Jean-Luc Mélenchon": 14.0}
    return [{"id": "20270424_ifop", "institute": "Ifop", "end": "2027-04-23", "sample": 1004, "round": 1, "shares": shares1},
            {"id": "20270424_ifop", "institute": "Ifop", "end": "2027-04-23", "sample": 1004, "round": 2,
             "hypothesis": "Le Pen / Philippe", "shares": {"Marine Le Pen": 47.0, "Édouard Philippe": 53.0}},
            {"id": "20270422_odoxa", "institute": "Odoxa", "end": "2027-04-22", "sample": 1200, "shares": shares1}]


def test_polls_are_labelled_by_round_between_the_rounds():
    end = "2027-04-25T05:00:00+00:00"
    s = summary(1, window_end=end, generated_at=end)
    s["poll_reference"]["polls"] = _between_polls()
    _, files = write(s, {"status": "ready", "data_cutoff": end, "published_at": "2027-04-25T05:10:00Z"})
    fr, en = files["edition.fr.txt"], files["edition.en.txt"]
    assert "Le premier tour a eu lieu le 18 avril 2027" in fr
    # never one "New polls" heading over both rounds: the run-off first, then the first round as history
    assert "Nouveaux sondages\n" not in fr and "New polls\n" not in en
    r2, r1, unk = (en.index(h) for h in ("New run-off polls", "First-round polls (historical)", "New polls (round not stated)"))
    assert r2 < r1 < unk
    assert "Édouard Philippe 53" in en[r2:r1] and "Mélenchon" not in en[r2:r1]
    assert "Ifop" in en[r1:unk] and "Philippe" not in en[r1:unk] and "Odoxa" in en[unk:]
    for lang in digest.LANGS:                                   # the HTML has the same separate headings
        html = files[f"edition.{lang}.html"]
        assert sum(f">{digest.t(k, lang)}</h2>" in html for k in ("polls.h.r2", "polls.h.r1.historic", "polls.h.unknown")) == 3
        assert f">{digest.t('polls.h', lang)}</h2>" not in html
    assert "New run-off polls</h2>" in files["edition.en.html"]
    assert "First-round polls (historical)</h2>" in files["edition.en.html"]
    # a poll without its own round takes the round its reference was built for
    s["poll_reference"]["round"] = 1
    _, files = write(s, {"status": "ready", "data_cutoff": end, "published_at": "2027-04-25T05:10:00Z"})
    en = files["edition.en.txt"]
    assert "round not stated" not in en and "Odoxa" in en[en.index("First-round polls (historical)"):]


def test_phase_follows_the_publication_date_not_the_data_cutoff():
    cutoff = "2027-04-17T05:00:00+00:00"                       # data ends the day before the first round
    s = summary(1, window_end=cutoff, generated_at=cutoff)
    s["poll_reference"]["polls"] = [dict(p, end="2027-04-15") for p in _between_polls()[:1]]
    before = write(s, {"status": "ready", "data_cutoff": cutoff, "published_at": "2027-04-17T06:00:00Z"})[1]
    assert "premier tour a eu lieu" not in before["edition.fr.txt"]
    assert "New first-round polls" in before["edition.en.txt"]
    # the same data published after the vote: the first round is held, its figures are history
    meta, after = write(s, {"status": "ready", "data_cutoff": cutoff, "published_at": "2027-04-20T07:00:00Z"})
    assert meta["edition_id"] == "2027-04-17" and meta["published"] == "2027-04-20" and meta["phase"] == "between"
    assert "Le premier tour a eu lieu le 18 avril 2027" in after["edition.fr.txt"]
    assert "First-round polls (historical)" in after["edition.en.txt"] and "New first-round polls" not in after["edition.en.txt"]
    # the reviewer's case: built on 22 April with a 17 April cutoff
    assert write(s, {"status": "ready", "data_cutoff": cutoff, "published_at": "2027-04-22T08:00:00Z"})[0]["phase"] == "between"
    # the vote day itself is still before; Paris time decides the day
    assert write(s, {"status": "ready", "data_cutoff": cutoff, "published_at": "2027-04-18T21:59:00Z"})[0]["phase"] == "before"
    assert write(s, {"status": "ready", "data_cutoff": cutoff, "published_at": "2027-04-18T22:00:00Z"})[0]["phase"] == "between"
    # older release.json files without published_at fall back to the run's generated_at, never the cutoff
    s2 = dict(s, generated_at="2027-04-20T07:00:00+00:00")
    assert write(s2, {"status": "ready", "data_cutoff": cutoff})[0]["phase"] == "between"
    try:
        write(dict(s, generated_at=None), {"status": "ready", "data_cutoff": cutoff})
        raise AssertionError("expected NoDigest")
    except digest.NoDigest as e:
        assert e.status == "invalid" and "publication time" in str(e)


def history_summary(end="2026-12-14T05:00:00Z"):
    """A summary shaped like pipeline.py --from-history's (#34): commenters, no videos, no polls."""
    rows = [("Marine Le Pen", 32.2, 140), ("Éric Zemmour", 31.3, 136), ("Jean-Luc Mélenchon", 31.0, 135)]
    return {"generated_at": end, "source": "history", "ranking_metric": "commenters",
            "ranking_window": {"start": "2026-11-15T23:00:00Z", "end": "2026-12-13T23:00:00Z", "days": 30},
            "window_days": 30, "ranking": [{"rank": i, "candidate": c, "share": v, "ci90": [v - 4, v + 4], "commenters": n}
                                            for i, (c, v, n) in enumerate(rows, 1)],
            "windows": {"7": {"state": "complete"}, "30": {"state": "partial"}}, "run": {"status": "ok", "steps": []}}


def test_summary_contract_commenters_from_stored_history():
    meta, files = write(history_summary(), {"status": "ready", "data_cutoff": "2026-12-13T23:00:00Z",
                                            "published_at": "2026-12-14T06:30:00Z"})
    en, fr = files["edition.en.txt"], files["edition.fr.txt"]
    assert meta["ranking_metric"] == "commenters" and meta["snapshot"]["metric"] == "commenters"
    assert "Commenters on YouTube" in en and "Attention on YouTube" not in en and "Commentateurs sur YouTube" in fr
    assert "not a representative sample" in en and "they are not from YouTube" in en
    assert "YouTube data from 16 November 2026 to 14 December 2026" in en          # from ranking_window, Paris days
    assert "No attributed video" not in en                                           # videos aren't part of this metric
    assert "New polls" not in en and "No new poll" not in en                         # no poll data: no polls section
    assert "30-day window: partial" in en
    # the previous edition ranked attention: the commenter ranking isn't compared with it
    att, _ = write(summary(1), release(1))
    meta, files = write(history_summary(), {"status": "ready", "data_cutoff": "2026-12-13T23:00:00Z",
                                            "published_at": "2026-12-14T06:30:00Z"}, prev=att)
    en = files["edition.en.txt"]
    assert "First edition" in en and "Changes since" not in en and " new" not in en and "↑" not in en
    # an unknown metric, or rows without intervals, are refused rather than mislabelled
    for bad in (dict(history_summary(), ranking_metric="views"),
                dict(history_summary(), ranking=[{"rank": 1, "candidate": "X", "share": 50.0}])):
        try:
            write(bad, {"status": "ready", "data_cutoff": "2026-12-13T23:00:00Z", "published_at": "2026-12-14T06:30:00Z"})
            raise AssertionError("expected NoDigest")
        except digest.NoDigest as e:
            assert e.status == "invalid"


def test_no_digest_once_the_second_rounds_result_is_out():
    cutoff = "2027-05-01T05:00:00+00:00"
    s = summary(1, window_end=cutoff, generated_at=cutoff)
    rel = lambda at: {"status": "ready", "data_cutoff": cutoff, "published_at": at}
    assert digest.final_close(CFG).isoformat() == "2027-05-02T20:00:00+02:00"      # polls close, result out
    # a minute before the close is still a between-rounds edition (in practice the blackout pauses it)
    assert write(s, rel("2027-05-02T17:59:00Z"))[0]["phase"] == "between"
    # from 20:00 Paris on 2 May, and every day after, nothing is built
    for at in ("2027-05-02T18:00:00Z", "2027-05-03T05:00:00Z", "2027-06-15T05:00:00Z"):
        out = Path(tempfile.mkdtemp())
        try:
            digest.write_edition(s, rel(at), None, CFG, out, {})
            raise AssertionError("expected NoDigest for " + at)
        except digest.NoDigest as e:
            assert e.status == "archived" and "no digest after the result" in str(e)
        assert list(out.iterdir()) == []
    # even if project_end is moved later to keep the site up, the digest stops at the result
    later = dict(CFG, project_end="2027-06-30T20:00")
    try:
        digest.write_edition(s, rel("2027-05-03T05:00:00Z"), None, later, Path(tempfile.mkdtemp()), {})
        raise AssertionError("expected NoDigest")
    except digest.NoDigest as e:
        assert e.status == "archived"
    # the CLI answers 4 (archived), like publish.py after the project end
    d = Path(tempfile.mkdtemp())
    (d / "summary.json").write_text(json.dumps(s), encoding="utf-8")
    (d / "release.json").write_text(json.dumps(rel("2027-05-04T06:00:00Z")), encoding="utf-8")
    assert digest.main(["--summary", str(d / "summary.json"), "--release", str(d / "release.json"),
                        "--out", str(d / "out")]) == 4
    assert "after" not in {k.split(".")[0] for k in digest.TEXT}             # no post-election wording left


def test_a_surveys_run_off_result_is_new_after_its_first_round_was_shown():
    end1, end2 = "2027-04-19T05:00:00+00:00", "2027-04-26T05:00:00+00:00"
    p1, p2 = _between_polls()[:2]
    s1 = summary(1, window_end=end1, generated_at=end1)
    s1["poll_reference"]["polls"] = [p1]
    prev, _ = write(s1, {"status": "ready", "data_cutoff": end1, "published_at": "2027-04-19T05:10:00Z"})
    s2 = summary(1, window_end=end2, generated_at=end2)
    s2["poll_reference"]["polls"] = [p1, p2]                  # same survey id, now with its run-off result
    meta, files = write(s2, {"status": "ready", "data_cutoff": end2, "published_at": "2027-04-26T05:10:00Z"}, prev=prev)
    en = files["edition.en.txt"]
    assert "New run-off polls" in en and "Édouard Philippe 53" in en
    assert "First-round polls" not in en                       # the first-round result was already shown
    assert meta["snapshot"]["poll_ids"] == ["20270424_ifop|r1|", "20270424_ifop|r2|Le Pen / Philippe"]


def test_html_is_self_contained_and_text_reads_alone():
    _, files = write(summary(2), release(2), prev=write(summary(1), release(1))[0])
    for lang in digest.LANGS:
        html = files[f"edition.{lang}.html"]
        assert f'<html lang="{lang}">' in html
        assert not re.search(r"<img|<link|<script|@import|url\(|src=", html, re.I), lang
        assert "style=" in html and "<table" in html
        txt = files[f"edition.{lang}.txt"]
        assert not re.search(r"</?[a-z]+[ >]", txt), lang                                   # no markup
        assert "https://election.xiaowang.dev/?lang=" in txt


def test_cli_exit_codes_and_github_output():
    d = Path(tempfile.mkdtemp())
    (d / "summary.json").write_text(json.dumps(summary(1)), encoding="utf-8")
    (d / "release.json").write_text(json.dumps(release(1)), encoding="utf-8")
    gh = d / "gh.txt"
    base = ["--summary", str(d / "summary.json"), "--release", str(d / "release.json"), "--out", str(d / "out"),
            "--github-output", str(gh)]
    assert digest.main(base) == 0
    assert gh.read_text() == "edition=ready\nedition_id=2026-12-07\n"
    assert digest.main(base + ["--publish-status", "paused"]) == 3
    assert digest.main(base + ["--publish-status", "archived"]) == 4
    (d / "release.json").unlink()                       # publish.py wrote nothing: not ready
    assert digest.main(base) == 1
    assert gh.read_text().endswith("edition=none\nedition_id=\n")


def test_workflow_builds_the_edition_only_after_a_ready_publish():
    wf = (Path(__file__).resolve().parent / ".github" / "workflows" / "dashboard.yml").read_text(encoding="utf-8")
    step = wf.split("- name: Build the weekly digest edition", 1)[1].split("- name:", 1)[0]
    assert "if: steps.publish.outputs.status == 'ready'" in step and "continue-on-error: true" in step
    assert "--previous https://election.xiaowang.dev/digest/edition.json" in step
    assert "cp site/digest/edition.json site/public/digest/edition.json" in step
    assert wf.index("Build the weekly digest edition") < wf.index("- name: Deploy to Cloudflare")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("all digest tests passed")
