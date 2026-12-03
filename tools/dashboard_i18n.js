// Drive a generated dashboard's language switch in jsdom (#38) and print what each step shows as JSON.
// Used by test_i18n.py when node and jsdom are available (npm install jsdom); skipped otherwise.
//
//   node tools/dashboard_i18n.js runs/latest/dashboard.html visits.json
//
// visits.json is a list of page visits. Each visit opens the page at `url` with `storage` already in
// localStorage (a reload or a returning visitor), then runs `actions` in order and snapshots after
// the load and after each action:
//   [{"url": "http://localhost/?lang=fr#historique", "storage": {"k": "v"}, "width": 375,
//     "actions": [{"lang": "zh-CN"}, {"tab": "live"}, {"window": "14"}, {"hover": "#share"}]}]
const { JSDOM, VirtualConsole } = require("jsdom");
const fs = require("fs");

const html = fs.readFileSync(process.argv[2], "utf8");
const visits = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));
const out = [];
for (const v of visits) {
  const errors = [];
  const vc = new VirtualConsole();
  vc.on("jsdomError", (e) => errors.push(String(e.message || e)));
  const dom = new JSDOM(html, {
    runScripts: "dangerously", virtualConsole: vc, pretendToBeVisual: true, url: v.url || "http://localhost/",
    beforeParse(w) {
      for (const [k, val] of Object.entries(v.storage || {})) w.localStorage.setItem(k, val);
      if (v.width) { w.innerWidth = v.width; w.outerWidth = v.width; }
    },
  });
  const w = dom.window, d = w.document;
  const q = (s) => d.querySelector(s);
  const text = (s) => { const n = q(s); return n ? n.textContent.replace(/\s+/g, " ").trim() : null; };
  const steps = [];
  const snap = (tag) => {
    const store = {};
    for (let i = 0; i < w.localStorage.length; i++) store[w.localStorage.key(i)] = w.localStorage.getItem(w.localStorage.key(i));
    const sel = q("#lookback");
    steps.push({
      tag, url: w.location.href, htmlLang: d.documentElement.lang, title: d.title, storage: store,
      tab: q("#app").hidden ? "hist" : "live", window: sel.value,
      pressed: [...d.querySelectorAll("#lang-switch button")].filter((b) => b.getAttribute("aria-pressed") === "true").map((b) => b.dataset.lang),
      langButtons: [...d.querySelectorAll("#lang-switch button")].map((b) => ({ lang: b.dataset.lang, text: b.textContent, type: b.type })),
      switchLabel: q("#lang-switch").getAttribute("aria-label"),
      heading: text("#page-title"), tabLive: text("#tab-live"), tabHist: text("#tab-hist"),
      period: text("#lookback-label"), options: [...sel.options].map((o) => o.textContent),
      dates: text("#window-dates"), startIso: q("#win-start") ? q("#win-start").dataset.iso : null,
      app: q("#app").hidden ? null : text("#app"), hist: q("#hist").hidden ? null : text("#hist"),
      pollCard: text("#poll-reference"), tip: q("#tip").style.display === "block" ? text("#tip") : null,
      notCollected: text("#window-unavailable"), histMissing: text("#hist-missing"),
      i18nLeft: d.querySelectorAll("[data-i18n]").length,
    });
  };
  snap("load");
  for (const a of v.actions || []) {
    if (a.lang) q(`#lang-switch button[data-lang="${a.lang}"]`).click();
    if (a.tab) q(`#tab-${a.tab}`).click();
    if (a.window) { const sel = q("#lookback"); sel.value = a.window; sel.dispatchEvent(new w.Event("change")); }
    if (a.hover) {
      const hit = d.querySelector(`${a.hover} svg rect[fill="transparent"]`);
      if (hit) hit.dispatchEvent(new w.MouseEvent("mousemove", { clientX: 10, clientY: 10, bubbles: true }));
    }
    if (a.resize) { w.innerWidth = a.resize; w.dispatchEvent(new w.Event("resize")); }
    snap(JSON.stringify(a));
  }
  out.push({ errors, steps });
  w.close();
}
console.log(JSON.stringify(out));
