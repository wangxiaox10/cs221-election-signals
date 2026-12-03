"""
digest.py — build one weekly digest edition from a published pipeline run (#29, part of #13).

    python digest.py --summary runs/latest/summary.json --release site/public/release.json \\
                     --previous https://election.xiaowang.dev/digest/edition.json --out site/digest

Writes to --out:
    edition.json            edition_id (the data snapshot date), subjects, and the aggregates the
                            edition was built from, so next week's edition can show what changed
    edition.<lang>.html     the e-mail body, one per digest language (en, fr, zh-CN: subscribers get
    edition.<lang>.txt      the language they chose at signup, #27); inline styles only, no images,
                            no remote CSS or fonts; the plain-text part reads on its own

The sender (#30) replaces {{UNSUBSCRIBE_URL}} and {{PRIVACY_URL}} per recipient. No address ever
passes through here, and every output goes through publish.py's leak scan.

Nothing is written when the pipeline run failed or publish.py did not return "ready" (paused
during a blackout, archived after the project end, or invalid), and never once the final round has
closed (the second round's result, 2 May 2027 at 20:00 Paris): there is no post-election digest,
even if project_end is moved later to keep the site up. Exit codes follow publish.py:
0 written, 1 invalid input or leak, 3 paused, 4 archived.

The same inputs always give the same edition: rerunning a week reproduces its id and content, and
compares against the same previous edition (kept in edition.json as "baseline").

Summary contract (what any pipeline's summary.json must carry for a digest):
  * "ranking_metric"   "attention" (views-based, the default when absent) or "commenters" (unique
                       commenters from the stored weekly totals, #34); anything else is refused
  * "ranking_window"   {"start", "end"} ISO times the ranking covers (else window_start/window_end)
  * "ranking"          rows with rank, candidate, share (%) and ci90; "videos" for attention,
                       "commenters" for commenters
  * optional: "comment_support_rank", "poll_reference" (no polls section without it), coverage
    fields. An edition only compares its ranking with a previous one built on the same metric.

Election phase: taken from the edition's publication time (release.json "published_at", written by
publish.py; the run's "generated_at" for older files), not from the data cutoff, so a digest
published after a round reads that round as held even when its data ends before the vote. Polls
are listed by their own round, each round under its own heading.
"""
from __future__ import annotations

import argparse
import html as _html
import json
import sys
import urllib.request
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import publish

ROOT = Path(__file__).resolve().parent
LANGS = ("en", "fr", "zh-CN")
PLACEHOLDERS = {"unsubscribe": "{{UNSUBSCRIBE_URL}}", "privacy": "{{PRIVACY_URL}}"}
MAX_ROWS = 10                       # attention rows shown; the rest are on the dashboard
SHARE_MOVE_PP = 0.5                 # share changes below this many points read as "stable"
MONTHS = {
    "en": "January February March April May June July August September October November December".split(),
    "fr": "janvier février mars avril mai juin juillet août septembre octobre novembre décembre".split(),
}


class NoDigest(Exception):
    def __init__(self, status: str, reason: str):
        super().__init__(reason)
        self.status = status


def _m(fr: str, en: str, zh: str) -> dict:
    return {"fr": fr, "en": en, "zh-CN": zh}


TEXT = {
    "subject": _m("Présidentielle 2027 · résumé de la semaine (données au {date})",
                  "French presidential election 2027 · weekly digest (data to {date})",
                  "2027 法国总统选举 · 每周摘要（数据截至 {date}）"),
    "title": _m("Résumé hebdomadaire", "Weekly digest", "每周摘要"),
    "snapshot": _m("Données YouTube du {start} au {end}.", "YouTube data from {start} to {end}.",
                   "YouTube 数据：{start} 至 {end}。"),
    "dashboard": _m("Ouvrir le tableau de bord", "Open the dashboard", "打开仪表板"),
    "commenters.experimental": _m("Estimation expérimentale : les commentateurs YouTube ne sont pas un échantillon "
                                  "représentatif des électeurs, et ce résumé n'est ni un sondage ni une prévision.",
                                  "Experimental estimate: YouTube commenters are not a representative sample of "
                                  "voters, and this digest is neither a poll nor a forecast.",
                                  "实验性估计：YouTube 评论者并非选民的代表性样本，本摘要既不是民调也不是预测。"),
    "commenters.h": _m("Commentateurs sur YouTube", "Commenters on YouTube", "YouTube 评论者"),
    "commenters.note": _m("Part des commentateurs uniques qui parlent de chaque candidat (une fois par semaine et "
                          "par candidat), intervalle à 90 %.",
                          "Share of the unique commenters who talk about each candidate (once per week and "
                          "candidate), 90 % interval.",
                          "谈论每位候选人的独立评论者占比（每周每位候选人计一次），90% 区间。"),
    "disclosure": _m("Ces indicateurs sont calculés par ce projet à partir de données publiques ; ils ne proviennent "
                     "pas de YouTube et ne sont pas des statistiques YouTube.",
                     "These figures are calculated by this project from public data; they are not from YouTube "
                     "and are not YouTube metrics.",
                     "这些指标由本项目根据公开数据计算得出；并非来自 YouTube，也不是 YouTube 的统计数据。"),
    "experimental": _m("Estimation expérimentale : l'attention sur YouTube n'est pas une intention de vote, "
                       "et ce résumé n'est pas une prévision.",
                       "Experimental estimate: attention on YouTube is not voting intention, and this digest "
                       "is not a forecast.",
                       "实验性估计：YouTube 上的关注度并不等于投票意向，本摘要也不是预测。"),
    "first": _m("Première édition : les évolutions apparaîtront à partir de la semaine prochaine.",
                "First edition: week-on-week changes start next week.",
                "首期摘要：从下周起将显示每周变化。"),
    "since": _m("Évolutions par rapport à l'édition du {date}.", "Changes since the {date} edition.",
                "与 {date} 那一期相比的变化。"),
    "attention.h": _m("Attention sur YouTube", "Attention on YouTube", "YouTube 关注度"),
    "attention.note": _m("Part estimée de l'attention, intervalle à 90 %.", "Estimated share of attention, "
                         "90 % interval.", "估计的关注度份额，90% 区间。"),
    "col.rank": _m("Rang", "Rank", "排名"),
    "col.candidate": _m("Candidat·e", "Candidate", "候选人"),
    "col.share": _m("Part", "Share", "份额"),
    "col.interval": _m("Intervalle", "Interval", "区间"),
    "col.change": _m("Évolution", "Change", "变化"),
    "more": _m("… et {n} autres sur le tableau de bord.", "… and {n} more on the dashboard.",
               "……另有 {n} 位见仪表板。"),
    "new": _m("nouveau", "new", "新"),
    "stable": _m("stable", "steady", "持平"),
    "support.h": _m("Soutien dans les commentaires", "Support in the comments", "评论中的支持度"),
    "support.note": _m("Part des commentateurs favorables parmi ceux qui prennent position (au moins 30).",
                       "Share of commenters in favour among those taking a side (at least 30).",
                       "表明立场的评论者（至少 30 人）中支持者的比例。"),
    "support.none": _m("Pas assez de commentaires classés cette semaine.",
                       "Not enough classified comments this week.", "本周已分类的评论不足。"),
    "polls.h": _m("Nouveaux sondages", "New polls", "新民调"),
    "polls.h.r1": _m("Nouveaux sondages du premier tour", "New first-round polls", "第一轮新民调"),
    "polls.h.r1.historic": _m("Sondages du premier tour (historique)", "First-round polls (historical)",
                              "第一轮民调（历史）"),
    "polls.h.r2": _m("Nouveaux sondages du second tour", "New run-off polls", "第二轮（决选）新民调"),
    "polls.h.unknown": _m("Nouveaux sondages (tour non précisé)", "New polls (round not stated)",
                          "新民调（未注明轮次）"),
    "polls.none": _m("Aucun nouveau sondage depuis la dernière édition.", "No new poll since the last edition.",
                     "自上一期以来没有新的民调。"),
    "polls.line": _m("{institute}, terrain achevé le {end}, {sample} personnes", "{institute}, fieldwork ended "
                     "{end}, {sample} respondents", "{institute}，调查于 {end} 结束，{sample} 名受访者"),
    "coverage.h": _m("Couverture des données", "Data coverage", "数据覆盖"),
    "coverage.ok": _m("Toutes les chaînes et étapes sont couvertes cette semaine.",
                      "All channels and steps are covered this week.", "本周所有频道和步骤均已覆盖。"),
    "coverage.truncated": _m("Chaînes incomplètes (sous-pondérées) : {list}.",
                             "Incomplete channels (under-weighted): {list}.", "数据不完整的频道（权重偏低）：{list}。"),
    "coverage.novideo": _m("Sans vidéo attribuée : {list}.", "No attributed video: {list}.", "没有归属视频：{list}。"),
    "coverage.window": _m("Fenêtre de {days} jours : {state}.", "{days}-day window: {state}.",
                          "{days} 天窗口：{state}。"),
    "coverage.skipped": _m("Étapes non exécutées : {list}.", "Steps not run: {list}.", "未运行的步骤：{list}。"),
    "state.partial": _m("partielle", "partial", "部分"),
    "state.empty": _m("vide", "empty", "空"),
    "state.not_collected": _m("non collectée", "not collected", "未采集"),
    "between": _m("Le premier tour a eu lieu le {date}. Les données de la campagne du premier tour sont "
                  "historiques ; seuls les sondages du second tour, quand il y en a, portent sur le duel.",
                  "The first round took place on {date}. First-round campaign data is historical; only "
                  "second-round polls, when there are any, are about the run-off.",
                  "第一轮投票已于 {date} 举行。第一轮竞选数据仅供参考；只有第二轮民调（如有）反映决选情况。"),
    "footer.why": _m("Vous recevez cet e-mail parce que vous vous êtes inscrit·e au résumé hebdomadaire.",
                     "You get this e-mail because you signed up for the weekly digest.",
                     "您收到此邮件是因为您订阅了每周摘要。"),
    "footer.unsubscribe": _m("Se désinscrire", "Unsubscribe", "退订"),
    "footer.privacy": _m("Confidentialité", "Privacy", "隐私"),
}


def t(key: str, lang: str, **args) -> str:
    s = TEXT[key][lang]
    for k, v in args.items():
        s = s.replace("{" + k + "}", str(v))
    return s


def fmt_date(d: date, lang: str) -> str:
    if lang == "zh-CN":
        return f"{d.year}年{d.month}月{d.day}日"
    return f"{d.day} {MONTHS[lang][d.month - 1]} {d.year}"


def colon(lang: str) -> str:
    return {"fr": "\u00a0: ", "zh-CN": "："}.get(lang, ": ")


def fmt_pct(x: float, lang: str) -> str:
    s = f"{x:.1f}"
    return (s.replace(".", ",") + " %") if lang == "fr" else s + "%"


def fmt_pp(x: float, lang: str) -> str:
    s = f"{x:+.1f}"
    return (s.replace(".", ",") + " pt") if lang == "fr" else s + " pt"


def _day(iso: str | None, tz: ZoneInfo) -> date | None:
    if not iso:
        return None
    d = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return (d.astimezone(tz) if d.tzinfo else d).date()


# ------------------------------------------------------------------------------- inputs → data
def load_previous(src: str | None) -> dict | None:
    """The previous edition.json from a path or an https URL; None when missing or unreadable."""
    if not src:
        return None
    try:
        if src.startswith(("http://", "https://")):
            with urllib.request.urlopen(urllib.request.Request(src, headers={"User-Agent": "digest.py"}),
                                        timeout=20) as r:
                return json.loads(r.read().decode("utf-8"))
        p = Path(src)
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None
    except (OSError, ValueError) as e:
        print(f"previous edition unavailable ({type(e).__name__}): treating this as the first edition",
              file=sys.stderr)
        return None


def poll_round(p: dict, summary: dict) -> int | None:
    """A poll's round: its own "round", else the round its poll reference was built for."""
    r = p.get("round") or (summary.get("poll_reference") or {}).get("round")
    return int(r) if r in (1, 2, "1", "2") else None


def poll_key(p: dict, summary: dict) -> str:
    """Identifies one poll result: the same survey's first round, run-off and hypotheses differ."""
    base = p.get("id") or f'{p.get("institute")}|{p.get("end")}'
    return f'{base}|r{poll_round(p, summary) or "?"}|{p.get("hypothesis") or ""}'


METRICS = ("attention", "commenters")


def metric(summary: dict) -> str:
    m = summary.get("ranking_metric") or "attention"
    if m not in METRICS:
        raise NoDigest("invalid", f"unknown ranking_metric {m!r} (expected one of {', '.join(METRICS)})")
    return m


def snapshot(summary: dict) -> dict:
    """The aggregates an edition is compared on next week (no comment text, no commenter ids)."""
    support = [{"candidate": r["candidate"], "rank": r["support_rank"],
                "share": round(100 * r["support_share"], 1), "expressed": r["expressed"]}
               for r in summary.get("comment_support_rank") or [] if r.get("support_rank")]
    support.sort(key=lambda r: r["rank"])
    polls = (summary.get("poll_reference") or {}).get("polls") or []
    return {"metric": metric(summary),
            "ranking": [{"candidate": r["candidate"], "rank": r["rank"], "share": r["share"]}
                        for r in summary.get("ranking") or []],
            "support": support,
            "poll_ids": sorted(poll_key(p, summary) for p in polls)}


def final_close(cfg: dict) -> datetime:
    """When the final round's polls close and its result is out: the end of its blackout window
    (2 May 2027 20:00 Paris). No digest is built from then on."""
    return max(end for _, _, end in publish.blackout_windows(cfg))


def phase(day: date, cfg: dict) -> tuple[str, list[date]]:
    """'before' the first round or 'between' the rounds, and the vote dates. `day` is the
    publication day: a round counts as held from the day after its vote. (There is no 'after':
    build() refuses editions once the final round has closed.)"""
    votes = sorted(date.fromisoformat(r["vote_date"]) for r in cfg["rounds"])
    return ("before" if day <= votes[0] else "between"), votes


def build(summary: dict, release: dict, previous: dict | None, cfg: dict) -> dict:
    """The edition: id, dates, per-row changes and coverage notes. Raises NoDigest."""
    run_status = (summary.get("run") or {}).get("status", "ok")
    if run_status != "ok":
        raise NoDigest("invalid", f"pipeline run status is {run_status!r}")
    status = release.get("status")
    if status != "ready":
        raise NoDigest(status if status in ("paused", "archived") else "invalid",
                       f"publish status is {status!r}: no digest")
    tz = ZoneInfo(cfg["timezone"])
    m = metric(summary)
    win = summary.get("ranking_window") or {}
    # The outlook refreshes daily, but a commenter digest is keyed to the finished week.
    if m == "commenters":
        source_cutoff = win.get("end")
    else:
        source_cutoff = release.get("data_cutoff") or win.get("end") or summary.get("window_end")
    cutoff = _day(source_cutoff, tz)
    if not cutoff:
        raise NoDigest("invalid", "no data cutoff in release.json or summary.json")
    published_iso = release.get("published_at") or summary.get("generated_at")
    published = _day(published_iso, tz)
    if not published:
        raise NoDigest("invalid", "no publication time in release.json (published_at) or summary.json (generated_at)")
    published_at = datetime.fromisoformat(published_iso.replace("Z", "+00:00"))
    if published_at.tzinfo is None:
        published_at = published_at.replace(tzinfo=tz)
    close = final_close(cfg)
    if published_at >= close:
        raise NoDigest("archived", f"the final round closed on {close:%d/%m/%Y %H:%M} ({cfg['timezone']}): "
                                   "no digest after the result")
    edition_id = cutoff.isoformat()
    snap = snapshot(summary)

    base = None
    if previous and previous.get("edition_id") == edition_id:
        base = previous.get("baseline")             # a rerun of the same week: same comparison
    elif previous and previous.get("edition_id", "") < edition_id:
        base = {"edition_id": previous["edition_id"], **previous.get("snapshot", {})}

    def moves(rows, prev_rows):
        prev = {r["candidate"]: r for r in prev_rows or []}
        out = []
        for r in rows:
            p = prev.get(r["candidate"])
            out.append({**r, "new": base is not None and p is None,
                        "rank_change": (p["rank"] - r["rank"]) if p else None,
                        "share_change": round(r["share"] - p["share"], 1) if p else None})
        return out

    ranking_full = {r["candidate"]: r for r in summary.get("ranking") or []}
    same_metric = base is not None and base.get("metric", "attention") == m     # never compare across metrics
    ranking = [{**x, "ci90": ranking_full[x["candidate"]].get("ci90"), "videos": ranking_full[x["candidate"]].get("videos")}
               for x in moves(snap["ranking"], base.get("ranking") if same_metric else None)]
    if base is not None and not same_metric:
        for r in ranking:
            r["new"] = False                                 # not new, just not comparable
    missing = [r["candidate"] for r in ranking if not r["ci90"]]
    if missing:
        raise NoDigest("invalid", f"ranking rows without ci90: {', '.join(missing)}")
    support = moves(snap["support"], base and base.get("support"))

    polls = (summary.get("poll_reference") or {}).get("polls") or []
    seen = set(base.get("poll_ids") or []) if base else set()
    new_polls = [{**p, "round": poll_round(p, summary)} for p in polls if poll_key(p, summary) not in seen]
    new_polls.sort(key=lambda p: (p.get("end") or "", p.get("institute") or ""), reverse=True)

    windows = summary.get("windows") or {}
    calib = summary.get("poll_calibration") or {}
    steps = (summary.get("run") or {}).get("steps") or []
    coverage = {
        "truncated": sorted(summary.get("truncated_channels") or []),
        "no_video": sorted(({r["candidate"] for r in ranking if not r.get("videos")} if m == "attention" else set())
                           | set(calib.get("missing_youtube") or [])),
        "windows": [{"days": int(k), "state": v["state"]} for k, v in sorted(windows.items(), key=lambda kv: int(kv[0]))
                    if v.get("state") in ("partial", "empty", "not_collected")],
        "skipped": [s["step"] for s in steps if s.get("skipped") or not s.get("ok", True)],
    }
    ph, votes = phase(published, cfg)
    return {"edition_id": edition_id, "cutoff": cutoff, "published": published, "votes": votes, "metric": m,
            "comparable": base is None or same_metric, "has_polls": "poll_reference" in summary,
            "start": _day(win.get("start") or summary.get("window_start"), tz),
            "baseline": base, "snapshot": snap, "ranking": ranking, "support": support,
            "has_support": bool(summary.get("comment_support_rank")), "new_polls": new_polls,
            "coverage": coverage, "phase": ph, "first_round": votes[0],
            "dashboard": cfg.get("public_url", "").rstrip("/")}


# ------------------------------------------------------------------------------------ render
def _change(r: dict, lang: str) -> str:
    if r.get("new"):
        return t("new", lang)
    if r.get("rank_change") is None:
        return "–"
    rank = r["rank_change"]
    parts = [("↑" if rank > 0 else "↓") + str(abs(rank))] if rank else []
    if r["share_change"] is not None and abs(r["share_change"]) >= SHARE_MOVE_PP:
        parts.append(fmt_pp(r["share_change"], lang))
    return " ".join(parts) or t("stable", lang)


def sections(e: dict, lang: str) -> dict:
    """Language-specific pieces shared by the HTML and the text renderers."""
    base = e["baseline"]
    intro = [t("snapshot", lang, start=fmt_date(e["start"], lang) if e["start"] else "…",
               end=fmt_date(e["cutoff"], lang)),
             t("since", lang, date=fmt_date(date.fromisoformat(base["edition_id"]), lang)) if base
             else t("first", lang)]
    if e["phase"] == "between":
        intro.append(t("between", lang, date=fmt_date(e["first_round"], lang)))
    cov = e["coverage"]
    notes = []
    if cov["truncated"]:
        notes.append(t("coverage.truncated", lang, list=", ".join(cov["truncated"])))
    if cov["no_video"]:
        notes.append(t("coverage.novideo", lang, list=", ".join(cov["no_video"])))
    notes += [t("coverage.window", lang, days=w["days"], state=t("state." + w["state"], lang)) for w in cov["windows"]]
    if cov["skipped"]:
        notes.append(t("coverage.skipped", lang, list=", ".join(cov["skipped"])))
    nnbsp = "\u202f"                                   # French thousands separator
    line = lambda p: (t("polls.line", lang, institute=p.get("institute", "?"),
                        end=fmt_date(date.fromisoformat(p["end"]), lang) if p.get("end") else "?",
                        sample=f'{p.get("sample", "?"):,}'.replace(",", nnbsp if lang == "fr" else ","))
                      + " \u00b7 " + ", ".join(f"{c} {fmt_pct(v, lang)}" for c, v in
                                                sorted((p.get("shares") or {}).items(), key=lambda kv: -kv[1])[:5]))
    # one heading per round, never mixed; a round already held reads as historical; the current round first
    held = {"before": set(), "between": {1}}[e["phase"]]
    order = (2, 1, None) if e["phase"] == "between" else (1, 2, None)
    groups = []
    for rnd in order:
        ps = [p for p in e["new_polls"] if p.get("round") == rnd]
        if ps:
            key = "polls.h.unknown" if rnd is None else f"polls.h.r{rnd}" + (".historic" if rnd in held else "")
            groups.append({"h": t(key, lang), "polls": [line(p) for p in ps]})
    if not e["comparable"]:
        intro[1] = t("first", lang)                         # the previous edition ranked a different metric
    return {"intro": intro, "notes": notes or [t("coverage.ok", lang)], "poll_groups": groups,
            "experimental": "experimental" if e["metric"] == "attention" else "commenters.experimental",
            "polls_h": t("polls.h", lang), "link": f'{e["dashboard"]}/?lang={lang}'}


def render_text(e: dict, lang: str) -> str:
    s = sections(e, lang)
    pre = "attention" if e["metric"] == "attention" else "commenters"
    out = [t("title", lang).upper(), "", *s["intro"], "", t(s["experimental"], lang), t("disclosure", lang), "",
           f'{t("dashboard", lang)}{colon(lang)}{s["link"]}', "", t(pre + ".h", lang), t(pre + ".note", lang)]
    for r in e["ranking"][:MAX_ROWS]:
        out.append(f'{r["rank"]:>2}. {r["candidate"]}{colon(lang)}{fmt_pct(r["share"], lang)} '
                   f'[{fmt_pct(r["ci90"][0], lang)} – {fmt_pct(r["ci90"][1], lang)}]  {_change(r, lang)}')
    if len(e["ranking"]) > MAX_ROWS:
        out.append(t("more", lang, n=len(e["ranking"]) - MAX_ROWS))
    if e["has_support"]:
        out += ["", t("support.h", lang), t("support.note", lang)]
        out += [f'{r["rank"]:>2}. {r["candidate"]}{colon(lang)}{fmt_pct(r["share"], lang)}  {_change(r, lang)}'
                for r in e["support"]] or [t("support.none", lang)]
    for g in s["poll_groups"]:
        out += ["", g["h"], *(f"- {p}" for p in g["polls"])]
    if not s["poll_groups"] and e["has_polls"]:
        out += ["", s["polls_h"], t("polls.none", lang)]
    out += ["", t("coverage.h", lang), *(f"- {n}" for n in s["notes"]), "", "--", t("footer.why", lang),
            f'{t("footer.unsubscribe", lang)}{colon(lang)}{PLACEHOLDERS["unsubscribe"]}',
            f'{t("footer.privacy", lang)}{colon(lang)}{PLACEHOLDERS["privacy"]}', ""]
    return "\n".join(out)


def render_html(e: dict, lang: str) -> str:
    s, esc = sections(e, lang), _html.escape
    td = 'style="padding:6px 8px;border-bottom:1px solid #e5e5e5;text-align:{a}"'
    th = 'style="padding:6px 8px;border-bottom:2px solid #ccc;text-align:{a};font-weight:600"'
    rows = "".join(
        f'<tr><td {td.format(a="right")}>{r["rank"]}</td><td {td.format(a="left")}>{esc(r["candidate"])}</td>'
        f'<td {td.format(a="right")}>{esc(fmt_pct(r["share"], lang))}</td>'
        f'<td {td.format(a="right;color:#666")}>{esc(fmt_pct(r["ci90"][0], lang))} – {esc(fmt_pct(r["ci90"][1], lang))}</td>'
        f'<td {td.format(a="right")}>{esc(_change(r, lang))}</td></tr>' for r in e["ranking"][:MAX_ROWS])
    head = "".join(f'<th {th.format(a=a)}>{esc(t(k, lang))}</th>' for k, a in
                   (("col.rank", "right"), ("col.candidate", "left"), ("col.share", "right"),
                    ("col.interval", "right"), ("col.change", "right")))
    more = f'<p style="color:#666">{esc(t("more", lang, n=len(e["ranking"]) - MAX_ROWS))}</p>' \
        if len(e["ranking"]) > MAX_ROWS else ""
    support = ""
    if e["has_support"]:
        items = "".join(f'<li>{r["rank"]}. {esc(r["candidate"])}{esc(colon(lang))}{esc(fmt_pct(r["share"], lang))} '
                        f'<span style="color:#666">({esc(_change(r, lang))})</span></li>' for r in e["support"])
        support = (f'<h2 style="font-size:17px;margin:24px 0 4px">{esc(t("support.h", lang))}</h2>'
                   f'<p style="color:#666;margin:0 0 6px">{esc(t("support.note", lang))}</p>'
                   + (f'<ol style="list-style:none;padding:0;margin:0">{items}</ol>' if items
                      else f'<p>{esc(t("support.none", lang))}</p>'))
    p = lambda x: f"<p>{esc(x)}</p>"
    h2 = lambda x: f'<h2 style="font-size:17px;margin:24px 0 4px">{esc(x)}</h2>'
    polls = "".join(h2(g["h"]) + '<ul style="padding-left:20px;margin:0">' + "".join(f"<li>{esc(x)}</li>" for x in g["polls"])
                    + "</ul>" for g in s["poll_groups"]) or (h2(s["polls_h"]) + p(t("polls.none", lang)) if e["has_polls"] else "")
    pre = "attention" if e["metric"] == "attention" else "commenters"
    return f"""<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(t("title", lang))}</title></head>
<body style="margin:0;padding:0;background:#f6f6f6">
<div style="max-width:640px;margin:0 auto;padding:20px;background:#fff;color:#1a1a1a;font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;font-size:15px;line-height:1.5">
<h1 style="font-size:22px;margin:0 0 8px">{esc(t("title", lang))}</h1>
{"".join(p(x) for x in s["intro"])}
<p style="background:#fff4d6;border-left:4px solid #e0a800;padding:8px 12px">{esc(t(s["experimental"], lang))}<br>{esc(t("disclosure", lang))}</p>
<p><a href="{esc(s["link"])}" style="color:#1a56db">{esc(t("dashboard", lang))}</a></p>
<h2 style="font-size:17px;margin:24px 0 4px">{esc(t(pre + ".h", lang))}</h2>
<p style="color:#666;margin:0 0 6px">{esc(t(pre + ".note", lang))}</p>
<table role="presentation" style="border-collapse:collapse;width:100%;font-size:14px"><tr>{head}</tr>{rows}</table>{more}
{support}
{polls}
<h2 style="font-size:17px;margin:24px 0 4px">{esc(t("coverage.h", lang))}</h2>
<ul style="padding-left:20px;margin:0">{"".join(f"<li>{esc(n)}</li>" for n in s["notes"])}</ul>
<hr style="border:0;border-top:1px solid #e5e5e5;margin:24px 0 12px">
<p style="color:#666;font-size:13px">{esc(t("footer.why", lang))}<br>
<a href="{PLACEHOLDERS["unsubscribe"]}" style="color:#666">{esc(t("footer.unsubscribe", lang))}</a> ·
<a href="{PLACEHOLDERS["privacy"]}" style="color:#666">{esc(t("footer.privacy", lang))}</a></p>
</div></body></html>
"""


def render(e: dict) -> dict[str, str]:
    """{filename: content} for the whole edition."""
    files = {}
    for lang in LANGS:
        files[f"edition.{lang}.html"] = render_html(e, lang)
        files[f"edition.{lang}.txt"] = render_text(e, lang)
    meta = {"edition_id": e["edition_id"], "data_cutoff": e["cutoff"].isoformat(),
            "published": e["published"].isoformat(), "phase": e["phase"], "ranking_metric": e["metric"],
            "languages": list(LANGS),
            "subjects": {lang: t("subject", lang, date=fmt_date(e["cutoff"], lang)) for lang in LANGS},
            "placeholders": PLACEHOLDERS, "snapshot": e["snapshot"], "baseline": e["baseline"]}
    files["edition.json"] = json.dumps(meta, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    return files


def write_edition(summary: dict, release: dict, previous: dict | None, cfg: dict, out: Path,
                  env: dict | None = None) -> dict:
    """Build, scan and write an edition. Returns edition.json's content; raises NoDigest."""
    files = render(build(summary, release, previous, cfg))
    problems = [p for name, text in files.items() for p in publish.scan(name, text, env)]
    if problems:
        raise NoDigest("invalid", "unsendable content: " + "; ".join(problems))
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("edition*"):
        if old.name not in files:
            old.unlink()
    for name, text in files.items():
        (out / name).write_text(text, encoding="utf-8")
    return json.loads(files["edition.json"])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Build the weekly digest edition from a published run (#29)")
    ap.add_argument("--summary", type=Path, default=ROOT / "runs" / "latest" / "summary.json")
    ap.add_argument("--release", type=Path, default=ROOT / "site" / "public" / "release.json",
                    help="written by publish.py only when the site is ready; missing = no digest")
    ap.add_argument("--publish-status", help="publish.py's status (ready, paused, archived, invalid), if known")
    ap.add_argument("--previous", help="last edition.json: a path or an https URL (missing = first edition)")
    ap.add_argument("--out", type=Path, default=ROOT / "site" / "digest")
    ap.add_argument("--config", type=Path, default=publish.CONFIG)
    ap.add_argument("--github-output", help="append edition=… and edition_id=… to this file ($GITHUB_OUTPUT)")
    args = ap.parse_args(argv)
    cfg = publish.load_config(args.config)
    try:
        if args.publish_status and args.publish_status != "ready":
            raise NoDigest(args.publish_status if args.publish_status in publish.EXIT else "invalid",
                           f"publish status is {args.publish_status!r}: no digest")
        if not args.summary.is_file() or not args.release.is_file():
            raise NoDigest("invalid", f"missing {args.summary if not args.summary.is_file() else args.release}")
        summary = json.loads(args.summary.read_text(encoding="utf-8"))
        release = json.loads(args.release.read_text(encoding="utf-8"))
        meta = write_edition(summary, release, load_previous(args.previous), cfg, args.out)
    except NoDigest as e:
        print(f"no digest: {e}", file=sys.stderr)
        if args.github_output:
            with open(args.github_output, "a", encoding="utf-8") as f:
                f.write("edition=none\nedition_id=\n")
        return publish.EXIT.get(e.status, 1)
    print(f"digest edition {meta['edition_id']} written to {args.out}"
          + (f" (compared with {meta['baseline']['edition_id']})" if meta["baseline"] else " (first edition)"),
          file=sys.stderr)
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as f:
            f.write(f"edition=ready\nedition_id={meta['edition_id']}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
