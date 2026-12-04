// Read the live tab's methodology panels (#12) in jsdom and print them as JSON: for each language and
// lookback window, which panels exist, their text, and what a "How it's calculated" button opens.
// Used by test_methodology.py when node and jsdom are available.
//
//   node tools/methodology_panels.js runs/latest/dashboard.html
const { JSDOM, VirtualConsole } = require("jsdom");
const fs = require("fs");

const html = fs.readFileSync(process.argv[2], "utf8");
const out = { errors: [], views: [] };
for (const lang of ["en", "fr", "zh-CN"]) {
  const vc = new VirtualConsole();
  vc.on("jsdomError", (e) => out.errors.push(String(e.message || e)));
  const dom = new JSDOM(html, { runScripts: "dangerously", virtualConsole: vc, pretendToBeVisual: true,
                                url: `http://localhost/?lang=${lang}` });
  const d = dom.window.document, sel = d.querySelector("#lookback");
  for (const w of [...sel.options].map((o) => o.value)) {
    sel.value = w; sel.dispatchEvent(new dom.window.Event("change"));
    const card = d.querySelector("#methodology");
    const sections = card ? [...card.querySelectorAll("details.method")] : [];
    const view = {
      lang, window: w, present: !!card, heading: card ? card.querySelector("h2").textContent : null,
      sections: sections.map((s) => ({ id: s.id, open: s.open, summary: s.querySelector("summary").textContent,
                                       items: [...s.querySelectorAll("li")].map((li) => li.textContent.replace(/\s+/g, " ").trim()) })),
      buttons: [...d.querySelectorAll("#app .method-link")].map((b) => ({ method: b.dataset.method, text: b.textContent,
                                                                          card: b.closest(".card") && b.closest(".card").id })),
      opened: {},
    };
    for (const b of d.querySelectorAll("#app .method-link")) {      // each button opens its own panel
      sections.forEach((s) => { s.open = false; });
      b.click();
      view.opened[b.dataset.method] = sections.filter((s) => s.open).map((s) => s.id);
    }
    view.hash = dom.window.location.hash;
    out.views.push(view);
  }
  dom.window.close();
}
process.stdout.write(JSON.stringify(out));
