// Digest unsubscribe, deletion and purge (#28).
//
//   GET  /api/unsubscribe?t=…   page with an "Unsubscribe me" button (link scanners only GET)
//   POST /api/unsubscribe?t=…   unsubscribes: the button, or RFC 8058 one-click from the mail client
//                               (body "List-Unsubscribe=One-Click"); idempotent
//   scheduled (Cron Trigger)    deletes unconfirmed rows a week after their link expired, and every
//                               subscriber row once project_end + digest.purge_days_after_end passes
//
// Token: "<id>.<hex HMAC-SHA256(UNSUBSCRIBE_SECRET, 'unsub:v1:<id>:<created_at>')>". created_at is
// reset when an unsubscribed address signs up again, so links from the old subscription stop working.
// Unsubscribing deletes the address: only email_hash, status and dates stay, until the purge.
// A valid link keeps working for as long as its row exists, including the hours between the purge
// date and the first scheduled purge after it; "already deleted" (410) is only said once the row is
// gone and the purge date has passed.
import config from "../site/config.json" with { type: "json" };
import { projectEnd } from "./calendar.js";
import { escHtml, hmac, iso, json, normLang, page, readForm, t } from "./signup.js";

const DAY = 24 * 3600 * 1000;
const TOKEN_RX = /^(\d{1,15})\.([0-9a-f]{64})$/;

export function purgeDate(cfg = config) {
  return new Date(projectEnd(cfg).getTime() + (cfg.digest?.purge_days_after_end ?? 30) * DAY);
}

export async function unsubscribeToken(secret, row) {
  return `${row.id}.${await hmac(secret, `unsub:v1:${row.id}:${row.created_at}`)}`;
}

export function unsubscribeUrl(origin, token, lang) {
  return `${origin}/api/unsubscribe?t=${token}&lang=${encodeURIComponent(lang || "en")}`;
}

// Headers every digest carries (RFC 2369 / RFC 8058), for the sender (#30).
export function unsubscribeHeaders(url) {
  return { "List-Unsubscribe": `<${url}>`, "List-Unsubscribe-Post": "List-Unsubscribe=One-Click" };
}

function sameHex(a, b) {
  if (a.length !== b.length) return false;
  let d = 0;
  for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return d === 0;
}

// The subscriber row a token belongs to, or null (malformed, unknown id, or bad signature).
async function verify(db, secret, token) {
  const m = TOKEN_RX.exec(String(token || ""));
  if (!m) return null;
  const row = await db.prepare("SELECT id, status, created_at, lang FROM subscribers WHERE id = ?1").bind(Number(m[1])).first();
  if (!row) return null;
  const expected = (await unsubscribeToken(secret, row)).split(".")[1];
  return sameHex(expected, m[2]) ? row : null;
}

export async function handleUnsubscribe(request, env, now) {
  const url = new URL(request.url);
  if (request.method !== "GET" && request.method !== "POST") {
    return json(405, { ok: false, code: "method_not_allowed" }, { Allow: "GET, POST" });
  }
  let token = url.searchParams.get("t"), lang = normLang(url.searchParams.get("lang"));
  let oneClick = false;
  if (request.method === "POST") {
    // No Origin check: mail providers send one-click POSTs from their own servers, and the signed
    // token is the authorisation.
    const form = (await readForm(request)) || {};
    oneClick = form["List-Unsubscribe"] === "One-Click";
    token = token || form.t;
    lang = normLang(form.lang || url.searchParams.get("lang"));
  }
  const done = (status, title, body) => oneClick
    ? new Response(status === 200 ? "unsubscribed\n" : "not found\n", {
      status, headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" } })
    : page(status, lang, t(title, lang), `<p>${escHtml(t(body, lang))}</p>`);

  if (!env.DB || !env.UNSUBSCRIBE_SECRET) {
    console.error("unsubscribe: missing binding or secret");
    return done(500, "page.unsub_title", "form.err_server");
  }
  const row = await verify(env.DB, env.UNSUBSCRIBE_SECRET, token);
  if (!row) {
    // "already deleted" only once the final purge has actually run (it deletes every row at once);
    // before that, an unknown token is just invalid
    const purged = now >= purgeDate() && !(await env.DB.prepare("SELECT 1 FROM subscribers LIMIT 1").first());
    return purged ? done(410, "page.unsub_title", "page.unsub_expired_body")
                  : done(400, "page.invalid_title", "page.unsub_invalid_body");
  }
  if (!url.searchParams.get("lang") && row.lang) lang = normLang(row.lang);

  if (row.status === "unsubscribed") return done(200, "page.unsubscribed_title", "page.unsubscribed_body");
  if (request.method === "GET") {
    return page(200, lang, t("page.unsub_title", lang), `<p>${escHtml(t("page.unsub_body", lang))}</p>
<form method="post" action="/api/unsubscribe"><input type="hidden" name="t" value="${escHtml(token)}">
<input type="hidden" name="lang" value="${lang}">
<button type="submit" style="font:inherit;padding:.6rem 1.2rem;border-radius:6px">${escHtml(t("page.unsub_button", lang))}</button></form>`);
  }
  // Conditional on the same subscription (created_at): a re-signup in between is left alone.
  await env.DB.prepare(
    `UPDATE subscribers SET status = 'unsubscribed', email = '', unsubscribed_at = ?1, confirmed_at = NULL,
       confirm_token_hash = NULL, confirm_expires_at = NULL, confirm_sent_at = NULL
     WHERE id = ?2 AND created_at = ?3 AND status != 'unsubscribed'`,
  ).bind(iso(now), row.id, row.created_at).run();
  return done(200, "page.unsubscribed_title", "page.unsubscribed_body");
}

// Daily clean-up. Returns counts only (never addresses), for the log.
export async function purge(env, now, cfg = config) {
  if (!env.DB) return { skipped: "no D1 binding" };
  if (now >= purgeDate(cfg)) {
    const counts = {};
    // every table holding subscriber-derived data; later migrations add theirs here
    for (const table of ["sends", "editions", "subscribers", "rate_limits"]) {
      const r = await env.DB.prepare(`DELETE FROM ${table}`).run();
      counts[table] = r.meta?.changes ?? 0;
    }
    return { final: true, deleted: counts };
  }
  const days = cfg.digest?.purge_unconfirmed_after_days ?? 7;
  const r = await env.DB.prepare(
    "DELETE FROM subscribers WHERE status = 'pending' AND confirm_expires_at IS NOT NULL AND confirm_expires_at < ?1",
  ).bind(iso(new Date(now.getTime() - days * DAY))).run();
  const rl = await env.DB.prepare("DELETE FROM rate_limits WHERE window_start < ?1").bind(iso(new Date(now.getTime() - DAY))).run();
  return { final: false, deleted: { unconfirmed: r.meta?.changes ?? 0, rate_limits: rl.meta?.changes ?? 0 } };
}
