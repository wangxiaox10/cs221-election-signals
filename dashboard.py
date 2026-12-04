"""
dashboard.py — build a self-contained HTML dashboard from the ranker's output.

    from dashboard import build_dashboard
    html = build_dashboard(rows, ranking, calib=None, meta={...})

No external requests: data and chart code are inlined, so the file opens offline and can be
shared by email. Light/dark follows the OS setting. English by default, with French and Simplified
Chinese from the language switch; all text comes from the shared catalog in i18n.py (#38).
"""
from __future__ import annotations

import html as _html
import json
import os
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import i18n
import signup

MAX_SERIES = 8          # categorical palette has 8 slots; the rest fold into "Other"
CANDIDATES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "candidates_2027.json")
CANDIDATE_POSITIONS = ("far_left", "radical_left", "left", "centre_left", "ecologist", "centre", "centre_right",
                       "right", "sovereigntist", "far_right", "unaligned")
CANDIDATE_STATUSES = ("declared", "withdrawn")
CANDIDATE_NOTES = ("outside_primary", "primary_winner", "separate_after_primary", "independent_run", "own_movement")
CANDIDATE_CAVEATS = ("eligibility_pending",)
TREND_SERIES = 6


def _week_start(iso: str) -> str:
    d = datetime.fromisoformat(iso.replace("Z", "+00:00")).date()
    return (d - timedelta(days=d.weekday())).isoformat()


def prepare(rows, ranking, calib=None, meta=None) -> dict:
    top = [r["candidate"] for r in ranking[:MAX_SERIES]]
    color = {c: i for i, c in enumerate(top)}            # identity → slot, fixed for every chart

    # weekly trend: undo recency decay, so each week shows its own attention
    wk = defaultdict(lambda: defaultdict(float))
    for r in rows:
        w = r["weight"] / max(r.get("recency", 1.0), 1e-12)
        for c, a in r["attr"].items():
            wk[_week_start(r["published"])][c] += a * w
    weeks = sorted(wk)
    trend_c = top[:TREND_SERIES]
    trend = {"weeks": weeks, "series": [
        {"name": c, "slot": color[c],
         "values": [round(100 * wk[w][c] / (sum(wk[w].values()) or 1), 2) for w in weeks]}
        for c in trend_c]}

    # channel × candidate: share of each channel's attention
    ch = defaultdict(lambda: defaultdict(float))
    for r in rows:
        for c, a in r["attr"].items():
            ch[r["channel"]][c if c in color else "Other"] += a * r["weight"]
    cols = top + (["Other"] if any("Other" in v for v in ch.values()) else [])
    channels = sorted(ch, key=lambda k: -sum(ch[k].values()))
    heat = {"channels": channels, "candidates": cols,
            "values": [[round(100 * ch[k][c] / (sum(ch[k].values()) or 1), 1) for c in cols] for k in channels],
            "videos": [sum(1 for r in rows if r["channel"] == k) for k in channels]}

    videos = sorted(rows, key=lambda r: -r["weight"])[:30]
    vids = [{"id": r["id"], "title": r["title"], "channel": r["channel"], "views": int(r["views"]),
             "published": r["published"][:10], "weight": round(r["weight"], 2),
             "candidates": ", ".join(f"{c} {a:.0%}" for c, a in sorted(r["attr"].items(), key=lambda x: -x[1]))}
            for r in videos]

    return {
        "meta": meta or {},
        "ranking": [{**r, "share": round(100 * r["share"], 2),
                     "ci90": [round(100 * r["ci90"][0], 2), round(100 * r["ci90"][1], 2)],
                     "slot": color.get(r["candidate"], -1)} for r in ranking],
        "calib": calib and {**calib, "table": [{**t, "slot": color.get(t["candidate"], -1)} for t in calib["table"]]},
        "trend": trend, "heat": heat, "videos": vids,
        "n_videos": len(rows), "n_channels": len(channels),
    }


def _source(src, where: str) -> dict:
    url = (src or {}).get("url") or ""
    if not url.startswith("https://"):
        raise ValueError(f"{where}: a source needs an https:// url")
    return {"title": str(src.get("title") or url), "url": url}


def load_candidate_reference(path: str | None = CANDIDATES_FILE) -> dict | None:
    """The candidate card's reference data (#12): party, press-described position, candidacy status
    and source links, checked strictly so a bad entry fails the build instead of reaching the page.
    None when there's no file (the card is then left out)."""
    if not path or not os.path.isfile(path):
        return None
    raw = json.load(open(path, encoding="utf-8"))
    verified = raw.get("_verified")
    datetime.strptime(verified, "%Y-%m-%d")                     # a real date, or ValueError
    out, seen = [], set()
    for c in raw.get("candidates", []):
        name = c.get("name")
        if not name or name in seen:
            raise ValueError(f"candidate without a name or listed twice: {name!r}")
        seen.add(name)
        for field, allowed in (("position", CANDIDATE_POSITIONS), ("status", CANDIDATE_STATUSES)):
            if c.get(field) not in allowed:
                raise ValueError(f"{name}: {field} {c.get(field)!r} is not one of {allowed}")
        if c.get("note") not in (None, *CANDIDATE_NOTES) or c.get("caveat") not in (None, *CANDIDATE_CAVEATS):
            raise ValueError(f"{name}: unknown note or caveat")
        if c.get("declared"):
            datetime.strptime(c["declared"], "%Y-%m-%d")
        sources = [_source(x, name) for x in c.get("status_sources") or []]
        if not sources:
            raise ValueError(f"{name}: the candidacy status needs a source")
        out.append({"name": name, "party": c.get("party"), "party_short": c.get("party_short"),
                    "position": c["position"], "position_source": _source(c.get("position_source"), name),
                    "status": c["status"], "declared": c.get("declared"), "status_sources": sources,
                    "note": c.get("note"), "caveat": c.get("caveat")})
    return {"verified": verified, "candidates": out}


def _pct(x) -> str:
    return "—" if x is None else f"{float(x):.1f}%"


def _tspan(key: str, lang: str, tag: str = "span", attrs: str = "", **args) -> str:
    """A translatable element: its text in `lang` now, re-rendered by the page for the selected language."""
    a = _html.escape(json.dumps(args, ensure_ascii=False), quote=True)
    return f'<{tag}{attrs} data-i18n="{key}" data-i18n-args="{a}">{i18n.t(key, lang, **args)}</{tag}>'


def _pct_cell(x, bold=False) -> str:
    v = _pct(x)
    inner = f"<b>{v}</b>" if bold else v
    return f'<td class="num"{"" if x is None else f" data-pct={chr(34)}{float(x)}{chr(34)}"}>{inner}</td>'


def render_poll_reference(meta: dict | None, lang: str = i18n.DEFAULT) -> str:
    """The reference-poll card as static HTML, rendered whenever the poll average has values.

    Rendered here rather than in the page script so it can't be silently skipped: a flat polls file
    ({candidate: %}) or an older one without per-poll shares has an average but no detailed rows, and
    then gets an average-only table. The script only moves the card into place, and re-renders its
    `data-i18n`, `data-pct` and `data-day` parts in the selected language (#38)."""
    meta = meta or {}
    pr = meta.get("poll_reference") or {}
    average = {k: v for k, v in (pr.get("average") or {}).items() if v is not None}
    if not average:
        return ""
    e = _html.escape
    polls = [p for p in pr.get("polls") or [] if p.get("shares")]
    ve = meta.get("vote_estimate") or {}
    est = {r["candidate"]: r["estimate_on_poll_field"] for r in ve.get("table", [])
           if r.get("estimate_on_poll_field") is not None}
    pc = meta.get("poll_calibration") or {}
    note = ""
    if pc.get("available") is False:
        missing = pc.get("missing_youtube") or []
        note = " " + _tspan("pollref.calib_missing", lang, shared=pc.get("shared", 0), needed=pc.get("needed", 3),
                            missing={"$t": "pollref.calib_missing_list", "args": {"names": e(", ".join(missing))}}
                            if missing else "")
    src = e(pr.get("source") or "—")
    source = {"$t": "pollref.as_of", "args": {"source": src, "date": {"$day": str(pr["as_of"])}}} if pr.get("as_of") else src
    if polls:
        lead = _tspan("pollref.lead.polls", lang, n=len(polls), est={"$t": "pollref.lead.polls_est"} if est else "")
    else:
        lead = _tspan("pollref.lead.flat", lang, est={"$t": "pollref.lead.flat_est"} if est else "")

    def link(u):
        return u if isinstance(u, str) and u.startswith(("http://", "https://")) else None
    head = "".join(
        f'<th class="num">{e(p.get("institute", "?"))}<br><span class="sub"><span data-day="{e(str(p.get("end", "")))}">'
        f'{e(str(p.get("end", "")))}</span> · n={e(str(p.get("sample", "?")))}'
        + (f' · <a href="{e(link(p.get("link")))}" target="_blank" rel="noopener">{_tspan("pollref.notice", lang)}</a>'
           if link(p.get("link")) else "")
        + "</span></th>" for p in polls)
    body = []
    for n in sorted(average, key=lambda k: -average[k]):
        cells = "".join(_pct_cell(p["shares"].get(n)) for p in polls)
        body.append(f'<tr><td>{e(n)}</td>{cells}{_pct_cell(average[n], bold=True)}'
                    + (_pct_cell(est.get(n)) if est else "") + "</tr>")
    avg_head = _tspan("pollref.avg.weighted" if polls else "pollref.avg.plain", lang, tag="th", attrs=' class="num"')
    est_head = _tspan("pollref.est", lang, tag="th", attrs=' class="num"') if est else ""
    return (f'<div class="card" id="poll-reference">{_tspan("pollref.h", lang, tag="h2")}'
            f'<p class="sub">{lead} {_tspan("pollref.source", lang, source=source)} '
            f'{_tspan("pollref.window_note", lang)}{note}</p><div class="scroll">'
            f'<table class="poll-reference-table"><thead><tr>{_tspan("col.candidate", lang, tag="th")}{head}{avg_head}'
            f'{est_head}</tr></thead><tbody>{"".join(body)}</tbody></table></div></div>')


def build_dashboard(rows, ranking, calib=None, meta=None, windows=None, default_window=None, backtest=None,
                    candidates: str | None = CANDIDATES_FILE) -> str:
    """Two tabs: the current outlook (one precomputed view per lookback window) and the Historical
    Backtests tab (a saved backtest_report.py report, or the official-results-only fallback).

    Without `windows`, the single (rows, ranking, calib, meta) view becomes the only window. Every
    window's data is bundled, so switching is immediate and offline, and a window that wasn't
    collected carries only its dates and state, never another window's numbers.

    The page is in English by default, with French and Simplified Chinese one click away (#38): the
    translation catalog is embedded, so switching language is offline too."""
    meta = meta or {}
    if windows is None:
        w = str(meta.get("window_days", 30))
        windows = {w: {**prepare(rows, ranking, calib, meta), "days": int(w), "start": meta.get("window_start"),
                       "end": meta.get("window_end"), "state": meta.get("window_state", "complete")}}
        default_window = w
    if backtest is None:
        from backtest_report import empty_report
        backtest = empty_report()
    custom = meta.get("title")          # a caller's own title is shown as is; the default one is translated
    title = _html.escape(custom or i18n.t("title", i18n.DEFAULT))
    data = {"title": custom, "windows": windows, "candidates": load_candidate_reference(candidates),
            "default_window": str(default_window or next(iter(windows))), "backtest": backtest,
            "demo": bool(meta.get("demo")), "poll_reference": meta.get("poll_reference")}
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    catalog = json.dumps(i18n.catalog(), ensure_ascii=False).replace("</", "<\\/")
    return (TEMPLATE.replace("__TITLE__", title).replace("__LANG__", i18n.DEFAULT)
            .replace("__POLL_REFERENCE__", render_poll_reference(meta))
            .replace("__SIGNUP__", signup.render_card(lang=i18n.DEFAULT))
            .replace("__I18N__", catalog).replace("__DATA__", payload))


WINDOW_KEYS = {"7": "tr.period.1", "14": "tr.period.2", "30": "tr.period.4"}   # lookback → number of complete weeks


def build_history_dashboard(trends: dict, backtest=None, generated_at: str | None = None,
                            default_window: str = "30", outlook: dict | None = None,
                            candidates: str | None = CANDIDATES_FILE) -> str:
    """Render the saved outlook charts, weekly stance trends and the Historical tab."""
    from datetime import date, datetime, time
    import trend_history as th
    if backtest is None:
        from backtest_report import empty_report
        backtest = empty_report()
    windows = {}
    for w, r in trends["rankings"].items():
        start = end = None
        if r.get("span"):
            first = datetime.combine(date.fromisoformat(r["span"][0]), time(0), tzinfo=th.PARIS)
            last = datetime.combine(date.fromisoformat(r["span"][-1]), time(0), tzinfo=th.PARIS)
            start, end = th._iso(first), th._iso(th.week_end(last))
        windows[w] = {"kind": "commenters", "days": int(w), "start": start, "end": end, **r}
    outlook_windows = (outlook or {}).get("windows") or {}
    data = {"title": None, "windows": outlook_windows or windows, "default_window": default_window,
            "backtest": backtest, "trends": trends, "meta": {"generated_at": generated_at or ""},
            "demo": False, "candidates": load_candidate_reference(candidates)}
    if outlook_windows:
        data["trend_windows"] = windows
        data["trend_window_keys"] = WINDOW_KEYS
    else:
        data["window_keys"] = WINDOW_KEYS
    outlook_meta = (outlook_windows.get(default_window, {}).get("meta")
                    or outlook_windows.get((outlook or {}).get("default_window"), {}).get("meta")
                    or {})
    data["poll_reference"] = outlook_meta.get("poll_reference")
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    catalog = json.dumps(i18n.catalog(), ensure_ascii=False).replace("</", "<\\/")
    return (TEMPLATE.replace("__TITLE__", _html.escape(i18n.t("title", i18n.DEFAULT))).replace("__LANG__", i18n.DEFAULT)
            .replace("__POLL_REFERENCE__", render_poll_reference(outlook_meta))
            .replace("__SIGNUP__", signup.render_card(lang=i18n.DEFAULT))
            .replace("__I18N__", catalog).replace("__DATA__", payload))


TRENDS_JS = r'''// ---------------------------------------------------------------- stance trends (stored weekly totals, #34)
const ARROW = {up:'↑', down:'↓', stable:'→', insufficient:'·'};
const CALL_COL = {up:'var(--s2)', down:'var(--s7)', stable:'var(--sx)', insufficient:'var(--mid)'};
const callLabel = (c) => t('tr.call.' + c);
const share = (x, d=0) => x == null ? '—' : pct(100*x, d);          // a 0–1 share as a percentage
const sptsShare = (x, d=1) => x == null ? '—' : spts(100*x, d);     // a 0–1 change in percentage points
const rate = (x) => x == null ? '—' : pct(100*x, 0);
const weekOf = (w) => t('tr.week_of', {d: dayShort(w)});
const weekList = (ws) => (ws || []).map(dayShort).join(', ') || '—';

function renderCommenters(D, section){
  const app = section || document.getElementById('app');
  if (!section) {
    const keep = document.getElementById('poll-reference');
    if (keep) document.getElementById('static-cards').appendChild(keep);
    app.innerHTML = '';
  }
  const drawOutlook = section ? CURRENT_DRAW : null;
  const T = ALL.trends || {}, R = D.rows || [];
  app.appendChild($(`<div><p class="sub">${t('tr.generated', {at: esc((ALL.meta||{}).generated_at || '')})}</p></div>`));
  app.appendChild($(`<div class="banner" id="not-from-youtube">${t('tr.banner')} ${t('tr.disclosure')}</div>`));
  const out = Object.entries(D.left_out || {});
  if (D.state === 'empty') app.appendChild($(`<div class="banner" id="${section ? 'weekly-window-empty' : 'window-empty'}">${t('tr.window.empty')}</div>`));
  else if (D.state === 'partial') app.appendChild($(`<div class="banner" id="${section ? 'weekly-window-partial' : 'window-partial'}">${t('tr.window.partial', {k: D.reason.complete, n: D.reason.of})}${out.length ? ' ' + t('tr.window.left_out', {weeks: out.map(([w, c]) => `${esc(dayShort(w))} (${t('tr.cov.' + c)})`).join(', ')}) : ''}</div>`));
  const cur = T.current_week, curTot = cur ? Object.values(T.series || {}).reduce((s, xs) => s + ((xs.find(p => p.week === cur) || {}).commenters || 0), 0) : 0;
  const tiles = $(`<div class="tiles"></div>`); app.appendChild(tiles);
  const add = (k, v, n, id) => tiles.appendChild($(`<div class="tile"${id?` id="${id}"`:''}><div class="k">${k}</div><div class="v">${v}</div><div class="n">${n||''}</div></div>`));
  if (R[0]) add(t('tr.tile.lead'), esc(R[0].candidate), t('tr.tile.lead_n', {v: pct(R[0].share)}), section ? 'commenter-lead' : 'lead');
  add(t('tr.tile.total'), fmtN(D.total || 0), t('tr.tile.total_n', {n: (D.weeks||[]).length, weeks: weekList(D.weeks)}));
  add(t('tr.tile.current'), cur ? int(curTot) : '—', cur ? t('tr.tile.current_n', {d: dayShort(cur)}) : t('tr.tile.current_none'), 'current-week');
  const card = (id, h, sub, parent=app) => { const c = $(`<div class="card" id="${id}"><h2>${h}</h2><p class="sub">${sub}</p><div class="chart"></div></div>`); parent.appendChild(c); return c.querySelector('.chart'); };
  const cShare = R.length ? card('cshare', t('tr.cshare.h'), t('tr.cshare.sub')) : null;
  const draws = renderTrendCards(app, card);
  if (!section) renderCandidates(null, app);       // weekly-only page: reference data, no window coverage
  function drawCShare(host){
    host.innerHTML=''; const W = host.clientWidth || 640, rowH = 28, L = Math.min(170, W*0.38), Rm = 56, T0 = 8;
    const H = T0 + R.length*rowH + 24, svg = el('svg', {width:W, height:H}, host);
    const sc = niceScale(Math.max(...R.map(r => r.ci90[1]), ...R.map(r=>r.share))), x = v => L + (W-L-Rm) * v / sc.max;
    for (let i=0;i<=sc.k;i++){ const v = sc.step*i, X = x(v); el('line',{x1:X,x2:X,y1:T0,y2:H-20,stroke:'var(--grid)'},svg); txt(svg,X,H-6,tick(v,sc.step),{'text-anchor':'middle'}); }
    R.forEach((r,i)=>{ const y = T0 + i*rowH, cy = y + rowH/2;
      txt(svg, L-8, cy+4, W < 560 ? short(r.candidate) : r.candidate, {'text-anchor':'end', class:'lbl'});
      el('rect',{x:L, y:y+7, width:Math.max(2,x(r.share)-L), height:rowH-14, rx:4, fill:'var(--s0)'},svg);
      el('line',{x1:x(r.ci90[0]),x2:x(r.ci90[1]),y1:cy,y2:cy,stroke:'var(--text-secondary)','stroke-width':1.5},svg);
      txt(svg, Math.max(x(r.share), x(r.ci90[1]))+6, cy+4, pct(r.share), {class:'lbl'});
      const hit = el('rect',{x:0,y,width:W,height:rowH,fill:'transparent'},svg);
      hit.addEventListener('mousemove',e=>showTip(e,`<b>${esc(r.candidate)}</b>${t('tr.cshare.tip', {n: int(r.commenters), v: pct(r.share), lo: fmt(r.ci90[0]), hi: fmt(r.ci90[1]), e: int(r.expressed), s: share(r.support_share)})}`));
      hit.addEventListener('mouseleave',hideTip); });
  }
  const drawCommenters = () => { if (cShare) drawCShare(cShare); draws.forEach(f => f()); };
  CURRENT_DRAW = () => { if (drawOutlook) drawOutlook(); drawCommenters(); };
  drawCommenters();
}

function renderTrendCards(app, card){
  const T = ALL.trends; if (!T) return [];
  const draws = [], C = T.calls, note = T.calls_note || {}, rule = T.rule || {};
  // 1. who is going up, who is going down
  const cMove = card('movers', t('tr.movers.h'),
    C ? t('tr.movers.sub', {a: dayShort(C.based_on[0]), b: dayShort(C.based_on[1]), tau: fmt(100*rule.tau_youtube,0), min: rule.min_expressed})
      : t('tr.movers.none'));
  if (note.status === 'stale') cMove.parentNode.insertBefore($(`<div class="banner" id="movers-stale">${t('tr.movers.stale', {week: dayShort(note.week), blocked: dayShort(note.blocked_by), why: t('tr.cov.' + (note.coverage || 'missing'))})}</div>`), cMove);
  if (C) {
    const rows = C.calls.filter(r => r.call !== 'insufficient').sort((a,b) => b.delta - a.delta), thin = C.calls.filter(r => r.call === 'insufficient');
    cMove.parentNode.appendChild($(`<p class="sub" id="movers-insufficient">${thin.length ? t('tr.movers.thin', {names: thin.map(r => esc(r.candidate)).join(', ')}) : ''}</p>`));
    draws.push(() => {
      cMove.innerHTML = ''; if (!rows.length) { cMove.appendChild($(`<p class="sub">${t('tr.movers.empty')}</p>`)); return; }
      cMove.appendChild($(`<div class="legend"><span><i style="background:${CALL_COL.up}"></i>${callLabel('up')}</span><span><i style="background:${CALL_COL.stable}"></i>${callLabel('stable')}</span><span><i style="background:${CALL_COL.down}"></i>${callLabel('down')}</span></div>`));
      const W = cMove.clientWidth || 640, rowH = 28, L = Math.min(170, W*0.36), T0 = 6, H = T0 + rows.length*rowH + 24, svg = el('svg',{width:W,height:H},cMove);
      const pad = 64, half = (W - L - 2*pad) / 2, m = Math.max(rule.tau_youtube * 2, ...rows.map(r => Math.abs(r.delta))), mid = L + pad + half, x = v => mid + half * v / m;
      el('line',{x1:mid,x2:mid,y1:T0,y2:H-20,stroke:'var(--axis)'},svg);
      for (const v of [-rule.tau_youtube, rule.tau_youtube]) el('line',{x1:x(v),x2:x(v),y1:T0,y2:H-20,stroke:'var(--grid)','stroke-dasharray':'3 3'},svg);
      txt(svg, x(-m), H-6, sptsShare(-m, 0), {'text-anchor':'start'}); txt(svg, x(m), H-6, sptsShare(m, 0), {'text-anchor':'end'});
      rows.forEach((r,i) => { const y = T0 + i*rowH, cy = y + rowH/2, x0 = x(Math.min(0, r.delta)), x1 = x(Math.max(0, r.delta));
        txt(svg, L-8, cy+4, `${ARROW[r.call]} ${W < 560 ? short(r.candidate) : r.candidate}`, {'text-anchor':'end', class:'lbl'});
        el('rect',{x:x0, y:y+7, width:Math.max(2, x1-x0), height:rowH-14, rx:3, fill:CALL_COL[r.call]},svg);
        const v = txt(svg, r.delta >= 0 ? x1+6 : x0-6, cy+4, sptsShare(r.delta), {class:'lbl','text-anchor': r.delta >= 0 ? 'start' : 'end'});
        // a long negative value that would run into the candidate's name goes right of the zero line instead
        if (r.delta < 0 && v.getComputedTextLength && x0 - 6 - v.getComputedTextLength() < L + 4) { v.setAttribute('x', mid + 6); v.setAttribute('text-anchor', 'start'); }
        const hit = el('rect',{x:0,y,width:W,height:rowH,fill:'transparent'},svg);
        hit.addEventListener('mousemove',e=>showTip(e,`<b>${esc(r.candidate)}</b>${callLabel(r.call)}<br>${t('tr.movers.tip', {a: share(r.share[0]), b: share(r.share[1]), e1: int(r.expressed[0]), e2: int(r.expressed[1])})}`));
        hit.addEventListener('mouseleave',hideTip); });
    });
  }
  // 2. week by week, per candidate (small multiples); a week that isn't complete breaks the line
  const S = T.series || {}, cands = Object.keys(S).filter(c => S[c].some(p => (p.expressed||0) > 0));
  if (cands.length) {
    const host = card('spark', t('tr.spark.h'), t('tr.spark.sub'));
    const callOf = Object.fromEntries((C ? C.calls : []).map(r => [r.candidate, r.call]));
    draws.push(() => {
      host.innerHTML = ''; const grid = $(`<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:10px"></div>`); host.appendChild(grid);
      const weeks = T.weeks || [];
      cands.forEach(c => {
        const box = $(`<div class="spark-cell"><div style="font-size:12px"><b>${esc(c)}</b> <span style="color:${CALL_COL[callOf[c]] || 'var(--text-secondary)'}">${ARROW[callOf[c]] || ''}</span></div></div>`); grid.appendChild(box);
        const W = 170, H = 64, P = 6, svg = el('svg',{width:W,height:H},box), pts = S[c].filter(p => p.coverage === 'complete' || p.coverage === 'partial');
        const xi = w => P + (W - 2*P) * (weeks.length > 1 ? weeks.indexOf(w) / (weeks.length - 1) : .5), y = v => H - P - (H - 2*P) * v;
        el('line',{x1:P,x2:W-P,y1:y(.5),y2:y(.5),stroke:'var(--grid)'},svg);
        const band = pts.filter(p => p.interval90).map(p => [xi(p.week), y(p.interval90[1])]).concat(pts.filter(p => p.interval90).slice().reverse().map(p => [xi(p.week), y(p.interval90[0])]));
        if (band.length > 2) el('polygon',{points: band.map(q => q.join(',')).join(' '), fill:'var(--s0)', 'fill-opacity':.15},svg);
        let run = [];                                   // consecutive complete weeks only
        const flush = () => { if (run.length > 1) el('polyline',{points: run.map(p => `${xi(p.week)},${y(p.support_share_shrunk)}`).join(' '), fill:'none', stroke:'var(--s0)', 'stroke-width':2},svg); run = []; };
        weeks.forEach(w => { const p = pts.find(q => q.week === w); if (p && p.coverage === 'complete') run.push(p); else flush(); }); flush();
        pts.forEach(p => { const k = el('circle',{cx:xi(p.week), cy:y(p.support_share_shrunk), r:3, fill: p.coverage === 'complete' ? 'var(--s0)' : 'var(--surface-1)', stroke:'var(--s0)','stroke-width':1.5},svg);
          k.addEventListener('mousemove',e=>showTip(e,`<b>${esc(c)}</b>${weekOf(p.week)}${p.coverage === 'complete' ? '' : ' ' + t('tr.spark.running')}<br>${t('tr.spark.tip', {s: share(p.support_share_shrunk), lo: share(p.interval90[0]), hi: share(p.interval90[1]), e: int(p.expressed)})}`));
          k.addEventListener('mouseleave',hideTip); });
      });
    });
    const gaps = Object.entries(T.gaps || {});
    if (gaps.length) host.parentNode.appendChild($(`<p class="sub" id="spark-gaps">${t('tr.spark.gaps', {weeks: gaps.map(([w, c]) => `${esc(dayShort(w))} (${t('tr.cov.' + c)})`).join(', ')})}</p>`));
  }
  // 3. last week's calls vs the latest poll (live record, last 4 weeks of calls)
  const L = (T.live || {}).sets || [], last = L[L.length - 1], scored = L.filter(s => s.status === 'scored'), lastScored = scored[scored.length - 1];
  const cv = card('calls-vs-poll', t('tr.calls.h'), t('tr.calls.sub', {tau: fmt(rule.tau_poll,0), keep: T.keep_days || 28}));
  const sm = (T.live || {}).summary || {};
  const rateTile = (id, k, v, n) => `<div class="tile" id="${id}"><div class="k">${k}</div><div class="v">${rate(v)}</div><div class="n">${n}</div></div>`;
  cv.appendChild($(`<div class="tiles">${rateTile('hit-rule', t('tr.calls.ours'), sm.rule, t('tr.calls.checked', {n: sm.scored || 0}))}${rateTile('hit-stable', t('tr.calls.stable'), sm.stable, t('tr.calls.same'))}${rateTile('hit-momentum', t('tr.calls.momentum'), sm.momentum, t('tr.calls.same'))}</div>`));
  if (!L.length) cv.appendChild($(`<div class="banner" id="calls-none">${t('tr.calls.none')}</div>`));
  const callList = (s) => s.rows.filter(r => r.call !== 'insufficient').map(r => `${esc(short(r.candidate))} ${ARROW[r.call]}`).join(' · ');
  // calls count from the day they first appeared on the public page, not from when they were generated
  if (last && last.status === 'unpublished') cv.appendChild($(`<div class="banner" id="calls-unpublished">${t('tr.calls.unpublished', {made: esc(dt(last.made_at)), a: dayShort(last.based_on[0]), b: dayShort(last.based_on[1])})} ${callList(last)}</div>`));
  if (last && last.status === 'pending') cv.appendChild($(`<div class="banner" id="calls-pending">${t('tr.calls.pending', {at: esc(dt(last.published_at)), made: esc(dt(last.made_at)), a: dayShort(last.based_on[0]), b: dayShort(last.based_on[1])})} ${callList(last)}</div>`));
  if (lastScored) cv.appendChild(callsTable(lastScored, 'calls-table'));
  // 4. retrospective (after the fact), clearly apart
  const RS = T.retrospective || {}, rsm = RS.summary || {}, rsets = (RS.sets || []).filter(s => s.status === 'scored');
  const det = $(`<details id="retro"><summary>${t('tr.retro.summary', {n: rsm.scored || 0, rule: rate(rsm.rule), stable: rate(rsm.stable), momentum: rate(rsm.momentum)})}</summary><p class="sub">${t('tr.retro.note')}</p></details>`);
  rsets.forEach((s, i) => det.appendChild(callsTable(s, `retro-table-${i}`)));
  cv.parentNode.appendChild(det);
  // 5. method
  app.appendChild($(`<div class="card" id="trend-how"><h2>${t('tr.how.h')}</h2><ul class="how">
    <li>${t('tr.how.weeks')}</li><li>${t('tr.how.count')}</li><li>${t('tr.how.shrink')}</li>
    <li>${t('tr.how.rule', {v: esc(rule.version || '')})}</li><li>${t('tr.how.retention', {keep: T.keep_days || 28})}</li>
    <li>${t('tr.disclosure')}</li></ul></div>`));
  return draws;
}

function callsTable(s, id){
  const P = s.poll || {}, Q = s.previous_poll || {};
  const res = (r) => !r.scored ? `<span class="sub">${t('tr.table.unchecked')}</span>` : r.hit ? '<b style="color:var(--s2)">✓</b>' : '<b style="color:var(--s7)">✗</b>';
  const rows = s.rows.filter(r => r.call !== 'insufficient' || r.poll_move);
  return $(`<div class="scroll" id="${id}"><p class="sub">${t('tr.table.head', {at: esc(dt(s.published_at || s.made_at)), made: esc(dt(s.made_at)), a: dayShort(s.based_on[0]), b: dayShort(s.based_on[1]), firm: esc(P.institute || ''), start: day(P.start), end: day(P.end), hyp: P.hypothesis ? ` (${esc(P.hypothesis)})` : '', prev: day(Q.start)})}${P.link ? ` · <a href="${esc(P.link)}" rel="noopener">${t('tr.table.notice')}</a>` : ''}</p>
  <table><thead><tr><th>${t('col.candidate')}</th><th>${t('tr.table.call')}</th><th class="num">${t('tr.table.poll')}</th><th>${t('tr.table.move')}</th><th>${t('tr.table.result')}</th><th>${t('tr.table.momentum')}</th></tr></thead><tbody>${rows.map(r => `<tr>
    <td>${esc(r.candidate)}</td><td style="color:${CALL_COL[r.call]}">${ARROW[r.call]} ${callLabel(r.call)}</td>
    <td class="num">${r.poll_move ? `${fmt(r.poll_before,0)} → ${pct(r.poll_now,0)} (${spts(r.poll_delta)})` : '—'}</td>
    <td>${r.poll_move ? `${ARROW[r.poll_move]} ${callLabel(r.poll_move)}` : t('tr.table.not_polled')}</td><td>${res(r)}</td>
    <td>${r.momentum_call ? ARROW[r.momentum_call] : '—'}</td></tr>`).join('')}</tbody></table></div>`);
}
'''


HIST_JS = r'''// ---------------------------------------------------------------- historical backtests (saved aggregates)
const METHOD_SLOT = {polls: 'var(--s2)', combined: 'var(--s1)', combined_attention: 'var(--s6)',
                     uniform: 'var(--sx)', attention: 'var(--s0)', attention_stance: 'var(--s3)'};
// #12: the replayed live model and the polls-only baseline first, then the YouTube-only methods
const METHOD_ORDER = ['polls', 'combined', 'combined_attention', 'uniform', 'attention', 'attention_stance'];
const POLL_METHODS = ['polls', 'combined', 'combined_attention'];
const mlabel = (m) => I18N.messages['method.' + m] ? t('method.' + m) : m;
function election(E){       // a known election's label, unit and source in the selected language; others as saved
  const k = E.key && I18N.messages[`election.${E.key}.label`] ? `election.${E.key}.` : null;
  return {label: k ? t(k + 'label') : esc(E.label || t('hist.default_label')), unit: k ? t(k + 'unit') : esc(E.unit || t('hist.default_unit')),
          source: k ? t(k + 'official_source') : esc(E.official_source || '?')};
}
function renderHist(B, w){
  const host = document.getElementById('hist'); host.innerHTML = '';
  const E = B.election || {}, W = (B.windows || {})[w], EL = election(E);
  host.appendChild($(`<div><h2>${EL.label}</h2><p class="sub">${t('hist.sub', {unit: EL.unit, vote: esc(day(E.vote_date)), cutoff: esc(dt(E.cutoff)), source: EL.source})}</p></div>`));
  if (B.status === 'missing') host.appendChild($(`<div class="banner" id="hist-missing">${t('hist.missing', {reason: esc(tdata(B.reason || '')), c1: '<code>python backtest_2022.py collect</code>', c2: '<code>python stance.py fetch --candidates 2022 --before 2022-04-08T22:00:00Z</code>', c3: '<code>python backtest_report.py</code>'})}</div>`));
  if (!W) { host.appendChild($(`<div class="banner" id="hist-window-missing">${t('hist.window_missing', {n: esc(w)})}</div>`)); CURRENT_DRAW = null; return; }
  if (W.state === 'partial') host.appendChild($(`<div class="banner" id="hist-partial">${t('hist.partial', {from: esc(dt(W.covered_from)), start: esc(dt(W.start))})}</div>`));
  if (W.state === 'empty') host.appendChild($(`<div class="banner" id="hist-empty">${t('hist.empty')}</div>`));
  const U = W.unavailable || {};
  if (Object.keys(U).length) host.appendChild($(`<div class="banner" id="hist-unavailable">${t('hist.unavailable')}<ul style="margin:4px 0 0 18px;padding:0">${Object.entries(U).map(([k,v])=>`<li>${esc(mlabel(k))} — ${esc(tdata(v))}</li>`).join('')}</ul></div>`));
  const Mt = W.methods || {}, names = Object.keys(W.official).sort((a,b)=>W.official[b]-W.official[a]);
  // poll-based methods appear once a report knows about them (scored or unavailable); older reports skip them
  const listed = METHOD_ORDER.filter(m => !POLL_METHODS.includes(m) || Mt[m] || U[m]);
  const legacyPolls = !Mt.polls && W.poll_reference ? W.poll_reference : null;
  const tiles = $(`<div class="tiles"></div>`); host.appendChild(tiles);
  const add = (k, v, n, id) => tiles.appendChild($(`<div class="tile"${id?` id="${id}"`:''}><div class="k">${k}</div><div class="v">${v}</div><div class="n">${n||''}</div></div>`));
  listed.forEach(m => add(t('hist.tile.mae', {m: esc(mlabel(m))}), Mt[m] ? upts(Mt[m].mae) : '—',
    Mt[m] ? (Mt[m].spearman == null ? t('hist.tile.order_na') : t('hist.tile.spearman', {v: fmt(Mt[m].spearman,2)})) : t('hist.tile.unavailable'), `mae-${m}`));
  if (legacyPolls) add(t('hist.tile.polls'), upts(legacyPolls.mae), t('hist.tile.polls_n'), 'mae-polls');
  const CV = W.coverage;
  if (CV) {
    const gaps = CV.collection_gaps || [], nov = CV.candidates_without_videos || [];
    host.appendChild($(`<div class="card" id="hist-coverage"><h2>${t('hist.cov.h')}</h2><p class="sub">${t('hist.cov.body', {ch: int(CV.channels), v: int(CV.videos), s: int(CV.videos_scored), x: int(CV.capped_excluded), c: int(CV.eligible_comments),
      expressed: CV.stance_commenters_expressed != null ? t('hist.cov.expressed', {n: int(CV.stance_commenters_expressed)}) : ''})}${nov.length ? ' ' + t('hist.cov.no_videos', {names: nov.map(esc).join(', ')}) : ''} ${gaps.length ? t('hist.cov.gaps', {gaps: gaps.map(g=>`${esc(g.channel)} (${esc(g.status)})`).join(', ')}) : t('hist.cov.no_gaps')}</p></div>`));
  }
  const chart = $(`<div class="card" id="hist-chart"><h2>${t('hist.chart.h')}</h2><p class="sub">${t('hist.chart.sub', {n: names.length})}</p><div class="chart"></div></div>`);
  host.appendChild(chart);
  const primary = POLL_METHODS.filter(m=>Mt[m]);
  const shown = primary.length ? primary : ['attention','attention_stance'].filter(m=>Mt[m]);
  function drawHist(){
    const h = chart.querySelector('.chart'); h.innerHTML = '';
    h.appendChild($(`<div class="legend"><span><i style="background:var(--text-primary)"></i>${t('hist.legend.official')}</span>${shown.map(m=>`<span><i style="background:${METHOD_SLOT[m]}"></i>${esc(mlabel(m))}</span>`).join('')}<span><i style="background:var(--sx)"></i>${t('hist.legend.uniform', {v: pct(100/names.length)})}</span></div>`));
    const Wd = h.clientWidth || 600, rowH = 28, L = Math.min(170, Wd*0.38), Rm = 20, T = 6, H = T + names.length*rowH + 24, svg = el('svg',{width:Wd,height:H},h);
    const vmax = Math.max(...names.map(n=>Math.max(W.official[n], ...shown.map(m=>Mt[m].shares[n])))), sc = niceScale(vmax), x = v => L + (Wd-L-Rm)*v/sc.max;
    for (let i=0;i<=sc.k;i++){ const v=sc.step*i, X=x(v); el('line',{x1:X,x2:X,y1:T,y2:H-20,stroke:'var(--grid)'},svg); txt(svg,X,H-6,tick(v,sc.step),{'text-anchor':'middle'}); }
    el('line',{x1:x(100/names.length),x2:x(100/names.length),y1:T,y2:H-20,stroke:'var(--sx)','stroke-dasharray':'4 3'},svg);
    names.forEach((n,i)=>{ const cy = T + i*rowH + rowH/2;
      txt(svg, L-8, cy+4, n, {'text-anchor':'end', class:'lbl'});
      el('line',{x1:x(W.official[n]),x2:x(W.official[n]),y1:cy-8,y2:cy+8,stroke:'var(--text-primary)','stroke-width':2.5},svg);
      shown.forEach((m,k)=> el('circle',{cx:x(Mt[m].shares[n]),cy:cy+(k-(shown.length-1)/2)*4,r:5,fill:METHOD_SLOT[m],stroke:'var(--surface-1)','stroke-width':1.5},svg));
      const hit = el('rect',{x:0,y:cy-rowH/2,width:Wd,height:rowH,fill:'transparent'},svg);
      hit.addEventListener('mousemove',e=>showTip(e,`<b>${esc(n)}</b>${t('hist.tip.official', {v: pct(W.official[n]), r: W.official_ranks[n]})}${shown.map(m=>`<br>${esc(mlabel(m))} ${pct(Mt[m].shares[n])} (${spts(Mt[m].errors[n])})`).join('')}`));
      hit.addEventListener('mouseleave',hideTip); });
  }
  const tbl = $(`<div class="card" id="hist-table"><h2>${t('hist.table.h')}</h2><p class="sub">${t('hist.table.sub')}</p><div class="scroll"></div></div>`);
  host.appendChild(tbl);
  const AS = Mt.attention_stance, P = legacyPolls;
  const DS = Mt.combined && Mt.combined.stance_effect ? Mt.combined : AS;      // Δ support: live model when there
  const cellM = (m, n) => Mt[m] ? `<td class="num">${pct(Mt[m].shares[n])}</td><td class="num">${spts(Mt[m].errors[n])}</td>` : `<td class="num">—</td><td class="num">—</td>`;
  tbl.querySelector('.scroll').innerHTML = `<table><thead><tr><th>${t('col.candidate')}</th><th class="num">${t('hist.col.official')}</th><th class="num">${t('hist.col.rank')}</th>${listed.map(m=>`<th class="num" colspan="2">${esc(mlabel(m))}</th>`).join('')}<th class="num">${t('hist.col.delta')}</th>${P?`<th class="num">${t('hist.col.polls')}</th>`:''}</tr></thead><tbody>${
    names.map(n=>`<tr data-candidate="${esc(n)}"><td>${esc(n)}</td><td class="num"><b>${pct(W.official[n])}</b></td><td class="num">${W.official_ranks[n]}</td>${listed.map(m=>cellM(m,n)).join('')}<td class="num">${DS ? spts(DS.stance_effect[n]) : '—'}</td>${P?`<td class="num">${pct(P.shares[n])}</td>`:''}</tr>`).join('')
  }</tbody><tfoot><tr><td><b>${t('hist.col.mean')}</b></td><td></td><td></td>${listed.map(m=>`<td></td><td class="num"><b>${Mt[m] ? upts(Mt[m].mae) : '—'}</b></td>`).join('')}<td></td>${P?`<td class="num">${upts(P.mae)}</td>`:''}</tr></tfoot></table>`;
  const dir = d => t(d <= -0.05 ? 'hist.dir.better' : d >= 0.05 ? 'hist.dir.worse' : 'hist.dir.same');   // shown to 0.1 pt
  if (Mt.polls && Mt.combined) {
    const d = Mt.combined.mae - Mt.polls.mae;
    tbl.appendChild($(`<p class="sub" id="vs-polls" style="margin-top:6px">${t('hist.vs_polls', {p: fmt(Mt.polls.mae), c: upts(Mt.combined.mae), dir: dir(d), d: upts(Math.abs(d))})}</p>`));
  }
  if (Mt.combined && Mt.combined_attention) {
    const d = Mt.combined.mae - Mt.combined_attention.mae;
    tbl.appendChild($(`<p class="sub" id="combined-effect" style="margin-top:6px">${t('hist.combined_effect', {a: fmt(Mt.combined_attention.mae), b: upts(Mt.combined.mae), dir: dir(d), d: upts(Math.abs(d))})}</p>`));
  }
  if (Mt.attention && AS) {
    const d = AS.mae - Mt.attention.mae;
    tbl.appendChild($(`<p class="sub" id="stance-effect" style="margin-top:6px">${t('hist.stance_effect', {a: fmt(Mt.attention.mae), b: upts(AS.mae), dir: t(d < 0 ? 'hist.dir.better' : d > 0 ? 'hist.dir.worse' : 'hist.dir.same'), d: upts(Math.abs(d))})}</p>`));
  }
  const Pm = B.parameters || {}, I = B.inputs || {};
  const fit = Pm.fit === false ? (Pm.fit_note ? esc(tdata(Pm.fit_note)) : t('hist.fit.false')) : Pm.fit === true ? t('hist.fit.true') : t('hist.fit.none');
  const PI = I.polls && typeof I.polls === 'object' ? I.polls : null;
  const CF = (Mt.combined || {}).fit, AF = (Mt.combined_attention || {}).fit;
  const pollsLi = PI && (Mt.polls || U.polls) ? `<li id="hist-how-polls">${t('hist.how.polls_baseline', {n: int(PI.n_polls || 0), as_of: esc(day(PI.as_of || '')), file: `<code>${esc(PI.file || '')}</code>`})}</li>` : '';
  const combinedLi = CF || AF ? `<li id="hist-how-combined">${t('hist.how.combined', {alpha: esc(CF ? fmtNum(CF.alpha) : '—'), beta: esc(CF ? fmtNum(CF.beta) : '—'), n: int((CF || AF).n_fit), alpha0: esc(AF ? fmtNum(AF.alpha) : '—')})}</li>` : '';
  host.appendChild($(`<div class="card how" id="hist-how"><h2>${t('hist.how.h')}</h2><ul>
    <li>${t('hist.how.window', {start: esc(dt(W.start)), cutoff: esc(dt(W.cutoff))})}</li>
    <li>${t('hist.how.attribution')}</li>
    <li>${t('hist.how.attention')}</li>
    <li>${t('hist.how.stance', {backend: esc(I.stance_backend || '—')})}</li>
    ${pollsLi}${combinedLi}
    <li>${t('hist.how.shares', {alpha: esc(fmtNum(Pm.alpha ?? 1)), beta: esc(fmtNum(Pm.beta ?? 1)), prior: esc(fmtNum(Pm.prior_strength ?? 20))})}</li>
    <li>${t('hist.how.fit', {text: fit})}</li>
    <li>${t('hist.how.one')}</li>
    <li>${t('hist.how.diff', {polls: t(I.polls ? 'hist.how.polls_yes' : 'hist.how.polls_no')})}</li>
  </ul></div>`));
  CURRENT_DRAW = drawHist; drawHist();
}'''


TEMPLATE = r"""<!DOCTYPE html>
<html lang="__LANG__"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title>
<style>
.viz-root{color-scheme:light;--page:#f9f9f9;--surface-1:#fff;--text-primary:#191919;--text-secondary:#666;
 --grid:#e7e7e7;--axis:#c2c2c2;--border:rgba(11,11,11,.10);--warn-bg:#fff7e0;
 --s0:#257de0;--s1:#f47230;--s2:#00b894;--s3:#f2a600;--s4:#ee7fac;--s5:#008a17;--s6:#6a4ce2;--s7:#ec4647;--sx:#9a9a9a;
 --q1:#cce3fd;--q2:#84b9f3;--q3:#338ced;--q4:#1b64be;--q5:#0e3d7e;--pos:#257de0;--neg:#ec4647;--mid:#d9d9d9}
@media (prefers-color-scheme:dark){.viz-root{color-scheme:dark;--page:#0b0b0b;--surface-1:#191919;--text-primary:#efefef;
 --text-secondary:#9c9c9c;--grid:#303030;--axis:#474747;--border:rgba(255,255,255,.10);--warn-bg:#2b2412;
 --s0:#338ced;--s1:#e76624;--s2:#00a888;--s3:#d28e05;--s4:#e24d8b;--s5:#0aac23;--s6:#9887ef;--s7:#eb6263;--sx:#777;
 --q1:#16263b;--q2:#1757ac;--q3:#257de0;--q4:#6aabf1;--q5:#cce3fd;--pos:#338ced;--neg:#eb6263;--mid:#383838}}
*{box-sizing:border-box}
body{margin:0}
.viz-root{background:var(--page);color:var(--text-primary);font:14px/1.45 system-ui,-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei","Noto Sans CJK SC",sans-serif;
 padding:24px;min-height:100vh}
.wrap{max-width:1200px;margin:0 auto}
h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:0 0 2px}
.head{display:flex;flex-wrap:wrap;gap:8px 16px;align-items:center;justify-content:space-between;margin-bottom:4px}
.langs{display:inline-flex;border:1px solid var(--border);border-radius:8px;overflow:hidden;background:var(--surface-1)}
.langs button{font:inherit;font-size:13px;min-height:36px;min-width:44px;padding:6px 12px;border:0;background:none;color:var(--text-secondary);cursor:pointer}
.langs button+button{border-left:1px solid var(--border)}
.langs button[aria-pressed="true"]{background:var(--s0);color:#fff;font-weight:600}
.langs button:focus-visible,.tabs button:focus-visible{outline:2px solid var(--s0);outline-offset:-2px}
.sub{color:var(--text-secondary);font-size:13px;margin:0 0 12px}
.banner{background:var(--warn-bg);border:1px solid var(--border);border-radius:8px;padding:10px 14px;margin:12px 0 16px;font-size:13px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin:16px 0}
.tile{background:var(--surface-1);border:1px solid var(--border);border-radius:10px;padding:14px 16px}
.tile .k{color:var(--text-secondary);font-size:12px}.tile .v{font-size:26px;font-weight:600;margin-top:2px}
.tile .n{color:var(--text-secondary);font-size:12px}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:16px}
.card{background:var(--surface-1);border:1px solid var(--border);border-radius:10px;padding:16px;margin-bottom:16px;min-width:0}
.chart{width:100%;position:relative}
.legend{display:flex;flex-wrap:wrap;gap:6px 14px;font-size:12px;color:var(--text-secondary);margin:6px 0 4px}
.legend i{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:5px;vertical-align:-1px}
svg text{fill:var(--text-secondary);font-size:11px}
svg .lbl{fill:var(--text-primary);font-size:12px}
.tip{position:fixed;pointer-events:none;background:var(--surface-1);color:var(--text-primary);border:1px solid var(--border);
 border-radius:8px;padding:8px 10px;font-size:12px;box-shadow:0 4px 16px rgba(0,0,0,.15);display:none;z-index:9;max-width:280px}
.tip b{display:block;margin-bottom:2px}
table{width:100%;border-collapse:collapse;font-size:12.5px}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--grid);vertical-align:top}
th{color:var(--text-secondary);font-weight:500;cursor:pointer;white-space:nowrap}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
td.nw{white-space:nowrap}
table{min-width:760px}
#heat .chart{overflow-x:auto}
a{color:var(--s0)}
.scroll{overflow-x:auto}
details{margin-top:8px;font-size:12px;color:var(--text-secondary)}
.bar{display:flex;flex-wrap:wrap;gap:12px;align-items:center;justify-content:space-between;margin:8px 0 4px}
.tabs{display:flex;gap:4px;border-bottom:1px solid var(--border)}
.tabs button{font:inherit;background:none;border:0;border-bottom:2px solid transparent;padding:8px 12px;color:var(--text-secondary);cursor:pointer}
.tabs button[aria-selected="true"]{color:var(--text-primary);border-bottom-color:var(--s0);font-weight:600}
select{font:inherit;padding:4px 8px;border-radius:6px;border:1px solid var(--border);background:var(--surface-1);color:var(--text-primary)}
.cand-caveat{font-size:12px;color:var(--text-secondary)}
.method{margin:6px 0}.method summary{cursor:pointer;font-weight:600;padding:4px 0}
.method-link{font:inherit;font-size:12px;background:none;border:0;padding:0;color:var(--s0);cursor:pointer;text-decoration:underline}
.how li{margin:4px 0}.how{font-size:13px;color:var(--text-primary)}
.pos{color:var(--neg)}.neg{color:var(--pos)}
@media (max-width:520px){.viz-root{padding:12px}.grid2{grid-template-columns:1fr}
 .head{flex-direction:column;align-items:stretch}.langs{display:flex}.langs button{flex:1;min-height:44px}
 .tabs{width:100%}.tabs button{flex:1;min-height:44px;padding:8px 6px}.bar label{display:flex;gap:6px;align-items:center}
 select{min-height:40px}.tile .v{font-size:22px}}
</style></head>
<body><div class="viz-root"><div class="wrap" id="shell"></div><div class="wrap" id="app" role="tabpanel" aria-labelledby="tab-live"></div><div class="wrap" id="hist" role="tabpanel" aria-labelledby="tab-hist" hidden></div><div class="wrap" id="static-cards">__POLL_REFERENCE__</div><div class="wrap" id="signup-wrap">__SIGNUP__</div><div class="tip" id="tip"></div></div>
<script>
const I18N = __I18N__;
const ALL = __DATA__;
let CURRENT_DRAW = null;
const $ = (h) => { const t = document.createElement('template'); t.innerHTML = h.trim(); return t.content.firstChild; };
const esc = (s) => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

// ---------------------------------------------------------------- language (#38): catalog shared with i18n.py
const normLang = (c) => { if (!c) return null; const s = String(c).trim().toLowerCase();
  if (['zh','zh-cn','zh-hans','zh-hans-cn'].includes(s)) return 'zh-CN'; return ['en','fr'].includes(s) ? s : null; };
const LANG_KEY = 'cs221-election-dashboard.lang';
const stored = { get(){ try { return localStorage.getItem(LANG_KEY); } catch (e) { return null; } },
                 set(v){ try { localStorage.setItem(LANG_KEY, v); } catch (e) {} } };
const QS = new URLSearchParams(location.search);
let LANG = normLang(QS.get('lang')) || normLang(stored.get()) || I18N.default;
let LANG_IN_URL = !!normLang(QS.get('lang'));
let LOCALE = 'en-US', FMT = {};
function setLang(code){ LANG = code; LOCALE = (I18N.langs.find(l => l.code === LANG) || {}).locale || 'en-US'; FMT = {}; document.documentElement.lang = LANG; }
function argVal(v){ if (v == null) return ''; if (typeof v === 'object') { if (v.$t) return t(v.$t, v.args || {}); if (v.$day) return esc(day(v.$day)); } return String(v); }
function t(key, a={}){ const m = I18N.messages[key]; const s = m ? (m[LANG] ?? m[I18N.default]) : key;
  return s.replace(/\{(\w+)\}/g, (_, k) => argVal(a[k])); }
const reEsc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
const PHRASES = I18N.phrases.map(k => { const src = I18N.messages[k].fr, names = []; let rx = '', pos = 0;
  src.replace(/\{(\w+)\}/g, (m, n, off) => { rx += reEsc(src.slice(pos, off)) + '([\\s\\S]+?)'; names.push(n); pos = off + m.length; return m; });
  return [k, new RegExp('^' + rx + reEsc(src.slice(pos)) + '$'), names]; });
// a French sentence written by the pipeline, in the selected language (unknown text is shown as it came)
function tdata(s){ if (s == null || s === '') return s; s = String(s);
  for (const [k, rx, names] of PHRASES) { const m = rx.exec(s); if (m) { const a = {}; names.forEach((n, i) => a[n] = m[i + 1]); return t(k, a); } }
  return s; }
const cached = (kind, o) => { const k = kind + JSON.stringify(o); return FMT[k] || (FMT[k] = kind === 'n' ? new Intl.NumberFormat(LOCALE, o) : new Intl.DateTimeFormat(LOCALE, o)); };
const bad = (x) => x == null || x === '' || isNaN(x);
const fmt = (x, d=1) => bad(x) ? '—' : cached('n', {minimumFractionDigits:d, maximumFractionDigits:d}).format(Number(x));
const fmtNum = (x) => bad(x) ? String(x ?? '—') : cached('n', {maximumFractionDigits:6}).format(Number(x));
const int = (x) => bad(x) ? '—' : cached('n', {maximumFractionDigits:0}).format(Number(x));
const pct = (x, d=1) => bad(x) ? '—' : cached('n', {style:'percent', minimumFractionDigits:d, maximumFractionDigits:d}).format(Number(x)/100);
const upts = (x, d=1) => bad(x) ? '—' : t('unit.pts', {v: fmt(x, d)});
const spts = (x, d=1) => bad(x) ? '—' : t('unit.pts', {v: cached('n', {minimumFractionDigits:d, maximumFractionDigits:d, signDisplay:'exceptZero'}).format(Number(x))});
const fmtN = (x) => bad(x) ? '—' : cached('n', {notation:'compact', maximumFractionDigits:1}).format(Number(x));
const tick = (v, step) => pct(v, step >= 1 ? 0 : 1);
const dt = (iso) => { if (!iso) return '—'; const d = new Date(iso); return isNaN(d) ? String(iso)
  : cached('d', {year:'numeric', month:'short', day:'numeric', hour:'2-digit', minute:'2-digit', hourCycle:'h23', timeZone:'UTC'}).format(d) + ' UTC'; };
const dayAt = (s, o) => { if (!s) return '—'; const d = new Date(String(s).slice(0, 10) + 'T00:00:00Z'); return isNaN(d) ? String(s) : cached('d', {...o, timeZone:'UTC'}).format(d); };
const day = (s) => dayAt(s, {year:'numeric', month:'short', day:'numeric'});
const dayShort = (s) => dayAt(s, {month:'short', day:'numeric'});
// server-rendered parts (the reference-poll card) re-rendered in the selected language
function applyStatic(root=document){
  root.querySelectorAll('[data-i18n]').forEach(n => { let a = {}; try { a = JSON.parse(n.dataset.i18nArgs || '{}'); } catch (e) {} n.innerHTML = t(n.dataset.i18n, a); });
  root.querySelectorAll('[data-pct]').forEach(n => { const v = pct(n.dataset.pct); const b = n.querySelector('b'); if (b) b.textContent = v; else n.textContent = v; });
  root.querySelectorAll('[data-day]').forEach(n => { n.textContent = day(n.dataset.day); });
}
setLang(LANG);

const short = (c) => c === 'Other' ? t('other') : c.split(' ').slice(1).join(' ') || c;
const cname = (c) => c === 'Other' ? t('other') : c;
const col = (slot) => slot >= 0 ? `var(--s${slot})` : 'var(--sx)';
const tip = document.getElementById('tip');
function showTip(e, html){ tip.innerHTML = html; tip.style.display='block';
  const w = tip.offsetWidth, h = tip.offsetHeight;
  let x = e.clientX + 14, y = e.clientY + 14;
  if (x + w > innerWidth - 8) x = e.clientX - w - 14; if (y + h > innerHeight - 8) y = e.clientY - h - 14;
  tip.style.left = Math.max(8,x)+'px'; tip.style.top = Math.max(8,y)+'px'; }
const hideTip = () => tip.style.display='none';
const NS = 'http://www.w3.org/2000/svg';
function el(tag, attrs={}, parent){ const n = document.createElementNS(NS, tag);
  for (const k in attrs) n.setAttribute(k, attrs[k]); if (parent) parent.appendChild(n); return n; }
function txt(parent, x, y, s, attrs={}){ const t = el('text', {x, y, ...attrs}, parent); t.textContent = s; return t; }
function niceScale(v, n=4){ v = Math.max(v, 1e-9); const raw = v/n, p = Math.pow(10, Math.floor(Math.log10(raw)));
  const step = [1,2,5,10].map(m=>m*p).find(s=>s>=raw); const k = Math.ceil(v/step - 1e-9); return {max: k*step, step, k}; }

// ---------------------------------------------------------------- candidate reference (#12)
// Who is running, for which party, how the press places them, and whether each is in the selected poll
// line-up and on YouTube in this window. Everyone stays listed, with or without YouTube coverage.
const ckey = (s) => String(s || '').normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase().trim();
function renderCandidates(D, host){
  const CR = ALL.candidates;
  if (!CR || !CR.candidates || !CR.candidates.length) return;
  const PR = ALL.poll_reference || {};
  const avg = {}; Object.entries(PR.average || {}).forEach(([n, v]) => { if (v != null) avg[ckey(n)] = v; });
  const polls = (PR.polls || []).filter(p => p.shares);
  const R = D && Array.isArray(D.ranking) && D.state !== 'not_collected' ? D.ranking : null;   // null: no YouTube data
  const yt = {}; (R || []).forEach(r => { yt[ckey(r.candidate)] = r; });
  const ref = {}; CR.candidates.forEach(c => { ref[ckey(c.name)] = c; });
  const label = {};
  [...CR.candidates.map(c => c.name), ...Object.keys(PR.average || {}), ...(R || []).map(r => r.candidate)]
    .forEach(n => { if (!label[ckey(n)]) label[ckey(n)] = n; });
  const inS = k => k in avg;
  const keys = Object.keys(label).sort((a, b) => (inS(b) - inS(a)) || ((avg[b] || 0) - (avg[a] || 0))
    || (((yt[b] || {}).share || 0) - ((yt[a] || {}).share || 0)) || label[a].localeCompare(label[b]));
  const link = (s, text) => `<a href="${esc(s.url)}" target="_blank" rel="noopener" title="${esc(s.title)}">${text}</a>`;
  const rows = keys.map(k => {
    const c = ref[k], y = yt[k];
    const party = !c ? '<span class="sub">—</span>' : `${c.party ? esc(c.party) : t('cand.independent')}${c.party_short ? ` <span class="sub">(${esc(c.party_short)})</span>` : ''}${c.note ? `<br><span class="sub">${t('cand.note.' + c.note)}</span>` : ''}`;
    const pos = c ? link(c.position_source, t('cand.pos.' + c.position)) : '<span class="sub">—</span>';
    const status = !c ? `<span class="sub">${t('cand.status.unlisted')}</span>`
      : (c.declared ? t('cand.status.' + c.status, {date: esc(day(c.declared))}) : t('cand.status.' + c.status + '_nodate'))
        + (c.caveat ? `<br><span class="cand-caveat">⚠ ${t('cand.caveat.' + c.caveat)}</span>` : '');
    const scen = inS(k) ? `✓ <span class="sub">${pct(avg[k])}</span>` : '<span class="sub">—</span>';
    const tube = !R ? '<span class="sub">—</span>' : y && y.n_videos ? t('cand.yt.videos', {n: int(y.n_videos), share: pct(y.share)})
      : `<span class="sub">${t('cand.yt.none')}</span>`;
    const src = c ? c.status_sources.map((s, i) => link(s, `[${i + 1}]`)).join(' ') : '';
    return `<tr data-candidate="${esc(label[k])}"${inS(k) ? ' data-scenario="1"' : ''}${R && !(y && y.n_videos) ? ' data-no-youtube="1"' : ''}><td>${esc(label[k])}</td><td>${party}</td><td class="nw">${pos}</td><td>${status}</td><td class="num nw">${scen}</td><td class="num nw">${tube}</td><td class="nw">${src}</td></tr>`;
  });
  const nS = keys.filter(inS).length, nNo = R ? keys.filter(k => !(yt[k] && yt[k].n_videos)).length : null;
  const scenario = polls.length ? t('cand.scenario', {list: polls.map(p => `${esc(p.institute || '?')}${p.hypothesis ? ` (${esc(p.hypothesis)})` : ''}`).join(', '), n: nS})
    : nS ? t('cand.scenario_flat', {n: nS}) : t('cand.no_polls');
  const cov = R ? t('cand.coverage', {n: nNo}) : t('cand.coverage_na');
  const card = $(`<div class="card" id="candidate-reference"><h2>${t('cand.h')}</h2><p class="sub">${t('cand.sub', {date: esc(day(CR.verified))})} ${scenario} ${cov}</p><div class="scroll"><table><thead><tr><th>${t('col.candidate')}</th><th>${t('cand.col.party')}</th><th>${t('cand.col.position')}</th><th>${t('cand.col.status')}</th><th class="num">${t('cand.col.scenario')}</th><th class="num">${t('cand.col.youtube')}</th><th>${t('cand.col.sources')}</th></tr></thead><tbody>${rows.join('')}</tbody></table></div></div>`);
  host.appendChild(card);
  return card;
}

// ---------------------------------------------------------------- methodology panels (#12)
// What each number on the live tab is made of, with the settings this build actually used (meta.config,
// the stance backend, the estimate's fit). Opened from the "How it's calculated" buttons on the cards.
function renderMethodology(D, host){
  const M = D.meta || {}, cfg = M.config || {}, fw = cfg.field_weights || {};
  const ST = M.stance && M.stance.candidates ? M.stance : null, VE = M.vote_estimate || null;
  const n = (x, d = '—') => x == null ? d : esc(fmtNum(x));
  const clip = (c) => Array.isArray(c) ? `[${n(c[0])}, ${n(c[1])}]` : '—';
  const li = (k, a = {}) => `<li>${t(k, a)}</li>`;
  const section = (id, h, items, open) => `<details class="method" id="method-${id}"${open ? ' open' : ''}><summary>${h}</summary><ul class="how">${items.join('')}</ul></details>`;
  const att = [
    li('meth.att.inputs', {ch: int(D.n_channels || 0), v: int(D.n_videos || 0), reach: esc(cfg.reach_field || 'viewCount')}),
    li('meth.att.attribution', {title: n(fw.title), tags: n(fw.tags), desc: n(fw.description), chars: n(cfg.description_chars), share: n(cfg.description_only_share)}),
    li('meth.att.multi'),
    li('meth.att.weight', {tau: n(cfg.view_saturation_days), k: n(cfg.reach_exponent), oclip: clip(cfg.outperf_clip), beta: n(cfg.outperf_beta),
                           eclip: clip(cfg.engagement_clip), gamma: n(cfg.engagement_gamma), half: n(cfg.half_life_days), damp: n(cfg.channel_damping)}),
    li('meth.att.dedup', {days: n(cfg.dedup_window_days)}),
    li('meth.att.share', {boot: int(cfg.n_bootstrap || 0)}),
    li('meth.att.limits'),
  ];
  const sta = ST ? [
    li('meth.st.inputs'),
    li('meth.st.target'),
    li(ST._backend === 'nli' ? 'meth.st.nli' : 'meth.st.lexicon'),
    li('meth.st.dedup'),
    li('meth.st.denominator', {min: int(M.stance_min_expressed || 30)}),
    li('meth.st.not_yet'),
    li('meth.st.limits'),
  ] : [li('meth.st.unavailable')];
  const F = VE ? VE.fit || {} : null;
  const hasPollField = VE && VE.table.some(r => r.poll != null);
  const est = VE && F.status !== 'insufficient_data' ? [
    li('meth.est.formula', {normalization: t(hasPollField ? 'meth.est.poll_field' : 'meth.est.all_candidates')}),
    li('meth.est.inputs', {prior: n(F.prior_strength)}),
    li(F.calibrated ? 'meth.est.calibrated' : 'meth.est.uncalibrated', {alpha: n(F.alpha), beta: n(F.beta), n: int(F.n_common || 0)}),
    li('meth.est.field', {missing: (F.missing_youtube || []).length ? t('meth.est.missing', {names: F.missing_youtube.map(esc).join(', ')}) : ''}),
    li('meth.est.interval'),
    li('meth.est.validation'),
    li('meth.est.unavailable_when'),
  ] : [li('meth.est.unavailable')];
  const card = $(`<div class="card" id="methodology"><h2>${t('meth.h')}</h2><p class="sub">${t('meth.sub')}</p>
    ${section('attention', t('meth.att.h'), att)}${section('stance', t('meth.st.h'), sta)}${section('estimate', t('meth.est.h'), est)}</div>`);
  host.appendChild(card);
  host.querySelectorAll('.method-link').forEach(b => b.addEventListener('click', () => {
    const d = document.getElementById('method-' + b.dataset.method);
    if (d) { d.open = true; if (d.scrollIntoView) d.scrollIntoView({behavior: 'smooth', block: 'start'}); }
  }));
  return card;
}

// ---------------------------------------------------------------- current outlook (one lookback window)
function renderLive(D){
if (D && D.kind === 'commenters') return renderCommenters(D);
const app = document.getElementById('app');
{ const keep = document.getElementById('poll-reference'); if (keep) document.getElementById('static-cards').appendChild(keep); }
app.innerHTML = '';
if (!D || D.state === 'not_collected') {
  app.appendChild($(`<div class="banner" id="window-unavailable">${t('live.not_collected', {reason: esc(D ? tdata(D.reason) : t('live.no_data'))})}${D ? `<br><span class="sub">${t('live.not_collected_dates', {start: esc(dt(D.start)), end: esc(dt(D.end))})}</span>` : ''}</div>`));
  { const pc = document.getElementById('poll-reference'); if (pc) app.appendChild(pc); }
  renderCandidates(D, app);
  CURRENT_DRAW = null; return;
}
const M = D.meta || {}, R = D.ranking, C = D.calib;
app.appendChild($(`<div><p class="sub">${t('live.generated', {at: esc(M.generated_at || ''), v: int(D.n_videos), c: int(D.n_channels)})}</p></div>`));
if (D.state === 'partial') app.appendChild($(`<div class="banner" id="window-partial">${t('live.partial')}</div>`));
if (D.state === 'empty') app.appendChild($(`<div class="banner" id="window-empty">${t('live.empty')}</div>`));
if (M.stance_unavailable) app.appendChild($(`<div class="banner" id="stance-unavailable">${t('live.stance_unavailable', {reason: esc(tdata(M.stance_unavailable))})}</div>`));
if (ALL.demo) app.appendChild($(`<div class="banner">${t('live.demo')}</div>`));
app.appendChild($(`<div class="banner">${t('live.attention_note')}</div>`));

const lead = R[0], tiles = $(`<div class="tiles"></div>`);
const addTile = (k, v, n) => tiles.appendChild($(`<div class="tile"><div class="k">${k}</div><div class="v">${v}</div><div class="n">${n||''}</div></div>`));
if (lead) addTile(t('tile.lead'), esc(lead.candidate), t('tile.lead_n', {share: pct(lead.share), p: pct(lead.p_top1*100, 0)}));
addTile(t('tile.detected'), int(R.length), t('tile.detected_n', {n: int(D.n_videos)}));
if (C) { addTile(t('tile.mae_poll'), upts(C.mae_points), t('tile.mae_poll_n', {v: upts(C.loo_mae_points)}));
         addTile(t('tile.order_poll'), 'ρ '+fmt(C.spearman,2), `Kendall τ ${fmt(C.kendall_tau,2)} · α = ${fmt(C.alpha,2)}`); }
else addTile(t('tile.polls'), '—', t('tile.polls_n'));
app.appendChild(tiles);

const card = (id, h, sub, parent=app) => { const c = $(`<div class="card" id="${id}"><h2>${h}</h2><p class="sub">${sub}</p><div class="chart"></div></div>`); parent.appendChild(c); return c.querySelector('.chart'); };
const g1 = $(`<div class="grid2"></div>`); app.appendChild(g1);
const mlink = (k) => ` <button type="button" class="method-link" data-method="${k}">${t('meth.link')}</button>`;
const cShare = card('share', t('card.share.h'), t('card.share.sub') + mlink('attention'), g1);
const cPoll = C ? card('poll', t('card.poll.h'), t('card.poll.sub', {alpha: fmt(C.alpha,2)}), g1) : null;
const VE = M.vote_estimate || null;
const cEst = VE ? card('estimate', t('card.est.h'), `${t('card.est.formula')} ${VE.fit.calibrated ? t('card.est.calibrated', {alpha: fmt(VE.fit.alpha,2), beta: fmt(VE.fit.beta,2)}) : t('card.est.uncalibrated')} ${t('card.est.disclaimer')}${mlink('estimate')}`) : null;
{ const pc = document.getElementById('poll-reference'); if (pc) app.appendChild(pc); }   // rendered server-side whenever the poll average has values
renderCandidates(D, app);
const cTrend = card('trend', t('card.trend.h'), t('card.trend.sub', {n: D.trend.series.length}));
const ST = M.stance && M.stance.candidates ? M.stance : null;
const cStance = ST ? card('stance', t('card.stance.h'), t('card.stance.sub', {method: esc(ST._backend || '?')}) + mlink('stance')) : null;
const SR = M.stance_rank || null;
if (SR) {
  const mn = M.stance_min_expressed || 30, nr = SR.filter(r=>r.support_rank).length;
  const sc = $(`<div class="card" id="stance-rank"><h2>${t('rank.h')}</h2><p class="sub">${t('rank.sub', {min: mn, ranked: nr, total: SR.length})}</p><div class="scroll"></div></div>`);
  app.insertBefore(sc, document.getElementById('heat'));
  const cell = (r) => {
    const W = 150, H = 18, x = v => 4 + (W-8)*v;
    if (r.support_share == null) return '<span class="sub">—</span>';
    const o = r.sample === 'ok' ? 1 : .45;
    return `<svg width="${W}" height="${H}" style="vertical-align:middle"><line x1="4" x2="${W-4}" y1="9" y2="9" stroke="var(--grid)" stroke-width="2"/><line x1="${x(.5)}" x2="${x(.5)}" y1="3" y2="15" stroke="var(--axis)"/><rect x="${x(r.ci95[0])}" y="5" width="${Math.max(2,x(r.ci95[1])-x(r.ci95[0]))}" height="8" rx="3" fill="var(--pos)" fill-opacity="${.3*o}"/><circle cx="${x(r.support_share)}" cy="9" r="4" fill="var(--pos)" fill-opacity="${o}" stroke="var(--surface-1)" stroke-width="1.5"/></svg> ${pct(r.support_share*100,0)}`;
  };
  const badge = (r) => r.sample === 'ok' ? t('rank.badge.ok') : r.sample === 'sparse' ? t('rank.badge.sparse', {min: mn}) : t('rank.badge.none');
  sc.querySelector('.scroll').innerHTML = `<table><thead><tr><th class="num">${t('rank.col.support_rank')}</th><th>${t('col.candidate')}</th><th>${t('rank.col.share')}</th><th class="num">${t('rank.col.ci')}</th><th class="num">${t('rank.col.expressed')}</th><th class="num">${t('rank.col.commenters')}</th><th class="num">${t('rank.col.attention_rank')}</th><th>${t('rank.col.sample')}</th></tr></thead><tbody>${
    SR.map(r=>`<tr style="${r.sample==='ok'?'':'color:var(--text-secondary)'}"><td class="num">${r.support_rank ?? '—'}</td><td>${esc(r.candidate)}</td><td class="nw">${cell(r)}</td><td class="num">${r.support_share==null?'—':`${fmt(r.ci95[0]*100,0)}–${pct(r.ci95[1]*100,0)}`}</td><td class="num">${int(r.expressed)} <span class="sub">${t('rank.for_against', {s: int(r.support), o: int(r.oppose)})}</span></td><td class="num">${int(r.authors)}</td><td class="num">${r.attention_rank ?? '—'}</td><td class="nw">${badge(r)}</td></tr>`).join('')}</tbody></table>`;
}
const cHeat = card('heat', t('card.heat.h'), t('card.heat.sub'));
const vCard = $(`<div class="card" id="videos"><h2>${t('card.videos.h')}</h2><p class="sub">${t('card.videos.sub')}</p><div class="scroll"></div></div>`);
app.appendChild(vCard);
const COV = M.coverage || [];
if (COV.length) {
  const bad = COV.filter(c=>c.truncated);
  const cc = $(`<div class="card" id="coverage"><h2>${t('cov.h')}</h2><p class="sub">${bad.length ? t('cov.bad', {n: bad.length}) : t('cov.ok')} ${M.n_fetched ? t('cov.fetched', {f: int(M.n_fetched), a: int(D.n_videos)}) : ''}</p><div class="scroll"></div></div>`);
  app.insertBefore(cc, vCard);
  cc.querySelector('.scroll').innerHTML = `<table><thead><tr><th>${t('col.channel')}</th><th class="num">${t('cov.col.videos')}</th><th>${t('cov.col.first')}</th><th>${t('cov.col.last')}</th><th class="num">${t('cov.col.days')}</th><th>${t('cov.col.state')}</th></tr></thead><tbody>${
    COV.map(c=>`<tr><td>${esc(c.channel)}</td><td class="num">${int(c.videos)}</td><td class="nw">${esc(day(c.first))}</td><td class="nw">${esc(day(c.last))}</td><td class="num">${fmt(c.days_covered)} / ${esc(M.window_days ?? '?')}</td><td class="nw">${c.truncated ? t('cov.truncated') : t('cov.complete')}</td></tr>`).join('')}</tbody></table>`;
}
renderMethodology(D, app);
app.appendChild($(`<details><summary>${t('params')}</summary><pre>${esc(JSON.stringify(M.config || {}, null, 2))}</pre></details>`));

// ---------------------------------------------------------------- charts
function drawShare(host){
  host.innerHTML=''; const W = host.clientWidth, rowH = 28, L = Math.min(170, W*0.38), Rm = 56, T = 8;
  const H = T + R.length*rowH + 24, svg = el('svg', {width:W, height:H}, host);
  const sc = niceScale(Math.max(...R.map(r => r.ci90[1]), ...R.map(r=>r.share))), max = sc.max, x = v => L + (W-L-Rm) * v / max;
  for (let i=0;i<=sc.k;i++){ const v = sc.step*i, X = x(v);
    el('line',{x1:X,x2:X,y1:T,y2:H-20,stroke:'var(--grid)'},svg); txt(svg,X,H-6,tick(v,sc.step),{'text-anchor':'middle'}); }
  R.forEach((r,i)=>{ const y = T + i*rowH, cy = y + rowH/2;
    txt(svg, L-8, cy+4, r.candidate, {'text-anchor':'end', class:'lbl'});
    el('rect',{x:L, y:y+7, width:Math.max(2,x(r.share)-L), height:rowH-14, rx:4, fill:'var(--s0)'},svg);
    el('line',{x1:x(r.ci90[0]),x2:x(r.ci90[1]),y1:cy,y2:cy,stroke:'var(--text-secondary)','stroke-width':1.5},svg);
    for (const v of r.ci90) el('line',{x1:x(v),x2:x(v),y1:cy-4,y2:cy+4,stroke:'var(--text-secondary)','stroke-width':1.5},svg);
    txt(svg, Math.max(x(r.share), x(r.ci90[1]))+6, cy+4, pct(r.share), {class:'lbl'});
    const hit = el('rect',{x:0,y,width:W,height:rowH,fill:'transparent'},svg);
    hit.addEventListener('mousemove',e=>showTip(e,`<b>${esc(r.candidate)}</b>${t('share.tip', {share: pct(r.share), lo: fmt(r.ci90[0]), hi: fmt(r.ci90[1]), p: pct(r.p_top1*100,0), rank: r.median_rank, n: int(r.n_videos)})}`));
    hit.addEventListener('mouseleave',hideTip); });
}

function drawPoll(host){
  host.innerHTML=''; host.appendChild($(`<div class="legend"><span><i style="background:var(--s0)"></i>${t('poll.legend.model')}</span><span><i style="background:var(--s1)"></i>${t('poll.legend.poll')}</span></div>`));
  const rows = C.table, W = host.clientWidth, rowH = 28, L = Math.min(170, W*0.38), Rm = 20, T = 6, H = T + rows.length*rowH + 24;
  const svg = el('svg',{width:W,height:H},host);
  const sc = niceScale(Math.max(...rows.map(r=>Math.max(r.predicted,r.poll)))), max = sc.max, x = v => L + (W-L-Rm)*v/max;
  for (let i=0;i<=sc.k;i++){ const v=sc.step*i, X=x(v); el('line',{x1:X,x2:X,y1:T,y2:H-20,stroke:'var(--grid)'},svg); txt(svg,X,H-6,tick(v,sc.step),{'text-anchor':'middle'}); }
  rows.forEach((r,i)=>{ const cy = T + i*rowH + rowH/2;
    txt(svg, L-8, cy+4, r.candidate, {'text-anchor':'end', class:'lbl'});
    el('line',{x1:x(r.predicted),x2:x(r.poll),y1:cy,y2:cy,stroke:'var(--axis)','stroke-width':2},svg);
    el('circle',{cx:x(r.poll),cy,r:5,fill:'var(--s1)',stroke:'var(--surface-1)','stroke-width':2},svg);
    el('circle',{cx:x(r.predicted),cy,r:5,fill:'var(--s0)',stroke:'var(--surface-1)','stroke-width':2},svg);
    const hit = el('rect',{x:0,y:cy-rowH/2,width:W,height:rowH,fill:'transparent'},svg);
    hit.addEventListener('mousemove',e=>showTip(e,`<b>${esc(r.candidate)}</b>${t('poll.tip', {m: pct(r.predicted), p: pct(r.poll), e: spts(r.error)})}`));
    hit.addEventListener('mouseleave',hideTip); });
  const base = C.baselines_mae || {};
  host.appendChild($(`<p class="sub" style="margin-top:6px">${t('poll.mae', {m: upts(C.mae_points), u: upts(base.uniform), r: upts(base['raw_share(alpha=1)'])})}</p>`));
}

function drawTrend(host){
  host.innerHTML=''; const S = D.trend.series, wk = D.trend.weeks;
  host.appendChild($(`<div class="legend">${S.map(s=>`<span><i style="background:${col(s.slot)}"></i>${esc(cname(s.name))}</span>`).join('')}</div>`));
  if (wk.length < 2){ host.appendChild($(`<p class="sub">${t('trend.too_few', {n: wk.length})}</p>`)); return; }
  const W = host.clientWidth, H = 260, L = 40, Rm = 12, T = 10, B = 26, svg = el('svg',{width:W,height:H},host);
  const sc = niceScale(Math.max(...S.flatMap(s=>s.values))), max = sc.max, x = i => L + (W-L-Rm)*i/(wk.length-1), y = v => T + (H-T-B)*(1-v/max);
  for (let i=0;i<=sc.k;i++){ const v=sc.step*i; el('line',{x1:L,x2:W-Rm,y1:y(v),y2:y(v),stroke:'var(--grid)'},svg); txt(svg,L-6,y(v)+4,tick(v,sc.step),{'text-anchor':'end'}); }
  const step = Math.ceil(wk.length / Math.max(2, Math.floor((W-L)/70)));
  wk.forEach((w,i)=>{ if (i%step===0) txt(svg,x(i),H-8,dayShort(w),{'text-anchor':'middle'}); });
  S.forEach(s=>el('path',{d:s.values.map((v,i)=>(i?'L':'M')+x(i)+','+y(v)).join(''),fill:'none',stroke:col(s.slot),'stroke-width':2,'stroke-linejoin':'round'},svg));
  const cross = el('line',{y1:T,y2:H-B,stroke:'var(--axis)',visibility:'hidden'},svg);
  const dots = S.map(s=>el('circle',{r:4,fill:col(s.slot),stroke:'var(--surface-1)','stroke-width':2,visibility:'hidden'},svg));
  const hit = el('rect',{x:L,y:T,width:W-L-Rm,height:H-T-B,fill:'transparent'},svg);
  hit.addEventListener('mousemove',e=>{ const bx = svg.getBoundingClientRect().left, i = Math.max(0,Math.min(wk.length-1,Math.round((e.clientX-bx-L)/((W-L-Rm)/(wk.length-1)))));
    cross.setAttribute('x1',x(i)); cross.setAttribute('x2',x(i)); cross.setAttribute('visibility','visible');
    dots.forEach((d,k)=>{ d.setAttribute('cx',x(i)); d.setAttribute('cy',y(S[k].values[i])); d.setAttribute('visibility','visible'); });
    const lines = S.map(s=>[s,s.values[i]]).sort((a,b)=>b[1]-a[1]).map(([s,v])=>`<span style="color:${col(s.slot)}">●</span> ${esc(cname(s.name))} ${pct(v)}`).join('<br>');
    showTip(e, `<b>${t('trend.week', {w: esc(day(wk[i]))})}</b>${lines}`); });
  hit.addEventListener('mouseleave',()=>{ hideTip(); cross.setAttribute('visibility','hidden'); dots.forEach(d=>d.setAttribute('visibility','hidden')); });
}

function drawHeat(host){
  host.innerHTML=''; const Hd = D.heat, W = host.clientWidth, L = Math.min(150, W*0.3), T = 70, cellH = 26;
  const cw = Math.max(28, (W - L - 8) / Hd.candidates.length), H = T + Hd.channels.length*cellH + 4;
  const svg = el('svg',{width:Math.max(W, L + cw*Hd.candidates.length + 8),height:H},host);
  const ramp = ['--q1','--q2','--q3','--q4','--q5'], bin = v => v < 5 ? -1 : v < 15 ? 0 : v < 25 ? 1 : v < 40 ? 2 : v < 60 ? 3 : 4;
  Hd.candidates.forEach((c,j)=>{ const t = txt(svg, L + j*cw + cw/2, T-8, short(c), {'text-anchor':'start',
      transform:`rotate(-40 ${L + j*cw + cw/2} ${T-8})`}); });
  Hd.channels.forEach((ch,i)=>{ const y = T + i*cellH;
    txt(svg, L-8, y+cellH/2+4, ch.length>22 ? ch.slice(0,21)+'…' : ch, {'text-anchor':'end', class:'lbl'});
    Hd.candidates.forEach((c,j)=>{ const v = Hd.values[i][j], b = bin(v);
      const r = el('rect',{x:L+j*cw+1,y:y+1,width:cw-2,height:cellH-2,rx:3,fill: b<0 ? 'var(--grid)' : `var(${ramp[b]})`, 'fill-opacity': b<0 ? .5 : 1},svg);
      if (v >= 10 && cw >= 34) txt(svg, L+j*cw+cw/2, y+cellH/2+4, fmt(v,0), {'text-anchor':'middle', style:`fill:${b>=3?'#fff':'var(--text-primary)'}`});
      r.addEventListener('mousemove',e=>showTip(e,`<b>${esc(ch)} → ${esc(cname(c))}</b>${t('heat.tip', {v: pct(v), n: int(Hd.videos[i])})}`));
      r.addEventListener('mouseleave',hideTip); }); });
  host.appendChild($(`<div class="legend"><span><i style="background:var(--grid)"></i>&lt; ${pct(5,0)}</span><span><i style="background:var(--q1)"></i>${fmt(5,0)}–${fmt(15,0)}</span><span><i style="background:var(--q2)"></i>${fmt(15,0)}–${fmt(25,0)}</span><span><i style="background:var(--q3)"></i>${fmt(25,0)}–${fmt(40,0)}</span><span><i style="background:var(--q4)"></i>${fmt(40,0)}–${fmt(60,0)}</span><span><i style="background:var(--q5)"></i>≥ ${pct(60,0)}</span></div>`));
}

let sortKey = 'weight', sortDir = -1;
function drawTable(){
  const host = vCard.querySelector('.scroll'), V = [...D.videos].sort((a,b)=> (a[sortKey]>b[sortKey]?1:a[sortKey]<b[sortKey]?-1:0)*sortDir);
  const cols = [['title',t('vid.col.title')],['channel',t('col.channel')],['candidates',t('vid.col.candidates')],['views',t('vid.col.views'),'num'],['published',t('vid.col.published')],['weight',t('vid.col.weight'),'num']];
  host.innerHTML = `<table><thead><tr>${cols.map(([k,h,c])=>`<th data-k="${k}" class="${c||''}">${h}${k===sortKey?(sortDir<0?' ↓':' ↑'):''}</th>`).join('')}</tr></thead><tbody>${
    V.map(v=>`<tr><td>${/^[A-Za-z0-9_-]{6,20}$/.test(v.id||'') ? `<a href="https://www.youtube.com/watch?v=${esc(v.id)}" target="_blank" rel="noopener">${esc(v.title)}</a>` : esc(v.title)}</td>
      <td>${esc(v.channel)}</td><td>${esc(v.candidates)}</td><td class="num">${fmtN(v.views)}</td><td class="nw">${esc(day(v.published))}</td><td class="num">${fmt(v.weight,1)}</td></tr>`).join('')}</tbody></table>`;
  host.querySelectorAll('th').forEach(th=>th.addEventListener('click',()=>{ const k = th.dataset.k; sortDir = k===sortKey ? -sortDir : -1; sortKey = k; drawTable(); }));
}

function drawStance(host){
  host.innerHTML=''; host.appendChild($(`<div class="legend"><span><i style="background:var(--pos)"></i>${t('stance.support')}</span><span><i style="background:var(--mid)"></i>${t('stance.neutral')}</span><span><i style="background:var(--neg)"></i>${t('stance.oppose')}</span></div>`));
  const order = R.map(r=>r.candidate).filter(n=>ST.candidates[n]).concat(Object.keys(ST.candidates).filter(n=>!R.some(r=>r.candidate===n)));
  const W = host.clientWidth, compact = W < 560, rowH = 28, L = Math.min(170, W*0.37), Rm = compact ? 70 : 168, T = 4, H = T + order.length*rowH + 6;
  const svg = el('svg',{width:W,height:H},host), bw = W - L - Rm;
  order.forEach((n,i)=>{ const r = ST.candidates[n], y = T + i*rowH, tot = r.authors || 1;
    txt(svg, L-8, y+rowH/2+4, n, {'text-anchor':'end', class:'lbl'});
    let x = L; [['support','--pos'],['neutral','--mid'],['oppose','--neg']].forEach(([k,c],j)=>{ const w = bw * r[k] / tot;
      if (w > 0) el('rect',{x:x+(j?1:0), y:y+7, width:Math.max(0,w-(j?1:0)), height:rowH-14, rx:3, fill:`var(${c})`},svg); x += w; });
    // label = exactly what the bar shows: support and criticism as shares of all commenters, neutrals included
    const ps = 100*r.support/tot, po = 100*r.oppose/tot;
    txt(svg, L+bw+6, y+rowH/2+4, !r.authors ? '—' : compact ? `${fmt(ps,0)} / ${pct(po,0)}` : t('stance.label', {s: pct(ps,0), o: pct(po,0)}), {class:'lbl'});
    const hit = el('rect',{x:0,y,width:W,height:rowH,fill:'transparent'},svg);
    hit.addEventListener('mousemove',e=>showTip(e,`<b>${esc(n)}</b>${t('stance.tip', {a: int(r.authors), c: int(r.comments), s: int(r.support), ps: pct(ps,0), n: int(r.neutral), pn: pct(100*r.neutral/tot,0), o: int(r.oppose), po: pct(po,0),
      share: r.support_share==null ? '—' : pct(r.support_share*100,0) + ' ' + t('ci.range', {lo: fmt(r.support_share_ci95[0]*100,0), hi: fmt(r.support_share_ci95[1]*100,0)})})}`));
    hit.addEventListener('mouseleave',hideTip); });
  host.appendChild($(`<p class="sub" style="margin-top:6px">${t('stance.note', {legend: t(compact ? 'stance.note.compact' : 'stance.note.full')})}</p>`));
}

function drawEstimate(host){
  host.innerHTML=''; const F = VE.fit, withPoll = VE.table.filter(r=>r.poll!=null);
  if (F.status === 'insufficient_data') {
    host.appendChild($(`<div class="banner" style="margin-top:0">${t('est.insufficient', {why: t(F.note === 'no candidates' ? 'est.why.no_candidates' : 'est.why.no_attention')})}${withPoll.length ? `<br><span class="sub">${t('est.polled_no_yt', {names: withPoll.map(r=>esc(r.candidate)).join(', ')})}</span>` : ''}</div>`));
    return;
  }
  const rows = withPoll.length ? withPoll.slice().sort((a,b)=>b.poll-a.poll) : VE.table;
  const val = r => withPoll.length ? r.estimate_on_poll_field : r.estimate, iv = r => withPoll.length ? r.interval90_on_poll_field : r.interval90;
  if (F.calibrated) {
    const miss = (F.missing_youtube||[]).map(esc).join(', ');
    const msg = I18N.messages['est.verdict.' + F.verdict] ? t('est.verdict.' + F.verdict, {beta: fmt(F.beta,2), names: miss}) : '';
    host.appendChild($(`<div class="banner" style="margin-top:0">${msg}<br><span class="sub">${t('est.loo', {c: upts(F.within_poll_loo_mae), a: upts(F.attention_only.within_poll_loo_mae), u: upts(F.uniform_mae), n: F.n_poll_field,
      extra: F.missing_youtube && F.missing_youtube.length ? t('est.loo.extra', {k: F.missing_youtube.length}) : ''})}</span></div>`));
  }
  host.appendChild($(`<div class="legend"><span><i style="background:var(--s0)"></i>${t('est.legend.score')}</span>${withPoll.length?`<span><i style="background:var(--s1)"></i>${t('est.legend.polls')}</span>`:''}</div>`));
  const W = host.clientWidth, rowH = 28, L = Math.min(170, W*0.38), Rm = 56, T = 6, H = T + rows.length*rowH + 24, svg = el('svg',{width:W,height:H},host);
  const sc = niceScale(Math.max(...rows.map(r=>Math.max(iv(r)[1], r.poll||0, val(r))))), x = v => L + (W-L-Rm)*v/sc.max;
  for (let i=0;i<=sc.k;i++){ const v=sc.step*i, X=x(v); el('line',{x1:X,x2:X,y1:T,y2:H-20,stroke:'var(--grid)'},svg); txt(svg,X,H-6,tick(v,sc.step),{'text-anchor':'middle'}); }
  rows.forEach((r,i)=>{ const y = T+i*rowH, cy = y+rowH/2;
    txt(svg, L-8, cy+4, r.candidate, {'text-anchor':'end', class:'lbl'});
    el('rect',{x:L,y:y+8,width:Math.max(2,x(val(r))-L),height:rowH-16,rx:4,fill:'var(--s0)','fill-opacity':r.has_stance?1:.45},svg);
    el('line',{x1:x(iv(r)[0]),x2:x(iv(r)[1]),y1:cy,y2:cy,stroke:'var(--text-secondary)','stroke-width':1.5},svg);
    if (r.poll!=null) el('circle',{cx:x(r.poll),cy,r:5,fill:'var(--s1)',stroke:'var(--surface-1)','stroke-width':2},svg);
    let lx = Math.max(x(val(r)), x(iv(r)[1])) + 6;                  // value label next to the bar, not the poll dot
    if (r.poll!=null && x(r.poll) > lx - 8 && x(r.poll) < lx + 48) lx = x(r.poll) + 10;
    txt(svg, lx, cy+4, pct(val(r)), {class:'lbl'});
    const hit = el('rect',{x:0,y,width:W,height:rowH,fill:'transparent'},svg);
    const support = t('est.tip.support', {raw: r.support_raw==null ? t('est.tip.no_views') : t('est.tip.support_raw', {v: pct(r.support_raw*100,0), n: int(r.expressed)}), shrunk: pct(r.support_shrunk*100,0)});
    hit.addEventListener('mousemove',e=>showTip(e,`<b>${esc(r.candidate)}</b>${r.has_youtube===false ? t('est.tip.no_yt') + '<br>' : ''}${t('est.tip.score', {v: pct(val(r)), lo: fmt(iv(r)[0]), hi: fmt(iv(r)[1])})}${r.poll!=null ? '<br>' + t('est.tip.polls', {p: pct(r.poll), e: spts(r.error)}) : ''}<br>${t('est.tip.attention', {a: pct(r.attention)})}<br>${support}`));
    hit.addEventListener('mouseleave',hideTip); });
  const others = withPoll.length ? VE.table.filter(r=>r.poll==null) : [];
  const noYt = rows.filter(r=>r.has_youtube===false);
  host.appendChild($(`<p class="sub" style="margin-top:6px">${t('est.foot.pale')} ${noYt.length ? t('est.foot.no_yt', {names: noYt.map(r=>esc(r.candidate)).join(', ')}) + ' ' : ''}${others.length ? t('est.foot.others', {names: others.map(r=>esc(r.candidate)).join(', ')}) : ''}</p>`));
}

const trendDraws = renderTrendCards(app, card);
function drawAll(){ drawShare(cShare); if (cPoll) drawPoll(cPoll); if (cEst) drawEstimate(cEst); if (cStance) drawStance(cStance); drawTrend(cTrend); drawHeat(cHeat); trendDraws.forEach(f => f()); }
CURRENT_DRAW = drawAll; drawAll(); drawTable();
}

__HIST_JS__

__TRENDS_JS__

// ---------------------------------------------------------------- shell: language, tabs + lookback
// URL state: ?lang=en|fr|zh-CN and ?window=7|14|30 are shareable; the tab stays in the hash
// (#perspectives / #historique). A language picked here is also remembered for the next visit.
const BT = ALL.backtest || {windows:{}};
const WINDOWS = [...new Set([...Object.keys(ALL.windows), ...Object.keys(BT.windows || {})])].map(Number).sort((a,b)=>a-b).map(String);
let TAB = (location.hash === '#historique') ? 'hist' : 'live';
let WIN = WINDOWS.includes(QS.get('window')) ? QS.get('window')
        : WINDOWS.includes(String(ALL.default_window)) ? String(ALL.default_window) : WINDOWS[WINDOWS.length-1];
let WIN_IN_URL = WINDOWS.includes(QS.get('window'));
const shell = document.getElementById('shell');
shell.appendChild($(`<div><div class="head"><h1 id="page-title"></h1>
  <div class="langs" role="group" id="lang-switch">${I18N.langs.map(l=>`<button type="button" data-lang="${l.code}" lang="${l.code}">${esc(l.label)}</button>`).join('')}</div></div>
  <div class="bar"><div class="tabs" role="tablist">
    <button role="tab" id="tab-live" aria-controls="app"></button>
    <button role="tab" id="tab-hist" aria-controls="hist"></button></div>
  <label><span id="lookback-label"></span> <select id="lookback">${WINDOWS.map(w=>`<option value="${w}"></option>`).join('')}</select></label></div>
  <p class="sub" id="window-dates"></p></div>`));
const sel = shell.querySelector('#lookback');
function syncUrl(hash){
  try {
    const q = new URLSearchParams(location.search);
    if (LANG_IN_URL) q.set('lang', LANG); else q.delete('lang');
    if (WIN_IN_URL) q.set('window', WIN); else q.delete('window');
    const s = q.toString();
    history.replaceState(null, '', location.pathname + (s ? '?' + s : '') + (hash ?? location.hash));
  } catch (e) {}                         // file:// pages may refuse; the page still works
}
function relabel(){
  const title = ALL.title || t('title');
  document.title = title; document.getElementById('page-title').textContent = title;
  const sw = document.getElementById('lang-switch'); sw.setAttribute('aria-label', t('lang.label'));
  sw.querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.lang === LANG)));
  document.getElementById('tab-live').textContent = t('tab.live');
  document.getElementById('tab-hist').textContent = t('tab.hist');
  document.getElementById('lookback-label').textContent = t('period.label');
  [...sel.options].forEach(o => { o.textContent = ALL.window_keys && ALL.window_keys[o.value] ? t(ALL.window_keys[o.value]) : t('period.option', {n: o.value}); });
  applyStatic(document.getElementById('static-cards'));
  { const pc = document.getElementById('poll-reference'); if (pc) applyStatic(pc); }
}
function windowFor(tab){ return tab === 'live' ? ALL.windows[WIN] : (BT.windows || {})[WIN]; }
function show(){
  sel.value = WIN;
  document.getElementById('tab-live').setAttribute('aria-selected', TAB === 'live');
  document.getElementById('tab-hist').setAttribute('aria-selected', TAB === 'hist');
  document.getElementById('app').hidden = TAB !== 'live';
  document.getElementById('hist').hidden = TAB !== 'hist';
  const W = windowFor(TAB), end = W ? (W.end || W.cutoff) : null;
  const startB = W ? `<b id="win-start" data-iso="${esc(W.start || '')}">${esc(dt(W.start))}</b>` : '',
        endB = W ? `<b id="win-end" data-iso="${esc(end || '')}">${esc(dt(end))}</b>` : '';
  document.getElementById('window-dates').innerHTML = W && TAB === 'live' && W.kind === 'commenters'
    ? (W.start ? t('tr.window.dates', {label: t(ALL.window_keys[WIN]), start: startB, end: endB})
               : t('tr.window.none', {label: t(ALL.window_keys[WIN])}))
    : W
    ? t('window.dates', {n: esc(WIN), start: `<b id="win-start" data-iso="${esc(W.start || '')}">${esc(dt(W.start))}</b>`,
                         end: `<b id="win-end" data-iso="${esc(end || '')}">${esc(dt(end))}</b>`, label: t(TAB === 'live' ? 'window.end.live' : 'window.end.hist')})
    : t('window.unavailable', {n: esc(WIN)});
  hideTip();
  if (TAB === 'live') {
    renderLive(W);
    const weekly = (ALL.trend_windows || {})[WIN];
    if (weekly) {
      const label = t(ALL.trend_window_keys[WIN]);
      const dates = weekly.start ? t('tr.window.dates', {
        label, start: esc(dt(weekly.start)), end: esc(dt(weekly.end))
      }) : t('tr.window.none', {label});
      const section = $(`<section id="weekly-stance" aria-labelledby="weekly-stance-title">
        <h2 id="weekly-stance-title">${t('tr.section')}</h2><p class="sub">${dates}</p></section>`);
      document.getElementById('app').appendChild(section);
      renderCommenters(weekly, section);
    }
  } else renderHist(BT, WIN);
}
document.getElementById('tab-live').addEventListener('click', ()=>{ TAB = 'live'; syncUrl('#perspectives'); show(); });
document.getElementById('tab-hist').addEventListener('click', ()=>{ TAB = 'hist'; syncUrl('#historique'); show(); });
sel.addEventListener('change', ()=>{ WIN = sel.value; WIN_IN_URL = true; syncUrl(); show(); });
document.getElementById('lang-switch').addEventListener('click', (e)=>{
  const b = e.target.closest('button[data-lang]'); if (!b) return;
  stored.set(b.dataset.lang);  // an explicit click is saved even when that language is already shown (e.g. via ?lang=)
  if (b.dataset.lang === LANG) return;
  setLang(b.dataset.lang); LANG_IN_URL = true; syncUrl(); relabel(); show();
});
relabel(); show();
let rt; addEventListener('resize', ()=>{ clearTimeout(rt); rt = setTimeout(()=>{ if (CURRENT_DRAW) CURRENT_DRAW(); }, 120); });
</script></body></html>
"""
TEMPLATE = TEMPLATE.replace("__HIST_JS__", HIST_JS).replace("__TRENDS_JS__", TRENDS_JS)
