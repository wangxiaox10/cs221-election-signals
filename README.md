# CS221 Election Signals

A YouTube Data API v3 pilot for measuring attention to French presidential candidates across a fixed panel of news channels.

## Quick start: one command

```powershell
python -m pip install numpy
python pipeline.py --open
```

This collects the last 30 days from the channel panel, builds the poll comparison when `polls_2027.csv` has rows, ranks the candidates, writes the dashboard and opens it. Add `--stance` to also fetch comments and add the comment support ranking. Use `--no-collect` to re-rank the latest collection without calling the API. Paths such as `--runs-dir`, `--videos` and `--polls` are relative to where you run the command.

By default, `--stance` uses the offline keyword classifier. For the semantic (zero-shot NLI) classifier:

```powershell
python -m pip install transformers torch
python pipeline.py --stance --stance-backend nli --open
```

The first NLI run downloads the multilingual model (`MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7`, about 1 GB) from Hugging Face, and classification runs on the CPU unless a GPU is available, so expect it to be much slower than the keyword classifier. If `transformers` isn't installed, the pipeline stops with exit code 2 before collecting anything. Compare both classifiers against hand labels with `stance.py evaluate` before relying on either.

The API key comes from the `YOUTUBE_API_KEY` environment variable, or from a `.env` file next to `pipeline.py` containing `YOUTUBE_API_KEY=...`. The `.env` file is git-ignored. The pipeline never prompts, so it can run on a schedule.

Each run writes `runs/YYYY-MM-DD_HHMM/` with `dashboard.html`, `summary.json`, `run.log` and the collected data, and copies the dashboard and summary to `runs/latest/`. Run folders older than 30 days are deleted (`--keep-days`), as the YouTube API terms require. A failed run exits with code 1, records the failed step in its `summary.json`, and leaves `runs/latest/` on the last good dashboard. A missing key or input exits with code 2.

**Running it on a schedule.** On a Linux server, a crontab line for a daily 06:30 run:

```
30 6 * * * cd /srv/cs221-election-signals && /usr/bin/python3 pipeline.py >> runs/cron.log 2>&1
```

On Windows, Task Scheduler can run `python pipeline.py` with the repository as its start folder. `runs/latest/summary.json` holds the ranking, the poll comparison, truncated channels, the comment support rank (with `--stance`) and the run status: everything a daily or weekly email needs.

Quota: a 30-day collection of the panel costs a few hundred units of the 10,000-unit daily default. `--stance` adds 1 unit per 100 comments, up to 3 pages per video by default.

## Dashboard tabs and lookback windows (#24)

The dashboard has two tabs, **Perspectives 2027** (the current outlook) and **Rétrospectives (backtests)**, plus a **Période** selector: 7, 14 or 30 days, 30 by default. The selected window's exact start and end are shown under the tabs. The same command builds both tabs:

```powershell
python pipeline.py --stance --open
```

- **Live tab.** Each window ends at the data snapshot, which is the newest collected video, or `--as-of` on `run_ranker.py`. The window-dependent parts are all recomputed per window: attention, trend, channel heat map, coverage, comment stance and the exploratory score. The published-polls card has its own window and says so. All three windows are precomputed and bundled in the page, so switching is instant and works offline. A window longer than the collection (for example 30 days after `--days 7`) shows a "not collected" state with its dates, never another window's numbers.
- **Comment stance per window.** `stance.py classify --labels-out` saves each comment's label once, and `run_ranker.py --stance-labels` counts them per window, so the NLI classifier runs only once. With only `stance.json`, the stance covers the whole collection and is shown only for that window; shorter windows say it's unavailable.
- **Historical tab.** It reads the saved report `backtests/pres2022.json` (`pipeline.py --backtest` to use another path) and makes no API calls. Without that file, it still shows the official 2022 results and the uniform baseline, and says which outputs are missing.

**Building the 2022 report** is a one-time job that costs API quota. It uses only pre-cutoff inputs: videos published in the 30 days before the 8 April 2022 cutoff, pre-cutoff comment counts as reach, and pre-cutoff comment text without later edits.

```powershell
python backtest_2022.py collect --out backtest_2022_videos.json
python stance.py fetch --videos backtest_2022_videos.json --candidates 2022 --before 2022-04-08T22:00:00Z --max-pages 30 --out comments_2022.json
python backtest_report.py --videos backtest_2022_videos.json --comments comments_2022.json --out backtests/pres2022.json
```

Add `--backend nli` for the semantic classifier. The report holds aggregates only (counts, shares, errors), no comment text. For each window it scores six methods against the official result, all on the same 12 candidates and renormalised to 100 %:

- **Replay of the live model (#12).** The live tab's estimate is replayed with 2022 inputs:
  - **Polls only:** the pre-cutoff weighted poll average in `polls_2022.json`, which the report reads by default. This is the baseline.
  - **Live estimate:** attention^α × (shrunk support ÷ pooled support)^β. As on the live tab, α and β are fitted on the polls, here the same pre-cutoff polls. The result is then scaled to the poll field.
  - **Live estimate, attention only:** the same fit with β = 0. The gap between this and the live estimate shows whether comment stance adds signal.
- **YouTube-only methods, which use no polls:**
  - equal shares;
  - YouTube attention alone;
  - attention × commenter support, with α = β = 1 fixed in advance and 20 pseudo-commenters.

The tab reports each method's mean absolute error, rank correlation and per-candidate errors. It also says how the live estimate compares with polls alone, and what comment support adds.

**Holdout.** Nothing is tuned on the 2022 result. The YouTube-only methods use the live defaults. The live estimate's α and β come from polls published before the cutoff, and `backtest_report.py` checks that every poll behind the average was public before the cutoff instant, 22:00 UTC on 8 April 2022. It compares a publication timestamp with the cutoff in UTC. A publication date alone counts only if it's 7 April or earlier. A poll with no recorded publication date never counts: a date inferred from fieldwork end isn't a record. It refuses (exit code 2) a file with any poll it can't place before the cutoff, a time without a time zone, no `_as_of`, or no `_polls` list.

**Missing inputs.** When an input is missing, the method shows the reason instead of a number:
- a candidate is absent from the polls;
- fewer than 4 polled candidates have videos, so α and β can't be fitted;
- no comments.

`--no-polls` scores only the YouTube-only methods. Without any saved report, the tab still shows the official results, equal shares and the polls-only baseline, since that baseline needs no YouTube data.

The report checks the cutoff itself: any comment published or last edited at or after it, or without a usable timestamp, is dropped and counted under `inputs.comments_excluded`. A comments file fetched with a different `--before` or `--candidates` is refused (exit code 2). The tab's "How this backtest works" section explains each step and how the inputs differ from the live tab. A 2022 collection made before this change starts 28 days before the cutoff, so its 30-day window is marked partially covered.

The tab is built to take more elections later: the 2024 European and legislative elections in `elections.py` are candidates, compared by list or by bloc.

**Tests.** `python test_lookback_backtest.py` covers the report, window boundaries, missing data and window switching. The navigation check drives the page in jsdom when Node and `jsdom` are installed (`npm install jsdom`), and is skipped otherwise.

## Candidate reference card (#12)

The live tab lists every candidate the dashboard tracks on YouTube or finds in `polls_2027.csv`, with:
- **party**;
- **position**: how a linked press article describes the candidate or their party, with AFP's wording where available. The dashboard doesn't classify anyone itself;
- **candidacy status** and declaration date, linked to news reports;
- whether they're **in the selected poll line-up**, with their poll average, and which polls set that line-up;
- their **YouTube coverage** in the selected window.

Candidates with no YouTube videos stay in the table, marked "no videos (kept)". A polled name missing from the list still appears, as "not in the reference list". The card shows the date the list was last verified, and is translated like the rest of the page.

**Updating the list.** The data lives in `candidates_2027.json`:
1. Change the entry.
2. Set `_verified` to the day you checked.
3. Run `python test_candidates.py`.

The build refuses an entry with an unknown position, status, note or caveat, a source that isn't `https://`, a missing status source, a malformed date, or a duplicate name. The test also checks that everyone in `candidate_ranker.DEFAULT_CANDIDATES` and `polls_2027.csv` has an entry.

New positions, notes or caveats need a key in `dashboard.py` (`CANDIDATE_POSITIONS`, `CANDIDATE_NOTES`, `CANDIDATE_CAVEATS`) and its text in all three languages in `i18n.py` (`cand.*`).

## Methodology panels on the live tab (#12)

A **How the numbers are made** card at the bottom of the live tab explains each figure in three sections. The attention, comment-stance and exploratory-score cards each have a **How it's calculated** button that opens and scrolls to their section; the URL and the selected tab don't change.

- **YouTube attention share:**
  - inputs and the reach field;
  - how a video is attributed to candidates, including the title-versus-description rule, proxy names, and how a video about several candidates is split;
  - each factor of a video's weight;
  - duplicates;
  - the denominator (attention attributed to tracked candidates, not all news);
  - the bootstrap interval and the method's limits.
- **Support or criticism in comments:**
  - which comments are fetched and how each is targeted;
  - the classifier actually used (lexicon or NLI, with the NLI model, hypotheses and neutral margin);
  - one view per commenter per candidate;
  - the support-share denominator, with neutral and unclear comments left out;
  - the Wilson interval and the minimum sample for a rank;
  - what isn't done yet (explicit vote intent, a hand-labelled accuracy check) and the limits of generalising from commenters.
- **Exploratory YouTube score:**
  - the formula and the shrinkage of support;
  - how α and β are calibrated on polls, or why they aren't;
  - candidates without YouTube data;
  - the 90% interval;
  - why the leave-one-out error isn't a forecast test (the 2022 replay is);
  - when the score is unavailable.

The numbers in the panels (half-life, reach exponent, clipping bounds, channel damping, description length, duplicate window, bootstrap count, classifier, minimum sample, pseudo-commenters, fitted α and β) come from the build's own settings in each window's `meta`, so they can't drift from the code. `python test_methodology.py` checks this in jsdom for every window and language, along with the opening buttons and the "unavailable" states.

## Languages: English, Français, 简体中文 (#38)

The dashboard opens in **English**. The switch at the top right changes every part of both tabs to French or Simplified Chinese: navigation, charts and tooltips, table headings, dates and numbers (`12.3%` / `12,3 %`, `Apr 8, 2022` / `8 avr. 2022` / `2022年4月8日`), coverage and missing-data states, methodology and caveats. Candidate names, channel names, source links and original video titles stay as they are.

- **Shareable links.** `?lang=en`, `?lang=fr` or `?lang=zh-CN`, optionally with `?window=7|14|30`, and `#historique` for the backtests tab, e.g. `https://election.xiaowang.dev/?lang=en&window=14#historique`. Switching language keeps the current tab and window and updates the address.
- **Remembered choice.** A language picked with the switch is kept for the next visit (browser storage). A `?lang=` link wins over it without replacing it.
- **One catalog.** All text lives in `i18n.py`, used by the server-rendered reference-poll card and embedded in the page for everything the browser draws, so the page stays self-contained and offline. A few sentences the pipeline writes in French (a window's "not collected" reason, a backtest's unavailable outputs) are listed there as `data.*` messages; their French text must match the pipeline's word for word, and `test_i18n.py` checks that it does. To add text, add one entry with all three languages and the same `{placeholders}`.

**Tests.** `python test_i18n.py` checks the catalog and, with Node and `jsdom`, drives the page: a fresh English visit, switching language on either tab and window, reloads, returning visitors, direct links, the missing-data dashboards and a phone-width layout.

## Publishing on Cloudflare (#13)

The public site is **https://election.xiaowang.dev**: a Cloudflare Worker (`wrangler.jsonc`) that serves static files, plus a small API for the weekly digest signup (`worker/`, see below). The apex site at `xiaowang.dev` is untouched. Visitors see both tabs without signing in.

**What gets published.** `publish.py` validates a pipeline run and writes the only five files that go online: `index.html` (the dashboard, with the digest signup form), `404.html`, `privacy.html` (the digest privacy note), `release.json` (status, data cutoff, window states, commit) and `_headers` (a strict Content-Security-Policy and `Referrer-Policy: same-origin`). The referrer policy is `same-origin` rather than `no-referrer` because under `no-referrer` browsers send `Origin: null` on the signup form's request, and the Worker refuses that. The policy allows no third-party request: fetches and form posts may only go to the site itself.

It refuses to publish in these cases, and the last good dashboard stays online:
- the run failed;
- the dashboard lacks either tab, the lookback selector or the language switch;
- the page contains an API key, the value of a secret environment variable, comment text, commenter identifiers or an e-mail address;
- a form posts anywhere other than the site's own `/api/`.

Collected videos, comments, stance labels and `run.log` never leave the runner, and the workflow uploads only `site/public`.

**Calendar** (`site/config.json`, Europe/Paris time). Nothing is published from Saturday 00:00 to Sunday 20:00 around each round (17–18 April and 1–2 May 2027). That follows loi n° 77-808 art. 11, which bans publishing, distributing or commenting on any electoral poll the day before and the day of each round, including polls already published. After 2 May 2027 20:00, runs stop deploying and the site stays online as an archive. Exit codes: `0` ready, `3` paused (blackout), `4` archived, `1` invalid.

> **Before going live, confirm the publication rules.** The current site would keep showing the last published polls during a blackout. Whether leaving already-published polls online counts as "diffusion" is a legal question this code doesn't settle. If in doubt, publish a build without polls before each Saturday.

### Setup from a fresh checkout

1. **Prerequisites.** Python 3.10+, Node 20+, and the `xiaowang.dev` zone active in your Cloudflare account (Websites → the domain shows "Active").
2. **Build and check locally.**
   ```powershell
   python -m pip install numpy
   python pipeline.py --stance
   python publish.py            # → site/public, prints "ready: …; data cutoff …"
   ```
3. **Check the build locally.** Run `npx wrangler dev --env production` and check both tabs and the Période selector at the local address Wrangler prints.
4. **Create a deployment token.** In Cloudflare → My Profile → API Tokens, create a custom token with Account › Workers Scripts › Edit, Account › D1 › Edit and Zone › Workers Routes › Edit on `xiaowang.dev`. If the custom-domain step fails with an authorisation error, also add Zone › DNS › Edit on that zone.
5. **Configure GitHub Actions.** In Settings → Environments, create `production` and add `YOUTUBE_API_KEY`, `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` (Workers & Pages → Account details). Restrict deployments to `main`. Leave required reviewers off for unattended weekly updates.
6. **Run the first deployment.** After merging to `main`, open Actions → Dashboard → Run workflow and use `main`. The Worker attaches `election.xiaowang.dev` as its custom domain. Verify the dashboard loads over HTTPS and check the cutoff in the run summary.
7. **Scheduled runs.** The same workflow runs every Monday at 05:23 UTC. A failed run leaves the previous dashboard online.
8. **Historical tab in CI.** In GitHub Actions → **Dashboard** → **Run workflow**, enable **Collect and publish the 2022 historical backtest**. The first run uses date-bounded search for France 24, franceinfo, and BFMTV, with fixed search and comment page limits. Coverage gaps are shown in the historical tab. Later runs reuse the saved aggregate report from a successful publication build. You can also build and commit `backtests/pres2022.json` manually (see “Dashboard tabs and lookback windows”). Raw videos and comments from CI stay on the runner. Without a saved report, the tab shows official results and the uniform baseline.

**Rollback** to the last good dashboard. Either list versions with `npx wrangler deployments list --env production` and run `npx wrangler rollback <version-id> --env production`, or download the `site-production-<run>` artifact (kept 90 days) into `site/public` and run `npx wrangler deploy --env production`.

### Weekly digest signup (#27)

Visitors can sign up for a weekly e-mail digest from the card at the bottom of the dashboard. Signup uses double opt-in: the visitor asks, receives a link, and confirms. Unsubscribing and data deletion (#28) and sending the digest (#30) are described below.

**How it works.** `worker/index.js` runs only for `/api/*`; every other path is served from `site/public` as before.
- `POST /api/subscribe` validates the address and stores it as `pending`. It then sends a confirmation link through Resend. The link is valid for 48 hours.
- `GET /api/confirm` shows a "Confirm" button, and `POST /api/confirm` sets the row to `confirmed`. The button is there because mail scanners open links on their own, so a single GET can't count as consent.
- An expired, invalid or already-used link shows a page with a way to sign up again.

**Privacy and abuse protections.**
- **Neutral replies.** A pending address gets at most one new link per hour. A confirmed address gets the same reply as a new one, so the form can't be used to find out who is subscribed.
- **Rate limits.** A D1 counter allows 10 attempts per IP per hour and 5 per address per day. IPs are stored only as keyed hashes, and those are deleted after 24 hours.
- **Hashes only.** Tokens are stored only as SHA-256 hashes, and addresses are looked up by an HMAC.
- **Clean logs.** Errors are logged as codes, never with addresses.

**Calendar.** Signup is closed during each blackout window and after `project_end`. Both come from `site/config.json`, which the Worker bundles. The form says signup is closed (it reads the same calendar from the page), and the API returns `410`.

**Languages.** The form follows the page language (`<html lang>`), with copy in English, French and Simplified Chinese from `site/signup_copy.json`. That file is shared by the Worker and `signup.py`. The digest is sent in the language chosen at signup, and the form says which one that is.

**Switch.** `SIGNUP_ENABLED` in `wrangler.jsonc` is the public switch, and it ships as `"false"`. While it is off, only the addresses in the `SIGNUP_TEST_ADDRESSES` secret can sign up. Others are told signup isn't open yet. The weekly send (#30) gets its own switch. Turn public signup on only after signup, confirmation, test delivery and unsubscribe have been checked with a test address.

**Setup** (once, before merging this into `main`, because the weekly deployment needs the database):

1. **Create the database** and put its id in `wrangler.jsonc` (`env.production.d1_databases[0].database_id`, replacing `REPLACE_WITH_D1_DATABASE_ID`). The id isn't a secret.
   ```powershell
   npx wrangler d1 create election-digest
   ```
2. **Apply the migrations.** The workflow also does this before each deploy.
   ```powershell
   npx wrangler d1 migrations apply DB --remote --env production
   ```
3. **Set up Resend.** Verify a sending domain (for example a subdomain of `xiaowang.dev`) and create an API key with sending access only.
4. **Set the Worker secrets.** They live in Cloudflare and never pass through GitHub Actions or the repository:
   ```powershell
   npx wrangler secret put RESEND_API_KEY --env production
   npx wrangler secret put DIGEST_FROM --env production          # Display Name <sender on the verified domain>
   npx wrangler secret put DIGEST_REPLY_TO --env production      # optional, a monitored mailbox: the privacy note says to reply for deletion requests
   npx wrangler secret put SUBSCRIBER_HASH_KEY --env production  # 32+ random bytes, e.g. python -c "import secrets; print(secrets.token_urlsafe(32))"
   npx wrangler secret put UNSUBSCRIBE_SECRET --env production   # another 32+ random bytes (#28)
   npx wrangler secret put DIGEST_ADMIN_TOKEN --env production   # 32+ random bytes (#30); also a GitHub secret
   npx wrangler secret put RESEND_WEBHOOK_SECRET --env production  # from the Resend webhook (#30), starts with whsec_
   npx wrangler secret put DIGEST_TEST_RECIPIENT --env production  # your address, for test sends (#30)
   npx wrangler secret put DIGEST_REPORT_TO --env production     # optional: where the per-edition counts go (default DIGEST_REPLY_TO)
   npx wrangler secret put SIGNUP_TEST_ADDRESSES --env production  # your test address(es), comma-separated
   ```
   Don't change `SUBSCRIBER_HASH_KEY` once people have subscribed. Address lookups depend on it.
5. **Add the D1 permission** (Account › D1 › Edit) to the GitHub deployment token.
6. **Test locally.** Apply the migrations to a local database and start the Worker. With test values for the secrets in a `.dev.vars` file (git-ignored), the confirmation e-mail goes through your real Resend key:
   ```powershell
   npx wrangler d1 migrations apply DB --local --env production
   npx wrangler dev --env production
   ```
7. **Test in production** with your test address while `SIGNUP_ENABLED` is `"false"`: sign up, confirm, and check the row with `npx wrangler d1 execute DB --remote --env production --command "select status, lang, created_at, confirmed_at from subscribers"`. Then set `"true"` and deploy.

### Unsubscribe and data deletion (#28)

**The unsubscribe link.** Every digest carries a personal link, `/api/unsubscribe?t=…`. The token is `<id>.<HMAC-SHA256>`, signed with the `UNSUBSCRIBE_SECRET` secret over the subscriber id and the date the subscription started. When someone unsubscribes and later signs up again, the start date changes, so a link from the old subscription stops working.

**How unsubscribing works.**
- Opening the link shows an "Unsubscribe me" button, and pressing it unsubscribes. The button is there because mail scanners open links on their own.
- Mail clients that support one-click unsubscribe POST to the same URL (RFC 8058). For the sender (#30), `unsubscribeHeaders()` in `worker/unsubscribe.js` gives the `List-Unsubscribe` and `List-Unsubscribe-Post` headers.
- Unsubscribing deletes the address straight away. Only `email_hash`, the status and the dates stay.
- Unsubscribing twice is harmless.

**Deletion schedule** (the `digest` section of `site/config.json`). A daily Cron Trigger (`worker/index.js` → `purge()`) deletes:
- unconfirmed addresses 7 days after their confirmation link expired;
- every subscriber row, and the rate-limit counters, once `project_end` plus `purge_days_after_end` days has passed. With the current config that's 30 days, so 1 June 2027 at 20:00 Paris time. The first daily run after that is at 03:23 UTC on 2 June.

Valid unsubscribe links keep working for as long as their row exists, including the hours between the purge date and that first run. A link only says the data has been deleted once the purge has actually removed the rows.

The privacy note (`/privacy`, linked from the signup form and every digest) states these dates from the config.

**Manual deletion.** If the Cron Trigger ever can't run, delete the data by hand:
```powershell
npx wrangler d1 execute DB --remote --env production --command "DELETE FROM subscribers; DELETE FROM rate_limits"
```

### Sending the digest (#30)

Subscriber addresses never leave Cloudflare. After a successful weekly deploy, the workflow uploads the edition built by `digest.py` (`scripts/upload_edition.py`, authenticated with the `DIGEST_ADMIN_TOKEN` GitHub secret). The Worker then sends it.

**How an edition is sent.**
- `POST /api/admin/editions` stores the edition in D1. Uploading the same `edition_id` again changes nothing.
- A Cron Trigger runs every 5 minutes and sends the next batch: 40 e-mails per run, or `DIGEST_BATCH`.
- Each subscriber gets the edition in the language they chose, with their own unsubscribe and privacy links and the one-click `List-Unsubscribe` headers.
- People who confirm after the upload get the next edition, not this one.

**Exactly once.**
- Before each e-mail, the sender claims the pair (edition, subscriber) in the `sends` table. Only the run that wins the claim sends.
- **Opt-outs win:** the claim re-checks that the same subscription (id and start date) is still confirmed, and was confirmed before the upload. Someone who unsubscribes after the batch was selected, even if they then sign up again, is never mailed that edition.
- If a run crashes after the provider accepted an e-mail, its claim goes stale after 15 minutes. The pair is then retried with the same Resend `Idempotency-Key`, so the provider drops the duplicate.
- Provider errors are retried with backoff (10 minutes, doubling) up to 5 attempts. A 4xx answer (other than 429) fails at once.
- **The 24-hour limit:** Resend only remembers an `Idempotency-Key` for 24 hours. So retries stop 23 hours after the pair's first attempt (`SEND.retryWindowMs`), for example after a long outage. Anything still unresolved then is never retried:
  - a crashed claim, or one whose last attempt got a 5xx or no answer, becomes **`uncertain`**: it may or may not have arrived;
  - one only refused with 429 becomes `failed`.
- When an edition is finished, `DIGEST_REPORT_TO` (or `DIGEST_REPLY_TO`) gets the counts: sent, failed and uncertain. Never addresses.

**Bounces and complaints.** In Resend › Webhooks, add `https://election.xiaowang.dev/api/webhooks/resend` with the events `email.bounced` and `email.complained`, then store its signing secret as `RESEND_WEBHOOK_SECRET`. A hard bounce or a complaint unsubscribes the address and deletes it.

**When nothing is sent.**
- No upload when the run failed, or when `publish.py` returned paused or archived.
- The Worker re-checks `site/config.json`: it refuses uploads during a blackout and cancels any queued edition when the silence starts.
- **No digest after the result:** from the final round's close (2 May 2027, 20:00 Paris), the Worker refuses every upload and cancels anything still queued. That holds even if `project_end` is moved later to keep the site up. `digest.py` also builds nothing from then on (#47).
- **Weekly, on a daily workflow:** the Dashboard workflow runs daily since #34, and its automatic runs upload the edition every time. It still goes out once a week, because the edition id is the end of the latest finished week. That id stays the same all week, and the Worker sends each id once. If Monday's run fails, the next run sends that week's edition. An edition more than 6 days old (for example when the collection stopped) is refused (`stale_edition`), not sent late. A manual run sends whatever its `send` input says.
- `DIGEST_SEND_ENABLED` in `wrangler.jsonc` is the send switch, separate from the signup switch. It ships as `"false"`.

**Manual runs.** Actions › Dashboard › Run workflow lets you pick `send`:
- `none` (the default) sends nothing;
- `test` sends the edition in every language to `DIGEST_TEST_RECIPIENT` only, and stores nothing (it works while the switch is off);
- `all` sends to every confirmed subscriber.

The job summary shows the Worker's answer (`queued`, `exists`, `test_sent`, `sending_disabled`…), never an address.

**End-to-end test** (do this before opening signup or sending to anyone):
1. With `SIGNUP_ENABLED` and `DIGEST_SEND_ENABLED` both `"false"`, sign up with an address listed in `SIGNUP_TEST_ADDRESSES`, and confirm.
2. Run the workflow with `send: test`. Check the three test e-mails arrive and look right.
3. Set `DIGEST_SEND_ENABLED` to `"true"`, deploy, and run with `send: all`. Only your confirmed test address exists, so you get exactly one copy. Run it again: the answer is `exists`, and nothing more arrives.
4. Use the e-mail's unsubscribe link (or your mail client's unsubscribe button). Then check the row: `npx wrangler d1 execute DB --remote --env production --command "select status, email = '' as deleted from subscribers"`.
5. Only then set `SIGNUP_ENABLED` to `"true"`.

**Tests.** `node --test --no-warnings 'worker/test/*.test.mjs'` needs Node 22+. It runs the API against a D1 test double on `node:sqlite` with the real migrations. It covers signup to confirmation, expired, invalid and reused tokens, duplicates, rate limits, the switch and the calendar. `test_signup.py` checks the form, the privacy note and the publish checks. With `jsdom` installed, it also drives the form in all three languages. The workflow runs the Worker tests before every deployment.

### Weekly digest edition (#29)

After each publication that is `ready`, the workflow runs `digest.py`. It turns the run into one e-mail edition per digest language: `site/digest/edition.<lang>.html` and `.txt` for `en`, `fr` and `zh-CN`, plus `edition.json`. Subscribers get the language they chose at signup (#27). The sender (#30) delivers the editions; nothing is e-mailed yet.

```powershell
python digest.py --summary runs/latest/summary.json --release site/public/release.json `
  --previous https://election.xiaowang.dev/digest/edition.json --out site/digest
```

**What an edition contains**
- the data window and a link to the dashboard in the reader's language;
- an "experimental estimate" label;
- the ranking with its 90 % intervals: attention, or unique commenters when the dashboard is built from the stored weekly totals (#34), as the summary's `ranking_metric` says;
- the comment-support rank, when stance ran;
- polls that are new since the last edition;
- coverage notes: incomplete channels, candidates without videos, partial or uncollected windows, skipped steps.

**Week-on-week changes.** Each edition shows what changed in rank and share since the previous one. Share moves under 0.5 point read as "steady". `edition_id` is the data snapshot date, so rerunning a week gives the same id and the same comparison: `edition.json` keeps the data it was compared against.

**Where the previous edition comes from.** The workflow publishes `edition.json` (aggregates only) at `/digest/edition.json` next to the dashboard. Next week's edition reads it from there. If it's missing or unreadable, the edition is labelled the first one.

**Election phase and poll rounds:**
- The phase comes from the edition's **publication time** (`published_at` in `release.json`, Paris time), not from the data cutoff. A digest published after the first round reads it as held, even if its data ends before the vote.
- Each poll is listed under the heading of **its own round**: new first-round polls, new run-off polls, or historical first-round polls between the rounds. Rounds are never mixed under one heading.
- **No digest after the result:** once the final round closes (2 May 2027, 20:00 Paris, the end of its blackout window in `site/config.json`), `digest.py` builds nothing and exits 4 (archived). That holds even if `project_end` is moved later to keep the site up.
- A poll counts as a run-off only when its source says `round: 2`. `polls.py` now writes each poll's round. A poll with no stated round goes under its own heading.

**Summary contract:** the digest reads any `summary.json` that states:
- `ranking_metric`: `attention` (the default) or `commenters`;
- `ranking_window`: the `start` and `end` the ranking covers;
- `ranking`: rows with `ci90`.

Changes are only shown against a previous edition with the same metric. Without `poll_reference` there's no polls section. Every edition says its figures are calculated by the project and are not from YouTube.

**When no edition is built.** No digest is produced when the run failed, or when `publish.py` returned paused, archived or invalid. Exit codes follow `publish.py`: 0 written, 1 invalid or leak, 3 paused, 4 archived.

**Safety.** The HTML uses inline styles only: no images, scripts, remote CSS or fonts. The unsubscribe and privacy links are `{{UNSUBSCRIBE_URL}}` and `{{PRIVACY_URL}}` placeholders, which the sender fills per recipient. Every file goes through `publish.py`'s leak scan (API keys, secret values, comment text, commenter ids, e-mail addresses). A digest problem never blocks the dashboard deploy; the job summary reports it.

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

## Poll reference

`polls.py` turns published polls into the `polls.json` that `run_ranker.py --polls` compares against.

Use `--window-weeks` to choose a lookback of 1 to 12 whole weeks (default: 2). Use `--window DAYS` for a custom number of days. Both include polls ending on the cutoff and earliest lookback dates.

```powershell
python polls.py --nsppolls --round 1 --as-of 2022-04-07 --window 7 --require-published --out polls_2022.json   # 2022 backtest reference
python polls.py --csv polls_2027.csv --round 1 --window-weeks 4 --out polls.json                             # 2027, hand-maintained
python test_polls.py
```

- **Sources.** [NSPPolls](https://github.com/nsppolls/nsppolls) for 2022 (downloaded by default). For 2027, add rows to `polls_2027.csv` from the notices on the [Commission des sondages](https://www.commission-des-sondages.fr/) site: one row per poll × hypothesis × candidate, with the notice URL in `link`.
- **Hypotheses and line-ups.** A poll can test several candidate line-ups, and the one that best matches the modelled field is kept (`--field` sets the field; by default, the most recent poll's line-up). Only polls whose line-up is *identical* are then averaged, since shares from different line-ups can't be combined (A 60 / B 40 and A 60 / C 40 would sum to 140%). Polls dropped for another line-up are listed in `_excluded`.
  When line-ups are fragmented, few polls are left: in February 2022 each institute tested its own line-up, so at most 2 institutes shared one. In the final week before the vote, all 10 institutes used the same line-up.
- **One poll per institute.** Rolling series (Ifop, Ipsos, OpinionWay) publish overlapping daily waves, so only each institute's latest poll is kept (`--all-waves` keeps them all).
- **Weighting.** Recency half-life (5 days by default) × √(respondents expressing a choice).
- **Output.** Shares per candidate, plus `_polls` (the polls used, with links and weights), `_spread` (lowest and highest value per candidate) and `_method`.

`polls_2022.json` is the reference for the final week before the 10 April 2022 first round: 9 polls from 9 institutes, each with a recorded publication date of 7 April or earlier. The dates come from the date in each poll's Commission des sondages notice file name, and each row links its notice. The 2022 backtest fits on this file, so it holds only polls verifiably public before the cutoff, 22:00 UTC on 8 April. NSPPolls gives no publication times, so polls fielded or first published on 8 April are left out (`--as-of 2022-04-07`): Cluster17, Elabe, Harris Interactive, Ifop, Ipsos and OpinionWay's 8 April waves, and BVA's poll of 7 April. So are polls with no recorded publication date (`--require-published`), such as YouGov's of 31 March and AtlasIntel's of 6 April, rather than dating them by fieldwork end + 1 day. `backtest_report.py` refuses a file that lists any poll it can't place before the cutoff.


**Snapshots as of a past date (#17).** For a snapshot "as of T", use `--as-of T` instead of `--before`. Only polls that were already published by T count, so a poll fielded before T but published after T can't leak in. When a poll became public is decided in this order:
1. the `published` column, when the CSV has one;
2. the date in the Commission des sondages notice link, when the file name ends with one (`…-le-6-avril.pdf`, `…-30-novembre.pdf`, `…-le-08-04.pdf`; ambiguous names are ignored);
3. otherwise, fieldwork end plus `--publication-lag` days (default 1).

A publication date earlier than fieldwork end can't be right, so it's ignored and step 3 applies. A snapshot also never uses a poll whose fieldwork ends after T, even if its publication date says otherwise.

`_method` records the rule and how many polls had a known publication date. `bloc_polls.py` applies the same rule to its time-point snapshots. `--before` keeps the older fieldwork-end rule, which is right for the final reference before the silence, when every poll fielded by Friday is out by Friday night.

```powershell
python polls.py --nsppolls --round 1 --as-of 2022-03-10 --out polls_2022_T-1m.json
```
## Backtest on the 2022 first round

`backtest_2022.py` checks whether YouTube signals add anything to polls, using the official results of 10 April 2022 as ground truth.

```powershell
python backtest_2022.py collect --out backtest_2022_videos.json      # needs YOUTUBE_API_KEY
# Fast historical smoke test on one news channel:
python backtest_2022.py collect --discovery search --channel @FRANCE24 --out backtest_2022_france24.json
python backtest_2022.py evaluate --load backtest_2022_videos.json --polls polls_2022.json
python test_backtest.py
```

- **Time-correct reach.** The API only returns today's view and like counts, which include four years of later traffic. The backtest uses the number of top-level comments posted before the vote (cutoff: Saturday 9 April 2022, 00:00 Paris time) as each video's reach, ranks with `now` set to the cutoff, and switches off the likes-based engagement boost.
- **Historical search.** `--discovery search` queries `présidentielle` directly inside the 2022 publication window. It is a search-index sample. Use repeated `--channel` flags to select channels from the backtest panel and inspect `coverage` in the output JSON for page limits. A single-channel run is a collection smoke test.
- **Collection.** Walks each channel's uploads back to the window (the 30 days before the 8 April 2022 cutoff, so the 7-, 14- and 30-day lookbacks are all covered) at 1 quota unit per 50 uploads. Comments are fetched only for videos that name a 2022 candidate (1 unit per 100 comments, capped per video; counts that hit the cap are reported as lower bounds). Busy channels need many upload pages to reach 2022. The output reports the API calls used.
- **Fixed field and window.** The compared candidates are those in both the polls and the official result, chosen before looking at YouTube. A candidate no video mentions keeps zero YouTube attention and stays in every comparison. `evaluate` ignores videos published outside [cutoff − 30 days, cutoff) and reports how many.
- **Capped comment counts are excluded by default.** Comments are paged newest first, so a video still commented after the vote can hit `--max-comment-pages` before reaching 2022, and its pre-cutoff count is only a lower bound. The videos affected are the ones that stayed popular, so the bias isn't random. `evaluate` leaves them out and lists how many per candidate; `--include-capped` scores them as lower bounds. Neither choice is neutral (excluding also removes those videos from a candidate's attention), so the evaluation always reports the other choice's YouTube error as a sensitivity check.
- **Duplicates are resolved with time-correct reach.** When the same clip appears twice, the ranker keeps the copy with the larger `reach_field` (pre-cutoff comments in the backtest), never today's view count.
- **Insufficient data is reported, not scored.** If no pre-election comments were captured on any in-window video about a candidate (for example, because the comment page cap ran out before reaching 2022), `evaluate` reports only the poll and equal-shares baselines and marks the YouTube and blend figures unavailable (`n/a` on screen, `null` in `--json`).
- **API failures aren't zeros.** Only the API reason `commentsDisabled` counts as a complete zero. Quota, permission and other errors stop the collection, so a failure can't pass for an empty comment section.
- **No peeking at the result.** The exponent that maps YouTube scores to shares is fitted on the final polls, which were known before the vote. The comparison against the result reports mean absolute error for polls, YouTube, a 50/50 blend and equal shares, rank correlation, and whether YouTube's deviation from the polls points the same way as the polls' actual error. In 2022, polls under-estimated Mélenchon by about 4.5 points.
- **Data.** Collected YouTube data is git-ignored: the API terms require it to be refreshed or deleted after 30 days.

## Several elections, by bloc (#19)

The 2022 backtest has one election and about 12 candidates: too few to show that YouTube improves on polls. This part reframes the question as **correcting the polls**, at the level of **political blocs**, over four elections and several dates.

```powershell
python elections.py check                                                     # registry sanity checks
python elections.py blocs pres2022 --level coarse                             # official result per bloc
python bloc_polls.py snapshot --election pres2022 --nsppolls --as-of 2022-03-10
python bloc_polls.py samples --election pres2022 --nsppolls --out samples.csv
python bloc_polls.py samples --election eu2024 --csv polls_eu2024.csv --out samples.csv --append
python evaluate_cv.py --samples samples.csv --target A                        # leave-one-election-out
python test_elections.py
```

- **Registry (`elections.py`).** It covers 2017 presidential, 2022 presidential, 2024 European, 2024 legislative and 2027. For each election it records the first-round date, the cutoff (start of the pre-vote silence), the campaign start and the official results with their source. Every candidate, list or nuance maps to a fine bloc (`lfi`, `greens`, `rn`, `reconquete`…), and each fine bloc to a coarse one (`left`, `centre`, `right`, `far_right`, `other`). Debatable placements are marked `choice:` in the file; this is the only place to change them. The 2024 legislative NFP only exists as the whole left, so cross-election work uses `--level coarse`.
- **Partial results are flagged.** For 2024 only the main lists and nuances are entered. The remainder is stored as `_other`, and the election is marked `results_complete=False`. In those elections the `other` bloc gets no target, because it is a remainder, not a bloc. The smaller legislative nuances should come from the ministry's data.gouv.fr file; Wikipedia regroups nuances and gives different figures.
- **Bloc poll averages (`bloc_polls.py`).** A snapshot as of T only counts polls known at T: fieldwork end + `--lag` days (2 by default), the conservative rule from #17. Each poll contributes the mean of its hypotheses' bloc shares, so no line-up is chosen by looking at who finally ran. Then the latest poll per institute is kept, weighted by recency × √sample. Names without a bloc count as `other` and are listed.
- **Samples.** There is one row per election × bloc × date T. The dates are T−182, T−91, T−30 and T−7 days, and dates before the campaign are skipped rather than invented; for the 2024 legislative vote, which had a three-week campaign, only T−7 remains. Each row holds:
  - `target_A`: result − poll, the poll error;
  - `target_B`: poll in 14 days − poll now, the poll change; it is empty when T + 14 days falls after the silence;
  - `momentum`: poll now − poll 14 days ago.
  YouTube features (#19, next part) will be added as extra columns computed as of T.
- **Evaluation (`evaluate_cv.py`).** It holds out one election at a time; samples from one election share its polling error, so random splits would leak it. Three models are compared on the same rows: `polls` (no correction), `momentum` (k × momentum) and `ridge` over the `--features` columns. The report gives MAE per held-out election and, for target B, direction accuracy. With fewer than two elections that have the target, it reports that there is nothing to cross-validate (exit code 3).
- **Poll data still needed.** NSPPolls only covers 2022. 2017, the 2024 European and the 2024 legislative polls have to be entered from the Commission des sondages notices in the `polls.py` CSV format, into `polls_pres2017.csv`, `polls_eu2024.csv` and `polls_leg2024.csv`. These files are tracked by git; other CSVs are ignored. For a European list, the candidate is the head of the list; for the legislative polls, it is the nuance or alliance (`RN`, `UXD`, `UG`, `ENS`, `LR`…).

## Comment stance

Attention isn't support: many comments criticise the candidate a video is about. `stance.py` measures each commenter's stance (support, oppose or neutral) *towards a named candidate*, which isn't the same as sentiment: a positive comment can praise the journalist who attacks the candidate.

```powershell
python stance.py fetch --videos videos.json --out comments.json                # needs YOUTUBE_API_KEY
python stance.py classify --videos videos.json --comments comments.json --out stance.json
python run_ranker.py --load videos.json --stance stance.json --html dashboard.html
python stance.py export-sample --videos videos.json --comments comments.json --n 300 --out label_me.csv
python stance.py evaluate --labels label_me.csv --backend lexicon
python test_stance.py
```

- **Dated snapshots.** `fetch --before 2022-04-08T22:00:00Z` keeps only comments posted before the cutoff and pages in time order: the default `relevance` order ranks by today's likes and replies, so it would pick comments with post-cutoff information. The API only returns a comment's current text, so a pre-cutoff comment edited at or after the cutoff (`updatedAt`) is dropped too. The output records the cutoff, the videos whose walk hit `--max-pages` before reaching it (`incomplete_videos`) and the dropped edits (`edited_after_cutoff`). Use this for any backtest.
- **Candidate roster.** `--candidates 2022` (on `fetch`, `classify`, `export-sample` and `evaluate`) uses the 2022 field from `backtest_2022.py` for video attribution, comment targets and the lexicon's clause splitting. The default, `2027`, is the live list, which would skip a 2022-only candidate such as Pécresse. A 2022 run: `python stance.py fetch --videos backtest_2022_videos.json --candidates 2022 --before 2022-04-08T22:00:00Z --out comments_2022.json`, then `classify` with the same `--candidates 2022`.
- **Fetch.** Top-level comments of videos that name a candidate, at 1 quota unit per 100 comments, 3 pages per video by default. Only the API reason `commentsDisabled` means a video has no comments. Quota, permission and other errors stop the run instead of being read as empty.
- **Target.** The candidates a comment names. Otherwise, the video's main candidate, but only if one candidate leads the video outright: a comment naming nobody under an evenly split debate is skipped.
- **Classifiers.** `lexicon` uses French cue words with clause-level negation. When a comment names several candidates, each is scored only on the clauses about them, so "Bravo Villepin, Mélenchon est un menteur" is support for Villepin and opposition to Mélenchon. A clause naming nobody continues the previous clause's subject; one before any name, or naming two candidates at once, counts for nobody. It works offline but is weak, a floor to beat. `nli` is zero-shot with a multilingual NLI model (`pip install transformers torch`; the model downloads on first use).
- **Aggregation.** One stance per commenter per candidate (the majority of their comments), so a few prolific accounts can't dominate. The output gives support, oppose and neutral counts, plus the support share among expressed views with a 95% Wilson interval.
- **Comment support rank.** `run_ranker.py --stance` adds two dashboard sections: support / neutral / criticism bars in attention order, and a separate ranking by support / (support + oppose) among unique commenters. The ranking shows each candidate's interval, the number of commenters who took a side, and their attention rank next to it. Only candidates with at least 30 commenters taking a side are ranked (`--stance-min-expressed`, at least 1); smaller samples are listed as weak or empty, so a single supportive comment can't read as strong evidence. It's labelled as commenter stance, not voting intention.
- **Check before trusting.** Export a sample, fill `label` with `support` / `oppose` / `neutral`, and compare each backend's accuracy and macro-F1 against the majority-class baseline.

Commenters aren't a representative sample of voters. Brigading, bots and sarcasm are common, and channels moderate differently. Use stance as one more input next to attention and polls, not as a vote estimate.

## Weekly stance history (#32)

The trend charts and weekly direction calls (#33, #34) need per-candidate support week after week. The project keeps only **weekly aggregates** in `history/stance_weekly.jsonl`: counts of commenters per candidate and stance, with no comment text, commenter or comment IDs, or anything else that identifies a person. The file is never committed. The **Stance trends** workflow restores it from its previous run's artifact, updates it and saves it again (see "Data retention" below).

**Each week is collected once, then frozen.**
- **Finished weeks:** a week runs Monday 00:00 to Sunday 24:00, Paris time. After it ends, it's collected once and frozen. While it's kept, no run recounts it, so a direction call made from it can't change.
- **The current week** is collected on every daily run, from Monday 00:00 to now. It's marked *partial* and replaced by each later run, until it's frozen on the Monday after.
- **Catching up:** by default a run collects only the current week, plus any finished week collected since the last run: last week on Monday, or up to 4 weeks after missed runs.
- **Repairing gaps:** a week collected with gaps (`incomplete`, below) isn't recounted daily. Run a backfill (`--weeks N`) to revisit it: a gap-free recount replaces it.

```powershell
python trend_history.py collect --weeks 4    # backfill: the last 4 finished weeks and this week
python trend_history.py collect              # daily: freeze last week if needed, refresh this week
```

The workflow (`.github/workflows/trends.yml`) runs `collect` daily at 04:47 UTC. For a backfill, run it by hand from the Actions tab with **weeks** = 4. It needs `YOUTUBE_API_KEY` in the `production` environment. It only reads the repository and never pushes.

**Coverage.** Each line's `coverage` says how far its counts can be trusted:

| `coverage` | Meaning | Frozen? |
|---|---|---|
| `partial` | The week was still running at collection time, or the collection began after the week's 7-day video lookback. | No, replaced by every later count |
| `complete` | The week had ended, and the collection is verified to have no gaps. Every channel resolved, no channel hit the video cap, and every comment walk serving the week reached its Monday. A complete line with 0 commenters is a **verified zero**. | Yes |
| `incomplete` | The week had ended, but the collection had gaps. `gaps` lists them: `channels_missing`, `channels_capped`, `videos_truncated`. Treat these weeks as unavailable, not as low counts. | No. Daily runs don't recount it. A manual backfill (`--weeks N`) does, even when a newer week is complete, and a gap-free recount replaces it. A recount with gaps doesn't. |
| `dates_only` | The week had ended, but the counts came from saved files (`update`) without a collection report, so gaps are unknown. | No |

Every week a run collects gets one line per roster candidate, zeros included. A week missing from the file was never collected, or has expired. A truncated comment walk counts as a gap only for the weeks it didn't reach back to, so a busy video can make an older week incomplete without affecting the current one.

**What a week counts:**
- **Comments** posted in the week, on videos published that week or in the 7 days before. Every week is then counted from the same kind of video set. Only videos about a candidate have their comments fetched, newest first, stopping at the earliest week needed.
- **Commenters:** one stance per commenter, candidate and week (the majority of their comments that week; ties → neutral). Over several weeks these add up to commenter-weeks: weekly totals can't tell whether two weeks' commenters are the same person, by design.
- **Shrunk support share:** (supportive + 20 × 0.5) / (supportive + critical + 20), with its 90 % interval. The pull is towards a fixed 50 %, so a small candidate's trend is never driven by the other candidates. Raw counts are stored too, so any other rule can be recomputed.

**Each line** (one per week, candidate, roster and classifier) also records the collection window and time, the videos serving the week and how many were cut by the comment page cap (`--max-pages`, 20 pages of 100 by default), missing and capped channels, and the git commit.

**Quota:** a daily run reads two weeks of uploads per channel and the comments posted since Monday on videos about a candidate, typically a few hundred units. A backfill reads five weeks of uploads and pages back through newer comments to reach older weeks, so it costs more.

`trend_history.py update` adds weeks from saved `stance_labels.json` and `videos.json` files without calling the API. Its lines are `dates_only` unless you pass a collection report with `--collection` (`{"channels_missing": [], "channels_capped": [], "truncated": {}}`).

### Data retention

**Decision: each week's aggregates are saved in `history/stance_weekly.jsonl` and removed 4 weeks (28 days) after they were collected. Every stored copy stays within the 30-day limit on stored YouTube API data.**

The YouTube API Services [Developer Policies](https://developers.google.com/youtube/terms/developer-policies) don't grant indefinite storage of aggregates, so the project doesn't assume it:
- **III.E.4** limits stored Non-Authorized Data, which includes public comments and statistics retrieved without user credentials, to 30 calendar days. After that it must be deleted or refreshed.
- **III.E.2** restricts aggregating API Data, and **III.E.4.h** restricts creating new or derived metrics from it. Where such metrics are shown, it requires a clear disclosure that they are not from YouTube. Section L's extra storage and metrics allowances apply only to audited developers with explicit permission, which this project doesn't have.

**How it's enforced:**
- Each line records when its source data was collected (`collection.as_of`).
- Every write removes lines collected 4 weeks (28 days) or more before the current collection (`trend_history.KEEP_DAYS`).
- The workflow artifact holding the file expires after 2 days (`ARTIFACT_DAYS`, `retention-days: 2`), so no stored copy is older than 30 days.
- `history/` is git-ignored, and the workflow can't push, so no copy survives in git history.
- The direction calls (`history/predictions.jsonl`, #34) travel in the same artifact, and each call is removed 4 weeks after it was made.
- The published page embeds the weekly totals and calls, so the Dashboard workflow keeps each published site as a rollback artifact for 2 days only.
- If the daily run stops for more than 2 days, the history expires and the next run starts a new one. Collecting a week again then counts as the refresh the terms allow.

**What this means for trends:** a trend spans about the last four finished weeks plus the current one, not the whole campaign. #33 and #34 should plan their charts and direction calls around that window. Any page that shows these numbers needs the "not from YouTube" disclosure (III.E.4.h). Revisit this decision only after a policy review or explicit permission from YouTube.

## Stance trends and direction calls on the dashboard (#34)

The published dashboard is built **only from stored data**. The Stance trends workflow saves the weekly totals and logged calls before collecting the rolling 30-day outlook. It uploads only the public outlook chart data in a separate two-day artifact. If that refresh fails, the Dashboard workflow can use the latest unexpired outlook without losing weekly history. With no saved outlook, the current site stays online. Run Stance trends before the first deploy with this layout to create the outlook snapshot.

```powershell
python pipeline.py --from-history          # what the Dashboard workflow publishes
python trends.py show                       # this week's calls and the track record, in the terminal
```

The page is in English by default, with French and Simplified Chinese one click away. Its text comes from the shared catalog in `i18n.py`.

**What the "2027 outlook" tab shows in this mode:**
- **Outlook charts:** the 7-, 14- or 30-day YouTube attention ranking and chart, channel coverage, influential videos, comment stance, and poll comparisons when the necessary data is available. The weekly support section below has its own date labels and notes for missing weeks.
- **Commenters per candidate:** the ranking by unique commenters over the last 1, 2 or 4 weeks (the *Period* selector), ending at the latest finished week. A commenter counts once per candidate and week. Only **complete** weeks count. A week in the range that was never collected, had collection gaps (`incomplete`) or is unverified (`dates_only`) is left out and named on the page.
- **Who is going up, who is going down:** each candidate's change in shrunk support share between two **consecutive** complete weeks. It's up or down beyond ±3 points. With fewer than 20 commenters taking a side in either week, the data counts as insufficient. If last week, or the week before, isn't complete, the page says there's no call this week and which week blocks it, and shows the latest consecutive pair. Next to it are small weekly charts per candidate. The current week is shown as provisional, and a week that isn't complete breaks the line.
- **Our calls vs the latest poll:** each Monday, when the week that just ended and the week before are both complete, `trends.py predict` logs that week's up/down/stable calls to `history/predictions.jsonl`. A call counts as public only from the first successful deploy that shows it: the Dashboard workflow records that time (`history/publications.jsonl`) after the deploy succeeds. Each set of calls is checked against the first poll whose fieldwork **starts after the day it went public** (Paris time). Until then the page says the calls go live with this update, and they can't be scored. It's compared with the same polling firm's previous poll with the same candidates, and a move counts beyond ±1 point. Two baselines are scored on the same calls:
  - **stable:** nothing moves;
  - **momentum:** the poll keeps moving the way it last moved.
- **Retrospective check:** the same rule applied to every stored pair of consecutive complete weeks. It's labelled as computed after the fact and kept apart from the live record, because those calls weren't published in advance.
- **"Not from YouTube":** the page says these figures are calculated by the project and are not from YouTube (Developer Policies III.E.4.h).

**The rule is fixed in [TREND_RULE.md](TREND_RULE.md):** thresholds, poll matching and baselines. Changing it means a new rule version, and logged calls keep the version they were made with.

**Storage:** the calls log travels with the weekly totals in the `stance-history` workflow artifact and is never committed. Each call is removed 4 weeks after it was made (see "Data retention"), so the live track record covers the last four weeks of calls.

**Workflows:**
- **Stance trends** merges the latest publication times, collects, runs `trends.py predict`, and saves the artifact.
- A successful run triggers **Dashboard**. It downloads that run's artifact and any newer publication times, builds with `--from-history`, builds the weekly digest from the same summary, and deploys. After a successful deploy, it records when the calls on the page first went public and saves those times as a `call-publications` artifact (2 days) for the next collection. It also runs daily as a fallback, using the latest artifact.
- **The digest** (`digest.py`, #29) reads the summary's explicit `ranking_metric` (`commenters` here) and `ranking_window`, so it labels the ranking as commenters and covers the same weeks as the page. Its artifact lives 2 days, like the other copies of the weekly totals.

Neither workflow pushes to the repository. Publishing doesn't use `YOUTUBE_API_KEY`; only the manual 2022 backtest refresh does.

**Order of operations:** run **Stance trends** by hand once with **weeks = 4**, then let the daily schedule run. The first live call is logged on the first Monday when the week that just ended and the week before are both complete. Until then the page says no call has been logged.

The views-based page (attention from video views, calibration, vote estimate) is still built by `python pipeline.py` with a fresh collection, for local analysis.

## Replaying the trend rule on 2022 (#33)

Before trusting any live call, `trend_backtest.py` tests **the exact rule the dashboard uses** (`TREND_RULE.md`) on the 2022 first-round campaign. The question: does the direction of YouTube support predict the direction of the next poll move?

```powershell
python trend_backtest.py collect --out trend2022-collection.json   # needs YOUTUBE_API_KEY; raw data, keep local
python trend_backtest.py evaluate --collection trend2022-collection.json --out backtests/trend2022.json
```

In CI, run **Actions → Trend backtest 2022 → Run workflow**. It collects France 24, franceinfo and BFMTV by default and keeps only the aggregate report, as a 28-day artifact. The raw videos and comments stay on the runner, and nothing is deployed or pushed.

**How the replay works:**
- **Weeks:** Monday–Sunday weeks from 14 March 2022, the first Monday after 11 March, up to the silence on 9 April. They're built exactly like the live weekly totals (`trend_history.weekly_totals`): videos reach back 7 days, and a week with collection gaps gives no call.
- **Prediction times:** each Monday with two complete weeks before it, which gives **28 March and 4 April 2022**.
  - Only comments published before that Monday count.
  - The cutoff guard from PR #25 also drops comments edited on or after it, since the API only returns their current text.
- **Calls:** the rule's thresholds come only from the block in `TREND_RULE.md` (`trend_rule.py`). Too few commenters taking a side → no call. Those abstentions are counted and never scored.
- **Target:** the rule's own check. It's the first first-round poll whose fieldwork starts after the prediction day, against the same polling firm's previous poll with the same line-up. Polls come from NSPPolls, the source `bloc_polls.py --nsppolls` reads, with publication dates (#17).
  - **Why not the poll average:** the issue suggested comparing poll averages, but the live calls are checked per firm. The replay tests the rule as written, so the two can't diverge.
- **Baselines**, on exactly the same (week, candidate) pairs:
  - **stable:** always no change;
  - **momentum:** the target firm's latest move **already published** at the prediction time, meaning published on an earlier day, since a date alone can't show a poll was out by midnight. A pair without one counts as a miss.
- **Report** (`backtests/trend2022.json`, aggregates only): hit rates, confusion matrices (up / stable / down) and the abstention rate, each next to both baselines. It adds a bootstrap over prediction weeks, because one week's calls for different candidates are correlated.

**Result: not run yet.** The 2022 comments need the production API key, so the first result will come from the workflow above. This section will then report it as it is, including if the rule doesn't beat "stable" or momentum.

**What to expect from it:** two prediction weeks, about a dozen candidates each, and many abstentions are a very small sample. The bootstrap over two weeks can only say whether a difference is visible at all. A hit rate from this replay is a sanity check, not evidence that the rule works.

## Exploratory YouTube score (attention × support)

With `--stance`, the dashboard adds an exploratory **attention × support** score. With `--polls`, it also adds a table of reference polls. `pipeline.py --stance` does both.

    score ∝ attention^α × (support among commenters ÷ average commenter support)^β

- **Shrunk support.** Each candidate's support is pulled toward the average with 20 pseudo-commenters (`--estimate-prior-strength`), so one supportive comment barely moves the score. Candidates without stance data get no adjustment and show as pale bars.
- **The whole poll field.** Every polled candidate is scored, including those no video mentions. Those get a score of 0, are listed under `missing_youtube`, and count in every error, so an unmatched frontrunner can't drop out of the comparison. When any polled candidate is missing, no verdict is given (`incomplete_field`).
- **Calibration.** α and β are fitted on the poll average, over the whole poll field, when at least 4 polled candidates have YouTube data. Otherwise α = β = 1 and the score is labelled uncalibrated.
- **A diagnostic, not a forecast test.** The dashboard reports a leave-one-out error: each candidate predicted from parameters fitted on the others. It gives the same for attention only (β = 0) and for equal shares. The held-out candidate comes from the same jointly normalised poll average, so the other candidates already imply its share. That makes it a *within-poll diagnostic*, and it tests no future poll. Forecast value needs a later comparable poll, or the time-correct historical replay in #12.
- **No data, no score.** With no YouTube attention at all, the card shows an insufficient-data state instead of numbers. With fewer than 3 polled candidates covered by YouTube, the older attention-vs-poll calibration is skipped and marked unavailable (`poll_calibration` in the summary); the published poll rows are still shown.
- **Interval.** An approximate 90% interval from 2,000 draws: attention from the ranker's interval, support from its Beta posterior.
- **Scale.** Scores are compared with polls on the polls' own scale, renormalised within the poll field.

**Reference polls.** The dashboard lists the three most recent polls from established institutes (Ifop, Ipsos, Elabe, Odoxa, Harris Interactive, OpinionWay, BVA, Kantar/Verian, Viavoice), one per institute. Each comes with its fieldwork date, sample size and notice link, alongside the weighted average and the exploratory score. `polls.py` now stores each poll's figures in `_polls[].shares`.

This is an exploratory score of YouTube signals, not a forecast. Read it next to the polls, not instead of them.

## Interface prototype

Open `CS221-Election-Signals-Prototype.html` in a browser to see the 2022 comparison workflow. The prototype labels simulated social-media counts and cites its official vote totals.
