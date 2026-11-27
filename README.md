# CS221 Election Signals

A YouTube Data API v3 pilot for measuring attention to French presidential candidates across a fixed panel of news channels.

## Run the pilot

1. Enable YouTube Data API v3 in a Google Cloud project and create an API key.
2. Use Python 3.10 or later. If your installation lacks IANA time-zone data, run `python -m pip install tzdata`.
3. Run the collector from the repository root.

```powershell
python youtube-election-heat.py --start 2026-11-13 --end 2026-11-27 --output outputs/youtube-pilot
```

The date range uses Paris dates with an inclusive start and exclusive end. The output directory must be new. The script reads `YOUTUBE_API_KEY` from the environment or prompts for it without echoing the input. Keep your key out of source control.

| File | Contents |
| --- | --- |
| `candidate_summary.csv` | Title mention counts, coverage across channels, and median engagement among matching videos |
| `videos.csv` | Video metadata, collection timestamps, candidate matches, and cumulative engagement |
| `coverage.csv` | Channel resolution and search limits |

Run `python youtube-election-heat.py --help` for channel and pagination options.

The counts describe the sampled channels and titles. A video can count for multiple candidates. Engagement statistics are cumulative as of collection. Use these signals to study attention and media coverage.

## Interface prototype

Open `CS221-Election-Signals-Prototype.html` in a browser to see the 2022 comparison workflow. The prototype labels simulated social-media counts and cites its official vote totals.
