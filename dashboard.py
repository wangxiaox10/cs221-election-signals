"""
dashboard.py — build a self-contained HTML dashboard from the ranker's output.

    from dashboard import build_dashboard
    html = build_dashboard(rows, ranking, calib=None, meta={...})

No external requests: data and chart code are inlined, so the file opens offline and can be
shared by email. Light/dark follows the OS setting.
"""
from __future__ import annotations

import html as _html
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone

MAX_SERIES = 8          # categorical palette has 8 slots; the rest fold into "Other"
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


def _pct(x) -> str:
    return "—" if x is None else f"{float(x):.1f} %"


def render_poll_reference(meta: dict | None) -> str:
    """The reference-poll card as static HTML, rendered whenever the poll average has values.

    Rendered here rather than in the page script so it can't be silently skipped: a flat polls file
    ({candidate: %}) or an older one without per-poll shares has an average but no detailed rows, and
    then gets an average-only table. The script only moves the card into place."""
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
        note = (f" <b>Calibration attention / sondage indisponible</b> : {pc.get('shared', 0)} candidat(s) sondé(s) "
                f"avec des données YouTube, il en faut {pc.get('needed', 3)}"
                + (f" (sans couverture YouTube : {e(', '.join(missing))})" if missing else "") + ".")
    source = e(pr.get("source") or "—") + (f", terrain jusqu'au {e(pr['as_of'])}" if pr.get("as_of") else "")
    if polls:
        lead = (f"Les {len(polls)} sondages les plus récents d'instituts établis (un par institut), la moyenne "
                f"pondérée de tous les sondages retenus{' et le score YouTube exploratoire' if est else ''}.")
    else:
        lead = ("Moyenne des sondages du fichier fourni ; le détail par sondage n'y figure pas"
                f"{', avec le score YouTube exploratoire' if est else ''}.")

    def link(u):
        return u if isinstance(u, str) and u.startswith(("http://", "https://")) else None
    head = "".join(
        f'<th class="num">{e(p.get("institute", "?"))}<br><span class="sub">{e(str(p.get("end", "")))} · '
        f'n={e(str(p.get("sample", "?")))}'
        + (f' · <a href="{e(link(p.get("link")))}" target="_blank" rel="noopener">notice</a>' if link(p.get("link")) else "")
        + "</span></th>" for p in polls)
    body = []
    for n in sorted(average, key=lambda k: -average[k]):
        cells = "".join(f'<td class="num">{_pct(p["shares"].get(n))}</td>' for p in polls)
        body.append(f'<tr><td>{e(n)}</td>{cells}<td class="num"><b>{_pct(average[n])}</b></td>'
                    + (f'<td class="num">{_pct(est.get(n))}</td>' if est else "") + "</tr>")
    avg_head = "Moyenne<br><span class=\"sub\">pondérée</span>" if polls else "Moyenne<br><span class=\"sub\">des sondages</span>"
    est_head = '<th class="num">Score<br><span class="sub">YouTube exploratoire</span></th>' if est else ""
    return (f'<div class="card" id="poll-reference"><h2>Sondages publiés de référence</h2>'
            f'<p class="sub">{lead} Source : {source}. Ces sondages ont leur propre fenêtre et ne suivent pas le sélecteur de période.{note}</p><div class="scroll">'
            f'<table class="poll-reference-table"><thead><tr><th>Candidat</th>{head}<th class="num">{avg_head}</th>'
            f'{est_head}</tr></thead><tbody>{"".join(body)}</tbody></table></div></div>')


def build_dashboard(rows, ranking, calib=None, meta=None, windows=None, default_window=None, backtest=None) -> str:
    """Two tabs: the current outlook (one precomputed view per lookback window) and the Historical
    Backtests tab (a saved backtest_report.py report, or the official-results-only fallback).

    Without `windows`, the single (rows, ranking, calib, meta) view becomes the only window. Every
    window's data is bundled, so switching is immediate and offline, and a window that wasn't
    collected carries only its dates and state, never another window's numbers."""
    meta = meta or {}
    if windows is None:
        w = str(meta.get("window_days", 30))
        windows = {w: {**prepare(rows, ranking, calib, meta), "days": int(w), "start": meta.get("window_start"),
                       "end": meta.get("window_end"), "state": meta.get("window_state", "complete")}}
        default_window = w
    if backtest is None:
        from backtest_report import empty_report
        backtest = empty_report()
    title = _html.escape(meta.get("title", "Présidentielle 2027 — signaux YouTube"))
    data = {"title": meta.get("title", "Présidentielle 2027 — signaux YouTube"), "windows": windows,
            "default_window": str(default_window or next(iter(windows))), "backtest": backtest,
            "demo": bool(meta.get("demo"))}
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return (TEMPLATE.replace("__TITLE__", title).replace("__POLL_REFERENCE__", render_poll_reference(meta))
            .replace("__DATA__", payload))


WINDOW_LABELS = {"7": "Dernière semaine", "14": "2 dernières semaines", "30": "4 dernières semaines"}


def build_history_dashboard(trends: dict, backtest=None, generated_at: str | None = None,
                            default_window: str = "30") -> str:
    """The published dashboard, built only from stored data (#34): the commenter ranking per number of
    complete weeks, the stance trends and direction calls (trends.payload), and the Historical tab."""
    from datetime import date, datetime, time
    import trend_history as th
    if backtest is None:
        from backtest_report import empty_report
        backtest = empty_report()
    windows = {}
    for w, r in trends["rankings"].items():
        start = end = None
        if r["weeks"]:
            first = datetime.combine(date.fromisoformat(r["weeks"][0]), time(0), tzinfo=th.PARIS)
            last = datetime.combine(date.fromisoformat(r["weeks"][-1]), time(0), tzinfo=th.PARIS)
            start, end = th._iso(first), th._iso(th.week_end(last))
        windows[w] = {"kind": "commenters", "days": int(w), "start": start, "end": end, **r}
    title = "Présidentielle 2027 — signaux YouTube"
    data = {"title": title, "windows": windows, "default_window": default_window, "backtest": backtest,
            "trends": trends, "window_labels": WINDOW_LABELS, "meta": {"generated_at": generated_at or ""},
            "demo": False}
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return (TEMPLATE.replace("__TITLE__", _html.escape(title)).replace("__POLL_REFERENCE__", "")
            .replace("__DATA__", payload))


TRENDS_JS = r'''// ---------------------------------------------------------------- stance trends (stored weekly totals, #34)
const MONTHS = ['janv.','févr.','mars','avr.','mai','juin','juil.','août','sept.','oct.','nov.','déc.'];
const wk = (iso) => { if (!iso) return '—'; const [y,m,d] = iso.slice(0,10).split('-').map(Number); return `${d} ${MONTHS[m-1]}`; };
const ARROW = {up:'↑', down:'↓', stable:'→', insufficient:'·'};
const CALL_LABEL = {up:'en hausse', down:'en baisse', stable:'stable', insufficient:'données insuffisantes'};
const CALL_COL = {up:'var(--s2)', down:'var(--s7)', stable:'var(--sx)', insufficient:'var(--mid)'};
const pct = (x, d=0) => x == null ? '—' : fmt(100*x, d) + ' %';
const sgn = (x, d=1) => x == null ? '—' : (x > 0 ? '+' : '') + fmt(x, d);

function renderCommenters(D){
  const app = document.getElementById('app');
  { const keep = document.getElementById('poll-reference'); if (keep) document.getElementById('static-cards').appendChild(keep); }
  app.innerHTML = '';
  const T = ALL.trends || {}, R = D.rows || [];
  app.appendChild($(`<div><p class="sub">Généré le ${esc((ALL.meta||{}).generated_at || '')} · à partir des totaux hebdomadaires enregistrés (aucune collecte à la publication)</p></div>`));
  app.appendChild($(`<div class="banner">Ce tableau compte les <b>commentateurs YouTube</b> qui parlent de chaque candidat, et la part d'entre eux qui le soutiennent. Ce n'est <b>pas un sondage</b> ni une intention de vote : les commentateurs ne sont pas un échantillon représentatif des électeurs.</div>`));
  if (D.state === 'empty') app.appendChild($(`<div class="banner" id="window-empty"><b>Aucune semaine complète enregistrée pour l'instant.</b> La première semaine sera figée le lundi qui suit sa fin.</div>`));
  else if (D.state === 'partial') app.appendChild($(`<div class="banner" id="window-partial"><b>Période partiellement couverte</b> : ${esc(D.reason || '')}.</div>`));
  const cur = T.current_week, curTot = cur ? Object.values(T.series || {}).reduce((s, xs) => s + ((xs.find(p => p.week === cur) || {}).commenters || 0), 0) : 0;
  const tiles = $(`<div class="tiles"></div>`); app.appendChild(tiles);
  const add = (k, v, n, id) => tiles.appendChild($(`<div class="tile"${id?` id="${id}"`:''}><div class="k">${k}</div><div class="v">${v}</div><div class="n">${n||''}</div></div>`));
  if (R[0]) add('Le plus commenté', esc(R[0].candidate), `${fmt(R[0].share)} % des commentateurs`, 'lead');
  add('Commentateurs (semaines)', fmtN(D.total || 0), `${(D.weeks||[]).length} semaine(s) : ${(D.weeks||[]).map(wk).join(', ') || '—'}`);
  add('Semaine en cours', cur ? `${fmtN(curTot)}` : '—', cur ? `commentateurs depuis le lundi ${wk(cur)} (provisoire)` : 'pas encore collectée', 'current-week');
  const card = (id, h, sub, parent=app) => { const c = $(`<div class="card" id="${id}"><h2>${h}</h2><p class="sub">${sub}</p><div class="chart"></div></div>`); parent.appendChild(c); return c.querySelector('.chart'); };
  const cShare = R.length ? card('cshare', 'Commentateurs uniques par candidat', "Part des commentateurs qui parlent de chaque candidat sur la période (un commentateur compte une fois par semaine et par candidat), intervalle à 90 %.") : null;
  const draws = renderTrendCards(app, card);
  function drawCShare(host){
    host.innerHTML=''; const W = host.clientWidth || 640, rowH = 28, L = Math.min(170, W*0.38), Rm = 56, T0 = 8;
    const H = T0 + R.length*rowH + 24, svg = el('svg', {width:W, height:H}, host);
    const sc = niceScale(Math.max(...R.map(r => r.ci90[1]), ...R.map(r=>r.share))), x = v => L + (W-L-Rm) * v / sc.max;
    for (let i=0;i<=sc.k;i++){ const v = sc.step*i, X = x(v); el('line',{x1:X,x2:X,y1:T0,y2:H-20,stroke:'var(--grid)'},svg); txt(svg,X,H-6,tickFmt(v,sc.step)+' %',{'text-anchor':'middle'}); }
    R.forEach((r,i)=>{ const y = T0 + i*rowH, cy = y + rowH/2;
      txt(svg, L-8, cy+4, r.candidate, {'text-anchor':'end', class:'lbl'});
      el('rect',{x:L, y:y+7, width:Math.max(2,x(r.share)-L), height:rowH-14, rx:4, fill:'var(--s0)'},svg);
      el('line',{x1:x(r.ci90[0]),x2:x(r.ci90[1]),y1:cy,y2:cy,stroke:'var(--text-secondary)','stroke-width':1.5},svg);
      txt(svg, Math.max(x(r.share), x(r.ci90[1]))+6, cy+4, fmt(r.share)+' %', {class:'lbl'});
      const hit = el('rect',{x:0,y,width:W,height:rowH,fill:'transparent'},svg);
      hit.addEventListener('mousemove',e=>showTip(e,`<b>${esc(r.candidate)}</b>${fmtN(r.commenters)} commentateurs · ${fmt(r.share)} %<br>IC 90 % [${fmt(r.ci90[0])} ; ${fmt(r.ci90[1])}]<br>${r.expressed} ont pris position · soutien ${pct(r.support_share)}`));
      hit.addEventListener('mouseleave',hideTip); });
  }
  CURRENT_DRAW = () => { if (cShare) drawCShare(cShare); draws.forEach(f => f()); };
  CURRENT_DRAW();
}

function renderTrendCards(app, card){
  const T = ALL.trends; if (!T) return [];
  const draws = [], C = T.calls, rule = T.rule || {};
  // 1. who is going up, who is going down
  const cMove = card('movers', 'Qui monte, qui baisse',
    C ? `Variation de la part de soutien (lissée) entre la semaine du ${wk(C.based_on[0])} et celle du ${wk(C.based_on[1])} : hausse ou baisse au-delà de ±${fmt(100*rule.tau_youtube,0)} pts ; moins de ${rule.min_expressed} commentateurs ayant pris position dans l'une des deux semaines → données insuffisantes.`
      : 'Il faut deux semaines complètes pour comparer.');
  if (C) {
    const rows = C.calls.filter(r => r.call !== 'insufficient').sort((a,b) => b.delta - a.delta), thin = C.calls.filter(r => r.call === 'insufficient');
    cMove.parentNode.appendChild($(`<p class="sub" id="movers-insufficient">${thin.length ? `<b>Données insuffisantes :</b> ${thin.map(r => esc(r.candidate)).join(', ')}.` : ''}</p>`));
    draws.push(() => {
      cMove.innerHTML = ''; if (!rows.length) { cMove.appendChild($(`<p class="sub">Aucun candidat n'a assez de commentateurs ayant pris position.</p>`)); return; }
      cMove.appendChild($(`<div class="legend"><span><i style="background:${CALL_COL.up}"></i>En hausse</span><span><i style="background:${CALL_COL.stable}"></i>Stable</span><span><i style="background:${CALL_COL.down}"></i>En baisse</span></div>`));
      const W = cMove.clientWidth || 640, rowH = 28, L = Math.min(170, W*0.36), T0 = 6, H = T0 + rows.length*rowH + 24, svg = el('svg',{width:W,height:H},cMove);
      const pad = 64, half = (W - L - 2*pad) / 2, m = Math.max(rule.tau_youtube * 2, ...rows.map(r => Math.abs(r.delta))), mid = L + pad + half, x = v => mid + half * v / m;
      el('line',{x1:mid,x2:mid,y1:T0,y2:H-20,stroke:'var(--axis)'},svg);
      for (const v of [-rule.tau_youtube, rule.tau_youtube]) el('line',{x1:x(v),x2:x(v),y1:T0,y2:H-20,stroke:'var(--grid)','stroke-dasharray':'3 3'},svg);
      txt(svg, x(-m), H-6, sgn(-100*m,0)+' pts', {'text-anchor':'start'}); txt(svg, x(m), H-6, sgn(100*m,0)+' pts', {'text-anchor':'end'});
      rows.forEach((r,i) => { const y = T0 + i*rowH, cy = y + rowH/2, x0 = x(Math.min(0, r.delta)), x1 = x(Math.max(0, r.delta));
        txt(svg, L-8, cy+4, `${ARROW[r.call]} ${W < 560 ? short(r.candidate) : r.candidate}`, {'text-anchor':'end', class:'lbl'});
        el('rect',{x:x0, y:y+7, width:Math.max(2, x1-x0), height:rowH-14, rx:3, fill:CALL_COL[r.call]},svg);
        txt(svg, r.delta >= 0 ? x1+6 : x0-6, cy+4, sgn(100*r.delta)+' pts', {class:'lbl','text-anchor': r.delta >= 0 ? 'start' : 'end'});
        const hit = el('rect',{x:0,y,width:W,height:rowH,fill:'transparent'},svg);
        hit.addEventListener('mousemove',e=>showTip(e,`<b>${esc(r.candidate)}</b>${CALL_LABEL[r.call]}<br>soutien ${pct(r.share[0])} → ${pct(r.share[1])}<br>${r.expressed[0]} puis ${r.expressed[1]} commentateurs ayant pris position`));
        hit.addEventListener('mouseleave',hideTip); });
    });
  }
  // 2. week by week, per candidate (small multiples)
  const S = T.series || {}, cands = Object.keys(S).filter(c => S[c].some(p => (p.expressed||0) > 0));
  if (cands.length) {
    const host = card('spark', 'Soutien semaine par semaine', `Part de soutien lissée de chaque candidat, avec son intervalle à 90 %. Le point creux est la semaine en cours (provisoire).`);
    const callOf = Object.fromEntries((C ? C.calls : []).map(r => [r.candidate, r.call]));
    draws.push(() => {
      host.innerHTML = ''; const grid = $(`<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:10px"></div>`); host.appendChild(grid);
      const weeks = T.weeks || [];
      cands.forEach(c => {
        const box = $(`<div class="spark-cell"><div style="font-size:12px"><b>${esc(c)}</b> <span style="color:${CALL_COL[callOf[c]] || 'var(--text-secondary)'}">${ARROW[callOf[c]] || ''}</span></div></div>`); grid.appendChild(box);
        const W = 170, H = 64, P = 6, svg = el('svg',{width:W,height:H},box), pts = S[c];
        const xi = w => P + (W - 2*P) * (weeks.length > 1 ? weeks.indexOf(w) / (weeks.length - 1) : .5), y = v => H - P - (H - 2*P) * v;
        el('line',{x1:P,x2:W-P,y1:y(.5),y2:y(.5),stroke:'var(--grid)'},svg);
        const band = pts.filter(p => p.interval90).map(p => [xi(p.week), y(p.interval90[1])]).concat(pts.filter(p => p.interval90).slice().reverse().map(p => [xi(p.week), y(p.interval90[0])]));
        if (band.length > 2) el('polygon',{points: band.map(q => q.join(',')).join(' '), fill:'var(--s0)', 'fill-opacity':.15},svg);
        const done = pts.filter(p => p.coverage === 'complete');
        if (done.length > 1) el('polyline',{points: done.map(p => `${xi(p.week)},${y(p.support_share_shrunk)}`).join(' '), fill:'none', stroke:'var(--s0)', 'stroke-width':2},svg);
        pts.forEach(p => { const k = el('circle',{cx:xi(p.week), cy:y(p.support_share_shrunk), r:3, fill: p.coverage === 'complete' ? 'var(--s0)' : 'var(--surface-1)', stroke:'var(--s0)','stroke-width':1.5},svg);
          k.addEventListener('mousemove',e=>showTip(e,`<b>${esc(c)}</b>semaine du ${wk(p.week)}${p.coverage === 'complete' ? '' : ' (en cours)'}<br>soutien ${pct(p.support_share_shrunk)} [${pct(p.interval90[0])} ; ${pct(p.interval90[1])}]<br>${p.expressed} commentateurs ayant pris position`));
          k.addEventListener('mouseleave',hideTip); });
      });
    });
  }
  // 3. last week's calls vs the latest poll (live record)
  const L = (T.live || {}).sets || [], last = L[L.length - 1], scored = L.filter(s => s.status === 'scored'), lastScored = scored[scored.length - 1];
  const cv = card('calls-vs-poll', 'Nos appels vs le dernier sondage',
    `Chaque lundi, les appels ci-dessus sont enregistrés avant le sondage suivant, puis comparés au premier sondage dont le terrain commence après, face au précédent sondage du même institut avec les mêmes candidats (mouvement au-delà de ±${fmt(rule.tau_poll,0)} pt). Deux repères : « stable » (aucun changement) et « inertie » (le sondage continue dans le sens de son mouvement précédent).`);
  const sm = (T.live || {}).summary || {};
  const rateTile = (id, k, v, n) => `<div class="tile" id="${id}"><div class="k">${k}</div><div class="v">${v == null ? '—' : fmt(100*v,0) + ' %'}</div><div class="n">${n}</div></div>`;
  cv.appendChild($(`<div class="tiles">${rateTile('hit-rule','Nos appels', sm.rule, `${sm.scored || 0} appel(s) vérifié(s)`)}${rateTile('hit-stable','Repère « stable »', sm.stable, 'mêmes appels')}${rateTile('hit-momentum','Repère « inertie »', sm.momentum, 'mêmes appels')}</div>`));
  if (!L.length) cv.appendChild($(`<div class="banner" id="calls-none"><b>Aucun appel enregistré pour l'instant.</b> Le premier est publié le lundi où une deuxième semaine complète est figée.</div>`));
  if (last && last.status === 'pending') cv.appendChild($(`<div class="banner" id="calls-pending"><b>En attente du prochain sondage</b> : appels du ${esc(dt(last.made_at))} (semaines du ${wk(last.based_on[0])} → ${wk(last.based_on[1])}). ${last.rows.filter(r => r.call !== 'insufficient').map(r => `${esc(short(r.candidate))} ${ARROW[r.call]}`).join(' · ')}</div>`));
  if (lastScored) cv.appendChild(callsTable(lastScored, 'calls-table'));
  // 4. retrospective (after the fact), clearly apart
  const RS = T.retrospective || {}, rsm = RS.summary || {}, rsets = (RS.sets || []).filter(s => s.status === 'scored');
  const det = $(`<details id="retro"><summary><b>Vérification rétrospective (calculée après coup)</b> — même règle appliquée aux semaines déjà enregistrées : ${rsm.scored || 0} appel(s) vérifié(s) · nos appels ${rsm.rule == null ? '—' : fmt(100*rsm.rule,0)+' %'} · « stable » ${rsm.stable == null ? '—' : fmt(100*rsm.stable,0)+' %'} · « inertie » ${rsm.momentum == null ? '—' : fmt(100*rsm.momentum,0)+' %'}</summary><p class="sub">Ces appels n'ont pas été publiés à l'avance : ils ne comptent pas comme un test, seulement comme un aperçu.</p></details>`);
  rsets.forEach((s, i) => det.appendChild(callsTable(s, `retro-table-${i}`)));
  cv.parentNode.appendChild(det);
  // 5. method
  app.appendChild($(`<div class="card" id="trend-how"><h2>Méthode des tendances</h2><ul class="how">
    <li>Chaque semaine (lundi → dimanche, heure de Paris) est collectée une fois puis <b>figée</b> : elle n'est plus jamais recomptée. La semaine en cours est mise à jour chaque jour.</li>
    <li>Une semaine compte les commentaires publiés pendant la semaine sur les vidéos de la semaine et des 7 jours précédents. Un commentateur compte une fois par candidat et par semaine.</li>
    <li>Part de soutien lissée : (soutiens + 20 × 50 %) / (soutiens + critiques + 20), pour qu'un petit échantillon ne produise pas de fausse tendance.</li>
    <li>Règle ${esc(rule.version || '')} fixée à l'avance (TREND_RULE.md) : seuils, appariement des sondages et repères ne changent pas après coup.</li>
    <li>On ne conserve que des totaux : aucun texte de commentaire ni identifiant de commentateur (conditions de l'API YouTube).</li></ul></div>`));
  return draws;
}

function callsTable(s, id){
  const P = s.poll || {}, Q = s.previous_poll || {};
  const res = (r) => !r.scored ? '<span class="sub">non vérifié</span>' : r.hit ? '<b style="color:var(--s2)">✓</b>' : '<b style="color:var(--s7)">✗</b>';
  const rows = s.rows.filter(r => r.call !== 'insufficient' || r.poll_move);
  return $(`<div class="scroll" id="${id}"><p class="sub">Appels du ${esc(dt(s.made_at))} (semaines du ${wk(s.based_on[0])} → ${wk(s.based_on[1])}) · sondage ${esc(P.institute || '')} du ${esc(P.start || '')} au ${esc(P.end || '')}${P.hypothesis ? ` (${esc(P.hypothesis)})` : ''}, comparé à celui du ${esc(Q.start || '')}${P.link ? ` · <a href="${esc(P.link)}" rel="noopener">notice</a>` : ''}</p>
  <table><thead><tr><th>Candidat</th><th>Notre appel</th><th class="num">Sondage</th><th>Mouvement</th><th>Résultat</th><th>Inertie</th></tr></thead><tbody>${rows.map(r => `<tr>
    <td>${esc(r.candidate)}</td><td style="color:${CALL_COL[r.call]}">${ARROW[r.call]} ${CALL_LABEL[r.call]}</td>
    <td class="num">${r.poll_move ? `${fmt(r.poll_before,0)} → ${fmt(r.poll_now,0)} % (${sgn(r.poll_delta)})` : '—'}</td>
    <td>${r.poll_move ? `${ARROW[r.poll_move]} ${CALL_LABEL[r.poll_move]}` : 'absent du sondage'}</td><td>${res(r)}</td>
    <td>${r.momentum_call ? ARROW[r.momentum_call] : '—'}</td></tr>`).join('')}</tbody></table></div>`);
}
'''


HIST_JS = r'''// ---------------------------------------------------------------- historical backtests (saved aggregates)
const METHOD_LABEL = {uniform: 'Parts égales', attention: 'Attention YouTube', attention_stance: 'Attention × soutien'};
const METHOD_SLOT = {uniform: 'var(--sx)', attention: 'var(--s0)', attention_stance: 'var(--s1)'};
const pts = (x) => x == null ? '—' : (x > 0 ? '+' : '') + fmt(x) + ' pts';
function renderHist(B, w){
  const host = document.getElementById('hist'); host.innerHTML = '';
  const E = B.election || {}, W = (B.windows || {})[w];
  host.appendChild($(`<div><h2>${esc(E.label || 'Backtest')}</h2><p class="sub">Unité de comparaison : ${esc(E.unit || 'candidat')} · vote le ${esc(E.vote_date || '?')} · seuil ${esc(dt(E.cutoff))} · cible : résultat officiel (${esc(E.official_source || '?')}).</p></div>`));
  if (B.status === 'missing') host.appendChild($(`<div class="banner" id="hist-missing"><b>Aucun backtest enregistré</b> (${esc(B.reason || '')}). Seuls les résultats officiels et la base « parts égales » sont affichés. Pour le générer : <code>python backtest_2022.py collect</code>, <code>python stance.py fetch --candidates 2022 --before 2022-04-08T22:00:00Z</code>, puis <code>python backtest_report.py</code> (voir README).</div>`));
  if (!W) { host.appendChild($(`<div class="banner" id="hist-window-missing"><b>Fenêtre de ${esc(w)} jours absente du backtest enregistré.</b> Aucun résultat d'une autre fenêtre n'est affiché à la place.</div>`)); CURRENT_DRAW = null; return; }
  if (W.state === 'partial') host.appendChild($(`<div class="banner" id="hist-partial"><b>Fenêtre partiellement couverte</b> : la collecte commence le ${esc(dt(W.covered_from))}, après le début de la fenêtre (${esc(dt(W.start))}).</div>`));
  if (W.state === 'empty') host.appendChild($(`<div class="banner" id="hist-empty"><b>Aucune vidéo collectée dans cette fenêtre.</b></div>`));
  const U = W.unavailable || {};
  if (Object.keys(U).length) host.appendChild($(`<div class="banner" id="hist-unavailable"><b>Sorties indisponibles pour cette fenêtre :</b><ul style="margin:4px 0 0 18px;padding:0">${Object.entries(U).map(([k,v])=>`<li>${esc(METHOD_LABEL[k]||k)} — ${esc(v)}</li>`).join('')}</ul></div>`));
  const Mt = W.methods || {}, names = Object.keys(W.official).sort((a,b)=>W.official[b]-W.official[a]);
  const tiles = $(`<div class="tiles"></div>`); host.appendChild(tiles);
  const add = (k, v, n, id) => tiles.appendChild($(`<div class="tile"${id?` id="${id}"`:''}><div class="k">${k}</div><div class="v">${v}</div><div class="n">${n||''}</div></div>`));
  ['uniform','attention','attention_stance'].forEach(m => add(`Erreur moyenne · ${METHOD_LABEL[m]}`, Mt[m] ? fmt(Mt[m].mae)+' pts' : '—',
    Mt[m] ? (Mt[m].spearman == null ? 'ordre : sans objet' : `ρ de Spearman ${fmt(Mt[m].spearman,2)}`) : 'indisponible', `mae-${m}`));
  if (W.poll_reference) add('Référence · sondages', fmt(W.poll_reference.mae)+' pts', 'séparée, hors méthodes', 'mae-polls');
  const CV = W.coverage;
  if (CV) {
    const gaps = CV.collection_gaps || [];
    host.appendChild($(`<div class="card" id="hist-coverage"><h2>Couverture</h2><p class="sub">${CV.channels} chaînes · ${CV.videos} vidéos dans la fenêtre (${CV.videos_scored} retenues, ${CV.capped_excluded} écartées car leur décompte de commentaires est tronqué) · ${CV.eligible_comments} commentaires antérieurs au seuil${CV.stance_commenters_expressed != null ? ` · ${CV.stance_commenters_expressed} commentateurs ayant pris position` : ''}.${(CV.candidates_without_videos||[]).length ? ` <b>Sans vidéo :</b> ${CV.candidates_without_videos.map(esc).join(', ')} (gardés, part 0).` : ''}${gaps.length ? ` <b>Lacunes de collecte :</b> ${gaps.map(g=>`${esc(g.channel)} (${esc(g.status)})`).join(', ')}.` : ' Aucune lacune de collecte signalée.'}</p></div>`));
  }
  const chart = $(`<div class="card" id="hist-chart"><h2>Estimations vs résultat officiel</h2><p class="sub">Part estimée par chaque méthode, renormalisée sur les ${names.length} candidats officiels ; le trait noir est le résultat officiel.</p><div class="chart"></div></div>`);
  host.appendChild(chart);
  const shown = ['attention','attention_stance'].filter(m=>Mt[m]);
  function drawHist(){
    const h = chart.querySelector('.chart'); h.innerHTML = '';
    h.appendChild($(`<div class="legend"><span><i style="background:var(--text-primary)"></i>Officiel</span>${shown.map(m=>`<span><i style="background:${METHOD_SLOT[m]}"></i>${METHOD_LABEL[m]}</span>`).join('')}<span><i style="background:var(--sx)"></i>Parts égales (${fmt(100/names.length)} %)</span></div>`));
    const Wd = h.clientWidth || 600, rowH = 28, L = Math.min(170, Wd*0.38), Rm = 20, T = 6, H = T + names.length*rowH + 24, svg = el('svg',{width:Wd,height:H},h);
    const vmax = Math.max(...names.map(n=>Math.max(W.official[n], ...shown.map(m=>Mt[m].shares[n])))), sc = niceScale(vmax), x = v => L + (Wd-L-Rm)*v/sc.max;
    for (let i=0;i<=sc.k;i++){ const v=sc.step*i, X=x(v); el('line',{x1:X,x2:X,y1:T,y2:H-20,stroke:'var(--grid)'},svg); txt(svg,X,H-6,tickFmt(v,sc.step)+' %',{'text-anchor':'middle'}); }
    el('line',{x1:x(100/names.length),x2:x(100/names.length),y1:T,y2:H-20,stroke:'var(--sx)','stroke-dasharray':'4 3'},svg);
    names.forEach((n,i)=>{ const cy = T + i*rowH + rowH/2;
      txt(svg, L-8, cy+4, n, {'text-anchor':'end', class:'lbl'});
      el('line',{x1:x(W.official[n]),x2:x(W.official[n]),y1:cy-8,y2:cy+8,stroke:'var(--text-primary)','stroke-width':2.5},svg);
      shown.forEach((m,k)=> el('circle',{cx:x(Mt[m].shares[n]),cy:cy+(k?3:-3),r:5,fill:METHOD_SLOT[m],stroke:'var(--surface-1)','stroke-width':1.5},svg));
      const hit = el('rect',{x:0,y:cy-rowH/2,width:Wd,height:rowH,fill:'transparent'},svg);
      hit.addEventListener('mousemove',e=>showTip(e,`<b>${esc(n)}</b>Officiel ${fmt(W.official[n])} % (rang ${W.official_ranks[n]})${shown.map(m=>`<br>${METHOD_LABEL[m]} ${fmt(Mt[m].shares[n])} % (${pts(Mt[m].errors[n])})`).join('')}`));
      hit.addEventListener('mouseleave',hideTip); });
  }
  const tbl = $(`<div class="card" id="hist-table"><h2>Candidat par candidat</h2><p class="sub">Erreur = estimation − officiel, en points. Δ soutien = effet du soutien des commentateurs par rapport à l'attention seule.</p><div class="scroll"></div></div>`);
  host.appendChild(tbl);
  const AS = Mt.attention_stance, P = W.poll_reference;
  const cellM = (m, n) => Mt[m] ? `<td class="num">${fmt(Mt[m].shares[n])} %</td><td class="num">${pts(Mt[m].errors[n])}</td>` : `<td class="num">—</td><td class="num">—</td>`;
  tbl.querySelector('.scroll').innerHTML = `<table><thead><tr><th>Candidat</th><th class="num">Officiel</th><th class="num">Rang</th>${['uniform','attention','attention_stance'].map(m=>`<th class="num" colspan="2">${METHOD_LABEL[m]}</th>`).join('')}<th class="num">Δ soutien</th>${P?'<th class="num">Sondages (réf.)</th>':''}</tr></thead><tbody>${
    names.map(n=>`<tr data-candidate="${esc(n)}"><td>${esc(n)}</td><td class="num"><b>${fmt(W.official[n])} %</b></td><td class="num">${W.official_ranks[n]}</td>${['uniform','attention','attention_stance'].map(m=>cellM(m,n)).join('')}<td class="num">${AS ? pts(AS.stance_effect[n]) : '—'}</td>${P?`<td class="num">${fmt(P.shares[n])} %</td>`:''}</tr>`).join('')
  }</tbody><tfoot><tr><td><b>Erreur moyenne</b></td><td></td><td></td>${['uniform','attention','attention_stance'].map(m=>`<td></td><td class="num"><b>${Mt[m] ? fmt(Mt[m].mae)+' pts' : '—'}</b></td>`).join('')}<td></td>${P?`<td class="num">${fmt(P.mae)} pts</td>`:''}</tr></tfoot></table>`;
  if (Mt.attention && AS) {
    const d = AS.mae - Mt.attention.mae;
    tbl.appendChild($(`<p class="sub" id="stance-effect" style="margin-top:6px">Effet du soutien des commentateurs : erreur moyenne ${fmt(Mt.attention.mae)} → ${fmt(AS.mae)} pts (${d < 0 ? 'amélioration' : d > 0 ? 'dégradation' : 'sans changement'} de ${fmt(Math.abs(d))} pt).</p>`));
  }
  const Pm = B.parameters || {}, I = B.inputs || {};
  host.appendChild($(`<div class="card how" id="hist-how"><h2>Comment fonctionne ce backtest</h2><ul>
    <li><b>Fenêtre et seuil.</b> Vidéos publiées entre le ${esc(dt(W.start))} et le ${esc(dt(W.cutoff))}, début du silence électoral. Rien de postérieur n'est utilisé.</li>
    <li><b>Attribution.</b> Une vidéo est attribuée aux candidats de 2022 que nomment son titre et sa description (liste de 2022) ; une vidéo sur plusieurs candidats est partagée entre eux.</li>
    <li><b>Attention.</b> Mêmes réglages que le tableau en direct, mais la portée est le nombre de commentaires publiés avant le seuil : vues et likes d'époque ne sont pas récupérables (les totaux d'aujourd'hui incluent l'après-élection). L'engagement est donc désactivé. Les vidéos dont le décompte est tronqué sont écartées.</li>
    <li><b>Soutien des commentateurs.</b> Commentaires publiés avant le seuil, ceux modifiés après sont exclus. Classifieur ${esc(I.stance_backend || '—')} ; un avis par commentateur et par candidat (majorité de ses commentaires).</li>
    <li><b>Des scores aux parts.</b> Attention seule : part d'attention. Combinée : attention<sup>α</sup> × (soutien ramené vers la moyenne ÷ soutien moyen)<sup>β</sup> avec α = ${esc(Pm.alpha ?? 1)}, β = ${esc(Pm.beta ?? 1)} et ${esc(Pm.prior_strength ?? 20)} pseudo-commentateurs. Les deux sont renormalisées à 100 % sur les candidats officiels ; un candidat sans vidéo garde 0.</li>
    <li><b>Ajustement ou test ?</b> ${Pm.fit === false ? esc(Pm.fit_note || 'Paramètres fixés à l\'avance : test rétrospectif, aucun réglage sur le résultat.') : Pm.fit === true ? '<b>Paramètres choisis avec le résultat de 2022 : ceci est un ajustement, pas un test.</b>' : 'Aucun backtest enregistré.'}</li>
    <li><b>Une élection, un test.</b> Un seul scrutin rétrospectif ne prouve pas que la méthode prévoit : c'est une vérification, pas une validation.</li>
    <li><b>Différences avec le tableau en direct.</b> Portée = commentaires avant le seuil (pas les vues), engagement désactivé, liste de candidats de 2022, comparaison au résultat officiel plutôt qu'aux sondages.${I.polls ? ' Les sondages ne sont qu\'une référence séparée.' : ' Aucun sondage n\'est utilisé.'}</li>
  </ul></div>`));
  CURRENT_DRAW = drawHist; drawHist();
}'''


TEMPLATE = r"""<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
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
.viz-root{background:var(--page);color:var(--text-primary);font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif;
 padding:24px;min-height:100vh}
.wrap{max-width:1200px;margin:0 auto}
h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:0 0 2px}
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
.how li{margin:4px 0}.how{font-size:13px;color:var(--text-primary)}
.pos{color:var(--neg)}.neg{color:var(--pos)}
@media (max-width:520px){.viz-root{padding:12px}.grid2{grid-template-columns:1fr}}
</style></head>
<body><div class="viz-root"><div class="wrap" id="shell"></div><div class="wrap" id="app" role="tabpanel" aria-labelledby="tab-live"></div><div class="wrap" id="hist" role="tabpanel" aria-labelledby="tab-hist" hidden></div><div class="wrap" id="static-cards">__POLL_REFERENCE__</div><div class="tip" id="tip"></div></div>
<script>
const ALL = __DATA__;
let CURRENT_DRAW = null;
const $ = (h) => { const t = document.createElement('template'); t.innerHTML = h.trim(); return t.content.firstChild; };
const esc = (s) => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const short = (c) => c === 'Other' ? 'Autres' : c.split(' ').slice(1).join(' ') || c;
const col = (slot) => slot >= 0 ? `var(--s${slot})` : 'var(--sx)';
const fmt = (x, d=1) => (x == null || isNaN(x)) ? '—' : Number(x).toFixed(d);
const dt = (iso) => { if (!iso) return '—'; const d = new Date(iso); return isNaN(d) ? String(iso) : d.toISOString().slice(0,16).replace('T',' ') + ' UTC'; };
const fmtN = (x) => x >= 1e6 ? (x/1e6).toFixed(1)+' M' : x >= 1e3 ? Math.round(x/1e3)+' k' : String(x);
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
function tickFmt(v, step){ return step >= 1 ? fmt(v,0) : fmt(v,1); }

// ---------------------------------------------------------------- current outlook (one lookback window)
function renderLive(D){
if (D && D.kind === 'commenters') return renderCommenters(D);
const app = document.getElementById('app');
{ const keep = document.getElementById('poll-reference'); if (keep) document.getElementById('static-cards').appendChild(keep); }
app.innerHTML = '';
if (!D || D.state === 'not_collected') {
  app.appendChild($(`<div class="banner" id="window-unavailable"><b>Fenêtre non collectée.</b> ${esc(D ? D.reason : 'aucune donnée')}${D ? `<br><span class="sub">Fenêtre demandée : du ${esc(dt(D.start))} au ${esc(dt(D.end))}. Aucun résultat d'une autre fenêtre n'est affiché à la place.</span>` : ''}</div>`));
  { const pc = document.getElementById('poll-reference'); if (pc) app.appendChild(pc); }
  CURRENT_DRAW = null; return;
}
const M = D.meta || {}, R = D.ranking, C = D.calib;
app.appendChild($(`<div><p class="sub">Généré le ${esc(M.generated_at || '')} · ${D.n_videos} vidéos attribuées · ${D.n_channels} chaînes</p></div>`));
if (D.state === 'partial') app.appendChild($(`<div class="banner" id="window-partial"><b>Fenêtre partiellement couverte</b> : certaines chaînes n'atteignent pas le début de la fenêtre (voir « Couverture des chaînes »).</div>`));
if (D.state === 'empty') app.appendChild($(`<div class="banner" id="window-empty"><b>Aucune vidéo sur un candidat dans cette fenêtre.</b></div>`));
if (M.stance_unavailable) app.appendChild($(`<div class="banner" id="stance-unavailable"><b>Soutien des commentateurs indisponible pour cette fenêtre</b> : ${esc(M.stance_unavailable)}.</div>`));
if (ALL.demo) app.appendChild($(`<div class="banner"><b>Données de démonstration.</b> Vidéos et sondage fictifs, générés pour montrer le tableau de bord — aucun chiffre ici n'est réel.</div>`));
app.appendChild($(`<div class="banner">Ce tableau mesure l'<b>attention</b> sur YouTube, pas l'intention de vote. Les parts « modèle » ne deviennent comparables aux sondages qu'après calibration.</div>`));

const lead = R[0], tiles = $(`<div class="tiles"></div>`);
const addTile = (k, v, n) => tiles.appendChild($(`<div class="tile"><div class="k">${k}</div><div class="v">${v}</div><div class="n">${n||''}</div></div>`));
if (lead) addTile('En tête (attention)', esc(lead.candidate), `${fmt(lead.share)} % · P(n°1) ${fmt(lead.p_top1*100,0)} %`);
addTile('Candidats détectés', R.length, `${D.n_videos} vidéos attribuées`);
if (C) { addTile('Erreur moyenne vs sondage', fmt(C.mae_points)+' pts', `diagnostic sans le candidat (LOO, même sondage) ${fmt(C.loo_mae_points)} pts`);
         addTile('Ordre vs sondage', 'ρ '+fmt(C.spearman,2), `Kendall τ ${fmt(C.kendall_tau,2)} · α = ${fmt(C.alpha,2)}`); }
else addTile('Sondages', '—', 'lancer avec --polls pour comparer');
app.appendChild(tiles);

const card = (id, h, sub, parent=app) => { const c = $(`<div class="card" id="${id}"><h2>${h}</h2><p class="sub">${sub}</p><div class="chart"></div></div>`); parent.appendChild(c); return c.querySelector('.chart'); };
const g1 = $(`<div class="grid2"></div>`); app.appendChild(g1);
const cShare = card('share', "Part d'attention YouTube", 'Part pondérée de chaque candidat, intervalle à 90 % (bootstrap sur les vidéos).', g1);
const cPoll = C ? card('poll', 'Modèle calibré vs sondage', `Part prédite (puissance α = ${fmt(C.alpha,2)}) et part dans le sondage, renormalisées sur les candidats communs.`, g1) : null;
const VE = M.vote_estimate || null;
const cEst = VE ? card('estimate', 'Score YouTube exploratoire : attention × soutien', `Score ∝ attention<sup>α</sup> × (soutien des commentateurs ÷ soutien moyen)<sup>β</sup>, le soutien étant ramené vers la moyenne quand l'échantillon est petit. ${VE.fit.calibrated ? `α = ${fmt(VE.fit.alpha,2)} et β = ${fmt(VE.fit.beta,2)} sont ajustés sur la moyenne des sondages, sur tous les candidats sondés. L'erreur « sans le candidat » ci-dessous est un diagnostic intra-sondage : le candidat retiré vient de la même moyenne, dont les autres impliquent déjà la part. Ce n'est pas une validation de prévision ; celle-ci demande un sondage ultérieur comparable ou la reconstitution historique (#12).` : 'Non calibré (α = β = 1) : sans sondages, ces niveaux ne sont pas comparables à des intentions de vote.'} Score exploratoire des signaux YouTube, pas une prévision.`) : null;
{ const pc = document.getElementById('poll-reference'); if (pc) app.appendChild(pc); }   // rendered server-side whenever the poll average has values
const cTrend = card('trend', 'Évolution hebdomadaire', `Part d'attention par semaine de publication (${D.trend.series.length} premiers candidats), sans décroissance temporelle.`);
const ST = M.stance && M.stance.candidates ? M.stance : null;
const cStance = ST ? card('stance', 'Soutien ou critique dans les commentaires', `Position des commentateurs uniques envers chaque candidat (un avis par personne et par candidat). Méthode : ${esc(ST._backend || '?')}. Les commentateurs ne sont pas un échantillon représentatif des électeurs.`) : null;
const SR = M.stance_rank || null;
if (SR) {
  const mn = M.stance_min_expressed || 30, nr = SR.filter(r=>r.support_rank).length;
  const sc = $(`<div class="card" id="stance-rank"><h2>Classement par soutien des commentateurs</h2><p class="sub">Stance des commentateurs, pas intention de vote. Part de soutien = soutien ÷ (soutien + critique), un avis par commentateur unique et par candidat, avec intervalle de confiance à 95 %. Seuls les candidats avec au moins ${mn} commentateurs ayant pris position sont classés (${nr} sur ${SR.length}) ; les échantillons plus petits sont signalés et non classés.</p><div class="scroll"></div></div>`);
  app.insertBefore(sc, document.getElementById('heat'));
  const cell = (r) => {
    const W = 150, H = 18, x = v => 4 + (W-8)*v;
    if (r.support_share == null) return '<span class="sub">—</span>';
    const o = r.sample === 'ok' ? 1 : .45;
    return `<svg width="${W}" height="${H}" style="vertical-align:middle"><line x1="4" x2="${W-4}" y1="9" y2="9" stroke="var(--grid)" stroke-width="2"/><line x1="${x(.5)}" x2="${x(.5)}" y1="3" y2="15" stroke="var(--axis)"/><rect x="${x(r.ci95[0])}" y="5" width="${Math.max(2,x(r.ci95[1])-x(r.ci95[0]))}" height="8" rx="3" fill="var(--pos)" fill-opacity="${.3*o}"/><circle cx="${x(r.support_share)}" cy="9" r="4" fill="var(--pos)" fill-opacity="${o}" stroke="var(--surface-1)" stroke-width="1.5"/></svg> ${fmt(r.support_share*100,0)} %`;
  };
  const badge = (r) => r.sample === 'ok' ? '✓ suffisant' : r.sample === 'sparse' ? `⚠ faible (&lt; ${mn})` : '— aucun avis';
  sc.querySelector('.scroll').innerHTML = `<table><thead><tr><th class="num">Rang soutien</th><th>Candidat</th><th>Part de soutien</th><th class="num">IC 95 %</th><th class="num">Avis exprimés</th><th class="num">Commentateurs</th><th class="num">Rang attention</th><th>Échantillon</th></tr></thead><tbody>${
    SR.map(r=>`<tr style="${r.sample==='ok'?'':'color:var(--text-secondary)'}"><td class="num">${r.support_rank ?? '—'}</td><td>${esc(r.candidate)}</td><td class="nw">${cell(r)}</td><td class="num">${r.support_share==null?'—':`${fmt(r.ci95[0]*100,0)}–${fmt(r.ci95[1]*100,0)} %`}</td><td class="num">${r.expressed} <span class="sub">(${r.support} pour · ${r.oppose} contre)</span></td><td class="num">${r.authors}</td><td class="num">${r.attention_rank ?? '—'}</td><td class="nw">${badge(r)}</td></tr>`).join('')}</tbody></table>`;
}
const cHeat = card('heat', 'Qui parle de qui', "Répartition de l'attention de chaque chaîne entre candidats (% de la ligne). Révèle les biais de couverture.");
const vCard = $(`<div class="card" id="videos"><h2>Vidéos les plus influentes</h2><p class="sub">Les 30 vidéos qui pèsent le plus dans le score. Cliquer un en-tête pour trier.</p><div class="scroll"></div></div>`);
app.appendChild(vCard);
const COV = M.coverage || [];
if (COV.length) {
  const bad = COV.filter(c=>c.truncated);
  const cc = $(`<div class="card" id="coverage"><h2>Couverture des chaînes</h2><p class="sub">${bad.length ? `<b>${bad.length} chaîne(s) ne couvrent qu'une partie de la fenêtre</b> (plafond de vidéos atteint) : elles sont sous-pondérées. Relancer la collecte avec un plafond plus élevé.` : 'Toutes les chaînes couvrent la fenêtre.'} ${M.n_fetched ? `${M.n_fetched} vidéos collectées, ${D.n_videos} attribuées à un candidat.` : ''}</p><div class="scroll"></div></div>`);
  app.insertBefore(cc, vCard);
  cc.querySelector('.scroll').innerHTML = `<table><thead><tr><th>Chaîne</th><th class="num">Vidéos</th><th>Première</th><th>Dernière</th><th class="num">Jours couverts</th><th>État</th></tr></thead><tbody>${
    COV.map(c=>`<tr><td>${esc(c.channel)}</td><td class="num">${c.videos}</td><td class="nw">${esc(c.first)}</td><td class="nw">${esc(c.last)}</td><td class="num">${fmt(c.days_covered)} / ${esc(M.window_days ?? '?')}</td><td class="nw">${c.truncated ? '⚠ tronquée' : '✓ complète'}</td></tr>`).join('')}</tbody></table>`;
}
app.appendChild($(`<details><summary>Paramètres du modèle</summary><pre>${esc(JSON.stringify(M.config || {}, null, 2))}</pre></details>`));

// ---------------------------------------------------------------- charts
function drawShare(host){
  host.innerHTML=''; const W = host.clientWidth, rowH = 28, L = Math.min(170, W*0.38), Rm = 56, T = 8;
  const H = T + R.length*rowH + 24, svg = el('svg', {width:W, height:H}, host);
  const sc = niceScale(Math.max(...R.map(r => r.ci90[1]), ...R.map(r=>r.share))), max = sc.max, x = v => L + (W-L-Rm) * v / max;
  for (let i=0;i<=sc.k;i++){ const v = sc.step*i, X = x(v);
    el('line',{x1:X,x2:X,y1:T,y2:H-20,stroke:'var(--grid)'},svg); txt(svg,X,H-6,tickFmt(v,sc.step)+' %',{'text-anchor':'middle'}); }
  R.forEach((r,i)=>{ const y = T + i*rowH, cy = y + rowH/2;
    txt(svg, L-8, cy+4, r.candidate, {'text-anchor':'end', class:'lbl'});
    el('rect',{x:L, y:y+7, width:Math.max(2,x(r.share)-L), height:rowH-14, rx:4, fill:'var(--s0)'},svg);
    el('line',{x1:x(r.ci90[0]),x2:x(r.ci90[1]),y1:cy,y2:cy,stroke:'var(--text-secondary)','stroke-width':1.5},svg);
    for (const v of r.ci90) el('line',{x1:x(v),x2:x(v),y1:cy-4,y2:cy+4,stroke:'var(--text-secondary)','stroke-width':1.5},svg);
    txt(svg, Math.max(x(r.share), x(r.ci90[1]))+6, cy+4, fmt(r.share)+' %', {class:'lbl'});
    const hit = el('rect',{x:0,y,width:W,height:rowH,fill:'transparent'},svg);
    hit.addEventListener('mousemove',e=>showTip(e,`<b>${esc(r.candidate)}</b>Part ${fmt(r.share)} %<br>IC 90 % [${fmt(r.ci90[0])} ; ${fmt(r.ci90[1])}]<br>P(n°1) ${fmt(r.p_top1*100,0)} % · rang médian ${r.median_rank}<br>${r.n_videos} vidéos`));
    hit.addEventListener('mouseleave',hideTip); });
}

function drawPoll(host){
  host.innerHTML=''; host.appendChild($(`<div class="legend"><span><i style="background:var(--s0)"></i>Modèle calibré</span><span><i style="background:var(--s1)"></i>Sondage</span></div>`));
  const rows = C.table, W = host.clientWidth, rowH = 28, L = Math.min(170, W*0.38), Rm = 20, T = 6, H = T + rows.length*rowH + 24;
  const svg = el('svg',{width:W,height:H},host);
  const sc = niceScale(Math.max(...rows.map(r=>Math.max(r.predicted,r.poll)))), max = sc.max, x = v => L + (W-L-Rm)*v/max;
  for (let i=0;i<=sc.k;i++){ const v=sc.step*i, X=x(v); el('line',{x1:X,x2:X,y1:T,y2:H-20,stroke:'var(--grid)'},svg); txt(svg,X,H-6,tickFmt(v,sc.step)+' %',{'text-anchor':'middle'}); }
  rows.forEach((r,i)=>{ const cy = T + i*rowH + rowH/2;
    txt(svg, L-8, cy+4, r.candidate, {'text-anchor':'end', class:'lbl'});
    el('line',{x1:x(r.predicted),x2:x(r.poll),y1:cy,y2:cy,stroke:'var(--axis)','stroke-width':2},svg);
    el('circle',{cx:x(r.poll),cy,r:5,fill:'var(--s1)',stroke:'var(--surface-1)','stroke-width':2},svg);
    el('circle',{cx:x(r.predicted),cy,r:5,fill:'var(--s0)',stroke:'var(--surface-1)','stroke-width':2},svg);
    const hit = el('rect',{x:0,y:cy-rowH/2,width:W,height:rowH,fill:'transparent'},svg);
    hit.addEventListener('mousemove',e=>showTip(e,`<b>${esc(r.candidate)}</b>Modèle ${fmt(r.predicted)} %<br>Sondage ${fmt(r.poll)} %<br>Écart ${r.error>0?'+':''}${fmt(r.error)} pts`));
    hit.addEventListener('mouseleave',hideTip); });
  const base = C.baselines_mae || {};
  host.appendChild($(`<p class="sub" style="margin-top:6px">Erreur moyenne : modèle ${fmt(C.mae_points)} pts · parts égales ${fmt(base.uniform)} pts · part brute ${fmt(base['raw_share(alpha=1)'])} pts. Le modèle n'apporte quelque chose que s'il bat ces deux références hors-échantillon.</p>`));
}

function drawTrend(host){
  host.innerHTML=''; const S = D.trend.series, wk = D.trend.weeks;
  host.appendChild($(`<div class="legend">${S.map(s=>`<span><i style="background:${col(s.slot)}"></i>${esc(s.name)}</span>`).join('')}</div>`));
  if (wk.length < 2){ host.appendChild($(`<p class="sub">Pas assez de semaines pour une tendance (${wk.length}).</p>`)); return; }
  const W = host.clientWidth, H = 260, L = 40, Rm = 12, T = 10, B = 26, svg = el('svg',{width:W,height:H},host);
  const sc = niceScale(Math.max(...S.flatMap(s=>s.values))), max = sc.max, x = i => L + (W-L-Rm)*i/(wk.length-1), y = v => T + (H-T-B)*(1-v/max);
  for (let i=0;i<=sc.k;i++){ const v=sc.step*i; el('line',{x1:L,x2:W-Rm,y1:y(v),y2:y(v),stroke:'var(--grid)'},svg); txt(svg,L-6,y(v)+4,tickFmt(v,sc.step)+' %',{'text-anchor':'end'}); }
  const step = Math.ceil(wk.length / Math.max(2, Math.floor((W-L)/70)));
  wk.forEach((w,i)=>{ if (i%step===0) txt(svg,x(i),H-8,w.slice(5),{'text-anchor':'middle'}); });
  S.forEach(s=>el('path',{d:s.values.map((v,i)=>(i?'L':'M')+x(i)+','+y(v)).join(''),fill:'none',stroke:col(s.slot),'stroke-width':2,'stroke-linejoin':'round'},svg));
  const cross = el('line',{y1:T,y2:H-B,stroke:'var(--axis)',visibility:'hidden'},svg);
  const dots = S.map(s=>el('circle',{r:4,fill:col(s.slot),stroke:'var(--surface-1)','stroke-width':2,visibility:'hidden'},svg));
  const hit = el('rect',{x:L,y:T,width:W-L-Rm,height:H-T-B,fill:'transparent'},svg);
  hit.addEventListener('mousemove',e=>{ const bx = svg.getBoundingClientRect().left, i = Math.max(0,Math.min(wk.length-1,Math.round((e.clientX-bx-L)/((W-L-Rm)/(wk.length-1)))));
    cross.setAttribute('x1',x(i)); cross.setAttribute('x2',x(i)); cross.setAttribute('visibility','visible');
    dots.forEach((d,k)=>{ d.setAttribute('cx',x(i)); d.setAttribute('cy',y(S[k].values[i])); d.setAttribute('visibility','visible'); });
    const lines = S.map(s=>[s,s.values[i]]).sort((a,b)=>b[1]-a[1]).map(([s,v])=>`<span style="color:${col(s.slot)}">●</span> ${esc(s.name)} ${fmt(v)} %`).join('<br>');
    showTip(e, `<b>Semaine du ${wk[i]}</b>${lines}`); });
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
      r.addEventListener('mousemove',e=>showTip(e,`<b>${esc(ch)} → ${esc(c)}</b>${fmt(v)} % de l'attention de la chaîne<br>${Hd.videos[i]} vidéos de cette chaîne`));
      r.addEventListener('mouseleave',hideTip); }); });
  host.appendChild($(`<div class="legend"><span><i style="background:var(--grid)"></i>&lt; 5 %</span><span><i style="background:var(--q1)"></i>5–15</span><span><i style="background:var(--q2)"></i>15–25</span><span><i style="background:var(--q3)"></i>25–40</span><span><i style="background:var(--q4)"></i>40–60</span><span><i style="background:var(--q5)"></i>≥ 60 %</span></div>`));
}

let sortKey = 'weight', sortDir = -1;
function drawTable(){
  const host = vCard.querySelector('.scroll'), V = [...D.videos].sort((a,b)=> (a[sortKey]>b[sortKey]?1:a[sortKey]<b[sortKey]?-1:0)*sortDir);
  const cols = [['title','Vidéo'],['channel','Chaîne'],['candidates','Candidats (attribution)'],['views','Vues','num'],['published','Publiée'],['weight','Poids','num']];
  host.innerHTML = `<table><thead><tr>${cols.map(([k,h,c])=>`<th data-k="${k}" class="${c||''}">${h}${k===sortKey?(sortDir<0?' ↓':' ↑'):''}</th>`).join('')}</tr></thead><tbody>${
    V.map(v=>`<tr><td>${/^[A-Za-z0-9_-]{6,20}$/.test(v.id||'') ? `<a href="https://www.youtube.com/watch?v=${esc(v.id)}" target="_blank" rel="noopener">${esc(v.title)}</a>` : esc(v.title)}</td>
      <td>${esc(v.channel)}</td><td>${esc(v.candidates)}</td><td class="num">${fmtN(v.views)}</td><td class="nw">${esc(v.published)}</td><td class="num">${fmt(v.weight,1)}</td></tr>`).join('')}</tbody></table>`;
  host.querySelectorAll('th').forEach(th=>th.addEventListener('click',()=>{ const k = th.dataset.k; sortDir = k===sortKey ? -sortDir : -1; sortKey = k; drawTable(); }));
}

function drawStance(host){
  host.innerHTML=''; host.appendChild($(`<div class="legend"><span><i style="background:var(--pos)"></i>Soutien</span><span><i style="background:var(--mid)"></i>Neutre</span><span><i style="background:var(--neg)"></i>Critique</span></div>`));
  const order = R.map(r=>r.candidate).filter(n=>ST.candidates[n]).concat(Object.keys(ST.candidates).filter(n=>!R.some(r=>r.candidate===n)));
  const W = host.clientWidth, compact = W < 560, rowH = 28, L = Math.min(170, W*0.37), Rm = compact ? 70 : 168, T = 4, H = T + order.length*rowH + 6;
  const svg = el('svg',{width:W,height:H},host), bw = W - L - Rm;
  order.forEach((n,i)=>{ const r = ST.candidates[n], y = T + i*rowH, tot = r.authors || 1;
    txt(svg, L-8, y+rowH/2+4, n, {'text-anchor':'end', class:'lbl'});
    let x = L; [['support','--pos'],['neutral','--mid'],['oppose','--neg']].forEach(([k,c],j)=>{ const w = bw * r[k] / tot;
      if (w > 0) el('rect',{x:x+(j?1:0), y:y+7, width:Math.max(0,w-(j?1:0)), height:rowH-14, rx:3, fill:`var(${c})`},svg); x += w; });
    // label = exactly what the bar shows: support and criticism as shares of all commenters, neutrals included
    const ps = 100*r.support/tot, po = 100*r.oppose/tot;
    txt(svg, L+bw+6, y+rowH/2+4, !r.authors ? '—' : compact ? `${fmt(ps,0)} / ${fmt(po,0)} %` : `${fmt(ps,0)} % pour · ${fmt(po,0)} % contre`, {class:'lbl'});
    const hit = el('rect',{x:0,y,width:W,height:rowH,fill:'transparent'},svg);
    hit.addEventListener('mousemove',e=>showTip(e,`<b>${esc(n)}</b>${r.authors} commentateurs · ${r.comments} commentaires<br>Soutien ${r.support} (${fmt(ps,0)} %) · neutre ${r.neutral} (${fmt(100*r.neutral/tot,0)} %) · critique ${r.oppose} (${fmt(po,0)} %)<br>Part de soutien hors neutres ${r.support_share==null?'—':fmt(r.support_share*100,0)+' %'}${r.support_share==null?'':` [${fmt(r.support_share_ci95[0]*100,0)} ; ${fmt(r.support_share_ci95[1]*100,0)}]`}`));
    hit.addEventListener('mouseleave',hideTip); });
  host.appendChild($(`<p class="sub" style="margin-top:6px">Barres et chiffres : part de <b>tous</b> les commentateurs uniques, neutres compris (${compact ? 'pour / contre' : 'pour · contre'}). Le classement par soutien ci-dessous exclut les neutres : soutien ÷ (soutien + critique).</p>`));
}

function drawEstimate(host){
  host.innerHTML=''; const F = VE.fit, withPoll = VE.table.filter(r=>r.poll!=null);
  if (F.status === 'insufficient_data') {
    host.appendChild($(`<div class="banner" style="margin-top:0">Données insuffisantes : aucun score calculé (${F.note === 'no candidates' ? 'aucun candidat' : "aucune attention YouTube mesurée"}).${withPoll.length ? `<br><span class="sub">Candidats sondés sans couverture YouTube : ${withPoll.map(r=>esc(r.candidate)).join(', ')}.</span>` : ''}</div>`));
    return;
  }
  const rows = withPoll.length ? withPoll.slice().sort((a,b)=>b.poll-a.poll) : VE.table;
  const val = r => withPoll.length ? r.estimate_on_poll_field : r.estimate, iv = r => withPoll.length ? r.interval90_on_poll_field : r.interval90;
  if (F.calibrated) {
    const miss = (F.missing_youtube||[]).map(esc).join(', ');
    const msg = {beats_uniform_and_attention_only: "Diagnostic intra-sondage : le score combiné reproduit mieux la moyenne des sondages que l'attention seule et que des parts égales.",
                 support_adds_nothing: `Diagnostic intra-sondage : le soutien des commentateurs n'améliore pas le score (β = ${fmt(F.beta,2)}) ; l'attention seule fait aussi bien.`,
                 no_better_than_uniform: "Diagnostic intra-sondage : le score ne reproduit pas mieux la moyenne des sondages que des parts égales.",
                 incomplete_field: `Pas de verdict : des candidats sondés n'ont aucune couverture YouTube (${miss}). Ils sont comptés avec un score de 0 dans les erreurs.`}[F.verdict];
    host.appendChild($(`<div class="banner" style="margin-top:0">${msg}<br><span class="sub">Erreur moyenne « sans le candidat » (diagnostic, pas une prévision) : combinée ${fmt(F.within_poll_loo_mae)} pts · attention seule ${fmt(F.attention_only.within_poll_loo_mae)} pts · parts égales ${fmt(F.uniform_mae)} pts, sur les ${F.n_poll_field} candidats sondés${F.missing_youtube && F.missing_youtube.length ? ` dont ${F.missing_youtube.length} sans YouTube` : ''}.</span></div>`));
  }
  host.appendChild($(`<div class="legend"><span><i style="background:var(--s0)"></i>Score, chiffre affiché (intervalle à 90 %)</span>${withPoll.length?'<span><i style="background:var(--s1)"></i>Moyenne des sondages (survol pour le détail)</span>':''}</div>`));
  const W = host.clientWidth, rowH = 28, L = Math.min(170, W*0.38), Rm = 56, T = 6, H = T + rows.length*rowH + 24, svg = el('svg',{width:W,height:H},host);
  const sc = niceScale(Math.max(...rows.map(r=>Math.max(iv(r)[1], r.poll||0, val(r))))), x = v => L + (W-L-Rm)*v/sc.max;
  for (let i=0;i<=sc.k;i++){ const v=sc.step*i, X=x(v); el('line',{x1:X,x2:X,y1:T,y2:H-20,stroke:'var(--grid)'},svg); txt(svg,X,H-6,tickFmt(v,sc.step)+' %',{'text-anchor':'middle'}); }
  rows.forEach((r,i)=>{ const y = T+i*rowH, cy = y+rowH/2;
    txt(svg, L-8, cy+4, r.candidate, {'text-anchor':'end', class:'lbl'});
    el('rect',{x:L,y:y+8,width:Math.max(2,x(val(r))-L),height:rowH-16,rx:4,fill:'var(--s0)','fill-opacity':r.has_stance?1:.45},svg);
    el('line',{x1:x(iv(r)[0]),x2:x(iv(r)[1]),y1:cy,y2:cy,stroke:'var(--text-secondary)','stroke-width':1.5},svg);
    if (r.poll!=null) el('circle',{cx:x(r.poll),cy,r:5,fill:'var(--s1)',stroke:'var(--surface-1)','stroke-width':2},svg);
    let lx = Math.max(x(val(r)), x(iv(r)[1])) + 6;                  // value label next to the bar, not the poll dot
    if (r.poll!=null && x(r.poll) > lx - 8 && x(r.poll) < lx + 48) lx = x(r.poll) + 10;
    txt(svg, lx, cy+4, fmt(val(r))+' %', {class:'lbl'});
    const hit = el('rect',{x:0,y,width:W,height:rowH,fill:'transparent'},svg);
    hit.addEventListener('mousemove',e=>showTip(e,`<b>${esc(r.candidate)}</b>${r.has_youtube===false?'Aucune vidéo YouTube : score 0<br>':''}Score ${fmt(val(r))} % [${fmt(iv(r)[0])} ; ${fmt(iv(r)[1])}]${r.poll!=null?`<br>Sondages ${fmt(r.poll)} % · écart ${r.error>0?'+':''}${fmt(r.error)} pts`:''}<br>Attention ${fmt(r.attention)} %<br>Soutien ${r.support_raw==null?'aucun avis':fmt(r.support_raw*100,0)+' % brut sur '+r.expressed+' avis'} → ${fmt(r.support_shrunk*100,0)} % après lissage`));
    hit.addEventListener('mouseleave',hideTip); });
  const others = withPoll.length ? VE.table.filter(r=>r.poll==null) : [];
  const noYt = rows.filter(r=>r.has_youtube===false);
  host.appendChild($(`<p class="sub" style="margin-top:6px">Barres pâles : pas de données de soutien (aucun ajustement). ${noYt.length ? `Sondés sans couverture YouTube (score 0, gardés dans la comparaison) : ${noYt.map(r=>esc(r.candidate)).join(', ')}. ` : ''}${others.length ? `Sans sondage, non affichés : ${others.map(r=>esc(r.candidate)).join(', ')}.` : ''}</p>`));
}

const trendDraws = renderTrendCards(app, card);
function drawAll(){ drawShare(cShare); if (cPoll) drawPoll(cPoll); if (cEst) drawEstimate(cEst); if (cStance) drawStance(cStance); drawTrend(cTrend); drawHeat(cHeat); trendDraws.forEach(f => f()); }
CURRENT_DRAW = drawAll; drawAll(); drawTable();
}

__HIST_JS__

__TRENDS_JS__

// ---------------------------------------------------------------- shell: tabs + lookback
const BT = ALL.backtest || {windows:{}};
const WINDOWS = [...new Set([...Object.keys(ALL.windows), ...Object.keys(BT.windows || {})])].map(Number).sort((a,b)=>a-b).map(String);
let TAB = (location.hash === '#historique') ? 'hist' : 'live';
let WIN = WINDOWS.includes(String(ALL.default_window)) ? String(ALL.default_window) : WINDOWS[WINDOWS.length-1];
const shell = document.getElementById('shell');
const winLabel = (w) => (ALL.window_labels || {})[w] || `${w} derniers jours`;
shell.appendChild($(`<div><h1>${esc(ALL.title)}</h1>
  <div class="bar"><div class="tabs" role="tablist">
    <button role="tab" id="tab-live" aria-controls="app">Perspectives 2027</button>
    <button role="tab" id="tab-hist" aria-controls="hist">Rétrospectives (backtests)</button></div>
  <label>Période : <select id="lookback">${WINDOWS.map(w=>`<option value="${w}">${esc(winLabel(w))}</option>`).join('')}</select></label></div>
  <p class="sub" id="window-dates"></p></div>`));
const sel = shell.querySelector('#lookback');
function windowFor(tab){ return tab === 'live' ? ALL.windows[WIN] : (BT.windows || {})[WIN]; }
function show(){
  sel.value = WIN;
  document.getElementById('tab-live').setAttribute('aria-selected', TAB === 'live');
  document.getElementById('tab-hist').setAttribute('aria-selected', TAB === 'hist');
  document.getElementById('app').hidden = TAB !== 'live';
  document.getElementById('hist').hidden = TAB !== 'hist';
  const W = windowFor(TAB), label = TAB === 'live' ? 'données jusqu\'au' : 'seuil pré-électoral';
  document.getElementById('window-dates').innerHTML = W
    ? `${esc(TAB === 'live' && ALL.window_labels ? winLabel(WIN) : `Fenêtre de ${WIN} jours`)} : du <b id="win-start">${esc(dt(W.start))}</b> au <b id="win-end">${esc(dt(W.end || W.cutoff))}</b> (${label})`
    : `Fenêtre de ${esc(WIN)} jours : indisponible pour cet onglet`;
  hideTip();
  if (TAB === 'live') renderLive(W); else renderHist(BT, WIN);
}
document.getElementById('tab-live').addEventListener('click', ()=>{ TAB = 'live'; history.replaceState(null, '', '#perspectives'); show(); });
document.getElementById('tab-hist').addEventListener('click', ()=>{ TAB = 'hist'; history.replaceState(null, '', '#historique'); show(); });
sel.addEventListener('change', ()=>{ WIN = sel.value; show(); });
show();
let rt; addEventListener('resize', ()=>{ clearTimeout(rt); rt = setTimeout(()=>{ if (CURRENT_DRAW) CURRENT_DRAW(); }, 120); });
</script></body></html>
"""
TEMPLATE = TEMPLATE.replace("__HIST_JS__", HIST_JS).replace("__TRENDS_JS__", TRENDS_JS)
