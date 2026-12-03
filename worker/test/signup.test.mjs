// Tests for the digest signup API (#27): node --test worker/
import { test } from "node:test";
import assert from "node:assert/strict";
import { handle, sha256, normEmail, TOKEN_TTL_MS, LIMITS } from "../signup.js";
import worker from "../index.js";
import { blackoutWindows, projectEnd, signupState } from "../calendar.js";
import config from "../../site/config.json" with { type: "json" };
import copy from "../../site/signup_copy.json" with { type: "json" };
import { makeD1 } from "./d1.mjs";

const ORIGIN = "https://election.xiaowang.dev";
const ADDR = "Reader.One" + "@" + "example.org";          // split so no address sits in the source as one string
const SECRETS = { RESEND_API_KEY: "re_test_key", DIGEST_FROM: "Digest <digest" + "@" + "example.org>",
  SUBSCRIBER_HASH_KEY: "k".repeat(32) };

function setup({ enabled = "true", now = new Date("2026-12-10T12:00:00Z"), resendOk = true, extraEnv = {} } = {}) {
  const sent = [], logs = [];
  const clock = { now };
  const hooks = {};
  const DB = makeD1(hooks);
  const env = { DB, SIGNUP_ENABLED: enabled, ...SECRETS, ...extraEnv,
    ASSETS: { fetch: async (req) => new Response(`asset ${new URL(req.url).pathname}`) } };
  const deps = {
    now: () => clock.now,
    fetch: async (url, init) => {
      sent.push({ url, init, body: JSON.parse(init.body) });
      return new Response("{}", { status: resendOk ? 200 : 500 });
    },
  };
  const origError = console.error;
  console.error = (...a) => logs.push(a.join(" "));
  const call = async (path, { method = "GET", body, headers = {} } = {}) => {
    try {
      return await handle(new Request(ORIGIN + path, { method, body, headers }), env, deps);
    } finally { /* keep console patched for the whole test */ }
  };
  const subscribe = (fields, { ip = "203.0.113.7", json = true, origin = ORIGIN } = {}) => call("/api/subscribe", {
    method: "POST", body: JSON.stringify({ lang: "en", ...fields }),
    headers: { "Content-Type": "application/json", Accept: json ? "application/json" : "text/html",
      "CF-Connecting-IP": ip, ...(origin ? { Origin: origin } : {}) },
  });
  const row = () => DB.raw.prepare("SELECT * FROM subscribers").get();
  const tokenFrom = (mail) => new URL(mail.body.text.match(/https?:\/\/\S+\/api\/confirm\?\S+/)[0]).searchParams.get("token");
  const confirmPost = (token, lang = "en") => call("/api/confirm", { method: "POST",
    body: new URLSearchParams({ token, lang }).toString(),
    headers: { "Content-Type": "application/x-www-form-urlencoded", Origin: ORIGIN } });
  const restore = () => { console.error = origError; };
  return { env, sent, logs, clock, DB, hooks, call, subscribe, row, tokenFrom, confirmPost, restore };
}

const later = (d, ms) => new Date(d.getTime() + ms);
const HOUR = 3600 * 1000;

test("subscribe → pending → confirm → confirmed", async () => {
  const s = setup();
  try {
    const r = await s.subscribe({ email: `  ${ADDR} ` });
    assert.equal(r.status, 202);
    const body = await r.json();
    assert.equal(body.code, "check_inbox");
    assert.match(body.message, /48 hours/);
    assert.equal(s.sent.length, 1);
    const mail = s.sent[0];
    assert.equal(mail.url, "https://api.resend.com/emails");
    assert.equal(mail.init.headers.Authorization, "Bearer re_test_key");
    assert.deepEqual(mail.body.to, [ADDR.toLowerCase()]);
    assert.match(mail.body.text, /in English/);
    const row = s.row();
    assert.equal(row.status, "pending");
    assert.equal(row.email, ADDR.toLowerCase());
    assert.equal(row.lang, "en");
    const token = s.tokenFrom(mail);
    // only the hash of the token is stored
    assert.equal(row.confirm_token_hash, await sha256(token));
    assert.ok(!JSON.stringify(row).includes(token));
    assert.equal(Date.parse(row.confirm_expires_at) - s.clock.now.getTime(), TOKEN_TTL_MS);
    assert.notEqual(row.email_hash, row.email);

    // GET shows a confirm button and changes nothing (mail scanners prefetch links)
    const g = await s.call(`/api/confirm?token=${token}&lang=en`);
    assert.equal(g.status, 200);
    const html = await g.text();
    assert.match(html, /<form method="post" action="\/api\/confirm">/);
    assert.equal(g.headers.get("Referrer-Policy"), "no-referrer");
    assert.match(g.headers.get("Content-Security-Policy"), /form-action 'self'/);
    assert.equal(s.row().status, "pending");

    const c = await s.confirmPost(token);
    assert.equal(c.status, 200);
    assert.match(await c.text(), /Subscription confirmed/);
    const done = s.row();
    assert.equal(done.status, "confirmed");
    assert.equal(done.confirmed_at, s.clock.now.toISOString());
    assert.equal(done.confirm_token_hash, null);
    assert.equal(s.logs.join("\n").includes("@"), false);
  } finally { s.restore(); }
});

test("expired, invalid and reused tokens", async () => {
  const s = setup();
  try {
    await s.subscribe({ email: ADDR });
    const token = s.tokenFrom(s.sent[0]);

    for (const bad of ["", "short", "x".repeat(43), "not a token!"]) {
      const r = await s.confirmPost(bad);
      assert.equal(r.status, 400, bad);
      const html = await r.text();
      assert.match(html, /This link isn&#39;t valid/);
      assert.match(html, /href="\/\?lang=en#signup"/);             // a way to sign up again
    }
    const g = await s.call("/api/confirm?lang=fr");
    assert.equal(g.status, 400);
    assert.match(await g.text(), /Ce lien n&#39;est pas valide/);

    s.clock.now = later(s.clock.now, TOKEN_TTL_MS + 1000);           // expired
    for (const r of [await s.call(`/api/confirm?token=${token}&lang=en`), await s.confirmPost(token)]) {
      assert.equal(r.status, 410);
      const html = await r.text();
      assert.match(html, /This link has expired/);
      assert.match(html, /Sign up again/);
    }
    assert.equal(s.row().status, "pending");

    // a new signup after expiry sends a fresh link; the old token stays dead
    const again = await s.subscribe({ email: ADDR });
    assert.equal(again.status, 202);
    assert.equal(s.sent.length, 2);
    const token2 = s.tokenFrom(s.sent[1]);
    assert.notEqual(token2, token);
    assert.equal((await s.confirmPost(token)).status, 400);
    assert.equal((await s.confirmPost(token2)).status, 200);

    // reused token: clear page, nothing changes
    const confirmedAt = s.row().confirmed_at;
    s.clock.now = later(s.clock.now, 60 * 1000);
    const reused = await s.confirmPost(token2);
    assert.equal(reused.status, 400);
    assert.match(await reused.text(), /already been used/);
    assert.equal(s.row().status, "confirmed");
    assert.equal(s.row().confirmed_at, confirmedAt);
  } finally { s.restore(); }
});

test("duplicate signups: one resend per hour for pending, neutral for confirmed", async () => {
  const s = setup();
  try {
    const first = await (await s.subscribe({ email: ADDR })).json();
    const t0 = s.clock.now;
    s.clock.now = later(t0, 10 * 60 * 1000);
    const dup = await s.subscribe({ email: ADDR.toUpperCase() });     // same normalised address
    assert.equal(dup.status, 202);
    assert.deepEqual(await dup.json(), first);
    assert.equal(s.sent.length, 1);                                  // no resend within the hour
    assert.equal(s.DB.raw.prepare("SELECT COUNT(*) AS n FROM subscribers").get().n, 1);

    s.clock.now = later(t0, HOUR + 1000);
    assert.equal((await s.subscribe({ email: ADDR, lang: "zh-CN" })).status, 202);
    assert.equal(s.sent.length, 2);                                  // resent after an hour, new token
    assert.equal(s.row().lang, "zh-CN");
    assert.match(s.sent[1].body.subject, /确认/);
    assert.equal((await s.confirmPost(s.tokenFrom(s.sent[0]))).status, 400);   // old link rotated out
    assert.equal((await s.confirmPost(s.tokenFrom(s.sent[1]))).status, 200);

    // confirmed: same response as a new signup, and nothing is sent
    s.clock.now = later(s.clock.now, 2 * HOUR);
    const conf = await s.subscribe({ email: ADDR });
    assert.equal(conf.status, 202);
    assert.deepEqual(await conf.json(), first);
    assert.equal(s.sent.length, 2);
    assert.equal(s.row().status, "confirmed");

    // a brand-new address gets the very same answer
    const other = await s.subscribe({ email: "someone.else" + "@" + "example.net" }, { ip: "198.51.100.2" });
    assert.deepEqual(await other.json(), first);
  } finally { s.restore(); }
});

test("a confirmation landing during a resend is kept (PR #42 review)", async () => {
  const s = setup();
  try {
    await s.subscribe({ email: ADDR });
    const token = s.tokenFrom(s.sent[0]);
    s.clock.now = later(s.clock.now, HOUR + 1000);                   // eligible for a resend
    let fired = false;
    s.hooks.before = async (sql) => {
      // the subscriber confirms just before the resend writes
      if (!fired && sql.includes("INSERT INTO subscribers")) {
        fired = true;
        assert.equal((await s.confirmPost(token)).status, 200);
      }
    };
    const r = await s.subscribe({ email: ADDR, lang: "fr" });
    assert.ok(fired);
    assert.equal(r.status, 202);
    assert.equal((await r.json()).code, "check_inbox");
    const row = s.row();
    assert.equal(row.status, "confirmed");
    assert.equal(row.confirmed_at, s.clock.now.toISOString());
    assert.equal(row.confirm_token_hash, null);
    assert.equal(row.lang, "en");
    assert.equal(s.sent.length, 1);                                  // no e-mail for a confirmed address
  } finally { s.restore(); }
});

test("two simultaneous resends send one link, and it works (PR #42 review)", async () => {
  const s = setup();
  try {
    await s.subscribe({ email: ADDR });
    s.clock.now = later(s.clock.now, HOUR + 1000);
    // both requests reach their write before either runs it
    let arrived = 0, release;
    const gate = new Promise((r) => { release = r; });
    s.hooks.before = async (sql) => {
      if (sql.includes("INSERT INTO subscribers")) {
        if (++arrived === 2) release();
        await gate;
      }
    };
    const [a, b] = await Promise.all([
      s.subscribe({ email: ADDR, lang: "en" }, { ip: "198.51.100.1" }),
      s.subscribe({ email: ADDR, lang: "fr" }, { ip: "198.51.100.2" }),
    ]);
    s.hooks.before = null;
    assert.equal(arrived, 2);
    assert.deepEqual([a.status, b.status], [202, 202]);
    assert.deepEqual([(await a.json()).code, (await b.json()).code], ["check_inbox", "check_inbox"]);
    assert.equal(s.sent.length, 2);                                  // the first link + one resend
    const row = s.row();
    assert.equal(row.confirm_token_hash, await sha256(s.tokenFrom(s.sent[1])));
    assert.equal(row.lang, s.sent[1].body.subject.startsWith("Confirmez") ? "fr" : "en");
    assert.equal((await s.confirmPost(s.tokenFrom(s.sent[0]))).status, 400);
    assert.equal((await s.confirmPost(s.tokenFrom(s.sent[1]))).status, 200);
  } finally { s.restore(); }
});

test("cleanup after a failed send only touches its own link (PR #42 review)", async () => {
  const s = setup({ resendOk: false });
  try {
    let fired = false;
    s.hooks.before = async (sql) => {
      // the e-mail went out after all and gets confirmed before the cleanup runs
      if (!fired && sql.includes("SET confirm_sent_at = NULL")) {
        fired = true;
        assert.equal((await s.confirmPost(s.tokenFrom(s.sent[0]))).status, 200);
      }
    };
    assert.equal((await s.subscribe({ email: ADDR })).status, 502);
    assert.ok(fired);
    const row = s.row();
    assert.equal(row.status, "confirmed");
    assert.notEqual(row.confirm_sent_at, null);
  } finally { s.restore(); }
});

test("rate limits per IP and per address", async () => {
  const s = setup();
  try {
    for (let i = 0; i < LIMITS.ip.max; i++) {
      const r = await s.subscribe({ email: `user${i}` + "@" + "example.org" });
      assert.equal(r.status, 202, `attempt ${i}`);
    }
    const over = await s.subscribe({ email: "late" + "@" + "example.org" });
    assert.equal(over.status, 429);
    assert.equal((await over.json()).code, "rate_limited");
    assert.ok(Number(over.headers.get("Retry-After")) > 0);
    assert.equal(s.sent.length, LIMITS.ip.max);
    // another IP is not affected; the window resets after an hour
    assert.equal((await s.subscribe({ email: "late" + "@" + "example.org" }, { ip: "198.51.100.9" })).status, 202);
    s.clock.now = later(s.clock.now, LIMITS.ip.windowMs + 1000);
    assert.equal((await s.subscribe({ email: "later" + "@" + "example.org" })).status, 202);

    // per address, across IPs
    const t = setup();
    try {
      for (let i = 0; i < LIMITS.email.max; i++) {
        assert.equal((await t.subscribe({ email: ADDR }, { ip: `192.0.2.${i}` })).status, 202);
      }
      const r = await t.subscribe({ email: ADDR }, { ip: "192.0.2.200" });
      assert.equal(r.status, 429);
      // no IP or address in the counter table, and old rows are cleaned up
      const keys = t.DB.raw.prepare("SELECT key FROM rate_limits").all().map((x) => x.key);
      assert.ok(keys.every((k) => /^(ip|email):[0-9a-f]{64}$/.test(k)), keys.join());
      t.clock.now = later(t.clock.now, 25 * HOUR);
      await t.subscribe({ email: "fresh" + "@" + "example.org" }, { ip: "192.0.2.250" });
      assert.equal(t.DB.raw.prepare("SELECT COUNT(*) AS n FROM rate_limits").get().n, 2);
    } finally { t.restore(); }
  } finally { s.restore(); }
});

test("signup closed after project_end and during blackouts", async () => {
  const end = projectEnd(config);
  assert.equal(end.toISOString(), "2027-05-02T18:00:00.000Z");      // 20:00 Paris, summer time
  const s = setup({ now: end });
  try {
    const r = await s.subscribe({ email: ADDR });
    assert.equal(r.status, 410);
    const b = await r.json();
    assert.equal(b.code, "closed_ended");
    assert.match(b.message, /2 May 2027/);
    assert.equal(s.sent.length, 0);
    assert.equal(s.row(), undefined);
    const st = await (await s.call("/api/subscribe")).json();
    assert.equal(st.open, false);
    assert.equal(st.reason, "ended");
    // no-JS form post gets an HTML page
    const page = await s.subscribe({ email: ADDR, lang: "fr" }, { json: false });
    assert.equal(page.status, 410);
    assert.match(page.headers.get("Content-Type"), /text\/html/);
    assert.match(await page.text(), /le projet s&#39;est terminé le 2 mai 2027/);
    // a pending link can't be confirmed after the end either
    const c = await s.confirmPost("a".repeat(43));
    assert.equal(c.status, 410);
  } finally { s.restore(); }

  const [first] = blackoutWindows(config);
  assert.equal(first.start.toISOString(), "2027-04-16T22:00:00.000Z"); // Sat 17 Apr 00:00 Paris
  assert.equal(first.end.toISOString(), "2027-04-18T18:00:00.000Z");   // Sun 18 Apr 20:00 Paris
  const q = setup({ now: later(first.start, HOUR) });
  try {
    const r = await q.subscribe({ email: ADDR, lang: "en" });
    assert.equal(r.status, 410);
    const b = await r.json();
    assert.equal(b.code, "closed_blackout");
    assert.match(b.message, /premier tour/);
    assert.match(b.message, /18 April 2027/);
    assert.equal(signupState(first.end, config).open, true);           // reopens at 20:00
    assert.equal(signupState(new Date(first.start - 1), config).open, true);
  } finally { q.restore(); }
});

test("switch, validation, origin and routing", async () => {
  // closed switch: only the maintainer's test address gets through
  const s = setup({ enabled: "false", extraEnv: { SIGNUP_TEST_ADDRESSES: ` ${ADDR.toUpperCase()} , ` } });
  try {
    const off = await s.subscribe({ email: "public" + "@" + "example.org" });
    assert.equal(off.status, 503);
    assert.equal((await off.json()).code, "disabled");
    assert.equal((await s.subscribe({ email: ADDR })).status, 202);
    assert.equal(s.sent.length, 1);
    assert.equal((await (await s.call("/api/subscribe")).json()).enabled, false);

    const bad = await s.subscribe({ email: "not-an-address" });
    assert.equal(bad.status, 400);
    assert.equal((await bad.json()).code, "invalid_email");
    for (const e of ["a@b", "a b" + "@" + "example.org", "x".repeat(250) + "@" + "example.org", "<a>" + "@" + "example.org"]) {
      assert.equal(normEmail(e), null, e);
    }
    assert.equal((await s.subscribe({ email: ADDR }, { origin: "https://evil.example" })).status, 403);
    assert.equal((await s.call("/api/subscribe", { method: "DELETE" })).status, 405);
    assert.equal((await s.call("/api/nope")).status, 404);
    assert.equal(await (await s.call("/index.html")).text(), "asset /index.html");
  } finally { s.restore(); }

  // honeypot: neutral answer, nothing stored or sent
  const h = setup();
  try {
    assert.equal((await h.subscribe({ email: ADDR, website: "spam" })).status, 202);
    assert.equal(h.sent.length, 0);
    assert.equal(h.row(), undefined);
  } finally { h.restore(); }

  // provider failure: error shown, and the next attempt may resend straight away
  const f = setup({ resendOk: false });
  try {
    const r = await f.subscribe({ email: ADDR });
    assert.equal(r.status, 502);
    assert.equal((await r.json()).code, "send_failed");
    assert.equal(f.row().confirm_sent_at, null);
    assert.ok(f.logs.length && !f.logs.join("\n").includes("@"));
  } finally { f.restore(); }

  // missing secrets: server error, no secret names or values in the response
  const m = setup({ extraEnv: { RESEND_API_KEY: "" } });
  try {
    const r = await m.subscribe({ email: ADDR });
    assert.equal(r.status, 500);
    assert.equal((await r.json()).code, "server");
  } finally { m.restore(); }
});

test("copy catalog: every message in every language with the same placeholders", () => {
  const langs = Object.keys(copy.languages);
  assert.deepEqual(langs, ["en", "fr", "zh-CN"]);
  const ph = (s) => [...s.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort().join(",");
  for (const [key, m] of Object.entries(copy.messages)) {
    assert.deepEqual(Object.keys(m).sort(), [...langs].sort(), key);
    for (const l of langs) assert.equal(ph(m[l]), ph(m.en), `${key} ${l}`);
  }
  assert.doesNotMatch(JSON.stringify(copy), /[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z]{2,}/);
});

test("the entry module exports only the default handler", async () => {
  // workerd rejects any other named export of the main module as an invalid entrypoint
  assert.deepEqual(Object.keys(await import("../index.js")), ["default"]);
  assert.equal(typeof worker.fetch, "function");
});
