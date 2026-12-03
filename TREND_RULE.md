# Stance-trend direction rule (fixed in advance)

This file fixes, **before any live call is scored**, how the dashboard turns the weekly stance
history into direction calls and how those calls are checked against polls (#33, #34). Changing
any value below starts a new rule version; calls already logged keep the version they were made with.

**Rule version:** `trend-rule-v1`

The values the code uses are in the block below; `trend_rule.py` reads them, and nothing else in the
code defines a threshold. The prose and the block must agree (a test checks).

```json trend-rule
{"version": "trend-rule-v1", "tau_youtube": 0.03, "min_expressed": 20, "tau_poll": 1.0,
 "prior_strength": 20, "prior_share": 0.5}
```

## The call (YouTube side)
- **Inputs:** two **consecutive complete** weeks in `history/stance_weekly.jsonl`, for the 2027 roster and the lexicon classifier. A complete week was collected after it ended and verified to have no collection gaps (#32). Weeks marked `incomplete` (collection gaps), `dates_only` (unverified) or `partial` never feed a call. A call never spans a missing or incomplete week.
- **Shrunk support share:** (supportive + 20 × 0.5) / (supportive + critical + 20), a fixed prior of strength **20** at **0.5**, so a small sample can't make a false move.
- **Signal:** per candidate, Δ = shrunk support share (latest week) − shrunk support share (week before).
- **Call:**
  - **up** if Δ ≥ +0.03 (3 points of support share);
  - **down** if Δ ≤ −0.03;
  - otherwise **stable**.
- **Insufficient data:** fewer than **20** commenters taking a side in either week. No call is made and it isn't scored.

## When a call is made
- **Live calls:** `trends.py predict` runs after each daily collection. When **the week that has just ended** and the week before are both complete, it appends that week's calls to `history/predictions.jsonl`, once, stamped with the time they were made (`made_at`).
- **No call this week:** if the week that just ended, or the week before, isn't complete, no call is logged for it. An older pair is never logged late. If a backfill repairs last week later, its calls are logged then, stamped with that later time, and only polls starting after it can score them.
- **Never edited:** a logged call is never changed. The file only grows, except that each call is removed **4 weeks (28 days) after it was made**. The file lives in the same short-lived workflow artifact as the weekly totals, never in git (README, "Data retention"). So the live track record covers the calls of the last four weeks.

## The check (poll side)
- **Public from:** a call is public only once a Dashboard deploy that shows it has **succeeded**. The workflow then records that time in `history/publications.jsonl` (`published_at`, first publication wins). `made_at`, the time the collection job generated the call, is kept as well. Until it's published, a call is shown as going live with the current update and is never scored, so a failed or delayed deploy can't credit it against a poll that began before anyone could see it.
- **Target poll:** the first first-round poll whose fieldwork **starts after the day of `published_at`** (a strictly later date, Paris time). A poll already in the field when the call went public is never used. The retrospective check, which was never published, dates its calls at the end of their week (Monday 00:00 Paris) instead.
- **Comparison:** that poll against the **same polling firm's** previous poll with the **same candidate line-up**, so firm house effects and line-up changes don't count as moves. If that firm has no earlier comparable poll, the next qualifying poll is tried. Without any, the call stays pending.
- **Poll move:**
  - **up** if Δ ≥ +1.0 point;
  - **down** if Δ ≤ −1.0;
  - otherwise **stable**.
- **Hit:** the call equals the poll move.

## Baselines, scored on exactly the same (call, candidate) pairs
- **Stable:** always predict no change.
- **Poll momentum:** predict the direction of the target firm's latest move **already published when the call was made**: its two latest polls with the same line-up whose publication date (or fieldwork end + 1 day, `polls.known_on`) is **before** the call's day. A publication date alone can't show a poll was out at the time of a call made that day (the 2022 replay calls at Monday 00:00), so same-day publications are left out. A pair without such a move has no momentum call and counts as a miss for that baseline.

_Amended before the 2022 replay (#33) was run and before any live call was scored: momentum now only uses polls published by the call's time, so the baseline can't see a move nobody knew of yet. The thresholds moved into the block above unchanged._

## Retrospective check (not part of the live record)
- **What:** the dashboard also applies the same rule to every stored pair of consecutive complete weeks and scores them against later polls. These calls are computed after the fact, from weeks collected later, so they're shown separately and labelled "calculé après coup". Only the live record counts as a test.

## Known limits
- **Not a sample of voters:** YouTube commenters aren't representative, and the comments fetched are a sample of each video's comments (a page cap applies).
- **Few polls:** they're published irregularly and 1-point moves are often within the margin of error. Many weeks will have no scorable call, and a hit rate over a handful of calls is noise.
- **Four weeks only:** weekly totals and calls are kept 4 weeks, so neither the trend charts nor the track record span the whole campaign.
- **Not YouTube data:** these are the project's own derived figures. Every page that shows them says they're not from YouTube (YouTube API Developer Policies III.E.4.h).

_No live call had been logged when this rule was amended (consecutive complete weeks, the week just ended only, 4-week retention), so the version stays `trend-rule-v1`._
