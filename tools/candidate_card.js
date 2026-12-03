// Read the candidate reference card (#12) of a generated dashboard in jsdom and print it as JSON, for
// each lookback window and language. Used by test_candidates.py when node and jsdom are available.
//
//   node tools/candidate_card.js runs/latest/dashboard.html
const { JSDOM, VirtualConsole } = require("jsdom");
const fs = require("fs");

const html = fs.readFileSync(process.argv[2], "utf8");
const out = { errors: [], views: [] };
for (const lang of ["en", "fr", "zh-CN"]) {
  const vc = new VirtualConsole();
  vc.on("jsdomError", (e) => out.errors.push(String(e.message || e)));
  const dom = new JSDOM(html, { runScripts: "dangerously", virtualConsole: vc, pretendToBeVisual: true,
                                url: `http://localhost/?lang=${lang}` });
  const d = dom.window.document;
  const sel = d.querySelector("#lookback");
  const windows = sel ? [...sel.options].map((o) => o.value) : [""];
  for (const w of windows) {
    if (sel && w) { sel.value = w; sel.dispatchEvent(new dom.window.Event("change")); }
    const card = d.querySelector("#candidate-reference");
    out.views.push({
      lang, window: w, present: !!card,
      heading: card ? card.querySelector("h2").textContent : null,
      sub: card ? card.querySelector(".sub").textContent.replace(/\s+/g, " ").trim() : null,
      rows: card ? [...card.querySelectorAll("tbody tr")].map((tr) => ({
        name: tr.dataset.candidate, scenario: tr.dataset.scenario === "1", noYoutube: tr.dataset.noYoutube === "1",
        cells: [...tr.children].map((td) => td.textContent.replace(/\s+/g, " ").trim()),
        links: [...tr.querySelectorAll("a")].map((a) => ({ href: a.href, rel: a.rel, target: a.target })),
      })) : [],
    });
  }
  dom.window.close();
}
process.stdout.write(JSON.stringify(out));
