"""
publish.py — validate a pipeline run and assemble the public site for Cloudflare (#13).

Only files written here are published: the dashboard (with the digest signup form, #27), a 404
page, the privacy note, release.json (data cutoff, status) and _headers. Nothing from the run folder is copied as is: collected videos, comments,
stance labels and logs stay out of the web assets.

    python publish.py --run runs/latest --out site/public
    python publish.py --run runs/latest --out site/public --github-output "$GITHUB_OUTPUT"

Exit codes (and `status` in release.json / the GitHub output):
    0  ready      site assembled and validated: deploy it
    3  paused     inside an election blackout window (see site/config.json): don't deploy, the
                  last published dashboard stays up
    4  archived   after the project end date: don't deploy, the site stays as an archive
    1  invalid    the run failed or a check failed: don't deploy, the last good dashboard stays up

Checks before anything is written:
    - the run finished (summary.json run.status == "ok"), the dashboard has both tabs, the lookback
      selector and the language switch (#38), and its embedded data parses;
    - no secret or personal data in the page: no API key, no environment secret value, no comment
      text or commenter fields, no e-mail address;
    - every form posts to this site's /api/ (the Worker), never to another origin;
    - every file is under Cloudflare's 25 MiB per-asset limit.

The Content-Security-Policy in _headers allows no third-party request: scripts and styles are
inline, fetch() and form posts may only go to this origin ('self'), nothing else loads.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import signup

ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / "site" / "config.json"
MAX_ASSET_BYTES = 25 * 1024 * 1024
EXIT = {"ready": 0, "invalid": 1, "paused": 3, "archived": 4}

# what must never reach the public site
FORBIDDEN = [
    ("YouTube/Google API key", re.compile(r"AIza[0-9A-Za-z_\-]{35}")),
    ("Cloudflare API token field", re.compile(r"CLOUDFLARE_API_TOKEN|cf_api_token", re.I)),
    ("comment identifier", re.compile(r'"commentId"\s*:')),
    ("commenter identifier", re.compile(r'"(author|authorChannelId|authorDisplayName)"\s*:')),
    ("comment text", re.compile(r'"(textOriginal|textDisplay)"\s*:|"text"\s*:\s*"')),
    ("e-mail address", re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}\b")),
]
SECRET_ENV = ("YOUTUBE_API_KEY", "CLOUDFLARE_API_TOKEN", "RESEND_API_KEY")

# Referrer-Policy is same-origin, not no-referrer: with no-referrer, browsers send `Origin: null` on
# the signup card's same-origin POST to /api/subscribe, which the Worker refuses (403). The site's
# URLs carry no secrets (only ?lang=); the Worker's own token pages keep no-referrer.
HEADERS = """/*
  Content-Security-Policy: default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'
  X-Content-Type-Options: nosniff
  Referrer-Policy: same-origin
  Permissions-Policy: camera=(), microphone=(), geolocation=()
  Cache-Control: public, max-age=300
/release.json
  Cache-Control: no-cache
"""

NOT_FOUND = """<!doctype html><html lang="en"><meta charset="utf-8"><title>Page not found</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<body style="font-family:system-ui,sans-serif;max-width:40rem;margin:3rem auto;padding:0 1rem">
<h1>Page not found</h1><p><a href="/?lang=en">Back to the dashboard</a></p>
<p lang="fr">Page introuvable · <a href="/?lang=fr">Retour au tableau de bord</a></p>
<p lang="zh-CN">页面未找到 · <a href="/?lang=zh-CN">返回仪表板</a></p></body></html>
"""


class Invalid(Exception):
    pass


def load_config(path: Path = CONFIG) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def blackout_windows(cfg: dict) -> list[tuple[str, datetime, datetime]]:
    """(round, start, end) in local time: from `starts_days_before` days before the vote at
    `starts_at` to `ends_at` on vote day (Saturday 00:00 → Sunday 20:00 by default)."""
    tz, b = ZoneInfo(cfg["timezone"]), cfg["blackout"]
    out = []
    for r in cfg["rounds"]:
        day = datetime.fromisoformat(r["vote_date"]).replace(tzinfo=tz)
        h0, m0 = map(int, b["starts_at"].split(":"))
        h1, m1 = map(int, b["ends_at"].split(":"))
        start = (day - timedelta(days=b["starts_days_before"])).replace(hour=h0, minute=m0)
        out.append((r["name"], start, day.replace(hour=h1, minute=m1)))
    return out


def calendar_status(now: datetime, cfg: dict) -> tuple[str, str]:
    """("ready" | "paused" | "archived", reason) for a publish at `now`."""
    tz = ZoneInfo(cfg["timezone"])
    now = now.astimezone(tz)
    for name, start, end in blackout_windows(cfg):
        if start <= now < end:
            return "paused", (f"période de silence électoral ({name}) du {start:%d/%m %H:%M} au "
                              f"{end:%d/%m %H:%M} ({cfg['timezone']})")
    end = datetime.fromisoformat(cfg["project_end"]).replace(tzinfo=tz)
    if now >= end:
        return "archived", f"projet terminé le {end:%d/%m/%Y %H:%M} : le site reste en archive"
    return "ready", ""


def _payload(html: str) -> dict:
    try:
        return json.loads(html.split("const ALL = ", 1)[1].split(";\n", 1)[0])
    except (IndexError, ValueError) as e:
        raise Invalid(f"dashboard data can't be read ({e})") from None


def scan(name: str, text: str, env: dict | None = None) -> list[str]:
    """Problems that make `text` unpublishable (empty list = fine)."""
    env = os.environ if env is None else env
    found = [f"{name}: {label}" for label, rx in FORBIDDEN if rx.search(text)]
    for var in SECRET_ENV:
        val = env.get(var)
        if val and len(val) >= 8 and val in text:
            found.append(f"{name}: value of {var}")
    return found


def validate_run(run: Path) -> tuple[str, dict, dict]:
    """(dashboard html, summary, payload) of a finished run, or Invalid."""
    dash, summ = run / "dashboard.html", run / "summary.json"
    if not dash.is_file() or not summ.is_file():
        raise Invalid(f"{run} has no dashboard.html and summary.json")
    summary = json.loads(summ.read_text(encoding="utf-8"))
    status = (summary.get("run") or {}).get("status", "ok")
    if status != "ok":
        raise Invalid(f"pipeline run status is {status!r}")
    html = dash.read_text(encoding="utf-8")
    for marker in ('id="tab-live"', 'id="tab-hist"', 'id="lookback"', 'id="lang-switch"'):
        if marker not in html:
            raise Invalid(f"dashboard is missing {marker} (both tabs, the lookback selector and the language "
                          "switch are required)")
    for action in re.findall(r'<form\b[^>]*\baction="([^"]*)"', html):
        if not action.startswith("/api/"):
            raise Invalid(f"a form posts to {action!r}: forms may only post to this site's /api/")
    payload = _payload(html)
    if not payload.get("windows"):
        raise Invalid("dashboard has no lookback windows")
    return html, summary, payload


def release_info(summary: dict, payload: dict, status: str, reason: str, published_at: datetime | None = None) -> dict:
    default = str(payload.get("default_window"))
    w = payload["windows"].get(default, {})
    try:
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                             cwd=ROOT, timeout=10).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        sha = None
    bt = payload.get("backtest") or {}
    return {
        "status": status, "reason": reason or None,
        "data_cutoff": w.get("end"),
        # when this site was assembled for publication; the digest takes its election phase from it
        "published_at": published_at.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        if published_at else None,
        "default_window_days": int(default) if default.isdigit() else default,
        "windows": {k: v.get("state") for k, v in payload["windows"].items()},
        "generated_at": summary.get("generated_at"), "git_sha": sha,
        "backtest": bt.get("status"),
        "labels": {"score": "exploratoire, pas une prévision",
                   "coverage": "les fenêtres partielles ou non collectées sont signalées sur le tableau de bord"},
    }


def assemble(run: Path, out: Path, now: datetime | None = None, cfg: dict | None = None,
             env: dict | None = None) -> dict:
    """Validate the run and write the site. Returns release info; raises Invalid."""
    cfg = cfg or load_config()
    html, summary, payload = validate_run(run)
    now = now or datetime.now(ZoneInfo(cfg["timezone"]))
    status, reason = calendar_status(now, cfg)
    files = {"index.html": html, "404.html": NOT_FOUND, "privacy.html": signup.render_privacy(cfg),
             "_headers": HEADERS}
    info = release_info(summary, payload, status, reason, published_at=now)
    files["release.json"] = json.dumps(info, ensure_ascii=False, indent=1)
    problems = [p for name, text in files.items() for p in scan(name, text, env)]
    problems += [f"{name}: {len(text.encode())} bytes is over the 25 MiB asset limit"
                 for name, text in files.items() if len(text.encode()) > MAX_ASSET_BYTES]
    if problems:
        raise Invalid("unpublishable content: " + "; ".join(problems))
    if status != "ready":
        return info                                # nothing written: the live site stays as it is
    out.mkdir(parents=True, exist_ok=True)
    for old in out.iterdir():                      # the directory holds exactly the approved files
        if old.is_file() and old.name not in files:
            old.unlink()
    for name, text in files.items():
        (out / name).write_text(text, encoding="utf-8")
    return info


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Validate a run and assemble the public site (#13)")
    ap.add_argument("--run", type=Path, default=ROOT / "runs" / "latest")
    ap.add_argument("--out", type=Path, default=ROOT / "site" / "public")
    ap.add_argument("--config", type=Path, default=CONFIG)
    ap.add_argument("--now", help="pretend it's this time (ISO, for testing the calendar)")
    ap.add_argument("--github-output", help="append status=… and data_cutoff=… to this file ($GITHUB_OUTPUT)")
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    now = datetime.fromisoformat(args.now) if args.now else None
    if now and now.tzinfo is None:
        now = now.replace(tzinfo=ZoneInfo(cfg["timezone"]))
    try:
        info = assemble(args.run, args.out, now, cfg)
    except Invalid as e:
        info = {"status": "invalid", "reason": str(e), "data_cutoff": None}
    msg = {"ready": f"site ready in {args.out}", "paused": "not publishing", "archived": "not publishing",
           "invalid": "NOT publishing"}[info["status"]]
    print(f"{info['status']}: {msg}" + (f" ({info['reason']})" if info.get("reason") else "")
          + (f"; data cutoff {info['data_cutoff']}" if info.get("data_cutoff") else ""), file=sys.stderr)
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as f:
            f.write(f"status={info['status']}\ndata_cutoff={info.get('data_cutoff') or ''}\n")
            f.write(f"reason={(info.get('reason') or '').replace(chr(10), ' ')}\n")
    return EXIT[info["status"]]


if __name__ == "__main__":
    sys.exit(main())
