# Stance-trend direction rule (fixed in advance)

This file fixes, **before any live call is scored**, how the dashboard turns the weekly stance
history into direction calls and how those calls are checked against polls (#33, #34). Changing
any value below starts a new rule version; calls already logged keep the version they were made with.

**Rule version:** `trend-rule-v1`

## The call (YouTube side)
- **Inputs:** the two most recent **complete** (frozen) weeks in `history/stance_weekly.jsonl`, for the 2027 roster and the lexicon classifier.
- **Signal:** per candidate, Δ = shrunk support share (latest week) − shrunk support share (week before).
- **Call:**
  - **up** if Δ ≥ +0.03 (3 points of support share);
  - **down** if Δ ≤ −0.03;
  - otherwise **stable**.
- **Insufficient data:** fewer than **20** commenters taking a side in either week. No call is made and it isn't scored.

## When a call is made
- **Live calls:** `trends.py predict` runs after each daily collection. When a new week has just been frozen, it appends that week's calls to `history/predictions.jsonl`, stamped with the time they were made (`made_at`).
- **Never edited:** the file is append-only. A call is never edited or removed, and git history shows when each was added.

## The check (poll side)
- **Target poll:** the first first-round poll whose fieldwork **starts after the day of `made_at`** (strictly later date). A poll already in the field when the call was made is never used.
- **Comparison:** that poll against the **same polling firm's** previous poll with the **same candidate line-up**, so firm house effects and line-up changes don't count as moves. If that firm has no earlier comparable poll, the next qualifying poll is tried. Without any, the call stays pending.
- **Poll move:**
  - **up** if Δ ≥ +1.0 point;
  - **down** if Δ ≤ −1.0;
  - otherwise **stable**.
- **Hit:** the call equals the poll move.

## Baselines, scored on exactly the same (call, candidate) pairs
- **Stable:** always predict no change.
- **Poll momentum:** predict the direction of the same firm's previous move (the previous poll against the one before it, same line-up). A pair without an earlier move has no momentum call and counts as a miss for that baseline.

## Retrospective check (not part of the live record)
- **What:** the dashboard also applies the same rule to earlier frozen week pairs and scores them against later polls. These calls are computed after the fact, from weeks collected later, so they're shown separately and labelled "calculé après coup". Only the live record counts as a test.

## Known limits
- **Not a sample of voters:** YouTube commenters aren't representative, and the comments fetched are a sample of each video's comments (a page cap applies).
- **Few polls:** they're published irregularly and 1-point moves are often within the margin of error. Many weeks will have no scorable call, and a hit rate over a handful of calls is noise.
