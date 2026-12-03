"""Tests for scripts/upload_edition.py and the workflow's send step (#30)."""
import io
import json
import os
import sys
import tempfile
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "scripts"))

import digest                      # noqa: E402
import publish                     # noqa: E402
import test_digest                 # noqa: E402
import upload_edition              # noqa: E402

TOKEN = "t" * 40


def _edition_dir() -> Path:
    out = Path(tempfile.mkdtemp())
    digest.write_edition(test_digest.summary(1), test_digest.release(1), None, publish.load_config(), out, {})
    return out


class _Resp(io.BytesIO):
    def __init__(self, status, body):
        super().__init__(json.dumps(body).encode())
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _opener(status, body, seen):
    def open_(req, timeout=None):
        seen.append(req)
        if status >= 400:
            raise urllib.error.HTTPError(req.full_url, status, "x", {}, io.BytesIO(json.dumps(body).encode()))
        return _Resp(status, body)
    return open_


def test_payload_carries_every_language_and_the_placeholders():
    body = upload_edition.payload(_edition_dir(), "all")
    assert body["edition_id"] == "2026-12-07" and body["mode"] == "all"
    assert set(body["subjects"]) == set(body["html"]) == set(body["text"]) == {"en", "fr", "zh-CN"}
    for lang in body["html"]:
        assert "{{UNSUBSCRIBE_URL}}" in body["html"][lang] and "{{PRIVACY_URL}}" in body["text"][lang]


def test_upload_answers_and_exit_codes():
    d, gh = _edition_dir(), Path(tempfile.mkdtemp()) / "gh"
    os.environ["DIGEST_ADMIN_TOKEN"] = TOKEN
    try:
        cases = [((202, {"ok": True, "code": "queued"}), 0), ((200, {"ok": True, "code": "exists"}), 0),
                 ((200, {"ok": True, "code": "test_sent", "sent": 3}), 0),
                 ((403, {"ok": False, "code": "sending_disabled"}), 3), ((409, {"ok": False, "code": "closed_blackout"}), 3),
                 ((410, {"ok": False, "code": "closed_ended"}), 3), ((401, {"ok": False, "code": "unauthorized"}), 1),
                 ((500, {"ok": False, "code": "server"}), 1)]
        for (status, body), want in cases:
            seen = []
            got = upload_edition.main(["--dir", str(d), "--mode", "all", "--github-output", str(gh)],
                                      opener=_opener(status, body, seen))
            assert got == want, (status, body, got)
            req = seen[0]
            assert req.get_header("Authorization") == f"Bearer {TOKEN}" and req.full_url.endswith("/api/admin/editions")
            assert json.loads(req.data)["edition_id"] == "2026-12-07"
        assert gh.read_text().splitlines()[0] == "send=queued"
        os.environ["DIGEST_ADMIN_TOKEN"] = "short"
        assert upload_edition.main(["--dir", str(d), "--mode", "test"], opener=_opener(200, {}, [])) == 1
    finally:
        os.environ.pop("DIGEST_ADMIN_TOKEN", None)


def test_workflow_sends_only_after_a_deploy_and_lets_manual_runs_choose():
    wf = (ROOT / ".github" / "workflows" / "dashboard.yml").read_text(encoding="utf-8")
    step = wf.split("- name: Send the digest edition", 1)[1].split("- name:", 1)[0]
    assert "steps.deploy.outcome == 'success'" in step and "steps.digest.outputs.edition == 'ready'" in step
    assert "github.event_name != 'workflow_dispatch' || inputs.send != 'none'" in step
    # the workflow runs daily (#34) but the digest is weekly: automatic runs send on Mondays (Paris) only
    assert 'TZ=Europe/Paris date +%u)" != "1"' in step and '[ "$MANUAL" != "true" ]' in step
    assert "SEND_MODE: ${{ github.event_name == 'workflow_dispatch' && inputs.send || 'all' }}" in step
    assert "DIGEST_ADMIN_TOKEN: ${{ secrets.DIGEST_ADMIN_TOKEN }}" in step and "continue-on-error: true" in step
    assert "options: [none, test, all]" in wf and "default: none" in wf.split("send:", 1)[1].split("permissions:", 1)[0]
    assert wf.index("- name: Deploy to Cloudflare") < wf.index("- name: Send the digest edition") < wf.index("- name: Summary")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):        # not the imported test_digest module
            fn()
    print("all upload tests passed")
