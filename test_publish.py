"""Tests for publish.py (#13): what may reach the public site, and when."""
import io
import json
import re
import os
import shutil
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pipeline
import publish
import test_pipeline as tp

PARIS = ZoneInfo("Europe/Paris")
CFG = publish.load_config()


def _run_dir() -> Path:
    """A real pipeline run on synthetic videos (no API), with the poll reference."""
    runs = Path(tempfile.mkdtemp())
    videos = tp.fixture_videos()
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        assert pipeline.main(["--videos", str(videos), "--polls", "polls_2022.json", "--runs-dir", str(runs),
                              "--keep-days", "0"]) == 0
    return runs / "latest"


RUN = None


def run_dir() -> Path:
    global RUN
    if RUN is None:
        RUN = _run_dir()
    return RUN


def _copy_run(edit=None) -> Path:
    d = Path(tempfile.mkdtemp()) / "run"
    shutil.copytree(run_dir(), d)
    if edit:
        edit(d)
    return d


def _assemble(run, now=datetime(2026, 12, 2, 16, tzinfo=PARIS), env=None):
    out = Path(tempfile.mkdtemp()) / "public"
    return publish.assemble(run, out, now, CFG, env or {}), out


def test_ready_site_has_only_the_approved_files():
    info, out = _assemble(run_dir())
    assert info["status"] == "ready"
    assert sorted(p.name for p in out.iterdir()) == ["404.html", "_headers", "index.html", "privacy.html", "release.json"]
    rel = json.loads((out / "release.json").read_text(encoding="utf-8"))
    assert rel["data_cutoff"] and rel["data_cutoff"].endswith("Z") and rel["windows"]["30"] in ("complete", "partial")
    assert "exploratoire" in rel["labels"]["score"]
    headers = (out / "_headers").read_text(encoding="utf-8")
    assert "Content-Security-Policy: default-src 'none'" in headers and "frame-ancestors 'none'" in headers
    csp = headers.split("Content-Security-Policy: ", 1)[1].splitlines()[0]
    directives = dict((d.split()[0], d.split()[1:]) for d in csp.split("; "))
    # #27: the form may post and fetch only to this origin; nothing third-party can load
    assert directives["form-action"] == ["'self'"] and directives["connect-src"] == ["'self'"]
    assert directives["default-src"] == ["'none'"] and directives["img-src"] == ["data:"]
    assert not any(v.startswith(("http", "*")) or v == "https:" for vals in directives.values() for v in vals), csp
    # same-origin, never no-referrer: under no-referrer browsers send `Origin: null` on the signup POST,
    # and the Worker refuses it (worker/test/signup.test.mjs). Nothing leaves the site either way.
    site = headers.split("/release.json", 1)[0]
    assert re.findall(r"^\s+Referrer-Policy: (.+)$", site, re.M) == ["same-origin"]
    html = (out / "index.html").read_text(encoding="utf-8")
    assert '<form id="signup-form" method="post" action="/api/subscribe">' in html
    privacy = (out / "privacy.html").read_text(encoding="utf-8")
    assert all(f'id="{l}"' in privacy for l in ("en", "fr", "zh-CN")) and "Resend" in privacy
    html = (out / "index.html").read_text(encoding="utf-8")
    assert 'id="tab-hist"' in html and 'id="lookback"' in html
    # a stale file from an earlier release is removed, so the directory holds exactly what was approved
    (out / "videos.json").write_text("[]")
    publish.assemble(run_dir(), out, datetime(2026, 12, 2, tzinfo=PARIS), CFG, {})
    assert not (out / "videos.json").exists()


def test_secrets_and_personal_data_block_publication():
    leaks = {
        "API key": 'const k = "AIza' + "B" * 35 + '";',
        "commenter": '{"author": "UCxyz", "label": "support"}',
        "comment id": '{"commentId": "Ugx1"}',
        "comment text": '{"text": "Bravo Le Pen"}',
        "e-mail": "contact: xiao.wang.paris" + "@gmail.com",
    }
    for what, snippet in leaks.items():
        def edit(d, s=snippet):
            p = d / "dashboard.html"
            p.write_text(p.read_text(encoding="utf-8").replace("</body>", f"<!-- {s} --></body>"), encoding="utf-8")
        try:
            _assemble(_copy_run(edit))
            raise AssertionError(f"{what} was published")
        except publish.Invalid as e:
            assert "unpublishable" in str(e)
    # the value of an environment secret, whatever its shape
    secret = "s3cr3t-token-value-123"
    def edit(d):
        p = d / "dashboard.html"
        p.write_text(p.read_text(encoding="utf-8").replace("</body>", f"<!-- {secret} --></body>"), encoding="utf-8")
    try:
        _assemble(_copy_run(edit), env={"CLOUDFLARE_API_TOKEN": secret})
        raise AssertionError("secret value published")
    except publish.Invalid as e:
        assert "CLOUDFLARE_API_TOKEN" in str(e)


def test_failed_or_incomplete_runs_are_not_published():
    def failed(d):
        s = json.loads((d / "summary.json").read_text(encoding="utf-8"))
        s["run"] = {"status": "failed"}
        (d / "summary.json").write_text(json.dumps(s), encoding="utf-8")
    def no_tabs(d):
        p = d / "dashboard.html"
        p.write_text(p.read_text(encoding="utf-8").replace('id="tab-hist"', 'id="x"'), encoding="utf-8")
    def no_summary(d):
        (d / "summary.json").unlink()
    def broken_data(d):
        p = d / "dashboard.html"
        p.write_text(p.read_text(encoding="utf-8").replace("const ALL = {", "const ALL = {{"), encoding="utf-8")
    def third_party_form(d):
        p = d / "dashboard.html"
        p.write_text(p.read_text(encoding="utf-8").replace('action="/api/subscribe"', 'action="https://forms.example/x"'),
                     encoding="utf-8")
    for edit, msg in ((failed, "status is 'failed'"), (no_tabs, "tab-hist"), (no_summary, "no dashboard.html"),
                      (broken_data, "can't be read"), (third_party_form, "forms may only post")):
        try:
            _assemble(_copy_run(edit))
            raise AssertionError(f"published despite {msg}")
        except publish.Invalid as e:
            assert msg in str(e), e


def test_blackout_windows_and_project_end():
    at = lambda *a: datetime(*a, tzinfo=PARIS)
    cases = [(at(2027, 4, 16, 23, 59), "ready"), (at(2027, 4, 17, 0, 0), "paused"), (at(2027, 4, 18, 19, 59), "paused"),
             (at(2027, 4, 18, 20, 0), "ready"), (at(2027, 5, 1, 0, 0), "paused"), (at(2027, 5, 2, 19, 59), "paused"),
             (at(2027, 5, 2, 20, 0), "archived"), (at(2027, 9, 1), "archived")]
    for now, expected in cases:
        assert publish.calendar_status(now, CFG)[0] == expected, (now, expected)
    # a UTC timestamp is converted: 2027-04-16 22:00 UTC is 2027-04-17 00:00 in Paris (CEST)
    assert publish.calendar_status(datetime.fromisoformat("2027-04-16T22:00:00+00:00"), CFG)[0] == "paused"
    # paused and archived runs write nothing, so the live site is left as it was
    for now, expected in ((at(2027, 4, 17, 12), "paused"), (at(2027, 6, 1), "archived")):
        info, out = _assemble(run_dir(), now)
        assert info["status"] == expected and not out.exists()
    # the calendar is configurable
    cfg = json.loads(json.dumps(CFG))
    cfg["project_end"] = "2027-01-01T00:00"
    assert publish.calendar_status(at(2027, 1, 1), cfg)[0] == "archived"


def test_cli_exit_codes_and_github_output():
    d = tempfile.mkdtemp()
    gh = os.path.join(d, "gh_output")
    for now, code, status in (("2026-12-02T16:00", 0, "ready"), ("2027-04-17T10:00", 3, "paused"),
                              ("2027-06-01T10:00", 4, "archived")):
        with redirect_stderr(io.StringIO()):
            got = publish.main(["--run", str(run_dir()), "--out", os.path.join(d, status), "--now", now,
                                "--github-output", gh])
        assert got == code, (now, got)
        assert f"status={status}\n" in open(gh, encoding="utf-8").read()
    bad = _copy_run(lambda r: (r / "summary.json").unlink())
    with redirect_stderr(io.StringIO()) as err:
        assert publish.main(["--run", str(bad), "--out", os.path.join(d, "bad"), "--now", "2026-12-02T16:00"]) == 1
    assert "NOT publishing" in err.getvalue()


def test_deploy_config_and_workflow():
    import re
    root = Path(publish.__file__).resolve().parent
    raw = (root / "wrangler.jsonc").read_text(encoding="utf-8")
    cfg = json.loads(re.sub(r"^\s*//.*$", "", raw, flags=re.M))
    assert cfg["assets"]["directory"] == "./site/public"
    # #27: the Worker runs only for /api/* and hands the rest to the assets binding
    assert cfg["main"] == "worker/index.js" and cfg["assets"]["binding"] == "ASSETS"
    assert cfg["assets"]["run_worker_first"] == ["/api/*"]
    prod = cfg["env"]["production"]
    assert [d["binding"] for d in prod["d1_databases"]] == ["DB"]
    assert prod["vars"]["SIGNUP_ENABLED"] == "false"                    # public signup off by default
    assert prod["triggers"]["crons"] == ["23 3 * * *", "*/5 * * * *"]    # #28 purge, #30 sender
    assert prod["vars"]["DIGEST_SEND_ENABLED"] == "false"               # weekly sends off by default
    assert 'const PURGE_CRON = "23 3 * * *"' in (root / "worker" / "index.js").read_text(encoding="utf-8")
    assert cfg["env"]["production"]["routes"] == [{"pattern": "election.xiaowang.dev", "custom_domain": True}]
    assert set(cfg["env"]) == {"production"}
    assert cfg["env"]["production"]["workers_dev"] is False
    wf = (root / ".github" / "workflows" / "dashboard.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch" in wf and "schedule" in wf
    assert "name: production" in wf and re.search(r"command: deploy\b.*--env production", wf)
    assert "inputs.target" not in wf
    assert "if: steps.publish.outputs.status == 'ready'" in wf                       # gate before deploy
    assert "upload-artifact" in wf and "path: site/public" in wf and "path: runs" not in wf
    assert "permissions:\n  contents: read" in wf
    assert "site/public/" in (root / ".gitignore").read_text(encoding="utf-8")


def test_job_summary_reports_each_outcome():
    """PR #26 review: a successful deploy was reported as a failure (the summary step's last
    `[ ... ] && echo` returned 1 under bash -e). Every outcome must get the right title and exit code."""
    import subprocess
    root = Path(publish.__file__).resolve().parent
    script = root / "scripts" / "deploy_summary.sh"
    cases = {("ready", "success"): (0, "✅ Deployed to production"),
             ("ready", "failure"): (1, "❌ Deployment to production failure"),
             ("ready", "cancelled"): (1, "❌ Deployment to production cancelled"),
             ("paused", "skipped"): (0, "⏸️ Not deployed (paused)"),
             ("archived", "skipped"): (0, "⏸️ Not deployed (archived)"),
             ("invalid", "skipped"): (0, "❌ Not deployed (invalid)"),     # the publish step already failed the job
             ("not reached", "skipped"): (0, "❌ Not deployed (not reached)")}
    for (status, deploy), (code, title) in cases.items():
        out = Path(tempfile.mkdtemp()) / "summary.md"
        env = {"PATH": os.environ.get("PATH", ""), "GITHUB_STEP_SUMMARY": str(out), "STATUS": status,
               "DEPLOY": deploy, "CUTOFF": "2026-12-01T15:20:28Z", "REASON": ""}
        r = subprocess.run(["bash", "-e", str(script)], env=env, capture_output=True, text=True)
        assert r.returncode == code, (status, deploy, r.returncode, r.stderr)
        text = out.read_text(encoding="utf-8")
        assert text.startswith(f"### {title}"), text
        assert "data cutoff: 2026-12-01T15:20:28Z" in text
    # Prefer the deployment URL when Wrangler reports one.
    out = Path(tempfile.mkdtemp()) / "s.md"
    env.update(GITHUB_STEP_SUMMARY=str(out), STATUS="ready", DEPLOY="success",
               DEPLOY_URL="https://election.xiaowang.dev/")
    assert subprocess.run(["bash", "-e", str(script)], env=env).returncode == 0
    assert "Live at https://election.xiaowang.dev/." in out.read_text(encoding="utf-8")
    wf = (root / ".github" / "workflows" / "dashboard.yml").read_text(encoding="utf-8")
    assert "id: deploy" in wf and "steps.deploy.outcome" in wf and "bash scripts/deploy_summary.sh" in wf


if __name__ == "__main__":
    test_ready_site_has_only_the_approved_files()
    test_secrets_and_personal_data_block_publication()
    test_failed_or_incomplete_runs_are_not_published()
    test_blackout_windows_and_project_end()
    test_cli_exit_codes_and_github_output()
    test_deploy_config_and_workflow()
    test_job_summary_reports_each_outcome()
    print("all publish tests passed")
