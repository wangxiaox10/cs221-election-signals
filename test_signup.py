"""Tests for the digest signup form and privacy note (#27). The Worker API has its own tests:
node --test --no-warnings 'worker/test/*.test.mjs' (also run here when node 22+ is available)."""
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import dashboard
import publish
import signup

ROOT = Path(__file__).resolve().parent
CFG = publish.load_config()
COPY = signup.load_copy()
LANGS = ("en", "fr", "zh-CN")


def _page() -> str:
    """A minimal dashboard: one empty window, the default backtest fallback."""
    return dashboard.build_dashboard([], [], meta={"window_days": 30, "window_state": "empty"})


def test_copy_catalog_is_complete():
    assert tuple(COPY["languages"]) == LANGS
    ph = lambda s: sorted(re.findall(r"\{(\w+)\}", s))
    for key, msgs in COPY["messages"].items():
        assert set(msgs) == set(LANGS), key
        for lang in LANGS:
            assert msgs[lang].strip() and ph(msgs[lang]) == ph(msgs["en"]), (key, lang)
    assert not publish.scan("signup_copy.json", json.dumps(COPY, ensure_ascii=False), {})


def test_card_states_cadence_end_date_storage_and_privacy():
    html = signup.render_card(CFG, COPY, lang="fr")
    assert '<form id="signup-form" method="post" action="/api/subscribe">' in html
    assert 'name="email" type="email" required' in html and 'name="lang" value="fr"' in html
    assert "Un e-mail par semaine" in html and "2 mai 2027" in html          # cadence and end date
    assert "Ce que nous conservons" in html and 'href="/privacy#fr"' in html  # what is stored, privacy link
    assert "rédigé en français" in html                                      # language of the digest
    # every language is embedded for the script, the calendar too, and nothing leaks
    data = json.loads(html.split("const S = ", 1)[1].split(";\n", 1)[0])
    assert data["end"] == "2027-05-02T18:00:00Z"
    assert [w["start"] for w in data["windows"]] == ["2027-04-16T22:00:00Z", "2027-04-30T22:00:00Z"]
    assert all(set(m) == set(LANGS) for m in data["messages"].values())
    assert not publish.scan("card", html, {})
    for lang in LANGS:
        assert signup.fmt_date(datetime(2027, 5, 2), lang) in {"en": "2 May 2027", "fr": "2 mai 2027", "zh-CN": "2027年5月2日"}[lang]


def test_dashboard_carries_the_form_and_still_publishes():
    html = _page()
    assert html.count('id="signup-form"') == 1 and 'id="signup-wrap"' in html
    run = Path(tempfile.mkdtemp())
    (run / "dashboard.html").write_text(html, encoding="utf-8")
    (run / "summary.json").write_text(json.dumps({"run": {"status": "ok"}}), encoding="utf-8")
    out = run / "public"
    # the minimal page lacks the lookback selector; publish only cares about the form here
    try:
        publish.assemble(run, out, datetime(2026, 12, 10, tzinfo=ZoneInfo("Europe/Paris")), CFG, {})
    except publish.Invalid as e:
        assert "form" not in str(e) and "unpublishable" not in str(e), e


def test_privacy_note_in_three_languages():
    page = signup.render_privacy(CFG, COPY)
    for lang in LANGS:
        assert f'<section id="{lang}" lang="{lang}">' in page
    assert "Resend" in page and "Cloudflare D1" in page and "24" in page
    assert "2 May 2027" in page and "2 mai 2027" in page and "2027年5月2日" in page
    # #28: when data is deleted, from config (project_end + digest.purge_days_after_end)
    assert "deleted on 1 June 2027, 30 days after" in page and "supprimées le 1 juin 2027" in page
    assert "2027年6月1日" in page and "7 days after their link expires" in page
    assert not publish.scan("privacy.html", page, {})


# ------------------------------------------------------------------------------- node checks
def _node():
    node = shutil.which("node")
    if not node:
        return None, False, False
    major = int(subprocess.run([node, "-p", "process.versions.node.split('.')[0]"], capture_output=True,
                               text=True).stdout.strip() or 0)
    jsdom = subprocess.run([node, "-e", "require('jsdom')"], capture_output=True, cwd=ROOT).returncode == 0
    return node, major >= 22, jsdom


def test_worker_api():
    node, modern, _ = _node()
    if not modern:
        print("  (skipped: the Worker tests need node 22+)")
        return
    r = subprocess.run([node, "--test", "--no-warnings", "worker/test/signup.test.mjs"], cwd=ROOT,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]


def test_form_in_the_browser():
    node, _, jsdom = _node()
    if not jsdom:
        print("  (skipped: node with jsdom not available; npm install jsdom to run the form check)")
        return
    path = Path(tempfile.mkdtemp()) / "dashboard.html"
    path.write_text(_page(), encoding="utf-8")

    def drive(now):
        r = subprocess.run([node, str(ROOT / "tools" / "signup_form.js"), str(path), now], cwd=ROOT,
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)

    res = drive("2026-12-10T12:00:00Z")
    assert not res["errors"], res["errors"]
    s = {x["tag"]: x for x in res["steps"]}
    assert s["load"]["lang"] == "en" and s["load"]["status"] == "" and not s["load"]["disabled"]
    assert "valid e-mail" in s["invalid"]["status"] and s["invalid"]["kind"] == "error"
    assert len(res["requests"]) == 4                                 # the invalid address never left the page
    req = res["requests"][0]
    assert req["url"] == "/api/subscribe" and req["method"] == "POST" and req["body"]["lang"] == "en"
    assert req["headers"]["Accept"] == "application/json" and req["body"]["website"] == ""
    assert "confirmation link" in s["ok"]["status"] and s["ok"]["kind"] == "ok"
    # the card follows the page language, including the last result and the digest language
    assert s["en"]["title"] == "Weekly digest by e-mail" and "2 May 2027" in s["en"]["lead"]
    assert "confirmation link" in s["en"]["status"] and "written in English" in s["en"]["language"]
    assert s["en"]["privacy"] == "/privacy#en" and s["en"]["hiddenLang"] == "en"
    assert s["zh"]["title"] == "每周电子邮件摘要" and "2027年5月2日" in s["zh"]["lead"] and s["zh"]["hiddenLang"] == "zh-CN"
    assert res["requests"][1]["body"]["lang"] == "zh-CN"
    assert s["rate"]["status"] == "尝试次数过多，请稍后再试。"
    assert "无法连接" in s["network"]["status"]
    assert s["disabled"]["status"].startswith("Signup isn't open yet")

    # blackout: closed with the reopening time, in the page language; after the end: closed for good
    s = {x["tag"]: x for x in drive("2027-04-17T09:00:00Z")["steps"]}
    assert s["load"]["disabled"] and "premier tour" in s["load"]["status"] and "18 April 2027" in s["load"]["status"]
    assert "Signup is paused" in s["en"]["status"]
    s = {x["tag"]: x for x in drive("2027-05-02T18:00:00Z")["steps"]}
    assert s["load"]["disabled"] and "ended on 2 May 2027" in s["load"]["status"]
    assert s["zh"]["status"] == "订阅已关闭：项目已于2027年5月2日结束。"


if __name__ == "__main__":
    test_copy_catalog_is_complete()
    test_card_states_cadence_end_date_storage_and_privacy()
    test_dashboard_carries_the_form_and_still_publishes()
    test_privacy_note_in_three_languages()
    test_worker_api()
    test_form_in_the_browser()
    print("all signup tests passed")
