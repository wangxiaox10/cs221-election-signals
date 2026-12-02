"""Tests for pipeline.py. They run offline on a synthetic videos.json (no API calls, no collected data:
#18 keeps real YouTube data out of the repository, so a clean checkout must pass on its own)."""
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


def fixture_videos(path: Path | None = None) -> Path:
    """A small synthetic collection in videos.list shape: recent videos on three channels naming 2027
    candidates that the 2022 poll reference also contains (Le Pen, Mélenchon, Zemmour, Roussel, Dupont-Aignan)."""
    path = path or Path(tempfile.mkdtemp()) / "videos.json"
    now = datetime.now(timezone.utc)
    names = ["Marine Le Pen", "Jean-Luc Mélenchon", "Éric Zemmour", "Fabien Roussel", "Nicolas Dupont-Aignan"]
    vids, i = [], 0
    for ch_i, ch in enumerate(["franceinfo", "Le Monde", "BFMTV"]):
        for n_i, name in enumerate(names):
            for k in range(3):
                i += 1
                t = now - timedelta(days=1 + (i * 7) % 20, hours=k)
                vids.append({"kind": "youtube#video", "id": f"fx{i:03d}",
                             "snippet": {"title": f"{name} : l'interview, partie {k + 1}", "description": "",
                                         "tags": [], "channelTitle": ch, "channelId": f"UCfixture{ch_i}",
                                         "publishedAt": t.strftime("%Y-%m-%dT%H:%M:%SZ")},
                             "statistics": {"viewCount": str(1000 * (len(names) - n_i) * (k + 1)),
                                            "likeCount": str(20 * (k + 1)), "commentCount": str(5 * (k + 1))}})
    path.write_text(json.dumps(vids, ensure_ascii=False), encoding="utf-8")
    return path


def _seeded_runs():
    """A runs folder whose only earlier run holds the fixture, so --no-collect has something to re-rank."""
    runs = _runs()
    old = runs / "2000-01-01_0000"
    old.mkdir()
    fixture_videos(old / "videos.json")
    return runs


def _only_run(runs):
    (d,) = [d for d in runs.iterdir() if d.name not in ("latest", "2000-01-01_0000")]
    return d


def _empty_polls_csv() -> Path:
    """The poll template with no rows, so tests don't depend on the polls committed in polls_2027.csv."""
    path = Path(tempfile.mkdtemp()) / "polls_empty.csv"
    header = (pipeline.ROOT / "polls_2027.csv").read_text(encoding="utf-8-sig").splitlines()[0]
    path.write_text(header + "\n", encoding="utf-8")
    return path


def test_no_collect_builds_dashboard_and_summary():
    runs = _seeded_runs()
    code, out = _run(["--no-collect", "--runs-dir", str(runs), "--keep-days", "0", "--polls-csv", str(_empty_polls_csv())])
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
    code, out = _run(["--videos", str(fixture_videos()), "--polls", "polls_2022.json", "--runs-dir", str(runs)])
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
    runs = _seeded_runs()
    assert _run(["--no-collect", "--runs-dir", str(runs), "--keep-days", "0"])[0] == 0
    good = (runs / "latest" / "dashboard.html").read_bytes()
    bad = Path(tempfile.mkdtemp()) / "videos.json"
    bad.write_text("not json", encoding="utf-8")
    code, out = _run(["--videos", str(bad), "--runs-dir", str(runs)])
    assert code == 1 and "FAILED" in out
    failed = max((d for d in runs.iterdir() if d.name not in ("latest", "2000-01-01_0000")), key=lambda d: d.name)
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


def _fake_api():
    """A local fake YouTube Data API: one channel (franceinfo), three recent videos, comments on each."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from urllib.parse import parse_qs, urlparse
    now = datetime.now(timezone.utc)
    iso = lambda d: (now - timedelta(days=d)).strftime("%Y-%m-%dT%H:%M:%SZ")
    titles = {"v1": "Marine Le Pen en meeting", "v2": "Mélenchon au Bourget", "v3": "Météo du jour"}
    comments = {"v1": ["Bravo, enfin quelqu'un de sérieux", "Quelle honte"], "v2": ["Menteur !"], "v3": []}
    seen = []

    class Fake(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            endpoint = u.path.rsplit("/", 1)[-1]
            seen.append((endpoint, q))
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
            elif endpoint == "commentThreads":
                body = {"items": [{"id": f"{q['videoId']}-{i}", "snippet": {"topLevelComment": {"snippet": {
                    "textOriginal": t, "authorChannelId": {"value": f"a{i}"}, "publishedAt": iso(0),
                    "likeCount": 0}}}} for i, t in enumerate(comments.get(q["videoId"], []))]}
            else:
                self.send_response(404); self.end_headers(); return
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(data)

    srv = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    env = {"YOUTUBE_API_KEY": "test-key", "YOUTUBE_API_BASE": f"http://127.0.0.1:{srv.server_port}/youtube/v3/"}
    return srv, env, seen


def test_collect_against_a_fake_api():
    """End to end: the pipeline's collect step against a local fake YouTube Data API."""
    srv, env, seen = _fake_api()
    try:
        runs = _runs()
        code, out = _run(["--runs-dir", str(runs), "--days", "30"], env=env)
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


def test_stance_backend_is_forwarded():
    # regression: pipeline.py --stance never passed --backend, so it always used the lexicon
    srv, env, seen = _fake_api()
    try:
        runs = _runs()
        code, out = _run(["--runs-dir", str(runs), "--stance", "--stance-backend", "lexicon"], env=env)
    finally:
        srv.shutdown()
    assert code == 0, out
    run = _only_run(runs)
    s = json.loads((run / "summary.json").read_text(encoding="utf-8"))
    stance_step = next(x for x in s["run"]["steps"] if x["step"] == "stance")
    assert stance_step["command"][stance_step["command"].index("--backend") + 1] == "lexicon"
    assert s["run"]["stance_backend"] == "lexicon"
    st = json.loads((run / "stance.json").read_text(encoding="utf-8"))
    assert st["_backend"] == "lexicon" and st["candidates"]["Marine Le Pen"]["authors"] == 2
    assert any(e == "commentThreads" for e, _ in seen)
    # nli without its dependency fails fast with a clear message (exit 2, nothing written)
    import importlib.util
    if importlib.util.find_spec("transformers") is None:
        runs = _runs()
        code, out = _run(["--no-collect", "--stance", "--stance-backend", "nli", "--runs-dir", str(runs)],
                         env={"YOUTUBE_API_KEY": "k"})
        assert code == 2 and "pip install transformers" in out and list(runs.iterdir()) == []


def test_relative_paths_from_another_directory():
    # regression: a relative --runs-dir was created relative to the caller, but the steps run with the
    # repository as working directory and looked for it there
    import subprocess, sys
    caller = Path(tempfile.mkdtemp())
    (caller / "inputs").mkdir()
    fixture_videos(caller / "inputs" / "videos.json")
    (caller / "inputs" / "polls.json").write_bytes((pipeline.ROOT / "polls_2022.json").read_bytes())
    env = {k: v for k, v in os.environ.items() if k != "YOUTUBE_API_KEY"}
    # this test reads the output as UTF-8, so the child must write UTF-8 too; on Windows it would
    # otherwise inherit cp1252 and an "é" breaks the reader thread (cp1252 is covered by the next test)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run([sys.executable, str(pipeline.ROOT / "pipeline.py"), "--runs-dir", "my-runs",
                           "--videos", "inputs/videos.json", "--polls", "inputs/polls.json"],
                          cwd=caller, env=env, capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    runs = caller / "my-runs"
    run = _only_run(runs)
    assert (run / "dashboard.html").is_file() and (runs / "latest" / "dashboard.html").is_file()
    s = json.loads((run / "summary.json").read_text(encoding="utf-8"))
    assert s["run"]["status"] == "ok" and s["poll_comparison"] is not None
    assert not (pipeline.ROOT / "my-runs").exists()                      # nothing written inside the repo

def test_console_output_survives_a_non_utf8_console():
    # regression: on Windows, captured/redirected stdout is cp1252, and printing the "──" step prefix
    # (or a child's non-Latin line echoed by the parent) raised UnicodeEncodeError before the rank step
    import subprocess, sys
    caller = Path(tempfile.mkdtemp())
    env = {k: v for k, v in os.environ.items() if k != "YOUTUBE_API_KEY"}
    env["PYTHONIOENCODING"] = "cp1252"                                  # what Windows gives a pipe
    proc = subprocess.run([sys.executable, str(pipeline.ROOT / "pipeline.py"), "--runs-dir", "my-runs",
                           "--videos", str(fixture_videos())],
                          cwd=caller, env=env, capture_output=True)
    out = proc.stdout.decode("cp1252") + proc.stderr.decode("cp1252")
    assert proc.returncode == 0, out
    assert "UnicodeEncodeError" not in out and "rank done" in out
    run = _only_run(caller / "my-runs")
    assert (run / "dashboard.html").is_file()
    assert "── rank" in (run / "run.log").read_text(encoding="utf-8")   # the log keeps the real text
    # and the replacement also covers characters cp1252 lacks in echoed child output
    child = subprocess.run([sys.executable, "-c", "import pipeline; pipeline.make_console_safe(); print('── 選挙 ✓')"],
                           cwd=pipeline.ROOT, env=env, capture_output=True)
    assert child.returncode == 0 and child.stdout.decode("cp1252").strip() == "?? ?? ?"

if __name__ == "__main__":
    test_no_collect_builds_dashboard_and_summary(); test_explicit_videos_and_polls(); test_configuration_errors_exit_2()
    test_failed_step_exits_1_and_keeps_latest(); test_prune_runs_keeps_recent_and_unrelated_folders()
    test_env_file_and_csv_detection(); test_collect_against_a_fake_api()
    test_stance_backend_is_forwarded(); test_relative_paths_from_another_directory()
    test_console_output_survives_a_non_utf8_console(); print("all pipeline tests passed")
