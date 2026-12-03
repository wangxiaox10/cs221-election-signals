// Drive a generated dashboard in jsdom: load it, switch tabs and lookback windows, and print what
// each state shows as JSON. Used by test_lookback_backtest.py when node and jsdom are available
// (npm install jsdom); the Python tests skip this check otherwise.
//
//   node tools/dashboard_nav.js runs/latest/dashboard.html
const { JSDOM, VirtualConsole } = require("jsdom");
const fs = require("fs");

const vc = new VirtualConsole();
const errors = [];
vc.on("jsdomError", (e) => errors.push(String(e.message || e)));
const dom = new JSDOM(fs.readFileSync(process.argv[2], "utf8"),
  { runScripts: "dangerously", virtualConsole: vc, pretendToBeVisual: true, url: "http://localhost/" });
const w = dom.window, d = w.document;
const sel = d.getElementById("lookback");
const text = (q) => { const n = d.querySelector(q); return n ? n.textContent : null; };
const iso = (q) => { const n = d.querySelector(q); return n ? n.dataset.iso : null; };
const steps = [];
function snap(tag) {
  steps.push({
    tag, tab: d.getElementById("app").hidden ? "hist" : "live", window: sel.value,
    options: [...sel.options].map((o) => o.value),
    start: text("#win-start"), end: text("#win-end"), dates: text("#window-dates"),
    startIso: iso("#win-start"), endIso: iso("#win-end"), lang: d.documentElement.lang,
    live: { share: !!d.querySelector("#app #share"), notCollected: !!d.querySelector("#app #window-unavailable"),
            pollCard: !!d.querySelector("#app #poll-reference"), stanceUnavailable: !!d.querySelector("#app #stance-unavailable"),
            stanceCard: !!d.querySelector("#app #stance"), rows: d.querySelectorAll("#app #share svg text.lbl").length },
    hist: { rows: d.querySelectorAll("#hist #hist-table tbody tr").length, missing: !!d.querySelector("#hist #hist-missing"),
            maeAttention: text("#hist #mae-attention .v"), maeStance: text("#hist #mae-attention_stance .v"),
            maeUniform: text("#hist #mae-uniform .v"), unavailable: text("#hist #hist-unavailable"),
            partial: !!d.querySelector("#hist #hist-partial"), how: !!d.querySelector("#hist #hist-how") },
  });
}
const pick = (v) => { sel.value = v; sel.dispatchEvent(new w.Event("change")); };
snap("load");
for (const v of ["7", "14", "30"]) { pick(v); snap(`live-${v}`); }
d.getElementById("tab-hist").click(); snap("hist-30");
for (const v of ["7", "14", "30"]) { pick(v); snap(`hist-${v}`); }
pick("7"); d.getElementById("tab-live").click(); snap("live-again-7");
console.log(JSON.stringify({ errors, hash: w.location.hash, steps }));
