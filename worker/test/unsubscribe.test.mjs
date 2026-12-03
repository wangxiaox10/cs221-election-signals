// Tests for unsubscribe, deletion and the purge (#28): node --test worker/
import { test } from "node:test";
import assert from "node:assert/strict";
import worker from "../index.js";
import { purge, purgeDate, unsubscribeHeaders, unsubscribeToken, unsubscribeUrl } from "../unsubscribe.js";
import { projectEnd } from "../calendar.js";
import config from "../../site/config.json" with { type: "json" };
import { setup, later, HOUR, ORIGIN, ADDR, SECRETS } from "./helpers.mjs";

const DAY = 24 * HOUR;

// A confirmed subscriber and their unsubscribe token.
async function confirmed(s, email = ADDR, opts = {}) {
  await s.subscribe({ email, lang: opts.lang || "en" }, { ip: opts.ip || "203.0.113.7" });
  const mail = s.sent[s.sent.length - 1];
  assert.equal((await s.confirmPost(s.tokenFrom(mail))).status, 200);
  const row = s.DB.raw.prepare("SELECT * FROM subscribers WHERE email = ?").get(email.toLowerCase());
  return { row, token: await unsubscribeToken(SECRETS.UNSUBSCRIBE_SECRET, row) };
}

const post = (s, token, { oneClick = false, origin } = {}) => s.call(
  oneClick ? `/api/unsubscribe?t=${token}` : "/api/unsubscribe", {
    method: "POST",
    body: oneClick ? "List-Unsubscribe=One-Click" : new URLSearchParams({ t: token, lang: "en" }).toString(),
    headers: { "Content-Type": "application/x-www-form-urlencoded", ...(origin ? { Origin: origin } : {}) },
  });

test("a valid token unsubscribes and deletes the address; a second time is a no-op", async () => {
  const s = setup();
  try {
    const { row, token } = await confirmed(s);
    // GET only shows the button
    const g = await s.call(`/api/unsubscribe?t=${token}&lang=en`);
    assert.equal(g.status, 200);
    const html = await g.text();
    assert.match(html, /<form method="post" action="\/api\/unsubscribe">/);
    assert.equal(g.headers.get("Referrer-Policy"), "no-referrer");
    assert.equal(s.row().status, "confirmed");

    s.clock.now = later(s.clock.now, DAY);
    const r = await post(s, token);
    assert.equal(r.status, 200);
    assert.match(await r.text(), /You&#39;re unsubscribed/);
    const after = s.row();
    assert.equal(after.status, "unsubscribed");
    assert.equal(after.email, "");                                   // the address is gone
    assert.equal(after.email_hash, row.email_hash);                  // only the hash and dates stay
    assert.equal(after.unsubscribed_at, s.clock.now.toISOString());
    assert.equal(after.confirmed_at, null);
    assert.ok(!JSON.stringify(after).toLowerCase().includes(ADDR.toLowerCase()));

    s.clock.now = later(s.clock.now, HOUR);
    const again = await post(s, token);
    assert.equal(again.status, 200);
    assert.equal(s.row().unsubscribed_at, after.unsubscribed_at);    // idempotent
    assert.match(await (await s.call(`/api/unsubscribe?t=${token}`)).text(), /unsubscribed/);
  } finally { s.restore(); }
});

test("RFC 8058 one-click POST from the mail provider", async () => {
  const s = setup();
  try {
    const { token } = await confirmed(s, ADDR, { lang: "fr" });
    const url = unsubscribeUrl(ORIGIN, token, "fr");
    assert.deepEqual(unsubscribeHeaders(url), {
      "List-Unsubscribe": `<${ORIGIN}/api/unsubscribe?t=${token}&lang=fr>`,
      "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
    });
    const r = await post(s, token, { oneClick: true, origin: "https://mail.provider.example" });
    assert.equal(r.status, 200);
    assert.match(r.headers.get("Content-Type"), /text\/plain/);
    assert.equal(s.row().status, "unsubscribed");
    // pages use the subscriber's language when the link doesn't say
    const g = await s.call(`/api/unsubscribe?t=${token}`);
    assert.match(await g.text(), /Vous êtes désinscrit·e/);
  } finally { s.restore(); }
});

test("RFC 8058 one-click also works as multipart/form-data", async () => {
  const s = setup();
  try {
    const { token } = await confirmed(s);
    const fd = new FormData();
    fd.append("List-Unsubscribe", "One-Click");
    const body = new Response(fd);                   // serialise as the provider would, with its boundary
    const bytes = await body.arrayBuffer();
    const r = await s.call(`/api/unsubscribe?t=${token}`, {
      method: "POST", body: bytes,
      headers: { "Content-Type": body.headers.get("Content-Type"), "Content-Length": String(bytes.byteLength),
                 Origin: "https://mail.provider.example" },
    });
    assert.equal(r.status, 200);
    assert.match(r.headers.get("Content-Type"), /text\/plain/);     // recognised as one-click
    assert.equal(await r.text(), "unsubscribed\n");
    assert.equal(s.row().status, "unsubscribed");
  } finally { s.restore(); }
});

test("tampered, foreign, malformed and expired tokens are rejected", async () => {
  const s = setup();
  try {
    const { token } = await confirmed(s);
    const other = await confirmed(s, "second" + "@" + "example.org", { ip: "198.51.100.3" });
    const [id, sig] = token.split(".");
    const flipped = sig.slice(0, -1) + (sig.endsWith("0") ? "1" : "0");
    const bad = [`${id}.${flipped}`, `${other.row.id}.${sig}`, `${id}.${sig.slice(0, 40)}`, "nonsense", "",
      `${id}.${sig.toUpperCase()}`, `999.${sig}`];
    for (const tk of bad) {
      for (const r of [await s.call(`/api/unsubscribe?t=${encodeURIComponent(tk)}&lang=en`), await post(s, tk)]) {
        assert.equal(r.status, 400, tk);
        assert.match(await r.text(), /doesn&#39;t match a current subscription/);
      }
    }
    assert.equal(s.DB.raw.prepare("SELECT COUNT(*) n FROM subscribers WHERE status = 'confirmed'").get().n, 2);
    // signed with another secret
    const forged = await unsubscribeToken("x".repeat(32), other.row);
    assert.equal((await post(s, forged)).status, 400);

    // once the purge has run after the purge date, the rows are gone: "already deleted"
    s.clock.now = purgeDate();
    await purge(s.env, s.clock.now);
    const r = await post(s, token);
    assert.equal(r.status, 410);
    assert.match(await r.text(), /nothing left to unsubscribe/);
    const oc = await post(s, token, { oneClick: true });
    assert.equal(oc.status, 410);
    assert.equal((await s.call(`/api/unsubscribe?t=${token}&lang=en`)).status, 410);
  } finally { s.restore(); }
});

test("links keep working between the purge date and the first scheduled purge", async () => {
  const s = setup();
  try {
    const a = await confirmed(s);
    const b = await confirmed(s, "second" + "@" + "example.org", { ip: "198.51.100.3" });
    // the purge date is 1 June 2027 20:00 Paris; the daily Cron Trigger next fires at 03:23 UTC on 2 June
    assert.equal(purgeDate().toISOString(), "2027-06-01T18:00:00.000Z");
    s.clock.now = purgeDate();
    // the GET page still offers the button, and the button and one-click both work
    const g = await s.call(`/api/unsubscribe?t=${a.token}&lang=en`);
    assert.equal(g.status, 200);
    assert.match(await g.text(), /<form method="post" action="\/api\/unsubscribe">/);
    assert.equal((await post(s, a.token)).status, 200);
    let row = s.DB.raw.prepare("SELECT status, email FROM subscribers WHERE id = ?").get(a.row.id);
    assert.deepEqual({ ...row }, { status: "unsubscribed", email: "" });       // the address is gone at once
    s.clock.now = new Date(Date.UTC(2027, 5, 2, 3, 22, 59));                   // a minute before the purge
    const oc = await post(s, b.token, { oneClick: true });
    assert.equal(oc.status, 200);
    assert.equal(await oc.text(), "unsubscribed\n");
    // an already-unsubscribed link says so, not "deleted", while its row exists
    assert.equal((await post(s, a.token)).status, 200);
    // a bad token in the gap is still just invalid
    assert.equal((await post(s, "999." + "0".repeat(64))).status, 400);
    // the scheduled purge deletes everything; from then on the links say the data is gone
    const log = console.log;
    console.log = () => {};
    try { await worker.scheduled({ scheduledTime: Date.UTC(2027, 5, 2, 3, 23) }, s.env); } finally { console.log = log; }
    assert.equal(s.DB.raw.prepare("SELECT COUNT(*) n FROM subscribers").get().n, 0);
    s.clock.now = new Date(Date.UTC(2027, 5, 2, 3, 24));
    for (const tk of [a.token, b.token]) assert.equal((await post(s, tk)).status, 410);
  } finally { s.restore(); }
});

test("an old unsubscribe link can't end a later subscription", async () => {
  const s = setup();
  try {
    const first = await confirmed(s);
    assert.equal((await post(s, first.token)).status, 200);
    s.clock.now = later(s.clock.now, 2 * DAY);
    const second = await confirmed(s);                               // signs up again
    assert.equal(second.row.id, first.row.id);
    assert.notEqual(second.row.created_at, first.row.created_at);
    assert.equal(second.row.unsubscribed_at, null);
    assert.equal(second.row.email, ADDR.toLowerCase());
    assert.equal((await post(s, first.token)).status, 400);         // old link: no longer valid
    assert.equal(s.row().status, "confirmed");
    assert.equal((await post(s, second.token)).status, 200);
    assert.equal(s.row().status, "unsubscribed");
  } finally { s.restore(); }
});

test("the purge deletes stale pending rows, then everything after the configured date", async () => {
  const end = projectEnd(config);
  assert.equal(purgeDate().getTime() - end.getTime(), config.digest.purge_days_after_end * DAY);
  assert.equal(purgeDate().toISOString(), "2027-06-01T18:00:00.000Z");
  const s = setup({ now: new Date("2027-03-01T12:00:00Z") });
  try {
    await confirmed(s, "kept" + "@" + "example.org");
    const gone = await confirmed(s, "left" + "@" + "example.org", { ip: "198.51.100.4" });
    await post(s, gone.token);
    await s.subscribe({ email: "stale" + "@" + "example.org" }, { ip: "198.51.100.5" });  // never confirmed
    s.clock.now = later(s.clock.now, 2 * DAY + 7 * DAY - HOUR);
    await s.subscribe({ email: "fresh" + "@" + "example.org" }, { ip: "198.51.100.6" });
    const statuses = () => s.DB.raw.prepare("SELECT status, email FROM subscribers ORDER BY id").all()
      .map((r) => `${r.status}:${r.email.split("@")[0]}`);

    // link expired 7 days ago minus an hour: not yet
    assert.deepEqual((await purge(s.env, s.clock.now)).deleted.unconfirmed, 0);
    s.clock.now = later(s.clock.now, 2 * HOUR);
    const r = await purge(s.env, s.clock.now);
    assert.deepEqual(r, { final: false, deleted: { unconfirmed: 1, rate_limits: r.deleted.rate_limits } });
    assert.deepEqual(statuses(), ["confirmed:kept", "unsubscribed:", "pending:fresh"]);

    // just before the purge date nothing else goes; at the date, everything does
    // (by then "fresh" has been unconfirmed for weeks too, so only it goes)
    assert.equal((await purge(s.env, new Date(purgeDate() - 1))).final, false);
    assert.deepEqual(statuses(), ["confirmed:kept", "unsubscribed:"]);
    const fin = await purge(s.env, purgeDate());
    assert.equal(fin.final, true);
    assert.equal(fin.deleted.subscribers, 2);
    assert.equal(s.DB.raw.prepare("SELECT COUNT(*) n FROM subscribers").get().n, 0);
    assert.equal(s.DB.raw.prepare("SELECT COUNT(*) n FROM rate_limits").get().n, 0);
    assert.ok(!JSON.stringify(fin).includes("@"));

    // the Worker's Cron Trigger runs the same purge
    await s.subscribe({ email: "late" + "@" + "example.org" });       // closed after the end: nothing stored
    const logs = [];
    const log = console.log;
    console.log = (...a) => logs.push(a.join(" "));
    try { await worker.scheduled({ scheduledTime: purgeDate().getTime() + DAY }, s.env); } finally { console.log = log; }
    assert.match(logs.join("\n"), /^purge: \{"final":true/);
  } finally { s.restore(); }
});
