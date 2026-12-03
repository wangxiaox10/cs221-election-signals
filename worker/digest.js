// Weekly digest sending (#30). Subscriber addresses never leave Cloudflare: the workflow uploads the
// edition built by digest.py (#29), and this Worker sends it.
//
//   POST /api/admin/editions   Bearer DIGEST_ADMIN_TOKEN. {edition_id, mode, subjects, html, text},
//                              one entry per language. mode "all" stores the edition and queues it
//                              (a repeat upload of the same edition_id is a no-op); mode "test" sends
//                              it right away to DIGEST_TEST_RECIPIENT only, in every language, and
//                              stores nothing.
//   POST /api/webhooks/resend  Resend (Svix-signed, RESEND_WEBHOOK_SECRET): a hard bounce or a
//                              complaint unsubscribes the address.
//   sendPending()              run by the Cron Trigger every few minutes: sends the next batch.
//
// Exactly once: before each e-mail the sender claims (edition_id, subscriber_id) in `sends` with a
// conditional insert; only the run that wins the claim sends. A claim left "sending" by a crashed
// run is retried after SEND.staleClaimMs with the same Resend Idempotency-Key, so the provider drops
// the duplicate. Provider errors are retried with backoff, up to SEND.maxAttempts.
//
// Switches: DIGEST_SEND_ENABLED must be "true" for mode "all" and for the sender to run (test mode
// works without it). No edition is accepted or sent during a blackout, or once the second round's
// result is out (the final round's close, 2 May 2027 20:00 Paris) or project_end has passed.
import config from "../site/config.json" with { type: "json" };
import { finalRoundClose, signupState } from "./calendar.js";

// Whether digests may be accepted and sent at `now`: closed during a blackout, and for good once the
// final round has closed (no post-election digest, even if project_end is later) or project_end passed.
export function digestState(now, cfg = config) {
  const close = finalRoundClose(cfg);
  if (now >= close) return { open: false, reason: "ended", end: close.toISOString() };
  return signupState(now, cfg);
}
import { escHtml, hmac, iso, json, normEmail, sha256 } from "./signup.js";
import { unsubscribeHeaders, unsubscribeToken, unsubscribeUrl } from "./unsubscribe.js";

export const SEND = {
  batch: 40,                        // e-mails per run (Workers subrequest limits); DIGEST_BATCH overrides
  maxAttempts: 5,
  staleClaimMs: 15 * 60 * 1000,
  // Resend remembers an Idempotency-Key for 24 hours; retries stop an hour before that, so a retry
  // can never be delivered as a second copy. What's still unresolved then is reported, not retried.
  retryWindowMs: 23 * 3600 * 1000,
  // An edition id is its data's snapshot day: since #34 the end of the latest finished week, so it
  // stays the same all week and each id is sent once. One older than this is a stale week (e.g. the
  // collection stopped) and is refused rather than sent late.
  maxEditionAgeDays: 6,
  backoffMs: 10 * 60 * 1000,        // doubles per attempt
  maxBackoffMs: 6 * 3600 * 1000,
};
const LANGS = ["en", "fr", "zh-CN"];
const ID_RX = /^\d{4}-\d{2}-\d{2}$/;
const MAX_UPLOAD = 2_000_000;
const PLACEHOLDERS = ["{{UNSUBSCRIBE_URL}}", "{{PRIVACY_URL}}"];

export class ProviderError extends Error {
  constructor(status) { super(`provider status ${status}`); this.status = status; }
  get permanent() { return this.status >= 400 && this.status < 500 && this.status !== 429; }
}

async function sameSecret(a, b) {
  const [x, y] = await Promise.all([sha256(String(a)), sha256(String(b))]);
  let d = 0;
  for (let i = 0; i < x.length; i++) d |= x.charCodeAt(i) ^ y.charCodeAt(i);
  return d === 0;
}

const enabled = (env) => env.DIGEST_SEND_ENABLED === "true";
const closedCode = (state) => (state.reason === "ended" ? "closed_ended" : "closed_blackout");

// ---------------------------------------------------------------------------------- e-mail
async function deliver(env, deps, msg, idempotencyKey) {
  const headers = { Authorization: `Bearer ${env.RESEND_API_KEY}`, "Content-Type": "application/json" };
  if (idempotencyKey) headers["Idempotency-Key"] = idempotencyKey;
  const r = await deps.fetch("https://api.resend.com/emails", { method: "POST", headers, body: JSON.stringify(msg) });
  if (!r.ok) throw new ProviderError(r.status);
}

// The edition in `lang`, with this recipient's unsubscribe and privacy links filled in.
export async function personalise(env, content, sub, langWanted) {
  const lang = content.html[langWanted] ? langWanted : "en";
  const origin = config.public_url.replace(/\/$/, "");
  const unsub = sub ? unsubscribeUrl(origin, await unsubscribeToken(env.UNSUBSCRIBE_SECRET, sub), lang)
    : `${origin}/privacy#${lang}`;                     // test sends: no subscription to end
  const privacy = `${origin}/privacy#${lang}`;
  const fill = (s, esc) => s.split(PLACEHOLDERS[0]).join(esc(unsub)).split(PLACEHOLDERS[1]).join(esc(privacy));
  return { lang, unsub, subject: content.subjects[lang], html: fill(content.html[lang], escHtml),
    text: fill(content.text[lang], (x) => x) };
}

function message(env, to, p, subjectPrefix = "") {
  const msg = { from: env.DIGEST_FROM, to: [to], subject: subjectPrefix + p.subject, html: p.html, text: p.text,
    headers: unsubscribeHeaders(p.unsub) };
  if (env.DIGEST_REPLY_TO) msg.reply_to = env.DIGEST_REPLY_TO;
  return msg;
}

// ------------------------------------------------------------------------------ admin upload
function validEdition(b) {
  if (!b || typeof b !== "object" || !ID_RX.test(String(b.edition_id || ""))) return false;
  if (!["all", "test"].includes(b.mode)) return false;
  for (const lang of LANGS) {
    for (const part of ["subjects", "html", "text"]) {
      const v = b[part] && b[part][lang];
      if (typeof v !== "string" || !v.trim()) return false;
    }
    if (!PLACEHOLDERS.every((ph) => b.html[lang].includes(ph) && b.text[lang].includes(ph))) return false;
  }
  return true;
}

export async function handleAdmin(request, env, deps, now) {
  if (request.method !== "POST") return json(405, { ok: false, code: "method_not_allowed" }, { Allow: "POST" });
  const token = env.DIGEST_ADMIN_TOKEN;
  if (!token || token.length < 32) {
    console.error("admin: DIGEST_ADMIN_TOKEN missing or too short");
    return json(503, { ok: false, code: "not_configured" });
  }
  const auth = request.headers.get("Authorization") || "";
  if (!auth.startsWith("Bearer ") || !(await sameSecret(auth.slice(7), token))) {
    return json(401, { ok: false, code: "unauthorized" }, { "WWW-Authenticate": "Bearer" });
  }
  const raw = await request.text();
  if (raw.length > MAX_UPLOAD) return json(413, { ok: false, code: "too_large" });
  let body;
  try { body = JSON.parse(raw); } catch { body = null; }
  if (!validEdition(body)) return json(400, { ok: false, code: "invalid_edition" });
  const state = digestState(now);
  if (!state.open) return json(state.reason === "ended" ? 410 : 409, { ok: false, code: closedCode(state) });
  if (!env.DB || !env.RESEND_API_KEY || !env.DIGEST_FROM || !env.UNSUBSCRIBE_SECRET) {
    console.error("admin: missing binding or secret");
    return json(500, { ok: false, code: "server" });
  }
  const content = { subjects: {}, html: {}, text: {} };
  for (const lang of LANGS) for (const k of Object.keys(content)) content[k][lang] = body[k][lang];

  if (body.mode === "test") {
    const to = String(env.DIGEST_TEST_RECIPIENT || "").split(",").map(normEmail).filter(Boolean);
    if (!to.length) return json(400, { ok: false, code: "no_test_recipient" });
    let sent = 0;
    for (const addr of to) {
      for (const lang of LANGS) {
        const p = await personalise(env, content, null, lang);
        await deliver(env, deps, message(env, addr, p, `[TEST ${lang}] `));
        sent++;
      }
    }
    return json(200, { ok: true, code: "test_sent", edition_id: body.edition_id, sent });
  }
  if (!enabled(env)) return json(403, { ok: false, code: "sending_disabled" });
  const today = new Intl.DateTimeFormat("en-CA", { timeZone: config.timezone }).format(now);   // YYYY-MM-DD, Paris
  const ageDays = (Date.parse(`${today}T00:00:00Z`) - Date.parse(`${body.edition_id}T00:00:00Z`)) / (24 * 3600 * 1000);
  if (ageDays > SEND.maxEditionAgeDays) return json(409, { ok: false, code: "stale_edition", edition_id: body.edition_id });
  const row = await env.DB.prepare(
    "INSERT INTO editions (edition_id, content, status, created_at) VALUES (?1, ?2, 'queued', ?3) ON CONFLICT(edition_id) DO NOTHING RETURNING edition_id",
  ).bind(body.edition_id, JSON.stringify(content), iso(now)).first();
  if (!row) return json(200, { ok: true, code: "exists", edition_id: body.edition_id });
  if (deps.waitUntil) deps.waitUntil(sendPending(env, deps, now).catch((e) => console.error(`send: ${e.name}`)));
  return json(202, { ok: true, code: "queued", edition_id: body.edition_id });
}

// ---------------------------------------------------------------------------------- sending
const backoff = (attempts) => Math.min(SEND.backoffMs * 2 ** (attempts - 1), SEND.maxBackoffMs);

async function counts(db, editionId) {
  const { results } = await db.prepare("SELECT status, COUNT(*) AS n FROM sends WHERE edition_id = ?1 GROUP BY status")
    .bind(editionId).all();
  return Object.fromEntries(results.map((r) => [r.status, r.n]));
}

async function report(env, deps, editionId, c) {
  const line = `digest ${editionId}: sent ${c.sent || 0}, failed ${c.failed || 0}, uncertain ${c.uncertain || 0}`;
  console.log(line);                                              // counts only
  const to = normEmail(env.DIGEST_REPORT_TO || env.DIGEST_REPLY_TO || "");
  if (!to) return;
  try {
    await deliver(env, deps, { from: env.DIGEST_FROM, to: [to], subject: line,
      text: `${line}\n\nFailures are permanent provider errors or ${SEND.maxAttempts} failed attempts. ` +
        "Uncertain deliveries may or may not have arrived: their last attempt crashed or got no clear answer, " +
        "and retrying after Resend's 24-hour idempotency window could send a second copy, so they were not retried. " +
        "Details: npx wrangler d1 execute DB --remote --env production --command " +
        `"SELECT status, error, COUNT(*) FROM sends WHERE edition_id = '${editionId}' GROUP BY status, error"\n` }, null);
  } catch (e) {
    console.error(`digest report not sent (${e.message})`);
  }
}

// Sends the next batch of every queued edition. Returns counts for this run only.
export async function sendPending(env, deps, now, opts = {}) {
  deps = { fetch: (...a) => fetch(...a), ...deps };
  const stats = { sent: 0, retry: 0, failed: 0, uncertain: 0, cancelled: [], done: [] };
  if (!env.DB) return stats;
  let budget = opts.batch ?? (Number(env.DIGEST_BATCH) || SEND.batch);
  const { results: editions } = await env.DB.prepare(
    "SELECT edition_id, content, created_at FROM editions WHERE status IN ('queued', 'sending') ORDER BY edition_id",
  ).all();
  for (const ed of editions) {
    const state = digestState(now);
    if (!state.open) {
      await env.DB.prepare("UPDATE editions SET status = 'cancelled', finished_at = ?2, note = ?3 WHERE edition_id = ?1 AND status IN ('queued', 'sending')")
        .bind(ed.edition_id, iso(now), closedCode(state)).run();
      stats.cancelled.push(ed.edition_id);
      continue;
    }
    if (!enabled(env)) break;                                     // switch off: stays queued
    await env.DB.prepare("UPDATE editions SET status = 'sending' WHERE edition_id = ?1 AND status = 'queued'").bind(ed.edition_id).run();
    const content = JSON.parse(ed.content);
    const stale = iso(new Date(now.getTime() - SEND.staleClaimMs));
    const window = iso(new Date(now.getTime() - SEND.retryWindowMs));   // first attempts before this: no retry
    // Past the retry window: a stale claim or a retry after an unclear answer may have been delivered
    // (uncertain); one only rate-limited (429) was refused outright (failed). Never retried again.
    const closed = await env.DB.prepare(
      `UPDATE sends SET status = CASE WHEN status = 'retry' AND error = '429' THEN 'failed' ELSE 'uncertain' END,
         error = COALESCE(error, 'crashed'), next_attempt_at = NULL
       WHERE edition_id = ?1 AND first_attempt_at <= ?2
         AND (status = 'retry' OR (status = 'sending' AND claimed_at <= ?3))
       RETURNING status`,
    ).bind(ed.edition_id, window, stale).all();
    for (const r of closed.results || []) stats[r.status]++;
    while (budget > 0) {
      const { results: due } = await env.DB.prepare(
        `SELECT s.id, s.email, s.lang, s.created_at FROM subscribers s
         LEFT JOIN sends x ON x.edition_id = ?1 AND x.subscriber_id = s.id
         WHERE s.status = 'confirmed' AND s.confirmed_at <= ?2
           AND (x.subscriber_id IS NULL OR (x.first_attempt_at > ?6 AND
                ((x.status = 'retry' AND x.next_attempt_at <= ?3) OR (x.status = 'sending' AND x.claimed_at <= ?4))))
         ORDER BY s.id LIMIT ?5`,
      ).bind(ed.edition_id, ed.created_at, iso(now), stale, budget, window).all();
      if (!due.length) break;
      let claimed = 0;
      for (const sub of due) {
        if (budget <= 0) break;
        // One atomic claim. It re-checks, at claim time, that the same subscription (id and created_at)
        // is still confirmed and was confirmed before the upload, so someone who unsubscribed (or
        // unsubscribed and signed up again) after the batch was selected is never mailed. A retry is
        // only claimed within the retry window of the key's first use.
        const claim = await env.DB.prepare(
          `INSERT INTO sends (edition_id, subscriber_id, status, attempts, first_attempt_at, claimed_at)
           SELECT ?1, s.id, 'sending', 1, ?3, ?3 FROM subscribers s
           WHERE s.id = ?2 AND s.created_at = ?5 AND s.status = 'confirmed' AND s.confirmed_at <= ?6
           ON CONFLICT(edition_id, subscriber_id) DO UPDATE SET status = 'sending', attempts = sends.attempts + 1,
             claimed_at = excluded.claimed_at
           WHERE sends.first_attempt_at > ?7 AND
             ((sends.status = 'retry' AND sends.next_attempt_at <= ?3) OR (sends.status = 'sending' AND sends.claimed_at <= ?4))
           RETURNING attempts`,
        ).bind(ed.edition_id, sub.id, iso(now), stale, sub.created_at, ed.created_at, window).first();
        if (!claim) continue;                                     // another run has it, or it's done
        claimed++;
        budget--;
        try {
          const p = await personalise(env, content, sub, sub.lang);
          await deliver(env, deps, message(env, sub.email, p), `digest/${ed.edition_id}/${sub.id}`);
          await env.DB.prepare("UPDATE sends SET status = 'sent', sent_at = ?3, error = NULL WHERE edition_id = ?1 AND subscriber_id = ?2")
            .bind(ed.edition_id, sub.id, iso(now)).run();
          stats.sent++;
        } catch (e) {
          if (!(e instanceof ProviderError) && e.name !== "TypeError") throw e;   // a crash: the claim goes stale
          const code = e instanceof ProviderError ? String(e.status) : "network";
          const final = (e instanceof ProviderError && e.permanent) || claim.attempts >= SEND.maxAttempts;
          await env.DB.prepare(
            "UPDATE sends SET status = ?3, error = ?4, next_attempt_at = ?5 WHERE edition_id = ?1 AND subscriber_id = ?2",
          ).bind(ed.edition_id, sub.id, final ? "failed" : "retry", code,
            final ? null : iso(new Date(now.getTime() + backoff(claim.attempts)))).run();
          stats[final ? "failed" : "retry"]++;
        }
      }
      if (!claimed) break;                                        // all taken by an overlapping run
    }
    // done when every subscriber it is for has a final outcome
    const left = await env.DB.prepare(
      `SELECT COUNT(*) AS n FROM subscribers s LEFT JOIN sends x ON x.edition_id = ?1 AND x.subscriber_id = s.id
       WHERE s.status = 'confirmed' AND s.confirmed_at <= ?2 AND (x.status IS NULL OR x.status IN ('sending', 'retry'))`,
    ).bind(ed.edition_id, ed.created_at).first();
    if (left.n === 0) {
      const fin = await env.DB.prepare(
        "UPDATE editions SET status = 'done', finished_at = ?2 WHERE edition_id = ?1 AND status = 'sending' RETURNING edition_id",
      ).bind(ed.edition_id, iso(now)).first();
      if (fin) {
        stats.done.push(ed.edition_id);
        await report(env, deps, ed.edition_id, await counts(env.DB, ed.edition_id));
      }
    }
  }
  return stats;
}

// ---------------------------------------------------------------------- bounces, complaints
function b64decode(s) {
  return Uint8Array.from(atob(s), (c) => c.charCodeAt(0));
}

// Svix signature (what Resend webhooks use): base64 HMAC-SHA256 of "id.timestamp.body".
export async function svixSignature(secret, id, timestamp, body) {
  const key = await crypto.subtle.importKey("raw", b64decode(secret.replace(/^whsec_/, "")),
    { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(`${id}.${timestamp}.${body}`));
  return btoa(String.fromCharCode(...new Uint8Array(sig)));
}

export async function handleWebhook(request, env, now) {
  if (request.method !== "POST") return json(405, { ok: false, code: "method_not_allowed" }, { Allow: "POST" });
  if (!env.RESEND_WEBHOOK_SECRET || !env.DB || !env.SUBSCRIBER_HASH_KEY) {
    console.error("webhook: missing binding or secret");
    return json(503, { ok: false, code: "not_configured" });
  }
  const id = request.headers.get("svix-id"), ts = request.headers.get("svix-timestamp");
  const sigs = (request.headers.get("svix-signature") || "").split(" ").map((s) => s.split(",")[1]).filter(Boolean);
  const body = await request.text();
  if (!id || !ts || !sigs.length || Math.abs(now.getTime() / 1000 - Number(ts)) > 300) {
    return json(401, { ok: false, code: "unauthorized" });
  }
  const expected = await svixSignature(env.RESEND_WEBHOOK_SECRET, id, ts, body);
  if (!(await Promise.all(sigs.map((s) => sameSecret(s, expected)))).some(Boolean)) {
    return json(401, { ok: false, code: "unauthorized" });
  }
  let event;
  try { event = JSON.parse(body); } catch { return json(400, { ok: false, code: "invalid" }); }
  const type = event && event.type;
  const transient = String(event?.data?.bounce?.type || "").toLowerCase() === "transient";
  if (!(type === "email.complained" || (type === "email.bounced" && !transient))) {
    return json(200, { ok: true, code: "ignored" });
  }
  let changed = 0;
  for (const addr of [].concat(event.data?.to || []).map(normEmail).filter(Boolean)) {
    const hash = await hmac(env.SUBSCRIBER_HASH_KEY, `email:${addr}`);
    const r = await env.DB.prepare(
      `UPDATE subscribers SET status = 'unsubscribed', email = '', unsubscribed_at = ?2, confirmed_at = NULL,
         confirm_token_hash = NULL, confirm_expires_at = NULL, confirm_sent_at = NULL
       WHERE email_hash = ?1 AND status != 'unsubscribed'`,
    ).bind(hash, iso(now)).run();
    changed += r.meta?.changes ?? 0;
  }
  console.log(`webhook ${type}: ${changed} unsubscribed`);
  return json(200, { ok: true, code: "unsubscribed", count: changed });
}
