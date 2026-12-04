"""Tests for the live tab's methodology panels (#12), offline on synthetic data with jsdom."""
import json
import os
import shutil
import subprocess
import tempfile

import i18n
import test_lookback_backtest as tl

ROOT = os.path.dirname(os.path.abspath(__file__))


def _panels(html_path):
    node = shutil.which("node")
    if not node or subprocess.run([node, "-e", "require('jsdom')"], capture_output=True, cwd=ROOT).returncode:
        return None
    out = subprocess.run([node, os.path.join(ROOT, "tools", "methodology_panels.js"), html_path],
                         capture_output=True, encoding="utf-8", cwd=ROOT, timeout=180)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _polls(d):
    path = os.path.join(d, "p.json")
    json.dump({"_source": "t", "_as_of": "2026-11-30", "Marine Le Pen": 33, "Jean-Luc Mélenchon": 14,
               "Éric Zemmour": 6, "Fabien Roussel": 3, "Nicolas Dupont-Aignan": 2, "Teddy Riner": 2},
              open(path, "w", encoding="utf-8"))
    return path


def test_three_panels_describe_the_settings_this_build_used():
    d = tempfile.mkdtemp()
    run_dir, _, payload, _ = tl._live_run(extra=["--polls", _polls(d)], stance_files="labels")
    res = _panels(os.path.join(run_dir, "d.html"))
    if res is None:
        print("  (skipped jsdom check: node with jsdom not available)")
        return
    assert res["errors"] == []
    views = {(v["lang"], v["window"]): v for v in res["views"]}
    assert len(views) == 9 and all(v["present"] for v in views.values())       # 3 languages × 3 windows
    en = views[("en", "30")]
    assert en["heading"] == "How the numbers are made"
    secs = {s["id"]: s for s in en["sections"]}
    assert list(secs) == ["method-attention", "method-stance", "method-estimate"]
    assert not any(s["open"] for s in en["sections"])                        # collapsed until asked for
    # the numbers come from this window's own settings, not from copied text
    meta = payload["windows"]["30"]["meta"]
    cfg = meta["config"]
    att = " ".join(secs["method-attention"]["items"])
    for v in (cfg["half_life_days"], cfg["view_saturation_days"], cfg["reach_exponent"], cfg["channel_damping"],
              cfg["description_chars"], cfg["dedup_window_days"], cfg["n_bootstrap"]):
        assert f"{v:g}" in att, v
    assert cfg["reach_field"] in att and f"{payload['windows']['30']['n_channels']} channels" in att
    assert "split between the candidates" in att and "not all news" in att            # multi-candidate, denominator
    st = " ".join(secs["method-stance"]["items"])
    assert "lexicon" in st.lower() and f"fewer than {meta['stance_min_expressed']}" in st
    assert "One view per person" in st and "left out of the share" in st and "aren't a sample of voters" in st
    assert "Not done yet" in st                                                       # no hand-labelled check yet
    est = " ".join(secs["method-estimate"]["items"])
    fit = meta["vote_estimate"]["fit"]
    assert f"{fit['prior_strength']:g} pseudo-commenters" in est and "not a forecast" in est
    assert "scales the scores to their total in the poll" in est
    assert ("α = β = 1" in est) != bool(fit["calibrated"])
    # each card's button opens its own panel and leaves the tab in the URL alone
    assert {b["method"]: b["card"] for b in en["buttons"]} == {"attention": "share", "stance": "stance", "estimate": "estimate"}
    assert en["opened"] == {"attention": ["method-attention"], "stance": ["method-stance"], "estimate": ["method-estimate"]}
    assert en["hash"] in ("", "#perspectives")
    # translated: French and Chinese headings and button labels, same structure
    for lang, key in (("fr", "fr"), ("zh-CN", "zh-CN")):
        v = views[(lang, "30")]
        assert v["heading"] == i18n.MESSAGES["meth.h"][key]
        assert [s["id"] for s in v["sections"]] == list(secs)
        assert all(b["text"] == i18n.MESSAGES["meth.link"][key] for b in v["buttons"])


def test_panels_say_what_is_unavailable():
    run_dir, _, _, _ = tl._live_run()                       # no comments analysed, no polls
    res = _panels(os.path.join(run_dir, "d.html"))
    if res is None:
        print("  (skipped jsdom check: node with jsdom not available)")
        return
    en = next(v for v in res["views"] if v["lang"] == "en" and v["window"] == "30")
    secs = {s["id"]: s["items"] for s in en["sections"]}
    assert res["errors"] == []
    assert secs["method-stance"] == ["Comments weren't analysed for this window."]
    assert secs["method-estimate"] == ["No exploratory score for this window (no poll or no attention)."]
    assert len(secs["method-attention"]) == 7 and [b["method"] for b in en["buttons"]] == ["attention"]


def test_nli_backend_is_described_as_nli():
    d = tempfile.mkdtemp()
    run_dir, html, _, _ = tl._live_run(stance_files="labels")
    page = html.replace('"_backend": "lexicon"', '"_backend": "nli"')
    assert page != html
    path = os.path.join(d, "nli.html")
    open(path, "w", encoding="utf-8").write(page)
    res = _panels(path)
    if res is None:
        print("  (skipped jsdom check: node with jsdom not available)")
        return
    en = next(v for v in res["views"] if v["lang"] == "en" and v["window"] == "30")
    st = " ".join(next(s for s in en["sections"] if s["id"] == "method-stance")["items"])
    assert "semantic NLI" in st and "mDeBERTa" in st and "0.15" in st and "lexicon" not in st.lower()


if __name__ == "__main__":
    test_three_panels_describe_the_settings_this_build_used()
    test_panels_say_what_is_unavailable()
    test_nli_backend_is_described_as_nli()
    print("all tests passed")
