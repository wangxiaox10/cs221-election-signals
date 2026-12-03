// Drive the digest signup card (#27) of a generated dashboard in jsdom, with a fake /api and a
// fixed clock, and print what each state shows as JSON. Used by test_signup.py when node and jsdom
// are available (npm install jsdom); the Python test skips this check otherwise.
//
//   node tools/signup_form.js runs/latest/dashboard.html 2026-12-10T12:00:00Z
const { JSDOM, VirtualConsole } = require("jsdom");
const fs = require("fs");

const [file, nowIso] = process.argv.slice(2);
const NOW = Date.parse(nowIso || "2026-12-10T12:00:00Z");
const vc = new VirtualConsole();
const errors = [];
vc.on("jsdomError", (e) => errors.push(String(e.message || e)));
const requests = [];
let reply = { status: 202, body: { ok: true, code: "check_inbox" } };

const dom = new JSDOM(fs.readFileSync(file, "utf8"), {
  runScripts: "dangerously", virtualConsole: vc, pretendToBeVisual: true, url: "https://election.xiaowang.dev/",
  beforeParse(w) {
    const RealDate = w.Date;
    class FixedDate extends RealDate {
      constructor(...a) { if (a.length) super(...a); else super(NOW); }
      static now() { return NOW; }
    }
    w.Date = FixedDate;
    w.fetch = async (url, init) => {
      requests.push({ url, method: init.method, headers: init.headers, body: JSON.parse(init.body) });
      if (reply === "network") throw new TypeError("Failed to fetch");
      const r = reply;
      return { ok: r.status < 300, status: r.status, json: async () => r.body };
    };
  },
});
const w = dom.window, d = w.document;
const tick = () => new Promise((r) => setTimeout(r, 0));
const q = (s) => d.querySelector(s);
const snap = (tag) => ({
  tag, lang: q("#signup").getAttribute("lang"), title: q("#signup h2").textContent,
  lead: q('#signup [data-k="form.lead"]').textContent, language: q('#signup [data-k="form.language"]').textContent,
  button: q("#signup button").textContent, disabled: q("#signup-email").disabled,
  status: q("#signup-status").textContent, kind: q("#signup-status").dataset.kind || "",
  privacy: q("#signup-privacy").getAttribute("href"), hiddenLang: q('#signup-form [name="lang"]').value,
});

(async () => {
  const steps = [snap("load")];
  const submit = async (email, r) => {
    if (r) reply = r;
    q("#signup-email").value = email;
    q("#signup-form").dispatchEvent(new w.Event("submit", { cancelable: true, bubbles: true }));
    for (let i = 0; i < 5; i++) await tick();
  };
  await submit("not an address");
  steps.push(snap("invalid"));
  await submit("reader" + "@" + "example.org");
  steps.push(snap("ok"));
  d.documentElement.setAttribute("lang", "en");
  await tick();
  steps.push(snap("en"));
  d.documentElement.setAttribute("lang", "zh-CN");
  await tick();
  steps.push(snap("zh"));
  await submit("reader" + "@" + "example.org", { status: 429, body: { ok: false, code: "rate_limited" } });
  steps.push(snap("rate"));
  await submit("reader" + "@" + "example.org", "network");
  steps.push(snap("network"));
  d.documentElement.setAttribute("lang", "en");
  await submit("reader" + "@" + "example.org", { status: 503, body: { ok: false, code: "disabled" } });
  steps.push(snap("disabled"));
  console.log(JSON.stringify({ steps, requests, errors }, null, 1));
})();
