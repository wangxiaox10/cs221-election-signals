"""
pipeline.py — run the whole analysis with one command and get a dashboard.

    python pipeline.py --open                 # collect, rank, build the dashboard, open it
    python pipeline.py --stance --open        # also fetch comments and add the support ranking
    python pipeline.py --stance --stance-backend nli --open   # same, with the zero-shot NLI classifier
    python pipeline.py --no-collect           # re-rank the latest collection without calling the API

The dashboard has two tabs, the 2027 outlook and Historical Backtests, and a 7/14/30-day lookback
selector. The Historical tab reads the saved report backtests/pres2022.json (backtest_report.py)
when it exists, and otherwise shows the official 2022 results with the uniform baseline.

Steps
  1. collect   videos from the channel panel (run_ranker.py), needs YOUTUBE_API_KEY
  2. polls     build polls.json from polls_2027.csv when it has rows (polls.py); skipped otherwise
  3. stance    optional: fetch comments and classify them (stance.py), needs YOUTUBE_API_KEY
  4. rank      rank candidates, compare with polls, write the dashboard and summary.json
  5. history   optional (--history PATH, with --stance and a fresh collection): add this run's weekly
               per-candidate stance totals to the kept history file (trend_history.py, #32)

Each run writes a dated folder, runs/YYYY-MM-DD_HHMM/, with dashboard.html, summary.json, run.log
and the collected data, and copies the dashboard and summary to runs/latest/. Run folders older
than --keep-days (default 30) are deleted, because the YouTube API terms require collected data to
be refreshed or deleted after 30 days.

The API key is read from the YOUTUBE_API_KEY environment variable, or from a .env file next to this
script (a line YOUTUBE_API_KEY=...). It is never prompted for, so the pipeline can run unattended
on a schedule. Exit codes: 0 success, 1 a step failed, 2 configuration error.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STAMP_FORMAT = "%Y-%m-%d_%H%M"


def load_env_file(path: Path) -> dict[str, str]:
    """KEY=VALUE lines; blank lines and # comments ignored; optional surrounding quotes stripped."""
    values = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def csv_has_rows(path: Path) -> bool:
    if not path.is_file():
        return False
    lines = [l for l in path.read_text(encoding="utf-8-sig").splitlines() if l.strip()]
    return len(lines) > 1


def prune_runs(runs_dir: Path, keep_days: int, now: datetime, log) -> list[str]:
    """Delete dated run folders older than keep_days. Folders not named like a run are left alone."""
    removed = []
    if keep_days <= 0 or not runs_dir.is_dir():
        return removed
    limit = now - timedelta(days=keep_days)
    for d in sorted(runs_dir.iterdir()):
        try:
            stamp = datetime.strptime(d.name, STAMP_FORMAT)
        except ValueError:
            continue
        if d.is_dir() and stamp < limit:
            shutil.rmtree(d)
            removed.append(d.name)
    if removed:
        log(f"removed {len(removed)} run folder(s) older than {keep_days} days: {', '.join(removed)}")
    return removed


def make_console_safe():
    """Never crash on a character the console can't show.

    When output is redirected or captured on Windows, Python encodes stdout/stderr with the ANSI code
    page (cp1252), which has no "──" and none of the non-Latin text the steps may print. Keep the
    console's encoding but replace what it can't encode; run.log is always written in full UTF-8.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):   # replaced by a non-TextIOWrapper, or already closed
            pass


class Runner:
    def __init__(self, log_path: Path, env: dict[str, str]):
        self.log_file = open(log_path, "a", encoding="utf-8")
        self.env = env
        self.steps: list[dict] = []

    def log(self, message: str):
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {message}"
        print(line, flush=True)
        self.log_file.write(line + "\n")
        self.log_file.flush()

    def step(self, name: str, args: list[str]) -> bool:
        """Run one script of the repo with this Python; stream its output to the console and run.log."""
        self.log(f"── {name}: python {' '.join(args)}")
        start = time.time()
        proc = subprocess.Popen([sys.executable, *args], cwd=ROOT, env=self.env, text=True, encoding="utf-8",
                                errors="replace", stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        for line in proc.stdout:
            print("   " + line.rstrip("\n"), flush=True)
            self.log_file.write("   " + line)
        code = proc.wait()
        elapsed = round(time.time() - start, 1)
        self.steps.append({"step": name, "ok": code == 0, "exit_code": code, "seconds": elapsed,
                           "command": ["python", *args]})
        self.log(f"   {name} {'done' if code == 0 else f'FAILED (exit {code})'} in {elapsed}s")
        return code == 0

    def skip(self, name: str, reason: str):
        self.steps.append({"step": name, "ok": True, "skipped": reason})
        self.log(f"── {name}: skipped ({reason})")


def latest_collection(runs_dir: Path, current: Path) -> Path | None:
    """videos.json of the most recent earlier run, else a local videos.json next to this script.
    Collected data isn't committed (#18): the YouTube API terms require refreshing or deleting it after 30 days."""
    for d in sorted((d for d in runs_dir.iterdir() if d.is_dir() and d != current), reverse=True):
        if (d / "videos.json").is_file():
            return d / "videos.json"
    fallback = ROOT / "videos.json"
    return fallback if fallback.is_file() else None


def main(argv=None) -> int:
    make_console_safe()
    ap =argparse.ArgumentParser(description="Run the YouTube election analysis end to end and build the dashboard.")
    ap.add_argument("--days", type=int, default=30, help="collection window in days (default 30)")
    ap.add_argument("--no-collect", action="store_true",
                    help="don't call the API; re-rank the most recent collection (or the repo's videos.json)")
    ap.add_argument("--videos", type=Path, help="use this videos.json instead of collecting")
    ap.add_argument("--polls", type=Path, help="use this polls.json instead of building one from polls_2027.csv")
    ap.add_argument("--polls-csv", type=Path, default=ROOT / "polls_2027.csv",
                    help="poll rows to build polls.json from (default polls_2027.csv); skipped while it has no rows")
    ap.add_argument("--poll-weeks", type=int, default=4, help="poll lookback in weeks for polls_2027.csv (default 4)")
    ap.add_argument("--stance", action="store_true", help="also fetch comments and add the comment support ranking")
    ap.add_argument("--stance-backend", choices=("lexicon", "nli"), default="lexicon",
                    help="stance classifier: lexicon (offline keyword baseline, default) or nli (zero-shot "
                         "multilingual model; needs: pip install transformers torch)")
    ap.add_argument("--comment-pages", type=int, default=3, help="comment pages per video, 100 comments each (default 3)")
    ap.add_argument("--runs-dir", type=Path, default=ROOT / "runs", help="where run folders go (default runs/)")
    ap.add_argument("--keep-days", type=int, default=30,
                    help="delete run folders older than this many days, 0 to keep all (default 30)")
    ap.add_argument("--open", action="store_true", help="open the dashboard in the browser when done")
    ap.add_argument("--history", type=Path,
                    help="add weekly stance totals to this history file (e.g. history/stance_weekly.jsonl); "
                         "needs --stance and a fresh collection")
    ap.add_argument("--backtest", type=Path, default=ROOT / "backtests" / "pres2022.json",
                    help="saved historical backtest for the Historical tab (default backtests/pres2022.json)")
    args = ap.parse_args(argv)
    # Paths given on the command line are relative to where the pipeline is run from, but the steps
    # run with the repository as their working directory: make them absolute before building arguments.
    args.runs_dir = args.runs_dir.expanduser().resolve()
    if args.history:
        args.history = args.history.expanduser().resolve()
    args.polls_csv = args.polls_csv.expanduser().resolve()
    if args.videos:
        args.videos = args.videos.expanduser().resolve()
    if args.polls:
        args.polls = args.polls.expanduser().resolve()

    env = dict(os.environ)
    env_file = load_env_file(ROOT / ".env")
    if "YOUTUBE_API_KEY" not in env and env_file.get("YOUTUBE_API_KEY"):
        env["YOUTUBE_API_KEY"] = env_file["YOUTUBE_API_KEY"]
    env["PYTHONIOENCODING"] = "utf-8"
    collect = not (args.no_collect or args.videos)
    if (collect or args.stance) and not env.get("YOUTUBE_API_KEY"):
        print("YOUTUBE_API_KEY is not set. Set it in the environment or in a .env file next to pipeline.py\n"
              "(YOUTUBE_API_KEY=...), or run with --no-collect to re-rank existing data.", file=sys.stderr)
        return 2
    if args.stance and args.stance_backend == "nli":
        import importlib.util
        if importlib.util.find_spec("transformers") is None:
            print("--stance-backend nli needs the transformers package: pip install transformers torch",
                  file=sys.stderr)
            return 2
    if args.videos and not args.videos.is_file():
        print(f"{args.videos} not found", file=sys.stderr)
        return 2
    if args.polls and not args.polls.is_file():
        print(f"{args.polls} not found", file=sys.stderr)
        return 2

    now = datetime.now()
    as_of = datetime.now(timezone.utc)           # comments posted later than this are never counted
    args.runs_dir.mkdir(parents=True, exist_ok=True)
    run_dir = args.runs_dir / now.strftime(STAMP_FORMAT)
    if run_dir.exists():                       # two runs in the same minute: add seconds
        run_dir = args.runs_dir / (now.strftime(STAMP_FORMAT) + now.strftime("%S"))
    run_dir.mkdir()
    r = Runner(run_dir / "run.log", env)
    r.log(f"run folder: {run_dir}")
    started = time.time()
    ok = True

    # 1. videos
    videos = run_dir / "videos.json"
    if collect:
        ok = r.step("collect", ["run_ranker.py", "--days", str(args.days), "--save", str(videos)])
        # the collector's window started no earlier than this (conservative for "complete" weeks)
        window_start = datetime.now(timezone.utc) - timedelta(days=args.days)
    else:
        source = args.videos or latest_collection(args.runs_dir, run_dir)
        if source is None:
            r.log("no collection to re-rank: run once without --no-collect")
            ok = False
        else:
            shutil.copy2(source, videos)
            r.skip("collect", f"using {source}")

    # 2. polls
    polls = None
    if ok:
        if args.polls:
            polls = run_dir / "polls.json"
            shutil.copy2(args.polls, polls)
            r.skip("polls", f"using {args.polls}")
        elif csv_has_rows(args.polls_csv):
            polls = run_dir / "polls.json"
            if not r.step("polls", ["polls.py", "--csv", str(args.polls_csv), "--round", "1",
                                    "--window-weeks", str(args.poll_weeks), "--out", str(polls)]):
                r.log("   continuing without the poll comparison")
                polls = None
        else:
            r.skip("polls", f"{args.polls_csv.name} has no rows yet")

    # 3. stance
    stance = None
    if ok and args.stance:
        comments, stance, labels = run_dir / "comments.json", run_dir / "stance.json", run_dir / "stance_labels.json"
        ok = (r.step("comments", ["stance.py", "fetch", "--videos", str(videos), "--out", str(comments),
                                  "--max-pages", str(args.comment_pages)])
              and r.step("stance", ["stance.py", "classify", "--videos", str(videos), "--comments", str(comments),
                                    "--backend", args.stance_backend, "--out", str(stance),
                                    "--labels-out", str(labels)]))

    # 5 (before ranking, so a failure is visible in the same run record). The history only grows from
    # fresh collections: re-ranking old data would recount weeks against the wrong collection window.
    if ok and args.history:
        if not (stance and collect):
            r.skip("history", "needs --stance and a fresh collection")
        elif not r.step("history", ["trend_history.py", "update", "--labels", str(labels), "--videos", str(videos),
                                    "--as-of", as_of.isoformat(), "--window-start", window_start.isoformat(),
                                    "--history", str(args.history), "--run", run_dir.name]):
            r.log("   continuing: the dashboard doesn't depend on the history")

    # 4. rank + dashboard
    dashboard, summary_path = run_dir / "dashboard.html", run_dir / "summary.json"
    if ok:
        rank_args = ["run_ranker.py", "--load", str(videos), "--days", str(args.days),
                     "--html", str(dashboard), "--summary", str(summary_path)]
        if polls:
            rank_args += ["--polls", str(polls)]
        if stance:
            rank_args += ["--stance", str(stance), "--stance-labels", str(labels)]
        if args.backtest and Path(args.backtest).is_file():
            rank_args += ["--backtest", str(args.backtest)]
        else:
            r.log(f"   no saved backtest at {args.backtest}: the Historical tab shows official results only")
        ok = r.step("rank", rank_args)

    # run record: the step list goes into summary.json so a mailer can report failures too
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {}
    summary["run"] = {"status": "ok" if ok else "failed", "folder": run_dir.name,
                      "started_at": now.isoformat(timespec="seconds"),
                      "seconds": round(time.time() - started, 1), "steps": r.steps,
                      "collected": collect, "polls": bool(polls), "stance": bool(stance),
                      "stance_backend": args.stance_backend if args.stance else None}
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    if ok:
        latest = args.runs_dir / "latest"
        latest.mkdir(exist_ok=True)
        for f in (dashboard, summary_path):
            shutil.copy2(f, latest / f.name)
        prune_runs(args.runs_dir, args.keep_days, now, r.log)
        r.log(f"dashboard: {dashboard}")
        r.log(f"latest:    {latest / 'dashboard.html'}")
        if args.open:
            webbrowser.open(dashboard.resolve().as_uri())
    else:
        r.log(f"run FAILED, see {run_dir / 'run.log'}")
    r.log_file.close()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
