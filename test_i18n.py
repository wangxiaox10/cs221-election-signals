"""Tests for the English / French / Simplified Chinese dashboard (#38), offline on synthetic data.

The catalog checks run everywhere. The page checks drive the dashboard in jsdom (tools/dashboard_i18n.js)
when Node and jsdom are installed (npm install jsdom), and are skipped otherwise.
"""
import json
import os
import re
import subprocess
import tempfile

import backtest_2022 as bt
import backtest_report as br
import dashboard
import i18n
import publish
import test_backtest as tb
from test_lookback_backtest import ROOT, _comments, _live_run, _node_with_jsdom

KEY = "cs221-election-dashboard.lang"
BASE = "http://localhost/"


# --------------------------------------------------------------------------- catalog

def test_every_message_has_all_three_languages_with_the_same_placeholders():
    assert [l["code"] for l in i18n.LANGS] == ["en", "fr", "zh-CN"] and i18n.DEFAULT == "en"
    for key, m in i18n.MESSAGES.items():
        assert set(m) == {"en", "fr", "zh-CN"} and all(m[c].strip() for c in m), key
        assert i18n.placeholders(m["en"]) == i18n.placeholders(m["fr"]) == i18n.placeholders(m["zh-CN"]), key


def test_every_key_the_dashboard_uses_is_in_the_catalog():
    src = open(os.path.join(ROOT, "dashboard.py"), encoding="utf-8").read()
    used = set(re.findall(r"\bt\('([\w.]+)'", src)) | set(re.findall(r"_tspan\(\"([\w.]+)\"", src))
    used |= set(re.findall(r"\{\"\$t\": \"([\w.]+)\"", src))
    for a, b in re.findall(r"'([\w.]+)' : '([\w.]+)'", src):
        used |= {a, b}
    used = {k for k in used if not k.endswith(".") and ("." in k or k in ("title", "other", "params"))}
    missing = sorted(k for k in used if k not in i18n.MESSAGES)
    assert len(used) > 150 and not missing, missing
    # keys built at run time: methods, score verdicts and the 2022 election
    for k in [f"method.{m}" for m in br.METHODS] + ["election.pres2022.label",
              "election.pres2022.unit", "election.pres2022.official_source"] + [
              f"est.verdict.{v}" for v in ("beats_uniform_and_attention_only", "support_adds_nothing",
                                          "no_better_than_uniform", "incomplete_field")]:
        assert k in i18n.MESSAGES, k
    assert br.ELECTION["label"] == i18n.t("election.pres2022.label", "fr")
    assert br.ELECTION["official_source"] == i18n.t("election.pres2022.official_source", "fr")


def test_language_codes_are_normalised():
    assert [i18n.normalize(c) for c in ("en", "FR", "zh-CN", "zh-cn", "zh", "zh-Hans", "de", "", None)] == \
        ["en", "fr", "zh-CN", "zh-CN", "zh-CN", "zh-CN", None, None, None]
    assert i18n.t("period.option", "zh-CN", n=7) == "最近 7 天" and i18n.t("nope.key", "fr") == "nope.key"


def test_pipeline_sentences_are_recognised_and_translated():
    """Every French sentence the pipeline writes into the page is matched, with its values kept."""
    _, _, short, _ = _live_run(days=7)
    _, _, whole, _ = _live_run(stance_files=True)
    missing_path = os.path.join(tempfile.mkdtemp(), "none.json")
    unreadable = os.path.join(tempfile.mkdtemp(), "bad.json")
    open(unreadable, "w").write("{not json")
    no_windows = os.path.join(tempfile.mkdtemp(), "nw.json")
    json.dump({"status": "ok"}, open(no_windows, "w"))
    videos = tb._fixture()
    no_comments = br.build_report({"videos": videos, "start": "2022-03-11T00:00:00Z"})
    late = [{**c, "publishedAt": "2022-05-01T00:00:00Z"} for c in _comments(videos, bt.CUTOFF)]
    all_late = br.build_report({"videos": videos, "start": "2022-03-11T00:00:00Z"}, late)
    empty_doc = br.build_report({"videos": [], "start": "2022-03-11T00:00:00Z"})
    polls, _ = br.load_polls()
    partial_polls = br.build_report({"videos": videos, "start": "2022-03-11T00:00:00Z"},
                                    polls={k: v for k, v in polls.items() if k != "Jean Lassalle"})
    two = [v for v in videos if v["snippet"]["title"].startswith(("Emmanuel Macron", "Marine Le Pen"))]
    uncalibrated = br.build_report({"videos": two, "start": "2022-03-11T00:00:00Z"}, polls=polls)
    sentences = {
        "data.not_collected": short["windows"]["30"]["reason"],
        "data.stance_collection_only": whole["windows"]["7"]["meta"]["stance_unavailable"],
        "data.no_backtest": br.empty_report()["reason"],
        "data.no_backtest_path": br.load_report(missing_path)["reason"],
        "data.backtest_unreadable": br.load_report(unreadable)["reason"],
        "data.backtest_no_windows": br.load_report(no_windows)["reason"],
        "data.comments_not_collected": no_comments["windows"]["7"]["unavailable"]["attention_stance"],
        "data.no_precutoff_comments": all_late["windows"]["7"]["unavailable"]["attention_stance"],
        "data.no_candidate_videos": empty_doc["windows"]["7"]["unavailable"]["attention"],
        "data.fit_note": no_comments["parameters"]["fit_note"],
        "data.no_polls": no_comments["windows"]["7"]["unavailable"]["polls"],
        "data.polls_incomplete": partial_polls["windows"]["7"]["unavailable"]["combined"],
        "data.not_calibrated": uncalibrated["windows"]["30"]["unavailable"]["combined_attention"],
        "data.report_predates_replay": "rapport enregistré avant l'estimation du direct (relancer backtest_report.py)",
    }
    assert {"data.no_polls", "data.polls_incomplete", "data.not_calibrated"} <= set(i18n.DATA_PHRASES)
    for key, fr in sentences.items():
        en, zh = i18n.translate_data(fr, "en"), i18n.translate_data(fr, "zh-CN")
        assert i18n.translate_data(fr, "fr") == fr, key
        assert en != fr and zh != fr and en == i18n.t(key, "en", **i18n._PHRASE_RX[i18n.DATA_PHRASES.index(key)][1].match(fr).groupdict()), key
    assert i18n.translate_data(sentences["data.not_collected"], "en") == "the collection only covers 7 days (re-run with --days 30)"
    assert missing_path in i18n.translate_data(sentences["data.no_backtest_path"], "en")
    assert i18n.translate_data("something new from a later pipeline", "en") == "something new from a later pipeline"


# --------------------------------------------------------------------------- the generated page

def _polls_meta():
    return {"poll_reference": {"source": "Wikipedia", "as_of": "2026-11-20",
                               "average": {"Marine Le Pen": 33.0, "Jean-Luc Mélenchon": 14.5},
                               "polls": [{"institute": "Ifop", "end": "2026-11-20", "sample": 1000,
                                          "link": "https://example.org/ifop", "shares": {"Marine Le Pen": 33, "Jean-Luc Mélenchon": 14.5}}]},
            "poll_calibration": {"available": False, "shared": 1, "needed": 3, "missing_youtube": ["Jean-Luc Mélenchon"]}}


def test_server_rendered_card_is_english_and_translatable():
    en, fr = dashboard.render_poll_reference(_polls_meta()), dashboard.render_poll_reference(_polls_meta(), "fr")
    assert "Published reference polls" in en and "Attention-vs-poll calibration unavailable" in en and "33.0%" in en
    assert "Sondages publiés de référence" in fr and 'data-i18n="pollref.h"' in en and 'data-pct="33.0"' in en
    assert 'data-day="2026-11-20"' in en and 'href="https://example.org/ifop"' in en and "Ifop" in en
    assert "Jean-Luc Mélenchon" in en                         # names are never translated


def test_page_is_english_self_contained_and_publishable():
    _, html, payload, _ = _live_run()
    assert html.startswith("<!DOCTYPE html>\n<html lang=\"en\">")
    assert "<title>French presidential election 2027 — YouTube signals</title>" in html
    assert "const I18N = " in html and "<script src" not in html and "<link" not in html
    assert payload["title"] is None                           # the default title is translated in the page
    assert publish.scan("index.html", html, env={}) == []     # the catalog trips none of the publication checks
    for marker in ('id="tab-live"', 'id="tab-hist"', 'id="lookback"', 'id="lang-switch"'):
        assert marker in html
    mobile = html.split("@media (max-width:520px)", 1)[1].split("</style>", 1)[0]
    assert ".langs button{flex:1;min-height:44px}" in mobile and ".tabs button{flex:1;min-height:44px" in mobile


# --------------------------------------------------------------------------- in the browser (node + jsdom, optional)

def _drive(html_path, visits):
    vpath = os.path.join(tempfile.mkdtemp(), "visits.json")
    json.dump(visits, open(vpath, "w", encoding="utf-8"))
    out = subprocess.run([_node_with_jsdom(), os.path.join(ROOT, "tools", "dashboard_i18n.js"), html_path, vpath],
                         capture_output=True, text=True, cwd=ROOT, timeout=300)
    assert out.returncode == 0, out.stderr
    res = json.loads(out.stdout)
    for v in res:
        assert v["errors"] == [], v["errors"]
    return res


def _fragments(src, other):
    """Distinctive pieces of `src`-language messages that differ from the `other` language."""
    out = set()
    for m in i18n.MESSAGES.values():
        if m[src] == m[other]:
            continue
        for piece in re.split(r"\{\w+\}|<[^>]+>", m[src]):
            piece = piece.strip(" .,:;()（）。：，")
            if len(piece) >= 14 and piece not in m[other]:
                out.add(piece)
    return out


FR_ONLY, EN_ONLY = _fragments("fr", "en"), _fragments("en", "fr")


def _assert_in_language(step, lang):
    shown = " ".join(filter(None, [step["heading"], step["tabLive"], step["tabHist"], step["period"], step["dates"],
                                   step["app"], step["hist"], step["tip"], " ".join(step["options"])]))
    foreign = FR_ONLY if lang != "fr" else EN_ONLY
    left = sorted(f for f in foreign if f in shown)
    assert not left, (lang, step["tag"], left[:5])
    keys = sorted(k for k in i18n.MESSAGES if "." in k and re.search(r"(?<![\w.])" + re.escape(k) + r"(?![\w.])", shown))
    assert not keys, keys                                     # no message key shown in place of its text
    assert step["htmlLang"] == lang and step["pressed"] == [lang]


def _full_run():
    d = tempfile.mkdtemp()
    rep = os.path.join(d, "pres2022.json")
    json.dump(br.build_report({"videos": tb._fixture(), "start": "2022-03-11T00:00:00Z"},
                              _comments(tb._fixture(), bt.CUTOFF)), open(rep, "w", encoding="utf-8"))
    polls = os.path.join(d, "p.json")
    json.dump({"_source": "t", "Marine Le Pen": 33, "Jean-Luc Mélenchon": 14, "Éric Zemmour": 6}, open(polls, "w", encoding="utf-8"))
    run_dir, _, payload, _ = _live_run(extra=["--backtest", rep, "--polls", polls], stance_files="labels")
    return os.path.join(run_dir, "d.html"), payload


def test_switching_language_keeps_tab_and_window_and_is_shareable():
    if not _node_with_jsdom():
        print("  (skipped: node with jsdom not available; npm install jsdom to run the language checks)")
        return
    path, payload = _full_run()
    [fresh] = _drive(path, [{"url": BASE, "actions": [{"tab": "hist"}, {"window": "14"}, {"lang": "fr"}, {"lang": "zh-CN"},
                                                      {"tab": "live"}, {"hover": "#share"}, {"lang": "en"}, {"hover": "#share"}]}])
    s = {st["tag"]: st for st in fresh["steps"]}
    load = s["load"]
    _assert_in_language(load, "en")
    assert load["url"] == BASE and load["storage"] == {} and load["tab"] == "live" and load["window"] == "30"
    assert load["tabLive"] == "2027 outlook" and load["tabHist"] == "Historical backtests" and load["period"] == "Period:"
    assert load["title"] == load["heading"] == "French presidential election 2027 — YouTube signals"
    assert load["options"] == ["Last 7 days", "Last 14 days", "Last 30 days"] and load["switchLabel"] == "Language"
    assert [b["text"] for b in load["langButtons"]] == ["English", "Français", "简体中文"]
    assert all(b["type"] == "button" for b in load["langButtons"])
    assert "Published reference polls" in load["app"] and "YouTube attention share" in load["app"]

    fr = s['{"lang":"fr"}']
    _assert_in_language(fr, "fr")
    assert fr["tab"] == "hist" and fr["window"] == "14"                   # tab and window survive the switch
    assert fr["url"] == BASE + "?window=14&lang=fr#historique" and fr["storage"] == {KEY: "fr"}
    assert fr["tabHist"] == "Rétrospectives (backtests)" and "Comment fonctionne ce backtest" in fr["hist"]
    assert "8 avr. 2022, 22:00 UTC" in fr["dates"] and fr["title"] == "Présidentielle 2027 — signaux YouTube"
    assert re.search(r"\d,\d\s?pts", fr["hist"])                          # French decimal comma

    zh = s['{"lang":"zh-CN"}']
    _assert_in_language(zh, "zh-CN")
    assert zh["tab"] == "hist" and zh["window"] == "14" and zh["storage"] == {KEY: "zh-CN"}
    assert zh["url"] == BASE + "?window=14&lang=zh-CN#historique"
    assert "2022年4月8日 22:00 UTC" in zh["dates"] and "本回测的原理" in zh["hist"] and "第一轮" in zh["hist"]
    live_zh = s['{"tab":"live"}']
    _assert_in_language(live_zh, "zh-CN")
    assert live_zh["window"] == "14" and live_zh["url"].endswith("?window=14&lang=zh-CN#perspectives")
    assert "YouTube 关注度份额" in live_zh["app"] and "已发布的参考民调" in live_zh["app"]
    tips = [st["tip"] for st in fresh["steps"] if st["tag"] == '{"hover":"#share"}']
    assert "居首概率" in tips[0] and "P(#1)" in tips[1] and "median rank" in tips[1]
    assert s['{"lang":"en"}']["url"] == BASE + "?window=14&lang=en#perspectives"
    names = {r["candidate"] for r in payload["windows"]["14"]["ranking"]}
    assert all(n in live_zh["app"] for n in names)                       # candidate names are kept as is

    # reload, a returning visitor, a direct English link and unknown codes
    reload, back, link, lower, unknown = _drive(path, [
        {"url": zh["url"], "storage": zh["storage"]},
        {"url": BASE, "storage": {KEY: "fr"}},
        {"url": BASE + "?lang=en", "storage": {KEY: "zh-CN"}, "actions": [{"tab": "hist"}]},
        {"url": BASE + "?lang=zh-cn"},
        {"url": BASE + "?lang=de&window=99", "storage": {KEY: "xx"}},
    ])
    r = reload["steps"][0]
    assert (r["htmlLang"], r["tab"], r["window"]) == ("zh-CN", "hist", "14")
    b = back["steps"][0]
    assert (b["htmlLang"], b["tab"], b["window"], b["url"]) == ("fr", "live", "30", BASE)
    _assert_in_language(b, "fr")
    for st in link["steps"]:
        _assert_in_language(st, "en")
        assert st["storage"] == {KEY: "zh-CN"}                            # a shared link doesn't overwrite the choice
    assert link["steps"][-1]["url"] == BASE + "?lang=en#historique"
    assert lower["steps"][0]["htmlLang"] == "zh-CN"
    u = unknown["steps"][0]
    assert (u["htmlLang"], u["window"]) == ("en", "30")

    # clicking the language a ?lang= link already shows still saves it, so the next bare visit keeps it
    (same,) = _drive(path, [{"url": BASE + "?lang=en", "storage": {KEY: "fr"}, "actions": [{"lang": "en"}]}])
    opened, clicked = same["steps"]
    assert opened["storage"] == {KEY: "fr"}                               # loading the link alone saves nothing
    assert clicked["storage"] == {KEY: "en"} and clicked["htmlLang"] == "en"
    assert clicked["url"] == BASE + "?lang=en"
    _assert_in_language(clicked, "en")
    (bare,) = _drive(path, [{"url": BASE, "storage": clicked["storage"]}])
    assert bare["steps"][0]["htmlLang"] == "en" and bare["steps"][0]["url"] == BASE


def test_missing_data_states_in_each_language():
    if not _node_with_jsdom():
        print("  (skipped: node with jsdom not available)")
        return
    run_dir, _, _, _ = _live_run(days=7)
    path = os.path.join(run_dir, "d.html")
    expect = {"en": ("the collection only covers 7 days (re-run with --days 30)", "No saved backtest", "no saved backtest"),
              "fr": ("la collecte ne couvre que 7 jours (relancer avec --days 30)", "Aucun backtest enregistré", "aucun backtest enregistré"),
              "zh-CN": ("采集仅覆盖 7 天（请用 --days 30 重新运行）", "没有已保存的回测", "没有已保存的回测")}
    res = _drive(path, [{"url": f"{BASE}?lang={l}&window=30", "actions": [{"tab": "hist"}]} for l in expect])
    for (lang, (reason, banner, why)), v in zip(expect.items(), res):
        live, hist = v["steps"]
        _assert_in_language(live, lang)
        _assert_in_language(hist, lang)
        assert reason in live["notCollected"] and live["window"] == "30"
        assert banner in hist["histMissing"] and why in hist["histMissing"].split(banner, 1)[1]
    # stance computed on the whole collection only: shorter windows say so in the selected language
    run2, _, _, _ = _live_run(stance_files=True)
    en, zh = _drive(os.path.join(run2, "d.html"), [{"url": f"{BASE}?lang=en&window=7"}, {"url": f"{BASE}?lang=zh-CN&window=7"}])
    assert "commenter support is only computed over the whole collection (30 days)" in en["steps"][0]["app"]
    assert "评论者支持度仅基于整个采集期（30 天）计算" in zh["steps"][0]["app"]


def test_mobile_width_controls():
    if not _node_with_jsdom():
        print("  (skipped: node with jsdom not available)")
        return
    path, _ = _full_run()
    [v] = _drive(path, [{"url": BASE + "?lang=fr", "width": 375,
                         "actions": [{"resize": 375}, {"lang": "zh-CN"}, {"tab": "hist"}, {"window": "7"}, {"lang": "en"}]}])
    last = v["steps"][-1]
    _assert_in_language(last, "en")
    assert (last["tab"], last["window"]) == ("hist", "7") and len(last["langButtons"]) == 3


if __name__ == "__main__":
    test_every_message_has_all_three_languages_with_the_same_placeholders()
    test_every_key_the_dashboard_uses_is_in_the_catalog()
    test_language_codes_are_normalised()
    test_pipeline_sentences_are_recognised_and_translated()
    test_server_rendered_card_is_english_and_translatable()
    test_page_is_english_self_contained_and_publishable()
    test_switching_language_keeps_tab_and_window_and_is_shareable()
    test_missing_data_states_in_each_language()
    test_mobile_width_controls()
    print("all i18n tests passed")
