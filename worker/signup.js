// Digest signup API for the election dashboard Worker (#27). Entry point: worker/index.js.
//
// Static files in ./site/public are served by the assets layer. This script runs first only for
// /api/* (wrangler.jsonc run_worker_first) and hands anything else back to env.ASSETS:
//
//   GET  /api/subscribe            signup status for the form: {open, reason?, enabled}
//   POST /api/subscribe            email, lang (en | fr | zh-CN): double opt-in signup
//   GET  /api/confirm?token=…      page with a "confirm" button (link scanners only GET)
//   POST /api/confirm              token: pending → confirmed
//   GET|POST /api/unsubscribe      ./unsubscribe.js (#28)
//   POST /api/admin/editions       ./digest.js (#30), bearer DIGEST_ADMIN_TOKEN
//   POST /api/webhooks/resend      ./digest.js (#30), Svix-signed
//
// Bindings and settings (README "Weekly digest signup"):
//   DB                    D1 database (migrations/)
//   ASSETS                static assets
//   SIGNUP_ENABLED        "true" opens signup to everyone; anything else keeps it closed
//   RESEND_API_KEY        secret: Resend API key
//   DIGEST_FROM           secret: sender, e.g. "Election digest <digest@your-domain>"
//   DIGEST_REPLY_TO       secret, optional: monitored mailbox for replies (privacy requests)
//   SUBSCRIBER_HASH_KEY   secret: key for the address and IP hashes (32+ random bytes)
//   SIGNUP_TEST_ADDRESSES secret, optional: comma-separated addresses allowed while closed
//   UNSUBSCRIBE_SECRET    secret: key for unsubscribe links (./unsubscribe.js, #28)
//
// Addresses never reach logs: errors are logged as codes only.
import config from "../site/config.json" with { type: "json" };
import copy from "../site/signup_copy.json" with { type: "json" };
import { signupState } from "./calendar.js";
import { handleUnsubscribe } from "./unsubscribe.js";
import { handleAdmin, handleWebhook } from "./digest.js";

export const TOKEN_TTL_MS = 48 * 3600 * 1000;
export const RESEND_AFTER_MS = 3600 * 1000;
export const LIMITS = {
  ip: { max: 10, windowMs: 3600 * 1000 },          // signups from one IP per hour
  email: { max: 5, windowMs: 24 * 3600 * 1000 },   // attempts for one address per day
};
const LANGS = Object.keys(copy.languages);
const MAX_BODY = 4096;
const EMAIL_RX = /^[^\s@"<>()[\]\\,;:]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\.[A-Za-z]{2,63}$/;

// ------------------------------------------------------------------------------------ helpers
export function t(key, lang, vars = {}) {
  const m = copy.messages[key];
  const s = (m && (m[lang] || m.en)) || key;
  return s.replace(/\{(\w+)\}/g, (_, k) => (k in vars ? String(vars[k]) : `{${k}}`));
}

export const normLang = (v) => {
  const s = String(v || "").trim();
  return LANGS.find((l) => l.toLowerCase() === s.toLowerCase()) || "en";   // site default (#38)
};

export function normEmail(v) {
  const s = String(v || "").trim().toLowerCase();
  return s.length <= 254 && EMAIL_RX.test(s) && s.split("@")[0].length <= 64 ? s : null;
}

export function fmtDate(iso, lang, withTime = false) {
  const opts = { timeZone: config.timezone, day: "numeric", month: "long", year: "numeric" };
  if (withTime) Object.assign(opts, { hour: "2-digit", minute: "2-digit" });
  return new Intl.DateTimeFormat(copy.languages[lang].date_locale, opts).format(new Date(iso));
}

const hex = (buf) => [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");

export async function hmac(key, msg) {
  const k = await crypto.subtle.importKey("raw", new TextEncoder().encode(key), { name: "HMAC", hash: "SHA-256" },
    false, ["sign"]);
  return hex(await crypto.subtle.sign("HMAC", k, new TextEncoder().encode(msg)));
}

export async function sha256(msg) {
  return hex(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(msg)));
}

function newToken() {
  const b = crypto.getRandomValues(new Uint8Array(32));
  return btoa(String.fromCharCode(...b)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

const testAddresses = (env) => String(env.SIGNUP_TEST_ADDRESSES || "").split(",").map(normEmail).filter(Boolean);
export const iso = (d) => d.toISOString();

const SECURITY = {
  "Cache-Control": "no-store",
  "Referrer-Policy": "no-referrer",          // the confirm URL carries a token
  "X-Content-Type-Options": "nosniff",
};

export function json(status, body, extra = {}) {
  return new Response(JSON.stringify(body), {
    status, headers: { "Content-Type": "application/json; charset=utf-8", ...SECURITY, ...extra },
  });
}

export const escHtml = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

export function page(status, lang, title, body, extra = {}) {
  const html = `<!doctype html><html lang="${lang}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>${escHtml(title)}</title>
<style>
  :root{color-scheme:light;--bg:#f9f9f9;--card:#fff;--text:#191919;--muted:#525252;
    --line:#dedede;--accent:#155bb5;--on-accent:#fff}
  @media(prefers-color-scheme:dark){
    :root{color-scheme:dark;--bg:#0b0b0b;--card:#191919;--text:#efefef;--muted:#bbb;
      --line:#383838;--accent:#8dbdff;--on-accent:#102347}
  }
  *{box-sizing:border-box}
  body{margin:0;padding:clamp(1rem,6vw,4rem) 1rem;background:var(--bg);color:var(--text);
    font:1rem/1.6 system-ui,sans-serif}
  main{max-width:34rem;margin:auto;padding:clamp(1.25rem,5vw,2.5rem);background:var(--card);
    border:1px solid var(--line);border-radius:1rem}
  h1{margin:0 0 .75rem;font-size:clamp(1.5rem,5vw,2rem);line-height:1.2}
  p{margin:0 0 1rem;color:var(--muted)}
  form{margin:1.25rem 0 0}
  button{font:inherit;font-weight:600;min-height:44px;padding:.65rem 1rem;border:0;border-radius:.5rem;
    background:var(--accent);color:var(--on-accent);cursor:pointer}
  a{color:var(--accent);text-underline-offset:.2em}
  :focus-visible{outline:2px solid var(--accent);outline-offset:3px}
  footer{margin-top:1.5rem;padding-top:1rem;border-top:1px solid var(--line)}
</style></head>
<body><main><h1>${escHtml(title)}</h1>${body}
<footer><a href="/?lang=${lang}">${escHtml(t("page.back", lang))}</a></footer></main></body></html>`;
  return new Response(html, {
    status, headers: {
      "Content-Type": "text/html; charset=utf-8", ...SECURITY,
      "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
      ...extra,
    },
  });
}

// Message for a form result code, with the calendar details filled in.
function resultText(code, lang, state) {
  const end = fmtDate(state.end, lang);
  if (code === "check_inbox") return t("form.ok", lang, { hours: TOKEN_TTL_MS / 3600000 });
  if (code === "closed_blackout") return t("form.err_closed_blackout", lang, { round: state.round, until: fmtDate(state.until, lang, true) });
  if (code === "closed_ended") return t("form.err_closed_ended", lang, { end });
  return t(`form.err_${code}`, lang);
}

// ----------------------------------------------------------------------------------- D1 access
// One fixed-window counter per key; returns the count including this attempt.
async function hit(db, key, now, windowMs) {
  const row = await db.prepare(
    `INSERT INTO rate_limits (key, window_start, count) VALUES (?1, ?2, 1)
     ON CONFLICT(key) DO UPDATE SET
       count = CASE WHEN window_start <= ?3 THEN 1 ELSE count + 1 END,
       window_start = CASE WHEN window_start <= ?3 THEN ?2 ELSE window_start END
     RETURNING count, window_start`,
  ).bind(key, iso(now), iso(new Date(now - windowMs))).first();
  return row;
}

// ------------------------------------------------------------------------------------- e-mail
async function sendConfirmation(env, deps, { to, lang, link, site, end }) {
  const body = t("email.body", lang, { site, end, link, hours: TOKEN_TTL_MS / 3600000 });
  const html = `<div style="font-family:system-ui,sans-serif;line-height:1.5">${body.split("\n\n").map((p) =>
    `<p>${escHtml(p).replace(escHtml(link), `<a href="${escHtml(link)}">${escHtml(link)}</a>`).replace(/\n/g, "<br>")}</p>`).join("")}</div>`;
  const msg = { from: env.DIGEST_FROM, to: [to], subject: t("email.subject", lang), text: body, html };
  if (env.DIGEST_REPLY_TO) msg.reply_to = env.DIGEST_REPLY_TO;
  const r = await deps.fetch("https://api.resend.com/emails", {
    method: "POST",
    headers: { Authorization: `Bearer ${env.RESEND_API_KEY}`, "Content-Type": "application/json" },
    body: JSON.stringify(msg),
  });
  if (!r.ok) throw new Error(`resend status ${r.status}`);
}

// ----------------------------------------------------------------------------------- handlers
export async function readForm(request) {
  const len = Number(request.headers.get("Content-Length") || 0);
  if (len > MAX_BODY) return null;
  const type = request.headers.get("Content-Type") || "";
  if (type.includes("multipart/form-data")) {
    // RFC 8058 allows the one-click body as multipart/form-data too; text fields only
    if (!len) return null;                         // an unsized multipart body isn't read
    try {
      const fd = await request.formData();
      return Object.fromEntries([...fd].filter(([, v]) => typeof v === "string" && v.length <= MAX_BODY));
    } catch { return null; }
  }
  const raw = await request.text();
  if (raw.length > MAX_BODY) return null;
  if (type.includes("application/json")) {
    try { const o = JSON.parse(raw); return o && typeof o === "object" ? o : null; } catch { return null; }
  }
  return Object.fromEntries(new URLSearchParams(raw));
}

async function subscribe(request, env, deps, now) {
  const url = new URL(request.url);
  const asJson = (request.headers.get("Accept") || "").includes("application/json");
  const origin = request.headers.get("Origin");
  if (origin && origin !== url.origin) return json(403, { ok: false, code: "forbidden" });

  const form = await readForm(request);
  const lang = normLang(form && form.lang);
  const state = signupState(now, config);
  const reply = (status, code, extra = {}) => asJson
    ? json(status, { ok: status < 300, code, message: resultText(code, lang, state) }, extra)
    : page(status, lang, t(code.startsWith("closed") ? "page.closed_title" : "page.result_title", lang),
      `<p>${escHtml(resultText(code, lang, state))}</p>`, extra);

  if (!form) return reply(400, "invalid_email");
  if (!state.open) return reply(410, state.reason === "ended" ? "closed_ended" : "closed_blackout");
  const email = normEmail(form.email);
  if (!email) return reply(400, "invalid_email");
  if (env.SIGNUP_ENABLED !== "true" && !testAddresses(env).includes(email)) return reply(503, "disabled");
  if (form.website) return reply(202, "check_inbox");               // honeypot: pretend it worked
  if (!env.DB || !env.SUBSCRIBER_HASH_KEY || !env.RESEND_API_KEY || !env.DIGEST_FROM) {
    console.error("signup: missing binding or secret");
    return reply(500, "server");
  }

  const db = env.DB;
  const ip = request.headers.get("CF-Connecting-IP") || "unknown";
  const [ipKey, emailHash] = await Promise.all([hmac(env.SUBSCRIBER_HASH_KEY, `ip:${ip}`),
    hmac(env.SUBSCRIBER_HASH_KEY, `email:${email}`)]);
  await db.prepare("DELETE FROM rate_limits WHERE window_start < ?1").bind(iso(new Date(now - 24 * 3600 * 1000))).run();
  for (const [kind, key] of [["ip", `ip:${ipKey}`], ["email", `email:${emailHash}`]]) {
    const { max, windowMs } = LIMITS[kind];
    const row = await hit(db, key, now, windowMs);
    if (row.count > max) {
      const retry = Math.max(1, Math.ceil((Date.parse(row.window_start) + windowMs - now) / 1000));
      return reply(429, "rate_limited", { "Retry-After": String(retry) });
    }
  }

  // One atomic write decides everything (PR #42 review): insert a new address, or rotate the link
  // of an unsubscribed address or of a pending one whose last link is over an hour old. A
  // confirmed row, or a pending one with a recent link, is left untouched and RETURNING yields no
  // row, so nothing is sent. A separate SELECT first would let a confirmation (or a second resend)
  // land in between and be overwritten.
  const token = newToken();
  const tokenHash = await sha256(token);
  const written = await db.prepare(
    `INSERT INTO subscribers (email_hash, email, lang, status, created_at, confirm_token_hash, confirm_expires_at, confirm_sent_at)
     VALUES (?1, ?2, ?3, 'pending', ?4, ?5, ?6, ?4)
     ON CONFLICT(email_hash) DO UPDATE SET
       email = excluded.email, lang = excluded.lang, status = 'pending', confirmed_at = NULL,
       created_at = CASE WHEN subscribers.status = 'unsubscribed' THEN excluded.created_at ELSE subscribers.created_at END,
       unsubscribed_at = NULL,
       confirm_token_hash = excluded.confirm_token_hash, confirm_expires_at = excluded.confirm_expires_at,
       confirm_sent_at = excluded.confirm_sent_at
     WHERE subscribers.status = 'unsubscribed'
        OR (subscribers.status = 'pending'
            AND (subscribers.confirm_sent_at IS NULL OR subscribers.confirm_sent_at <= ?7))
     RETURNING id`,
  ).bind(emailHash, email, lang, iso(now), tokenHash, iso(new Date(now.getTime() + TOKEN_TTL_MS)),
    iso(new Date(now.getTime() - RESEND_AFTER_MS))).first();
  // Same answer whether the address is new, pending or confirmed: nobody can probe the list.
  if (!written) return reply(202, "check_inbox");

  const link = `${url.origin}/api/confirm?token=${token}&lang=${encodeURIComponent(lang)}`;
  try {
    await sendConfirmation(env, deps, { to: email, lang, link, site: config.public_url, end: fmtDate(state.end, lang) });
  } catch (e) {
    console.error(`signup: confirmation e-mail failed (${e.message})`);
    // only undo this attempt: if the row moved on (confirmed, or a newer link), leave it alone
    await db.prepare(
      "UPDATE subscribers SET confirm_sent_at = NULL WHERE email_hash = ?1 AND confirm_token_hash = ?2 AND status = 'pending'",
    ).bind(emailHash, tokenHash).run();
    return reply(502, "send_failed");
  }
  return reply(202, "check_inbox");
}

async function lookupToken(db, token, now) {
  if (!token || !/^[A-Za-z0-9_-]{20,100}$/.test(token)) return { kind: "invalid" };
  const tokenHash = await sha256(token);
  const row = await db.prepare(
    "SELECT id, status, confirm_expires_at FROM subscribers WHERE confirm_token_hash = ?1",
  ).bind(tokenHash).first();
  if (!row || row.status !== "pending") return { kind: "invalid" };
  if (!row.confirm_expires_at || Date.parse(row.confirm_expires_at) <= now) return { kind: "expired" };
  return { kind: "ok", row, tokenHash };
}

function tokenProblem(kind, lang, status = 400) {
  const again = `<p><a href="/?lang=${lang}#signup">${escHtml(t("page.signup_again", lang))}</a></p>`;
  if (kind === "expired") {
    return page(410, lang, t("page.expired_title", lang),
      `<p>${escHtml(t("page.expired_body", lang, { hours: TOKEN_TTL_MS / 3600000 }))}</p>${again}`);
  }
  return page(status, lang, t("page.invalid_title", lang), `<p>${escHtml(t("page.invalid_body", lang))}</p>${again}`);
}

async function confirm(request, env, now) {
  const url = new URL(request.url);
  let token = url.searchParams.get("token"), lang = normLang(url.searchParams.get("lang"));
  if (request.method === "POST") {
    const origin = request.headers.get("Origin");
    // The no-referrer landing page can cause native forms to send Origin: null.
    // The POST must still carry the unexpired, single-use token from the email.
    if (origin && origin !== "null" && origin !== url.origin) return tokenProblem("invalid", lang, 403);
    const form = (await readForm(request)) || {};
    token = form.token; lang = normLang(form.lang || lang);
  }
  if (!env.DB) { console.error("confirm: missing D1 binding"); return page(500, lang, t("form.err_server", lang), ""); }
  const state = signupState(now, config), end = fmtDate(state.end, lang);
  if (state.reason === "ended") return page(410, lang, t("page.closed_title", lang), `<p>${escHtml(resultText("closed_ended", lang, state))}</p>`);

  const found = await lookupToken(env.DB, token, now);
  if (found.kind !== "ok") return tokenProblem(found.kind, lang);

  if (request.method === "GET") {
    return page(200, lang, t("page.confirm_title", lang),
      `<p>${escHtml(t("page.confirm_body", lang, { end }))}</p>
<form method="post" action="/api/confirm"><input type="hidden" name="token" value="${escHtml(token)}">
<input type="hidden" name="lang" value="${lang}">
<button type="submit">${escHtml(t("page.confirm_button", lang))}</button></form>`);
  }
  const r = await env.DB.prepare(
    `UPDATE subscribers SET status = 'confirmed', confirmed_at = ?1, confirm_token_hash = NULL, confirm_expires_at = NULL
     WHERE id = ?2 AND confirm_token_hash = ?3 AND status = 'pending'`,
  ).bind(iso(now), found.row.id, found.tokenHash).run();
  if (!r.meta || r.meta.changes !== 1) return tokenProblem("invalid", lang);
  return page(200, lang, t("page.confirmed_title", lang), `<p>${escHtml(t("page.confirmed_body", lang, { end }))}</p>`);
}

// ------------------------------------------------------------------------------------- router
export async function handle(request, env, deps = {}) {
  deps = { fetch: (...a) => fetch(...a), now: () => new Date(), ...deps };
  const now = deps.now();
  const { pathname } = new URL(request.url);
  try {
    if (pathname === "/api/subscribe") {
      if (request.method === "POST") return await subscribe(request, env, deps, now);
      if (request.method === "GET") {
        const s = signupState(now, config);
        return json(200, { open: s.open, reason: s.reason || null, until: s.until || null,
          round: s.round || null, end: s.end, enabled: env.SIGNUP_ENABLED === "true" });
      }
      return json(405, { ok: false, code: "method_not_allowed" }, { Allow: "GET, POST" });
    }
    if (pathname === "/api/confirm") {
      if (request.method === "GET" || request.method === "POST") return await confirm(request, env, now);
      return json(405, { ok: false, code: "method_not_allowed" }, { Allow: "GET, POST" });
    }
    if (pathname === "/api/unsubscribe") return await handleUnsubscribe(request, env, now);
    if (pathname === "/api/admin/editions") return await handleAdmin(request, env, deps, now);
    if (pathname === "/api/webhooks/resend") return await handleWebhook(request, env, now);
    if (pathname.startsWith("/api/")) return json(404, { ok: false, code: "not_found" });
  } catch (e) {
    console.error(`api: unhandled ${e && e.name}`);   // no message: it could echo a bound address
    return json(500, { ok: false, code: "server" });
  }
  return env.ASSETS.fetch(request);
}


