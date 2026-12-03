// Shared harness for the Worker tests: a fresh D1 double, a fixed clock, a fake Resend, and helpers
// to subscribe and confirm through the real handler.
import { handle } from "../signup.js";
import { makeD1 } from "./d1.mjs";

export const ORIGIN = "https://election.xiaowang.dev";
export const ADDR = "Reader.One" + "@" + "example.org";          // split so no address sits in the source as one string
export const SECRETS = { RESEND_API_KEY: "re_test_key", DIGEST_FROM: "Digest <digest" + "@" + "example.org>",
  SUBSCRIBER_HASH_KEY: "k".repeat(32), UNSUBSCRIBE_SECRET: "u".repeat(32) };

export function setup({ enabled = "true", now = new Date("2026-12-10T12:00:00Z"), resendOk = true, extraEnv = {} } = {}) {
  const sent = [], logs = [];
  const clock = { now };
  const hooks = {};
  const DB = makeD1(hooks);
  const env = { DB, SIGNUP_ENABLED: enabled, ...SECRETS, ...extraEnv,
    ASSETS: { fetch: async (req) => new Response(`asset ${new URL(req.url).pathname}`) } };
  // Fake Resend. `provider.reply(mail)` may return a status or throw; like the real API, a repeat
  // Idempotency-Key that already succeeded within the last 24 hours is accepted without delivering
  // again; after that Resend has forgotten the key (`delivered` counts what would reach inboxes).
  const delivered = [], keysDone = new Map();
  const provider = { reply: () => (resendOk ? 200 : 500) };
  const deps = {
    now: () => clock.now,
    fetch: async (url, init) => {
      const mail = { url, init, body: JSON.parse(init.body), key: init.headers["Idempotency-Key"] || null };
      sent.push(mail);
      if (mail.key && keysDone.has(mail.key) && clock.now - keysDone.get(mail.key) < 24 * 3600 * 1000) {
        return new Response("{}", { status: 200 });
      }
      const status = provider.reply(mail);                  // may throw (network error, crash…)
      if (status < 300) {
        delivered.push(mail);
        if (mail.key) keysDone.set(mail.key, clock.now.getTime());
      }
      return new Response("{}", { status });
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
  return { env, deps, provider, delivered, sent, logs, clock, DB, hooks, call, subscribe, row, tokenFrom, confirmPost, restore };
}

export const later = (d, ms) => new Date(d.getTime() + ms);
export const HOUR = 3600 * 1000;
