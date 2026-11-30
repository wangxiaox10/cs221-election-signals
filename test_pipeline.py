"""Tests for pipeline.py. They run offline on the repository's videos.json (no API calls)."""
import io
import json
import os
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pipeline


def _run(argv, env=None):
    saved = dict(os.environ)
    os.environ.pop("YOUTUBE_API_KEY", None)
    os.environ.update(env or {})
    out, err = io.StringIO(), io.StringIO()
    try:
        with redirect_stdout(out), redirect_stderr(err):
            code = pipeline.main(argv)
    finally:
        os.environ.clear()
        os.environ.update(saved)
    return code, out.getvalue() + err.getvalue()


def _runs():
    return Path(tempfile.mkdtemp())


def _only_run(runs):
    (d,) = [d for d in runs.iterdir() if d.name != "latest"]
    return d


def test_no_collect_builds_dashboard_and_summary():
    runs = _runs()
    code, out = _run(["--no-collect", "--runs-dir", str(runs)])
    assert code == 0, out
    run = _only_run(runs)
    for f in ("videos.json", "dashboard.html", "summary.json", "run.log"):
        assert (run / f).is_file(), f
    assert (runs / "latest" / "dashboard.html").read_bytes() == (run / "dashboard.html").read_bytes()
    s = json.loads((runs / "latest" / "summary.json").read_text(encoding="utf-8"))
    assert s["run"]["status"] == "ok" and s["run"]["collected"] is False and s["run"]["polls"] is False
    assert [x["step"] for x in s["run"]["steps"]] == ["collect", "polls", "rank"]
    assert s["ranking"][0]["rank"] == 1 and s["videos_attributed"] > 0 and s["poll_comparison"] is None
    assert "rank done" in (run / "run.log").read_text(encoding="utf-8")


def test_explicit_videos_and_polls():
    runs = _runs()
    code, out = _run(["--videos", "videos.json", "--polls", "polls_2022.json", "--runs-dir", str(runs)])
    assert code == 0, out
    s = json.loads((_only_run(runs) / "summary.json").read_text(encoding="utf-8"))
    assert s["run"]["polls"] is True and s["poll_comparison"]["mae_points"] >= 0


def test_configuration_errors_exit_2():
    runs = _runs()
    code, out = _run(["--runs-dir", str(runs)])                         # collect needs a key
    assert code == 2 and "YOUTUBE_API_KEY" in out
    code, out = _run(["--no-collect", "--stance", "--runs-dir", str(runs)])  # stance needs a key too
    assert code == 2
    code, out = _run(["--videos", "missing.json", "--runs-dir", str(runs)])
    assert code == 2 and "missing.json" in out
    assert list(runs.iterdir()) == []                                    # nothing written


def test_failed_step_exits_1_and_keeps_latest():
    runs = _runs()
    assert _run(["--no-collect", "--runs-dir", str(runs)])[0] == 0
    good = (runs / "latest" / "dashboard.html").read_bytes()
    bad = Path(tempfile.mkdtemp()) / "videos.json"
    bad.write_text("not json", encoding="utf-8")
    code, out = _run(["--videos", str(bad), "--runs-dir", str(runs)])
    assert code == 1 and "FAILED" in out
    failed = max((d for d in runs.iterdir() if d.name != "latest"), key=lambda d: d.name)
    s = json.loads((failed / "summary.json").read_text(encoding="utf-8"))
    assert s["run"]["status"] == "failed" and s["run"]["steps"][-1] == {**s["run"]["steps"][-1], "step": "rank", "ok": False}
    assert (runs / "latest" / "dashboard.html").read_bytes() == good     # last good dashboard kept


def test_prune_runs_keeps_recent_and_unrelated_folders():
    runs = _runs()
    now = datetime(2026, 11, 30, 12, 0)
    for days in (0, 10, 29, 31, 60):
        (runs / (now - timedelta(days=days)).strftime(pipeline.STAMP_FORMAT)).mkdir()
    (runs / "latest").mkdir()
    (runs / "notes").mkdir()
    removed = pipeline.prune_runs(runs, 30, now, lambda m: None)
    assert len(removed) == 2
    assert sorted(d.name for d in runs.iterdir())[-2:] == ["latest", "notes"]
    assert len([d for d in runs.iterdir()]) == 5
    assert pipeline.prune_runs(runs, 0, now, lambda m: None) == []      # 0 keeps everything


def test_env_file_and_csv_detection():
    d = Path(tempfile.mkdtemp())
    (d / ".env").write_text('# key\nYOUTUBE_API_KEY="abc123"\n\nOTHER = x\n', encoding="utf-8")
    assert pipeline.load_env_file(d / ".env") == {"YOUTUBE_API_KEY": "abc123", "OTHER": "x"}
    assert pipeline.load_env_file(d / "missing") == {}
    (d / "p.csv").write_text("poll_id,institute\n", encoding="utf-8")
    assert not pipeline.csv_has_rows(d / "p.csv")
    (d / "p.csv").write_text("poll_id,institute\na,Ifop\n", encoding="utf-8")
    assert pipeline.csv_has_rows(d / "p.csv")


def test_collect_against_a_fake_api():
    """End to end: the pipeline's collect step against a local fake YouTube Data API."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from urllib.parse import parse_qs, urlparse
    now = datetime.now(timezone.utc)
    iso = lambda d: (now - timedelta(days=d)).strftime("%Y-%m-%dT%H:%M:%SZ")
    titles = {"v1": "Marine Le Pen en meeting", "v2": "Mélenchon au Bourget", "v3": "Météo du jour"}
    seen = []

    class Fake(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            seen.append((u.path.rsplit("/", 1)[-1], q))
            endpoint = u.path.rsplit("/", 1)[-1]
            if endpoint == "channels":
                body = {"items": [{"snippet": {"title": "franceinfo", "country": "FR"},
                                   "contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}]} \
                    if q.get("forHandle") == "franceinfo" else {"items": []}
            elif endpoint == "playlistItems":
                body = {"items": [{"contentDetails": {"videoId": v, "videoPublishedAt": iso(d)}}
                                  for v, d in (("v1", 1), ("v2", 2), ("v3", 3), ("old", 90))]}
            elif endpoint == "videos":
                body = {"items": [{"id": v, "snippet": {"title": titles[v], "channelTitle": "franceinfo",
                                                        "channelId": "UCfi", "publishedAt": iso(i + 1),
                                                        "description": "", "tags": []},
                                   "statistics": {"viewCount": "10000", "likeCount": "100", "commentCount": "10"}}
                                  for i, v in enumerate(q["id"].split(","))]}
            else:
                self.send_response(404); self.end_headers(); return
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(data)

    srv = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        runs = _runs()
        code, out = _run(["--runs-dir", str(runs), "--days", "30"],
                         env={"YOUTUBE_API_KEY": "test-key",
                              "YOUTUBE_API_BASE": f"http://127.0.0.1:{srv.server_port}/youtube/v3/"})
    finally:
        srv.shutdown()
    assert code == 0, out
    run = _only_run(runs)
    vids = json.loads((run / "videos.json").read_text(encoding="utf-8"))
    assert sorted(v["id"] for v in vids) == ["v1", "v2", "v3"]            # the 90-day-old upload is outside
    s = json.loads((run / "summary.json").read_text(encoding="utf-8"))
    assert s["run"]["collected"] is True and s["videos_fetched"] == 3 and s["videos_attributed"] == 2
    assert {r["candidate"] for r in s["ranking"]} == {"Marine Le Pen", "Jean-Luc Mélenchon"}
    assert all(q.get("key") == "test-key" for _, q in seen)
    assert (runs / "latest" / "dashboard.html").is_file()


if __name__ == "__main__":
    test_no_collect_builds_dashboard_and_summary(); test_explicit_videos_and_polls(); test_configuration_errors_exit_2()
    test_failed_step_exits_1_and_keeps_latest(); test_prune_runs_keeps_recent_and_unrelated_folders()
    test_env_file_and_csv_detection(); test_collect_against_a_fake_api(); print("all pipeline tests passed")
