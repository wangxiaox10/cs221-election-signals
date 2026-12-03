"""
signup.py — the weekly digest signup form and privacy note on the public site (#27).

The form posts to the Worker's /api/subscribe (worker/index.js); nothing about subscribers is ever
written into the site. Copy comes from site/signup_copy.json, shared with the Worker, in English,
French and Simplified Chinese. The form follows the page language (<html lang>, which the
dashboard's language switch (#38) sets) and the digest is sent in the language chosen at signup.

The calendar in site/config.json is embedded too, so a page published before a blackout or the
project end still shows signup as closed at the right moment; the Worker enforces it (410).
"""
from __future__ import annotations

import html as _html
import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
COPY = ROOT / "site" / "signup_copy.json"
TOKEN_TTL_HOURS = 48
DEFAULT_LANG = "en"                       # same as i18n.DEFAULT, the dashboard default

_MONTHS = {
    "en": ["January", "February", "March", "April", "May", "June", "July", "August", "September",
           "October", "November", "December"],
    "fr": ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre",
           "octobre", "novembre", "décembre"],
}


def load_copy(path: Path = COPY) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def t(copy: dict, key: str, lang: str, **vars) -> str:
    s = copy["messages"][key][lang]
    for k, v in vars.items():
        s = s.replace("{" + k + "}", str(v))
    return s


def fmt_date(d: datetime, lang: str) -> str:
    """'2 May 2027' / '2 mai 2027' / '2027年5月2日' (same output as Intl in the browser)."""
    if lang == "zh-CN":
        return f"{d.year}年{d.month}月{d.day}日"
    return f"{d.day} {_MONTHS[lang][d.month - 1]} {d.year}"


def calendar(cfg: dict) -> dict:
    """Project end and blackout windows as UTC instants, for the browser."""
    from publish import blackout_windows                  # publish imports this module
    tz = ZoneInfo(cfg["timezone"])
    utc = lambda d: d.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%SZ")
    end = datetime.fromisoformat(cfg["project_end"]).replace(tzinfo=tz)
    return {"timezone": cfg["timezone"], "end": utc(end), "end_local": end,
            "windows": [{"round": name, "start": utc(s), "end": utc(e)} for name, s, e in blackout_windows(cfg)]}


CARD_CSS = """<style>
#signup form{display:flex;flex-wrap:wrap;gap:8px;align-items:flex-end;margin:10px 0 6px}
#signup label{display:flex;flex-direction:column;gap:4px;font-size:13px;flex:1 1 260px}
#signup input[type=email]{font:inherit;padding:8px 10px;border-radius:6px;border:1px solid var(--border);
 background:var(--page);color:var(--text-primary);min-height:40px}
#signup button{font:inherit;padding:8px 16px;border-radius:6px;border:0;background:var(--s0);color:#fff;
 min-height:40px;cursor:pointer}
#signup button:disabled{opacity:.55;cursor:default}
#signup .hp{position:absolute;left:-10000px;width:1px;height:1px;overflow:hidden}
#signup-status{min-height:1.4em;margin:6px 0;font-size:13px}
#signup-status[data-kind=ok]{color:var(--s5)}#signup-status[data-kind=error]{color:var(--neg)}
</style>"""

CARD_JS = r"""<script>
(() => {
const S = __SIGNUP_DATA__;
const card = document.getElementById('signup'); if (!card) return;
const form = document.getElementById('signup-form'), input = document.getElementById('signup-email');
const btn = form.querySelector('button'), out = document.getElementById('signup-status');
let last = null;           // {code, kind, round?, until?} of the last submission
const pick = () => {
  const l = (document.documentElement.getAttribute('lang') || '').trim();
  const hit = Object.keys(S.languages).find(k => k.toLowerCase() === l.toLowerCase());
  return hit || (l.toLowerCase().startsWith('zh') ? 'zh-CN' : S.languages[l.slice(0,2)] ? l.slice(0,2) : S.fallback);
};
const tr = (k, lang, v={}) => (S.messages[k][lang] || S.messages[k][S.fallback]).replace(/\{(\w+)\}/g, (m, x) => x in v ? v[x] : m);
const date = (iso, lang, time) => new Intl.DateTimeFormat(S.languages[lang].date_locale, Object.assign(
  {timeZone: S.timezone, day: 'numeric', month: 'long', year: 'numeric'}, time ? {hour: '2-digit', minute: '2-digit'} : {})).format(new Date(iso));
function closed(now){
  if (now >= new Date(S.end)) return {code: 'closed_ended', kind: 'closed'};
  for (const w of S.windows) if (now >= new Date(w.start) && now < new Date(w.end)) return {code: 'closed_blackout', kind: 'closed', round: w.round, until: w.end};
  return null;
}
function message(r, lang){
  if (r.code === 'check_inbox') return tr('form.ok', lang, {hours: S.hours});
  if (r.code === 'closed_ended') return tr('form.err_closed_ended', lang, {end: date(S.end, lang)});
  if (r.code === 'closed_blackout') return tr('form.err_closed_blackout', lang, {round: r.round, until: date(r.until, lang, true)});
  return tr(S.messages['form.err_' + r.code] ? 'form.err_' + r.code : 'form.err_server', lang);
}
function render(){
  const lang = pick();
  card.setAttribute('lang', lang);
  card.querySelectorAll('[data-k]').forEach(n => { n.textContent = tr(n.dataset.k, lang, {end: date(S.end, lang), language: S.languages[lang].name}); });
  form.elements.lang.value = lang;
  document.getElementById('signup-privacy').href = '/privacy#' + lang;
  const c = closed(new Date()), r = c || last;
  input.disabled = btn.disabled = !!c;
  out.textContent = r ? message(r, lang) : '';
  out.dataset.kind = r ? (r.code === 'check_inbox' ? 'ok' : 'error') : '';
}
form.addEventListener('submit', async (e) => {
  e.preventDefault();
  const lang = pick();
  if (!input.value.trim() || !input.checkValidity()) { last = {code: 'invalid_email'}; render(); input.focus(); return; }
  btn.disabled = true; out.dataset.kind = ''; out.textContent = tr('form.sending', lang);
  try {
    const res = await fetch('/api/subscribe', {method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json', 'Accept': 'application/json'},
      body: JSON.stringify({email: input.value, lang, website: form.elements.website.value})});
    const body = await res.json().catch(() => ({}));
    last = {code: body.code || (res.ok ? 'check_inbox' : 'server')};
    if (res.status === 410 && last.code === 'closed_blackout') Object.assign(last, closed(new Date()) || {});
    if (res.ok) input.value = '';
  } catch (err) { last = {code: 'network'}; }
  btn.disabled = false; render();
});
input.addEventListener('input', () => { if (last && last.code === 'invalid_email') { last = null; render(); } });
new MutationObserver(render).observe(document.documentElement, {attributes: true, attributeFilter: ['lang']});
render();
})();
</script>"""


def render_card(cfg: dict | None = None, copy: dict | None = None, lang: str = DEFAULT_LANG) -> str:
    """The signup card for the dashboard: server-rendered in `lang` (so it works without JS, as a
    plain form post), then kept in the page language by the script."""
    from publish import load_config
    cfg, copy = cfg or load_config(), copy or load_copy()
    cal = calendar(cfg)
    end = fmt_date(cal["end_local"], lang)
    m = lambda k: _html.escape(t(copy, k, lang, end=end, language=copy["languages"][lang]["name"]))
    data = {"messages": {k: v for k, v in copy["messages"].items() if k.startswith("form.")},
            "languages": copy["languages"], "fallback": DEFAULT_LANG, "hours": TOKEN_TTL_HOURS,
            "timezone": cal["timezone"], "end": cal["end"], "windows": cal["windows"]}
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return f"""{CARD_CSS}
<div class="card" id="signup" lang="{lang}">
<h2 data-k="form.title">{m("form.title")}</h2>
<p class="sub" data-k="form.lead">{m("form.lead")}</p>
<p class="sub" data-k="form.language">{m("form.language")}</p>
<form id="signup-form" method="post" action="/api/subscribe">
<label><span data-k="form.email_label">{m("form.email_label")}</span>
<input id="signup-email" name="email" type="email" required maxlength="254" autocomplete="email" inputmode="email"></label>
<input type="hidden" name="lang" value="{lang}">
<div class="hp" aria-hidden="true"><label>Website <input name="website" tabindex="-1" autocomplete="off"></label></div>
<button type="submit" data-k="form.submit">{m("form.submit")}</button>
</form>
<p id="signup-status" role="status" aria-live="polite"></p>
<p class="sub"><span data-k="form.stored">{m("form.stored")}</span>
<a id="signup-privacy" href="/privacy#{lang}" data-k="form.privacy_link">{m("form.privacy_link")}</a></p>
</div>
{CARD_JS.replace("__SIGNUP_DATA__", payload)}"""


def render_privacy(cfg: dict | None = None, copy: dict | None = None) -> str:
    """privacy.html: the privacy note in all three languages, one section each (#en, #fr, #zh-CN)."""
    from publish import load_config
    cfg, copy = cfg or load_config(), copy or load_copy()
    end_local = calendar(cfg)["end_local"]
    keep = cfg.get("digest", {})
    purge_after, pending_days = keep.get("purge_days_after_end", 30), keep.get("purge_unconfirmed_after_days", 7)
    purge_local = end_local + timedelta(days=purge_after)
    nav = " · ".join(f'<a href="#{l}" lang="{l}">{_html.escape(v["name"])}</a>' for l, v in copy["languages"].items())
    sections = []
    for lang in copy["languages"]:
        end = fmt_date(end_local, lang)
        paras = "".join(f"<p>{_html.escape(t(copy, k, lang, end=end, purge=fmt_date(purge_local, lang), purge_after=purge_after, pending_days=pending_days))}</p>"
                        for k in ("privacy.what", "privacy.why", "privacy.where", "privacy.unconfirmed", "privacy.rights"))
        sections.append(f'<section id="{lang}" lang="{lang}"><h1>{_html.escape(t(copy, "privacy.title", lang))}</h1>{paras}'
                        f'<p><a href="/?lang={lang}">{_html.escape(t(copy, "page.back", lang))}</a></p></section>')
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Privacy · Confidentialité · 隐私</title>
<body style="font-family:system-ui,sans-serif;max-width:42rem;margin:2rem auto;padding:0 1rem;line-height:1.55">
<nav>{nav}</nav>
{"<hr>".join(sections)}
</body></html>
"""
