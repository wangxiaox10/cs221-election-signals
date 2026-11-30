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

## Rank candidates and build the dashboard

`run_ranker.py` collects the panel's uploads (cheap `playlistItems` calls rather than `search`), ranks candidates with `candidate_ranker.py` and writes a self-contained HTML dashboard with `dashboard.py`. It needs `numpy`.

```powershell
python -m pip install numpy
python run_ranker.py --days 30 --save videos.json                                  # collect
python run_ranker.py --load videos.json --polls polls.json --html dashboard.html   # rank offline
python test_candidate_ranker.py                                                    # tests
```

How a candidate's score is built:

- **Who a video is about.** The title decides. The description head counts only when the title names no candidate, and then passes on 30% of the video's attention. Tags are ignored by default because channels stuff them for SEO. Proxy names (Bardella, party names) count only in titles, at reduced weight.
- **How much it counts.** Views (projected forward for recent videos) to the power 0.35, compared with the channel's own median, with a small boost for likes and comments relative to views. The weight halves every 14 days, and prolific channels are damped.
- **Uncertainty.** Resampling the videos gives a 90% range for each share and each candidate's chance of ranking first.
- **Polls.** `calibrate()` fits one exponent mapping YouTube share to poll share and reports error in points, left-out-candidate error, rank correlation, and two baselines (equal shares, raw share). Fill `polls.json` with published figures; keys starting with `_` (such as `"_source"`) are ignored, and an all-zero file skips the comparison.

The dashboard shows attention shares, the poll comparison, the weekly trend, a channel × candidate grid, **channel coverage**, and the most influential videos. Coverage matters: with a 200-video cap, franceinfo covered only 2 of 30 days in the 2026-11-27 sample while Le Monde covered all 30, so busy channels were under-weighted. The collector now walks each channel's uploads back to the start of the window.

Channel handles are checked when resolved: a channel whose title doesn't match, or that is registered outside France, is skipped. `@CNEWS` resolved to a Taiwanese channel and is excluded, including from saved data.

Attention is not voting intention: controversy drives views. Treat shares as visibility until they are calibrated against polls.

## Interface prototype

Open `CS221-Election-Signals-Prototype.html` in a browser to see the 2022 comparison workflow. The prototype labels simulated social-media counts and cites its official vote totals.
