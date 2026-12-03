"""
upload_edition.py — hand the digest edition built by digest.py to the Worker, which sends it (#30).

    DIGEST_ADMIN_TOKEN=… python scripts/upload_edition.py --dir site/digest --mode all
    DIGEST_ADMIN_TOKEN=… python scripts/upload_edition.py --dir site/digest --mode test

mode "all" queues the edition for every confirmed subscriber (a repeat upload of the same edition
is a no-op); "test" sends it only to the Worker's DIGEST_TEST_RECIPIENT, in every language. The
Worker refuses during a blackout or after the project end, while DIGEST_SEND_ENABLED is off, and
an edition more than 6 days old (a stale week, e.g. when the collection stopped).

Prints the Worker's answer code and counts only: no address passes through here. Exit codes:
0 queued, already queued, or test sent; 3 refused by the calendar, the send switch or as stale
(expected);
1 anything else.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

LANGS = ("en", "fr", "zh-CN")
EXPECTED_REFUSALS = {"closed_blackout", "closed_ended", "sending_disabled", "stale_edition"}


def payload(folder: Path, mode: str) -> dict:
    meta = json.loads((folder / "edition.json").read_text(encoding="utf-8"))
    body = {"edition_id": meta["edition_id"], "mode": mode, "subjects": meta["subjects"], "html": {}, "text": {}}
    for lang in LANGS:
        body["html"][lang] = (folder / f"edition.{lang}.html").read_text(encoding="utf-8")
        body["text"][lang] = (folder / f"edition.{lang}.txt").read_text(encoding="utf-8")
    return body


def upload(url: str, token: str, body: dict, opener=urllib.request.urlopen) -> tuple[int, dict]:
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json", "User-Agent": "upload_edition.py"})
    try:
        with opener(req, timeout=60) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8") or "{}")
        except ValueError:
            return e.code, {}


def main(argv=None, opener=urllib.request.urlopen) -> int:
    ap = argparse.ArgumentParser(description="Upload the digest edition to the Worker (#30)")
    ap.add_argument("--dir", type=Path, default=Path("site/digest"))
    ap.add_argument("--mode", choices=("all", "test"), required=True)
    ap.add_argument("--url", default="https://election.xiaowang.dev/api/admin/editions")
    ap.add_argument("--github-output", help="append send=… to this file ($GITHUB_OUTPUT)")
    args = ap.parse_args(argv)
    token = os.environ.get("DIGEST_ADMIN_TOKEN", "")
    if len(token) < 32:
        print("DIGEST_ADMIN_TOKEN is missing or too short", file=sys.stderr)
        return 1
    body = payload(args.dir, args.mode)
    status, answer = upload(args.url, token, body, opener)
    code = answer.get("code", f"http_{status}")
    extra = f", {answer['sent']} test e-mails" if "sent" in answer else ""
    print(f"edition {body['edition_id']} ({args.mode}): HTTP {status} {code}{extra}", file=sys.stderr)
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as f:
            f.write(f"send={code}\n")
    if status in (200, 202) and answer.get("ok"):
        return 0
    return 3 if code in EXPECTED_REFUSALS else 1


if __name__ == "__main__":
    sys.exit(main())
