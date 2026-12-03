// Tests for sending the weekly digest (#30): node --test worker/
import { test } from "node:test";
import assert from "node:assert/strict";
import worker from "../index.js";
import { SEND, digestState, sendPending, svixSignature } from "../digest.js";
import { blackoutWindows, finalRoundClose, projectEnd, zoned } from "../calendar.js";
import { purge, purgeDate } from "../unsubscribe.js";
import config from "../../site/config.json" with { type: "json" };
import { setup, later, HOUR, ADDR } from "./helpers.mjs";

const ADMIN = "a".repeat(40);
const TEST_TO = "maintainer" + "@" + "example.net";
const REPORT_TO = "reports" + "@" + "example.net";
const WEBHOOK = "whsec_" + Buffer.from("w".repeat(32)).toString("base64");
const DIGEST_ENV = { DIGEST_ADMIN_TOKEN: ADMIN, DIGEST_SEND_ENABLED: "true", DIGEST_TEST_RECIPIENT: TEST_TO,
  DIGEST_REPORT_TO: REPORT_TO, RESEND_WEBHOOK_SECRET: WEBHOOK };
const LANGS = ["en", "fr", "zh-CN"];
const MIN = 60 * 1000;
const DAY = 24 * HOUR;

function edition(id = "2026-12-14", mode = "all") {
  const e = { edition_id: id, mode, subjects: {}, html: {}, text: {} };
  for (const l of LANGS) {
    e.subjects[l] = `Digest ${l} ${id}`;
    e.html[l] = `<p>${l}</p><a href="{{UNSUBSCRIBE_URL}}">u</a> <a href="{{PRIVACY_URL}}">p</a>`;
    e.text[l] = `${l}\nUnsubscribe: {{UNSUBSCRIBE_URL}}\nPrivacy: {{PRIVACY_URL}}\n`;
  }
  return e;
}

const upload = (s, body, token = ADMIN) => s.call("/api/admin/editions", {
  method: "POST", body: typeof body === "string" ? body : JSON.stringify(body),
  headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
});

// n confirmed subscribers (alternating languages), plus one pending and one unsubscribed.
async function audience(s, n = 3) {
  const addrs = [];
  for (let i = 0; i < n; i++) {
    const a = `reader${i}` + "@" + "example.org";
    await s.subscribe({ email: a, lang: LANGS[i % 3] }, { ip: `198.51.100.${i}` });
    assert.equal((await s.confirmPost(s.tokenFrom(s.sent[s.sent.length - 1]))).status, 200);
    addrs.push(a);
  }
  await s.subscribe({ email: "pending" + "@" + "example.org" }, { ip: "198.51.100.200" });
  await s.subscribe({ email: "gone" + "@" + "example.org" }, { ip: "198.51.100.201" });
  await s.confirmPost(s.tokenFrom(s.sent[s.sent.length - 1]));
  s.DB.raw.prepare("UPDATE subscribers SET status = 'unsubscribed', email = '' WHERE email = ?").run("gone" + "@" + "example.org");
  s.sent.length = 0; s.delivered.length = 0;
  return addrs;
}

const digests = (list) => list.filter((m) => m.key && m.key.startsWith("digest/"));
const perAddress = (list) => digests(list).reduce((o, m) => ({ ...o, [m.body.to[0]]: (o[m.body.to[0]] || 0) + 1 }), {});

test("admin upload needs the bearer token and a complete edition", async () => {
  const s = setup({ extraEnv: DIGEST_ENV });
  try {
    assert.equal((await upload(s, edition(), null)).status, 401);
    assert.equal((await upload(s, edition(), "b".repeat(40))).status, 401);
    assert.equal((await upload(s, edition(), ADMIN.slice(1))).status, 401);
    assert.equal((await s.call("/api/admin/editions")).status, 405);
    assert.equal((await upload(s, "{not json")).status, 400);
    const noPlaceholder = edition(); noPlaceholder.html.fr = "<p>fr</p>";
    const badId = edition("next week");
    const noLang = edition(); delete noLang.text["zh-CN"];
    for (const b of [noPlaceholder, badId, noLang, { ...edition(), mode: "everyone" }]) {
      assert.equal((await upload(s, b)).status, 400);
    }
    assert.equal(s.DB.raw.prepare("SELECT COUNT(*) n FROM editions").get().n, 0);
  } finally { s.restore(); }
  const u = setup({ extraEnv: { ...DIGEST_ENV, DIGEST_ADMIN_TOKEN: "" } });
  try { assert.equal((await upload(u, edition(), "")).status, 503); } finally { u.restore(); }
});

test("one copy per confirmed subscriber, in their language, with their own unsubscribe link", async () => {
  const s = setup({ extraEnv: DIGEST_ENV });
  try {
    const addrs = await audience(s, 3);
    s.clock.now = later(s.clock.now, HOUR);
    const r = await upload(s, edition());
    assert.equal(r.status, 202);
    assert.equal((await r.json()).code, "queued");
    const again = await upload(s, edition());                       // same edition again: no-op
    assert.equal(again.status, 200);
    assert.equal((await again.json()).code, "exists");

    const stats = await sendPending(s.env, s.deps, s.clock.now);
    assert.equal(stats.sent, 3);
    assert.deepEqual(stats.done, ["2026-12-14"]);
    assert.deepEqual(perAddress(s.delivered), Object.fromEntries(addrs.map((a) => [a, 1])));
    for (const [i, a] of addrs.entries()) {
      const m = digests(s.delivered).find((x) => x.body.to[0] === a);
      const lang = LANGS[i % 3];
      assert.equal(m.body.subject, `Digest ${lang} 2026-12-14`);
      const unsub = m.body.headers["List-Unsubscribe"].slice(1, -1);
      assert.equal(m.body.headers["List-Unsubscribe-Post"], "List-Unsubscribe=One-Click");
      assert.ok(m.body.text.includes(`Unsubscribe: ${unsub}`));
      assert.ok(m.body.text.includes(`Privacy: https://election.xiaowang.dev/privacy#${lang}`));
      assert.ok(m.body.html.includes(`href="${unsub.replace("&", "&amp;")}"`));       // escaped in HTML
      assert.ok(!m.body.html.includes("{{") && !m.body.text.includes("{{"));
      assert.equal(m.key, `digest/2026-12-14/${s.DB.raw.prepare("SELECT id FROM subscribers WHERE email = ?").get(a).id}`);
    }
    // the personal link really unsubscribes that one person
    const first = digests(s.delivered)[0];
    const u = new URL(first.body.headers["List-Unsubscribe"].slice(1, -1));
    const oc = await s.call(`${u.pathname}${u.search}`, { method: "POST", body: "List-Unsubscribe=One-Click",
      headers: { "Content-Type": "application/x-www-form-urlencoded" } });
    assert.equal(oc.status, 200);
    assert.equal(s.DB.raw.prepare("SELECT COUNT(*) n FROM subscribers WHERE status = 'confirmed'").get().n, 2);

    // nothing more to send; the maintainer got counts, no addresses
    assert.deepEqual(await sendPending(s.env, s.deps, later(s.clock.now, HOUR)), { sent: 0, retry: 0, failed: 0, uncertain: 0, cancelled: [], done: [] });
    const reports = s.delivered.filter((m) => m.body.to[0] === REPORT_TO);
    assert.equal(reports.length, 1);
    assert.equal(reports[0].body.subject, "digest 2026-12-14: sent 3, failed 0, uncertain 0");
    assert.ok(!addrs.some((a) => reports[0].body.text.includes(a)));
    assert.equal(s.DB.raw.prepare("SELECT status FROM editions").get().status, "done");
    // never to pending or unsubscribed
    assert.ok(!digests(s.sent).some((m) => /pending|gone/.test(m.body.to[0])));
    assert.ok(!s.logs.join("\n").includes("@"));
  } finally { s.restore(); }
});

test("a crash halfway, a retry and overlapping runs still send one copy each", async () => {
  const s = setup({ extraEnv: DIGEST_ENV });
  try {
    const addrs = await audience(s, 6);
    s.clock.now = later(s.clock.now, HOUR);
    assert.equal((await upload(s, edition())).status, 202);

    // the provider accepts the 3rd e-mail, then the Worker dies before recording it
    let marks = 0;
    s.hooks.before = (sql) => {
      if (sql.startsWith("UPDATE sends SET status = 'sent'") && ++marks === 3) throw new Error("Worker killed");
    };
    await assert.rejects(sendPending(s.env, s.deps, s.clock.now), /Worker killed/);
    s.hooks.before = null;
    assert.equal(s.delivered.length, 3);

    // a retry right away sends the others but leaves the fresh "sending" claim alone
    s.clock.now = later(s.clock.now, MIN);
    const r1 = await sendPending(s.env, s.deps, s.clock.now);
    assert.equal(r1.sent, 3);
    assert.deepEqual(r1.done, []);
    // once the claim is stale it's retried with the same Idempotency-Key: the provider drops it
    s.clock.now = later(s.clock.now, SEND.staleClaimMs);
    const r2 = await sendPending(s.env, s.deps, s.clock.now);
    assert.equal(r2.sent, 1);
    assert.deepEqual(r2.done, ["2026-12-14"]);
    assert.deepEqual(perAddress(s.delivered), Object.fromEntries(addrs.map((a) => [a, 1])));
    const keys = digests(s.sent).map((m) => m.key);
    assert.equal(keys.length, 7);                                   // 6 + one repeat of the crashed key
    assert.equal(new Set(keys).size, 6);

    // overlapping runs on a new edition: every e-mail is attempted exactly once
    s.clock.now = later(s.clock.now, HOUR);
    s.sent.length = 0;
    assert.equal((await upload(s, edition("2026-12-21"))).status, 202);
    const [a, b] = await Promise.all([sendPending(s.env, s.deps, s.clock.now), sendPending(s.env, s.deps, s.clock.now)]);
    assert.equal(a.sent + b.sent, 6);
    const k2 = digests(s.sent).map((m) => m.key);
    assert.equal(k2.length, 6);
    assert.equal(new Set(k2).size, 6);
  } finally { s.restore(); }
});

test("someone who unsubscribes after the batch was selected is never mailed", async () => {
  const s = setup({ extraEnv: DIGEST_ENV });
  try {
    const [a, b, c] = await audience(s, 3);
    s.clock.now = later(s.clock.now, HOUR);
    assert.equal((await upload(s, edition())).status, 202);
    const idOf = (addr) => s.DB.raw.prepare("SELECT id FROM subscribers WHERE email = ?").get(addr).id;
    const [ia, ib] = [idOf(a), idOf(b)];
    // the batch is selected; then, just before each claim, a opts out, and b opts out and signs up again
    // (a new subscription: new created_at, confirmed after the upload)
    s.hooks.before = (sql, args) => {
      if (!sql.startsWith("INSERT INTO sends")) return;
      if (args[1] === ia) s.DB.raw.prepare("UPDATE subscribers SET status = 'unsubscribed', email = '' WHERE id = ?").run(ia);
      if (args[1] === ib) s.DB.raw.prepare("UPDATE subscribers SET created_at = ?, confirmed_at = ? WHERE id = ?")
        .run(later(s.clock.now, MIN).toISOString(), later(s.clock.now, MIN).toISOString(), ib);
    };
    const r = await sendPending(s.env, s.deps, s.clock.now);
    s.hooks.before = null;
    assert.equal(r.sent, 1);
    assert.deepEqual(Object.keys(perAddress(s.delivered)), [c]);
    assert.equal(digests(s.sent).length, 1);                         // not even attempted for a or b
    assert.equal(s.DB.raw.prepare("SELECT COUNT(*) n FROM sends WHERE subscriber_id IN (?, ?)").get(ia, ib).n, 0);
    assert.deepEqual(r.done, ["2026-12-14"]);                         // neither is waited for
  } finally { s.restore(); }
});

test("retries stop before Resend's 24-hour idempotency window; unclear outcomes are reported", async () => {
  const s = setup({ extraEnv: DIGEST_ENV });
  try {
    const [a, b, c, d] = await audience(s, 4);
    s.clock.now = later(s.clock.now, HOUR);
    await upload(s, edition());
    const start = s.clock.now;
    // a: the provider accepts it, then the Worker dies before recording it (outcome unknown)
    // b keeps getting 500 (unclear), c keeps getting 429 (refused outright), d: 500 then fine
    const plan = { [b]: [500, 500], [c]: [429, 429], [d]: [500, 200] };
    s.provider.reply = (m) => (plan[m.body.to[0]] && plan[m.body.to[0]].length ? plan[m.body.to[0]].shift() : 200);
    s.hooks.before = (sql, args) => {
      if (sql.startsWith("UPDATE sends SET status = 'sent'") && s.DB.raw.prepare("SELECT email FROM subscribers WHERE id = ?").get(args[1])?.email === a) {
        throw new Error("Worker killed");
      }
    };
    await assert.rejects(sendPending(s.env, s.deps, s.clock.now), /Worker killed/);
    s.hooks.before = null;
    await sendPending(s.env, s.deps, s.clock.now);                     // b, c, d get their first attempt
    // retries inside the window still happen, with the same key: d gets through, b and c fail again
    const w = await sendPending(s.env, s.deps, later(start, SEND.backoffMs));
    assert.deepEqual([w.sent, w.retry], [1, 2]);
    // then the sender is down for 25 hours: Resend has forgotten the keys, so nothing is retried
    s.clock.now = later(start, 25 * HOUR);
    const r = await sendPending(s.env, s.deps, s.clock.now);
    assert.deepEqual([r.sent, r.uncertain, r.failed], [0, 2, 1]);
    const st = Object.fromEntries(s.DB.raw.prepare("SELECT x.status, x.error, s.email FROM sends x JOIN subscribers s ON s.id = x.subscriber_id").all()
      .map((x) => [x.email, `${x.status}/${x.error}`]));
    assert.deepEqual(st, { [a]: "uncertain/crashed", [b]: "uncertain/500", [c]: "failed/429", [d]: "sent/null" });
    // a was delivered exactly once: no second copy after the window
    assert.equal(digests(s.sent).filter((m) => m.body.to[0] === a).length, 1);
    assert.equal(perAddress(s.delivered)[a], 1);
    // the edition is finished and the report names the uncertain deliveries (counts only)
    assert.deepEqual(r.done, ["2026-12-14"]);
    const rep = s.delivered.find((m) => m.body.to[0] === REPORT_TO);
    assert.equal(rep.body.subject, "digest 2026-12-14: sent 1, failed 1, uncertain 2");
    assert.match(rep.body.text, /Uncertain deliveries may or may not have arrived/);
    assert.ok(![a, b, c, d].some((x) => rep.body.text.includes(x)));
    // at exactly 23 hours a stale claim is no longer retried either
    assert.equal(SEND.retryWindowMs, 23 * HOUR);
  } finally { s.restore(); }
});

test("batches continue on the next run", async () => {
  const s = setup({ extraEnv: { ...DIGEST_ENV, DIGEST_BATCH: "2" } });
  try {
    await audience(s, 5);
    s.clock.now = later(s.clock.now, HOUR);
    await upload(s, edition());
    const runs = [];
    for (let i = 0; i < 4; i++) runs.push((await sendPending(s.env, s.deps, later(s.clock.now, i * 5 * MIN))).sent);
    assert.deepEqual(runs, [2, 2, 1, 0]);
    assert.equal(Object.keys(perAddress(s.delivered)).length, 5);
  } finally { s.restore(); }
});

test("subscribers who confirm after the upload wait for the next edition", async () => {
  const s = setup({ extraEnv: DIGEST_ENV });
  try {
    await audience(s, 1);
    s.clock.now = later(s.clock.now, HOUR);
    await upload(s, edition());
    s.clock.now = later(s.clock.now, MIN);
    await s.subscribe({ email: ADDR }, { ip: "192.0.2.9" });
    await s.confirmPost(s.tokenFrom(s.sent[s.sent.length - 1]));
    const r = await sendPending(s.env, s.deps, s.clock.now);
    assert.equal(r.sent, 1);
    assert.deepEqual(r.done, ["2026-12-14"]);
    assert.ok(!digests(s.delivered).some((m) => m.body.to[0] === ADDR.toLowerCase()));
  } finally { s.restore(); }
});

test("no send during a blackout or after the end, even for a queued edition", async () => {
  const [first] = blackoutWindows(config);
  const s = setup({ now: later(first.start, -2 * HOUR), extraEnv: DIGEST_ENV });
  try {
    await audience(s, 2);
    s.clock.now = later(first.start, -HOUR);
    assert.equal((await upload(s, edition("2027-04-12"))).status, 202);
    s.clock.now = later(first.start, MIN);                           // the silence started before the run
    const r = await sendPending(s.env, s.deps, s.clock.now);
    assert.deepEqual(r.cancelled, ["2027-04-12"]);
    assert.equal(digests(s.sent).length, 0);
    const row = s.DB.raw.prepare("SELECT status, note FROM editions").get();
    assert.deepEqual({ ...row }, { status: "cancelled", note: "closed_blackout" });
    const b = await upload(s, edition("2027-04-17"));
    assert.equal(b.status, 409);
    assert.equal((await b.json()).code, "closed_blackout");
    s.clock.now = projectEnd(config);
    const e = await upload(s, edition("2027-05-03"));
    assert.equal(e.status, 410);
    assert.equal((await e.json()).code, "closed_ended");
    assert.equal(s.DB.raw.prepare("SELECT COUNT(*) n FROM editions").get().n, 1);
  } finally { s.restore(); }
});

test("no digest once the second round's result is out, even for a queued edition", async () => {
  const close = finalRoundClose(config);
  assert.equal(close.toISOString(), "2027-05-02T18:00:00.000Z");              // 20:00 Paris, polls closed
  const s = setup({ now: zoned(2027, 4, 26, 9, 0, config.timezone), extraEnv: DIGEST_ENV });
  try {
    await audience(s, 2);
    s.clock.now = zoned(2027, 4, 27, 7, 0, config.timezone);                  // the last regular Monday edition
    assert.equal((await upload(s, edition("2027-04-27"))).status, 202);
    // the sender doesn't run again until after the result: what's still queued is cancelled, never sent
    s.clock.now = close;
    const r = await sendPending(s.env, s.deps, s.clock.now);
    assert.deepEqual(r.cancelled, ["2027-04-27"]);
    assert.equal(digests(s.sent).length, 0);
    assert.deepEqual({ ...s.DB.raw.prepare("SELECT status, note FROM editions").get() },
                     { status: "cancelled", note: "closed_ended" });
    // uploads after the result are refused, in either mode
    for (const mode of ["all", "test"]) {
      s.clock.now = later(close, DAY * 3);
      const u = await upload(s, edition("2027-05-04", mode));
      assert.equal(u.status, 410, mode);
      assert.equal((await u.json()).code, "closed_ended");
    }
    // even if project_end is moved later to keep the site up, the digest stays closed after the result
    const kept = { ...config, project_end: "2027-06-30T20:00" };
    assert.equal(digestState(zoned(2027, 4, 27, 7, 0, config.timezone), kept).open, true);       // between the rounds
    assert.equal(digestState(later(close, -MIN), kept).reason, "blackout");                       // the vote day itself
    assert.deepEqual(digestState(close, kept), { open: false, reason: "ended", end: close.toISOString() });
    assert.equal(digestState(later(close, 30 * DAY), kept).reason, "ended");
  } finally { s.restore(); }
});

test("an edition more than 6 days old is refused, not sent late", async () => {
  const s = setup({ now: zoned(2026, 12, 14, 9, 0, config.timezone), extraEnv: DIGEST_ENV });
  try {
    await audience(s, 1);
    const stale = await upload(s, edition("2026-12-07"));            // last week's: the collection stalled
    assert.equal(stale.status, 409);
    assert.equal((await stale.json()).code, "stale_edition");
    assert.equal(s.DB.raw.prepare("SELECT COUNT(*) n FROM editions").get().n, 0);
    assert.equal((await upload(s, edition("2026-12-08"))).status, 202);  // 6 days old: still this week's
    assert.equal((await upload(s, edition("2026-12-14"))).status, 202);
  } finally { s.restore(); }
});

test("send switch off: nothing goes to subscribers; test mode reaches only the test recipient", async () => {
  const s = setup({ extraEnv: { ...DIGEST_ENV, DIGEST_SEND_ENABLED: "false" } });
  try {
    await audience(s, 2);
    s.clock.now = later(s.clock.now, HOUR);
    const off = await upload(s, edition());
    assert.equal(off.status, 403);
    assert.equal((await off.json()).code, "sending_disabled");
    const t = await upload(s, edition("2026-12-14", "test"));
    assert.equal(t.status, 200);
    assert.deepEqual(await t.json(), { ok: true, code: "test_sent", edition_id: "2026-12-14", sent: 3 });
    assert.deepEqual(s.delivered.map((m) => m.body.to[0]), [TEST_TO, TEST_TO, TEST_TO]);
    assert.deepEqual(s.delivered.map((m) => m.body.subject),
      ["[TEST en] Digest en 2026-12-14", "[TEST fr] Digest fr 2026-12-14", "[TEST zh-CN] Digest zh-CN 2026-12-14"]);
    assert.equal(s.DB.raw.prepare("SELECT COUNT(*) n FROM editions").get().n, 0);
    // an edition queued earlier stays queued while the switch is off
    s.DB.raw.prepare("INSERT INTO editions (edition_id, content, status, created_at) VALUES ('2026-12-07', ?, 'queued', ?)")
      .run(JSON.stringify({ subjects: edition().subjects, html: edition().html, text: edition().text }), s.clock.now.toISOString());
    assert.equal((await sendPending(s.env, s.deps, s.clock.now)).sent, 0);
    assert.equal(s.DB.raw.prepare("SELECT status FROM editions").get().status, "queued");
  } finally { s.restore(); }
  const n = setup({ extraEnv: { ...DIGEST_ENV, DIGEST_TEST_RECIPIENT: "" } });
  try { assert.equal((await upload(n, edition("2026-12-14", "test"))).status, 400); } finally { n.restore(); }
});

test("provider errors: retried with backoff, permanent ones and the attempt cap fail", async () => {
  const s = setup({ extraEnv: DIGEST_ENV });
  try {
    const [a, b, c] = await audience(s, 3);
    s.clock.now = later(s.clock.now, HOUR);
    await upload(s, edition());
    const plan = { [a]: [429, 200], [b]: [422], [c]: [500, 500, 500, 500, 500] };
    s.provider.reply = (m) => (plan[m.body.to[0]] ? plan[m.body.to[0]].shift() : 200);
    const r1 = await sendPending(s.env, s.deps, s.clock.now);
    assert.deepEqual([r1.sent, r1.retry, r1.failed], [0, 2, 1]);   // b: 422 is permanent
    const st = () => Object.fromEntries(s.DB.raw.prepare("SELECT x.status, x.attempts, x.error, s.email FROM sends x JOIN subscribers s ON s.id = x.subscriber_id").all()
      .map((r) => [r.email, `${r.status}/${r.attempts}/${r.error}`]));
    assert.deepEqual(st(), { [a]: "retry/1/429", [b]: "failed/1/422", [c]: "retry/1/500" });
    // nothing before the backoff ends
    assert.equal((await sendPending(s.env, s.deps, later(s.clock.now, SEND.backoffMs - MIN))).sent, 0);
    let t = s.clock.now, wait = SEND.backoffMs;
    for (let i = 0; i < 4; i++) { t = later(t, wait); wait *= 2; await sendPending(s.env, s.deps, t); }
    assert.deepEqual(st(), { [a]: "sent/2/null", [b]: "failed/1/422", [c]: `failed/${SEND.maxAttempts}/500` });
    const rep = s.delivered.find((m) => m.body.to[0] === REPORT_TO);
    assert.equal(rep.body.subject, "digest 2026-12-14: sent 1, failed 2, uncertain 0");
  } finally { s.restore(); }
});

test("a hard bounce or a complaint unsubscribes; bad signatures are refused", async () => {
  const s = setup({ extraEnv: DIGEST_ENV });
  try {
    const [a, b, c] = await audience(s, 3);
    const hook = async (event, { secret = WEBHOOK, age = 0 } = {}) => {
      const body = JSON.stringify(event), id = `msg_${Math.random()}`;
      const ts = String(Math.floor(s.clock.now.getTime() / 1000) - age);
      const sig = await svixSignature(secret, id, ts, body);
      return s.call("/api/webhooks/resend", { method: "POST", body,
        headers: { "svix-id": id, "svix-timestamp": ts, "svix-signature": `v1,${sig}` } });
    };
    const status = (e) => s.DB.raw.prepare("SELECT status FROM subscribers WHERE email_hash = (SELECT email_hash FROM subscribers WHERE email = ?)").get(e)?.status;
    const r = await hook({ type: "email.bounced", data: { to: [a.toUpperCase()], bounce: { type: "Permanent" } } });
    assert.equal(r.status, 200);
    assert.equal((await r.json()).count, 1);
    assert.equal(s.DB.raw.prepare("SELECT COUNT(*) n FROM subscribers WHERE email = ?").get(a).n, 0);   // address deleted
    assert.equal((await hook({ type: "email.complained", data: { to: [b] } })).status, 200);
    assert.equal(s.DB.raw.prepare("SELECT COUNT(*) n FROM subscribers WHERE email = ?").get(b).n, 0);
    // a transient bounce or another event changes nothing
    assert.equal((await (await hook({ type: "email.bounced", data: { to: [c], bounce: { type: "Transient" } } })).json()).code, "ignored");
    assert.equal((await (await hook({ type: "email.delivered", data: { to: [c] } })).json()).code, "ignored");
    assert.equal(status(c), "confirmed");
    // forged, stale or unsigned
    assert.equal((await hook({ type: "email.complained", data: { to: [c] } }, { secret: "whsec_" + Buffer.from("x".repeat(32)).toString("base64") })).status, 401);
    assert.equal((await hook({ type: "email.complained", data: { to: [c] } }, { age: 600 })).status, 401);
    assert.equal((await s.call("/api/webhooks/resend", { method: "POST", body: "{}" })).status, 401);
    assert.equal(status(c), "confirmed");
    assert.ok(!s.logs.join("\n").includes("@"));
  } finally { s.restore(); }
});

test("the final purge removes editions and sends too; the Cron runs the sender", async () => {
  const s = setup({ extraEnv: DIGEST_ENV });
  try {
    await audience(s, 2);
    s.clock.now = later(s.clock.now, HOUR);
    await upload(s, edition());
    const logs = [], log = console.log;
    console.log = (...x) => logs.push(x.join(" "));
    // the 5-minute Cron runs the sender (switched off here, so it sends nothing) but not the purge
    try {
      await worker.scheduled({ scheduledTime: s.clock.now.getTime(), cron: "*/5 * * * *" }, { ...s.env, DIGEST_SEND_ENABLED: "false" });
    } finally { console.log = log; }
    assert.ok(!logs.some((l) => l.startsWith("purge:")));            // the purge only runs on its own schedule
    await sendPending(s.env, s.deps, s.clock.now);
    assert.ok(s.DB.raw.prepare("SELECT COUNT(*) n FROM sends").get().n > 0);
    const fin = await purge(s.env, purgeDate());
    assert.equal(fin.deleted.sends, 2);
    assert.equal(fin.deleted.editions, 1);
    for (const t of ["sends", "editions", "subscribers", "rate_limits"]) {
      assert.equal(s.DB.raw.prepare(`SELECT COUNT(*) n FROM ${t}`).get().n, 0, t);
    }
  } finally { s.restore(); }
});
