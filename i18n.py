"""
i18n.py — the dashboard's translation catalog (#38): English, French and Simplified Chinese.

One catalog serves both renderers. dashboard.py uses `t()` here for the HTML it writes on the
server (the reference-poll card), and embeds `catalog()` in the page so the browser's `t()` reads
the same messages. Both fill `{name}` placeholders the same way, verbatim: callers escape values.

    from i18n import t
    t("tab.live", "fr")                       # 'Perspectives 2027'
    t("period.option", "zh-CN", n=7)          # '最近 7 天'

Messages may contain markup (<b>, <sup>, <code>); they are trusted. Names, source links and
original video titles are never translated: they come from the data, not from here.

Some text arrives from the pipeline as French sentences (a window's "not collected" reason, a
backtest's unavailable outputs). `DATA_PHRASES` lists the keys whose French message is exactly
that sentence; `translate_data()` (and the browser's `tdata()`) recognise it and render the same
message in the selected language, keeping its values. Text that matches none is shown as it came.
"""
from __future__ import annotations

import re

LANGS = [  # code, label in its own language, BCP 47 locale for number and date formatting
    {"code": "en", "label": "English", "short": "EN", "locale": "en-US"},
    {"code": "fr", "label": "Français", "short": "FR", "locale": "fr-FR"},
    {"code": "zh-CN", "label": "简体中文", "short": "中文", "locale": "zh-CN"},
]
CODES = [l["code"] for l in LANGS]
DEFAULT = "en"


def _m(fr: str, en: str, zh: str) -> dict:
    return {"fr": fr, "en": en, "zh-CN": zh}


MESSAGES: dict[str, dict[str, str]] = {
    # ------------------------------------------------------------------ shell
    "title": _m("Présidentielle 2027 — signaux YouTube", "French presidential election 2027 — YouTube signals",
                "2027 年法国总统选举 — YouTube 信号"),
    "lang.label": _m("Langue", "Language", "语言"),
    "tab.live": _m("Perspectives 2027", "2027 outlook", "2027 展望"),
    "tab.hist": _m("Rétrospectives (backtests)", "Historical backtests", "历史回测"),
    "period.label": _m("Période :", "Period:", "时间窗口："),
    "period.option": _m("{n} derniers jours", "Last {n} days", "最近 {n} 天"),
    "window.dates": _m("Fenêtre de {n} jours : du {start} au {end} ({label})",
                       "{n}-day window: {start} to {end} ({label})",
                       "{n} 天窗口：{start} 至 {end}（{label}）"),
    "window.end.live": _m("fin : dernières données collectées", "end: latest collected data", "截止：最新采集数据"),
    "window.end.hist": _m("fin : seuil pré-électoral", "end: pre-election cutoff", "截止：选前截止时间"),
    "window.unavailable": _m("Fenêtre de {n} jours : indisponible pour cet onglet",
                             "{n}-day window: not available on this tab", "{n} 天窗口：此标签页不可用"),
    "unit.pts": _m("{v} pts", "{v} pts", "{v} 百分点"),
    "ci.range": _m("[{lo} ; {hi}]", "[{lo}, {hi}]", "[{lo}, {hi}]"),
    "other": _m("Autres", "Other", "其他"),
    "col.candidate": _m("Candidat", "Candidate", "候选人"),
    "col.channel": _m("Chaîne", "Channel", "频道"),

    # ------------------------------------------------------------------ live tab: states and banners
    "live.not_collected": _m("<b>Fenêtre non collectée.</b> {reason}", "<b>Window not collected.</b> {reason}",
                             "<b>此窗口未采集数据。</b>{reason}"),
    "live.no_data": _m("aucune donnée", "no data", "无数据"),
    "live.not_collected_dates": _m(
        "Fenêtre demandée : du {start} au {end}. Aucun résultat d'une autre fenêtre n'est affiché à la place.",
        "Requested window: {start} to {end}. No results from another window are shown in its place.",
        "所选窗口：{start} 至 {end}。不会用其他窗口的结果代替显示。"),
    "live.generated": _m("Généré le {at} · {v} vidéos attribuées · {c} chaînes",
                         "Generated {at} · {v} attributed videos · {c} channels",
                         "生成于 {at} · {v} 个已归属视频 · {c} 个频道"),
    "live.partial": _m(
        "<b>Fenêtre partiellement couverte</b> : certaines chaînes n'atteignent pas le début de la fenêtre "
        "(voir « Couverture des chaînes »).",
        "<b>Window partially covered</b>: some channels don't reach back to the start of the window "
        "(see “Channel coverage”).",
        "<b>窗口仅部分覆盖</b>：部分频道的数据未回溯到窗口起点（见“频道覆盖”）。"),
    "live.empty": _m("<b>Aucune vidéo sur un candidat dans cette fenêtre.</b>",
                     "<b>No videos about a candidate in this window.</b>", "<b>此窗口内没有涉及候选人的视频。</b>"),
    "live.stance_unavailable": _m("<b>Soutien des commentateurs indisponible pour cette fenêtre</b> : {reason}.",
                                  "<b>Commenter support unavailable for this window</b>: {reason}.",
                                  "<b>此窗口没有评论者支持度数据</b>：{reason}。"),
    "live.demo": _m(
        "<b>Données de démonstration.</b> Vidéos et sondage fictifs, générés pour montrer le tableau de bord — "
        "aucun chiffre ici n'est réel.",
        "<b>Demo data.</b> Fictional videos and poll, generated to show the dashboard — none of these numbers are real.",
        "<b>演示数据。</b>视频和民调均为虚构，仅用于展示仪表板——此处数字均非真实。"),
    "live.attention_note": _m(
        "Ce tableau mesure l'<b>attention</b> sur YouTube, pas l'intention de vote. Les parts « modèle » ne "
        "deviennent comparables aux sondages qu'après calibration.",
        "This dashboard measures <b>attention</b> on YouTube, not voting intention. “Model” shares only become "
        "comparable with polls after calibration.",
        "本仪表板衡量的是 YouTube 上的<b>关注度</b>，而非投票意向。“模型”份额只有经过校准后才能与民调比较。"),

    # ------------------------------------------------------------------ live tab: tiles
    "tile.lead": _m("En tête (attention)", "Leading (attention)", "关注度领先"),
    "tile.lead_n": _m("{share} · P(n°1) {p}", "{share} · P(#1) {p}", "{share} · 居首概率 {p}"),
    "tile.detected": _m("Candidats détectés", "Candidates detected", "检测到的候选人"),
    "tile.detected_n": _m("{n} vidéos attribuées", "{n} attributed videos", "{n} 个已归属视频"),
    "tile.mae_poll": _m("Erreur moyenne vs sondage", "Mean error vs poll", "与民调的平均误差"),
    "tile.mae_poll_n": _m("diagnostic sans le candidat (LOO, même sondage) {v}",
                          "leave-one-out diagnostic (same poll) {v}", "留一法诊断（同一民调）{v}"),
    "tile.order_poll": _m("Ordre vs sondage", "Ranking vs poll", "与民调的排序一致性"),
    "tile.polls": _m("Sondages", "Polls", "民调"),
    "tile.polls_n": _m("lancer avec --polls pour comparer", "run with --polls to compare", "使用 --polls 运行以进行比较"),

    # ------------------------------------------------------------------ live tab: cards
    "card.share.h": _m("Part d'attention YouTube", "YouTube attention share", "YouTube 关注度份额"),
    "card.share.sub": _m("Part pondérée de chaque candidat, intervalle à 90 % (bootstrap sur les vidéos).",
                         "Weighted share for each candidate, with a 90% interval (bootstrap over videos).",
                         "每位候选人的加权份额，含 90% 区间（对视频做自助抽样）。"),
    "card.poll.h": _m("Modèle calibré vs sondage", "Calibrated model vs poll", "校准模型与民调对比"),
    "card.poll.sub": _m(
        "Part prédite (puissance α = {alpha}) et part dans le sondage, renormalisées sur les candidats communs.",
        "Predicted share (power α = {alpha}) and poll share, renormalised over the candidates in both.",
        "预测份额（幂 α = {alpha}）与民调份额，均在两者共有的候选人上重新归一化。"),
    "card.est.h": _m("Score YouTube exploratoire : attention × soutien", "Exploratory YouTube score: attention × support",
                     "探索性 YouTube 评分：关注度 × 支持度"),
    "card.est.formula": _m(
        "Score ∝ attention<sup>α</sup> × (soutien des commentateurs ÷ soutien moyen)<sup>β</sup>, le soutien étant "
        "ramené vers la moyenne quand l'échantillon est petit.",
        "Score ∝ attention<sup>α</sup> × (commenter support ÷ mean support)<sup>β</sup>, with support shrunk towards "
        "the mean when the sample is small.",
        "评分 ∝ 关注度<sup>α</sup> × （评论者支持度 ÷ 平均支持度）<sup>β</sup>，样本较小时支持度向均值收缩。"),
    "card.est.calibrated": _m(
        "α = {alpha} et β = {beta} sont ajustés sur la moyenne des sondages, sur tous les candidats sondés. L'erreur "
        "« sans le candidat » ci-dessous est un diagnostic intra-sondage : le candidat retiré vient de la même "
        "moyenne, dont les autres impliquent déjà la part. Ce n'est pas une validation de prévision ; celle-ci "
        "demande un sondage ultérieur comparable ou la reconstitution historique (#12).",
        "α = {alpha} and β = {beta} are fitted to the poll average over all polled candidates. The leave-one-out "
        "error below is a within-poll diagnostic: the held-out candidate comes from the same average, whose other "
        "entries already imply its share. It is not a forecast validation; that needs a later comparable poll or "
        "the historical replay (#12).",
        "α = {alpha} 和 β = {beta} 是在所有被调查候选人上对民调平均值拟合得到的。下方的“留一”误差是民调内部的诊断："
        "被留出的候选人来自同一平均值，其余候选人的数值已隐含了它的份额。这不是对预测的验证；验证需要之后一份可比的"
        "民调或历史回测（#12）。"),
    "card.est.uncalibrated": _m(
        "Non calibré (α = β = 1) : sans sondages, ces niveaux ne sont pas comparables à des intentions de vote.",
        "Not calibrated (α = β = 1): without polls, these levels are not comparable with voting intentions.",
        "未校准（α = β = 1）：没有民调时，这些数值不能与投票意向相比较。"),
    "card.est.disclaimer": _m("Score exploratoire des signaux YouTube, pas une prévision.",
                              "An exploratory score from YouTube signals, not a forecast.",
                              "这是基于 YouTube 信号的探索性评分，并非预测。"),
    "card.trend.h": _m("Évolution hebdomadaire", "Weekly trend", "每周趋势"),
    "card.trend.sub": _m(
        "Part d'attention par semaine de publication ({n} premiers candidats), sans décroissance temporelle.",
        "Attention share by publication week (top {n} candidates), without recency decay.",
        "按发布周统计的关注度份额（前 {n} 位候选人），不做时间衰减。"),
    "card.stance.h": _m("Soutien ou critique dans les commentaires", "Support or criticism in comments", "评论中的支持与批评"),
    "card.stance.sub": _m(
        "Position des commentateurs uniques envers chaque candidat (un avis par personne et par candidat). "
        "Méthode : {method}. Les commentateurs ne sont pas un échantillon représentatif des électeurs.",
        "Stance of unique commenters towards each candidate (one view per person per candidate). Method: {method}. "
        "Commenters are not a representative sample of voters.",
        "唯一评论者对每位候选人的立场（每人对每位候选人计一个观点）。方法：{method}。评论者并非选民的代表性样本。"),
    "card.heat.h": _m("Qui parle de qui", "Who talks about whom", "谁在谈论谁"),
    "card.heat.sub": _m(
        "Répartition de l'attention de chaque chaîne entre candidats (% de la ligne). Révèle les biais de couverture.",
        "How each channel's attention splits between candidates (% of the row). Reveals coverage bias.",
        "每个频道的关注度在候选人之间的分配（占该行的百分比），可揭示报道偏向。"),
    "card.videos.h": _m("Vidéos les plus influentes", "Most influential videos", "最具影响力的视频"),
    "card.videos.sub": _m("Les 30 vidéos qui pèsent le plus dans le score. Cliquer un en-tête pour trier.",
                          "The 30 videos that weigh most in the score. Click a heading to sort.",
                          "对评分影响最大的 30 个视频。点击表头可排序。"),
    "params": _m("Paramètres du modèle", "Model parameters", "模型参数"),

    # ------------------------------------------------------------------ live tab: support ranking
    "rank.h": _m("Classement par soutien des commentateurs", "Ranking by commenter support", "按评论者支持度排名"),
    "rank.sub": _m(
        "Stance des commentateurs, pas intention de vote. Part de soutien = soutien ÷ (soutien + critique), un avis "
        "par commentateur unique et par candidat, avec intervalle de confiance à 95 %. Seuls les candidats avec au "
        "moins {min} commentateurs ayant pris position sont classés ({ranked} sur {total}) ; les échantillons plus "
        "petits sont signalés et non classés.",
        "Commenter stance, not voting intention. Support share = support ÷ (support + criticism), one view per unique "
        "commenter per candidate, with a 95% confidence interval. Only candidates with at least {min} commenters who "
        "took a position are ranked ({ranked} of {total}); smaller samples are flagged and left unranked.",
        "这是评论者立场，不是投票意向。支持比例 = 支持 ÷（支持 + 批评），每位唯一评论者对每位候选人计一个观点，附 95% "
        "置信区间。只有至少 {min} 位表态评论者的候选人才参与排名（{total} 位中的 {ranked} 位）；样本较小的会被标注且不排名。"),
    "rank.col.support_rank": _m("Rang soutien", "Support rank", "支持度排名"),
    "rank.col.share": _m("Part de soutien", "Support share", "支持比例"),
    "rank.col.ci": _m("IC 95 %", "95% CI", "95% 置信区间"),
    "rank.col.expressed": _m("Avis exprimés", "Views expressed", "表态数"),
    "rank.col.commenters": _m("Commentateurs", "Commenters", "评论者"),
    "rank.col.attention_rank": _m("Rang attention", "Attention rank", "关注度排名"),
    "rank.col.sample": _m("Échantillon", "Sample", "样本"),
    "rank.for_against": _m("({s} pour · {o} contre)", "({s} for · {o} against)", "（{s} 支持 · {o} 反对）"),
    "rank.badge.ok": _m("✓ suffisant", "✓ sufficient", "✓ 充足"),
    "rank.badge.sparse": _m("⚠ faible (&lt; {min})", "⚠ small (&lt; {min})", "⚠ 偏少（&lt; {min}）"),
    "rank.badge.none": _m("— aucun avis", "— no views", "— 无表态"),

    # ------------------------------------------------------------------ live tab: channel coverage
    "cov.h": _m("Couverture des chaînes", "Channel coverage", "频道覆盖"),
    "cov.bad": _m(
        "<b>{n} chaîne(s) ne couvrent qu'une partie de la fenêtre</b> (plafond de vidéos atteint) : elles sont "
        "sous-pondérées. Relancer la collecte avec un plafond plus élevé.",
        "<b>{n} channel(s) cover only part of the window</b> (video cap reached): they are under-weighted. Re-run "
        "the collection with a higher cap.",
        "<b>{n} 个频道仅覆盖窗口的一部分</b>（达到视频数量上限）：其权重偏低。请用更高的上限重新采集。"),
    "cov.ok": _m("Toutes les chaînes couvrent la fenêtre.", "All channels cover the window.", "所有频道均覆盖整个窗口。"),
    "cov.fetched": _m("{f} vidéos collectées, {a} attribuées à un candidat.",
                      "{f} videos collected, {a} attributed to a candidate.", "共采集 {f} 个视频，其中 {a} 个归属于候选人。"),
    "cov.col.videos": _m("Vidéos", "Videos", "视频数"),
    "cov.col.first": _m("Première", "First", "最早"),
    "cov.col.last": _m("Dernière", "Last", "最新"),
    "cov.col.days": _m("Jours couverts", "Days covered", "覆盖天数"),
    "cov.col.state": _m("État", "Status", "状态"),
    "cov.truncated": _m("⚠ tronquée", "⚠ truncated", "⚠ 不完整"),
    "cov.complete": _m("✓ complète", "✓ complete", "✓ 完整"),

    # ------------------------------------------------------------------ live tab: charts and tooltips
    "share.tip": _m("Part {share}<br>IC 90 % [{lo} ; {hi}]<br>P(n°1) {p} · rang médian {rank}<br>{n} vidéos",
                    "Share {share}<br>90% CI [{lo}, {hi}]<br>P(#1) {p} · median rank {rank}<br>{n} videos",
                    "份额 {share}<br>90% 区间 [{lo}, {hi}]<br>居首概率 {p} · 排名中位数 {rank}<br>{n} 个视频"),
    "poll.legend.model": _m("Modèle calibré", "Calibrated model", "校准模型"),
    "poll.legend.poll": _m("Sondage", "Poll", "民调"),
    "poll.tip": _m("Modèle {m}<br>Sondage {p}<br>Écart {e}", "Model {m}<br>Poll {p}<br>Gap {e}", "模型 {m}<br>民调 {p}<br>差值 {e}"),
    "poll.mae": _m(
        "Erreur moyenne : modèle {m} · parts égales {u} · part brute {r}. Le modèle n'apporte quelque chose que s'il "
        "bat ces deux références hors-échantillon.",
        "Mean error: model {m} · equal shares {u} · raw share {r}. The model only adds something if it beats both "
        "baselines out of sample.",
        "平均误差：模型 {m} · 平均分配 {u} · 原始份额 {r}。只有在样本外优于这两个基准时，模型才有价值。"),
    "trend.too_few": _m("Pas assez de semaines pour une tendance ({n}).", "Not enough weeks for a trend ({n}).",
                        "周数不足，无法显示趋势（{n}）。"),
    "trend.week": _m("Semaine du {w}", "Week of {w}", "{w} 当周"),
    "heat.tip": _m("{v} de l'attention de la chaîne<br>{n} vidéos de cette chaîne",
                   "{v} of the channel's attention<br>{n} videos from this channel",
                   "占该频道关注度的 {v}<br>该频道共 {n} 个视频"),
    "vid.col.title": _m("Vidéo", "Video", "视频"),
    "vid.col.candidates": _m("Candidats (attribution)", "Candidates (attribution)", "候选人（归属）"),
    "vid.col.views": _m("Vues", "Views", "观看次数"),
    "vid.col.published": _m("Publiée", "Published", "发布日期"),
    "vid.col.weight": _m("Poids", "Weight", "权重"),
    "stance.support": _m("Soutien", "Support", "支持"),
    "stance.neutral": _m("Neutre", "Neutral", "中立"),
    "stance.oppose": _m("Critique", "Criticism", "批评"),
    "stance.label": _m("{s} pour · {o} contre", "{s} for · {o} against", "{s} 支持 · {o} 反对"),
    "stance.tip": _m(
        "{a} commentateurs · {c} commentaires<br>Soutien {s} ({ps}) · neutre {n} ({pn}) · critique {o} ({po})<br>"
        "Part de soutien hors neutres {share}",
        "{a} commenters · {c} comments<br>Support {s} ({ps}) · neutral {n} ({pn}) · criticism {o} ({po})<br>"
        "Support share excluding neutrals {share}",
        "{a} 位评论者 · {c} 条评论<br>支持 {s}（{ps}）· 中立 {n}（{pn}）· 批评 {o}（{po}）<br>不含中立的支持比例 {share}"),
    "stance.note": _m(
        "Barres et chiffres : part de <b>tous</b> les commentateurs uniques, neutres compris ({legend}). Le classement "
        "par soutien ci-dessous exclut les neutres : soutien ÷ (soutien + critique).",
        "Bars and figures: share of <b>all</b> unique commenters, neutrals included ({legend}). The support ranking "
        "below excludes neutrals: support ÷ (support + criticism).",
        "条形与数字：占<b>全部</b>唯一评论者的比例，含中立者（{legend}）。下方支持度排名不含中立者：支持 ÷（支持 + 批评）。"),
    "stance.note.compact": _m("pour / contre", "for / against", "支持 / 反对"),
    "stance.note.full": _m("pour · contre", "for · against", "支持 · 反对"),

    # ------------------------------------------------------------------ live tab: exploratory score
    "est.insufficient": _m("Données insuffisantes : aucun score calculé ({why}).",
                           "Insufficient data: no score computed ({why}).", "数据不足：未计算评分（{why}）。"),
    "est.why.no_candidates": _m("aucun candidat", "no candidates", "没有候选人"),
    "est.why.no_attention": _m("aucune attention YouTube mesurée", "no YouTube attention measured", "未测得 YouTube 关注度"),
    "est.polled_no_yt": _m("Candidats sondés sans couverture YouTube : {names}.",
                           "Polled candidates without YouTube coverage: {names}.", "有民调但无 YouTube 覆盖的候选人：{names}。"),
    "est.verdict.beats_uniform_and_attention_only": _m(
        "Diagnostic intra-sondage : le score combiné reproduit mieux la moyenne des sondages que l'attention seule "
        "et que des parts égales.",
        "Within-poll diagnostic: the combined score reproduces the poll average better than attention alone and "
        "better than equal shares.",
        "民调内部诊断：组合评分对民调平均值的拟合优于仅用关注度，也优于平均分配。"),
    "est.verdict.support_adds_nothing": _m(
        "Diagnostic intra-sondage : le soutien des commentateurs n'améliore pas le score (β = {beta}) ; l'attention "
        "seule fait aussi bien.",
        "Within-poll diagnostic: commenter support does not improve the score (β = {beta}); attention alone does "
        "as well.",
        "民调内部诊断：评论者支持度并未改善评分（β = {beta}）；仅用关注度效果相同。"),
    "est.verdict.no_better_than_uniform": _m(
        "Diagnostic intra-sondage : le score ne reproduit pas mieux la moyenne des sondages que des parts égales.",
        "Within-poll diagnostic: the score does not reproduce the poll average better than equal shares.",
        "民调内部诊断：评分对民调平均值的拟合并不优于平均分配。"),
    "est.verdict.incomplete_field": _m(
        "Pas de verdict : des candidats sondés n'ont aucune couverture YouTube ({names}). Ils sont comptés avec un "
        "score de 0 dans les erreurs.",
        "No verdict: some polled candidates have no YouTube coverage ({names}). They count with a score of 0 in the "
        "errors.",
        "无结论：部分被调查候选人没有 YouTube 覆盖（{names}）。计算误差时其评分记为 0。"),
    "est.loo": _m(
        "Erreur moyenne « sans le candidat » (diagnostic, pas une prévision) : combinée {c} · attention seule {a} · "
        "parts égales {u}, sur les {n} candidats sondés{extra}.",
        "Leave-one-out mean error (a diagnostic, not a forecast): combined {c} · attention only {a} · equal shares "
        "{u}, over the {n} polled candidates{extra}.",
        "“留一”平均误差（诊断，非预测）：组合 {c} · 仅关注度 {a} · 平均分配 {u}，基于 {n} 位被调查候选人{extra}。"),
    "est.loo.extra": _m(" dont {k} sans YouTube", ", {k} of them without YouTube", "，其中 {k} 位无 YouTube 数据"),
    "est.legend.score": _m("Score, chiffre affiché (intervalle à 90 %)", "Score, figure shown (90% interval)",
                           "评分，显示数值（90% 区间）"),
    "est.legend.polls": _m("Moyenne des sondages (survol pour le détail)", "Poll average (hover for details)",
                           "民调平均值（悬停查看详情）"),
    "est.tip.no_yt": _m("Aucune vidéo YouTube : score 0", "No YouTube videos: score 0", "无 YouTube 视频：评分为 0"),
    "est.tip.score": _m("Score {v} [{lo} ; {hi}]", "Score {v} [{lo}, {hi}]", "评分 {v} [{lo}, {hi}]"),
    "est.tip.polls": _m("Sondages {p} · écart {e}", "Polls {p} · gap {e}", "民调 {p} · 差值 {e}"),
    "est.tip.attention": _m("Attention {a}", "Attention {a}", "关注度 {a}"),
    "est.tip.support": _m("Soutien {raw} → {shrunk} après lissage", "Support {raw} → {shrunk} after smoothing",
                          "支持度 {raw} → 平滑后 {shrunk}"),
    "est.tip.support_raw": _m("{v} brut sur {n} avis", "{v} raw, based on {n} commenters who took a position", "原始 {v}（{n} 个表态）"),
    "est.tip.no_views": _m("aucun avis", "no expressed positions", "无表态"),
    "est.foot.pale": _m("Barres pâles : pas de données de soutien (aucun ajustement).",
                        "Pale bars: no support data (no adjustment).", "浅色条：无支持度数据（未调整）。"),
    "est.foot.no_yt": _m("Sondés sans couverture YouTube (score 0, gardés dans la comparaison) : {names}.",
                         "Polled without YouTube coverage (score 0, kept in the comparison): {names}.",
                         "有民调但无 YouTube 覆盖（评分为 0，仍纳入比较）：{names}。"),
    "est.foot.others": _m("Sans sondage, non affichés : {names}.", "Not polled, not shown: {names}.",
                          "无民调、未显示：{names}。"),

    # ------------------------------------------------------------------ reference-poll card (rendered on the server)
    "pollref.h": _m("Sondages publiés de référence", "Published reference polls", "已发布的参考民调"),
    "pollref.lead.polls": _m(
        "Les {n} sondages les plus récents d'instituts établis (un par institut), la moyenne pondérée de tous les "
        "sondages retenus{est}.",
        "The {n} most recent polls from established pollsters (one per pollster) and the weighted average of all "
        "polls kept{est}.",
        "来自知名民调机构的最近 {n} 份民调（每家一份）以及所有入选民调的加权平均{est}。"),
    "pollref.lead.polls_est": _m(" et le score YouTube exploratoire", ", with the exploratory YouTube score",
                                 "，并附探索性 YouTube 评分"),
    "pollref.lead.flat": _m("Moyenne des sondages du fichier fourni ; le détail par sondage n'y figure pas{est}.",
                            "Average of the polls in the supplied file, which has no per-poll detail{est}.",
                            "所提供文件中的民调平均值，文件中没有逐份民调的明细{est}。"),
    "pollref.lead.flat_est": _m(", avec le score YouTube exploratoire", ", with the exploratory YouTube score",
                                "，并附探索性 YouTube 评分"),
    "pollref.source": _m("Source : {source}.", "Source: {source}.", "来源：{source}。"),
    "pollref.as_of": _m("{source}, terrain jusqu'au {date}", "{source}, fieldwork up to {date}", "{source}，调查截至 {date}"),
    "pollref.window_note": _m("Ces sondages ont leur propre fenêtre et ne suivent pas le sélecteur de période.",
                              "These polls have their own window and don't follow the period selector.",
                              "这些民调有各自的时间窗口，不随时间窗口选择器变化。"),
    "pollref.calib_missing": _m(
        "<b>Calibration attention / sondage indisponible</b> : {shared} candidat(s) sondé(s) avec des données "
        "YouTube, il en faut {needed}{missing}.",
        "<b>Attention-vs-poll calibration unavailable</b>: {shared} polled candidate(s) with YouTube data, "
        "{needed} needed{missing}.",
        "<b>关注度与民调的校准不可用</b>：有 YouTube 数据的被调查候选人 {shared} 位，至少需要 {needed} 位{missing}。"),
    "pollref.calib_missing_list": _m(" (sans couverture YouTube : {names})", " (no YouTube coverage: {names})",
                                     "（无 YouTube 覆盖：{names}）"),
    "pollref.notice": _m("notice", "notice", "说明"),
    "pollref.avg.weighted": _m('Moyenne<br><span class="sub">pondérée</span>', 'Weighted<br><span class="sub">average</span>',
                               '加权<br><span class="sub">平均</span>'),
    "pollref.avg.plain": _m('Moyenne<br><span class="sub">des sondages</span>', 'Poll<br><span class="sub">average</span>',
                            '民调<br><span class="sub">平均</span>'),
    "pollref.est": _m('Score<br><span class="sub">YouTube exploratoire</span>',
                      'Exploratory<br><span class="sub">YouTube score</span>', '探索性<br><span class="sub">YouTube 评分</span>'),

    # ------------------------------------------------------------------ historical tab
    "method.polls": _m("Sondages seuls", "Polls only", "仅民调"),
    "method.combined": _m("Estimation du direct", "Live estimate", "实时模型估计"),
    "method.combined_attention": _m("Estimation du direct, attention seule", "Live estimate, attention only",
                                    "实时模型估计（仅关注度）"),
    "method.uniform": _m("Parts égales", "Equal shares", "平均分配"),
    "method.attention": _m("Attention YouTube", "YouTube attention", "YouTube 关注度"),
    "method.attention_stance": _m("Attention × soutien", "Attention × support", "关注度 × 支持度"),
    "hist.default_label": _m("Backtest", "Backtest", "回测"),
    "hist.default_unit": _m("candidat", "candidate", "候选人"),
    "hist.sub": _m("Unité de comparaison : {unit} · vote le {vote} · seuil {cutoff} · cible : résultat officiel ({source}).",
                   "Unit of comparison: {unit} · vote on {vote} · cutoff {cutoff} · target: official result ({source}).",
                   "比较单位：{unit} · 投票日 {vote} · 截止 {cutoff} · 目标：官方结果（{source}）。"),
    "election.pres2022.label": _m("Présidentielle 2022 — premier tour", "2022 presidential election — first round",
                                  "2022 年总统选举 — 第一轮"),
    "election.pres2022.unit": _m("candidat", "candidate", "候选人"),
    "election.pres2022.official_source": _m(
        "Ministère de l'Intérieur, résultats définitifs du 1er tour (11 avril 2022)",
        "French Ministry of the Interior, final first-round results (11 April 2022)",
        "法国内政部，第一轮最终结果（2022 年 4 月 11 日）"),
    "hist.missing": _m(
        "<b>Aucun backtest enregistré</b> ({reason}). Seuls les résultats officiels et la base « parts égales » sont "
        "affichés. Pour le générer : {c1}, {c2}, puis {c3} (voir README).",
        "<b>No saved backtest</b> ({reason}). Only the official results and the equal-shares baseline are shown. "
        "To generate it: {c1}, {c2}, then {c3} (see the README).",
        "<b>没有已保存的回测</b>（{reason}）。仅显示官方结果和“平均分配”基准。生成方法：{c1}、{c2}，然后 {c3}（见 README）。"),
    "hist.window_missing": _m(
        "<b>Fenêtre de {n} jours absente du backtest enregistré.</b> Aucun résultat d'une autre fenêtre n'est affiché à la place.",
        "<b>The {n}-day window is not in the saved backtest.</b> No results from another window are shown in its place.",
        "<b>已保存的回测中没有 {n} 天窗口。</b>不会用其他窗口的结果代替显示。"),
    "hist.partial": _m(
        "<b>Fenêtre partiellement couverte</b> : la collecte commence le {from}, après le début de la fenêtre ({start}).",
        "<b>Window partially covered</b>: the collection starts on {from}, after the start of the window ({start}).",
        "<b>窗口仅部分覆盖</b>：采集始于 {from}，晚于窗口起点（{start}）。"),
    "hist.empty": _m("<b>Aucune vidéo collectée dans cette fenêtre.</b>", "<b>No videos collected in this window.</b>",
                     "<b>此窗口内未采集到视频。</b>"),
    "hist.unavailable": _m("<b>Sorties indisponibles pour cette fenêtre :</b>", "<b>Outputs unavailable for this window:</b>",
                           "<b>此窗口不可用的输出：</b>"),
    "hist.tile.mae": _m("Erreur moyenne · {m}", "Mean error · {m}", "平均误差 · {m}"),
    "hist.tile.order_na": _m("ordre : sans objet", "ranking: not applicable", "排序：不适用"),
    "hist.tile.spearman": _m("ρ de Spearman {v}", "Spearman ρ {v}", "Spearman ρ {v}"),
    "hist.tile.unavailable": _m("indisponible", "unavailable", "不可用"),
    "hist.tile.polls": _m("Référence · sondages", "Reference · polls", "参考 · 民调"),
    "hist.tile.polls_n": _m("séparée, hors méthodes", "separate, not one of the methods", "单独列出，不属于上述方法"),
    "hist.cov.h": _m("Couverture", "Coverage", "覆盖情况"),
    "hist.cov.body": _m(
        "{ch} chaînes · {v} vidéos dans la fenêtre ({s} retenues, {x} écartées car leur décompte de commentaires est "
        "tronqué) · {c} commentaires antérieurs au seuil{expressed}.",
        "{ch} channels · {v} videos in the window ({s} kept, {x} excluded because their comment count is truncated) "
        "· {c} comments before the cutoff{expressed}.",
        "{ch} 个频道 · 窗口内 {v} 个视频（保留 {s} 个，{x} 个因评论计数被截断而排除）· 截止前评论 {c} 条{expressed}。"),
    "hist.cov.expressed": _m(" · {n} commentateurs ayant pris position", " · {n} commenters who took a position",
                             " · {n} 位表态评论者"),
    "hist.cov.no_videos": _m("<b>Sans vidéo :</b> {names} (gardés, part 0).", "<b>No videos:</b> {names} (kept, share 0).",
                             "<b>无视频：</b>{names}（保留，份额为 0）。"),
    "hist.cov.gaps": _m("<b>Lacunes de collecte :</b> {gaps}.", "<b>Collection gaps:</b> {gaps}.", "<b>采集缺口：</b>{gaps}。"),
    "hist.cov.no_gaps": _m("Aucune lacune de collecte signalée.", "No collection gaps reported.", "未报告采集缺口。"),
    "hist.chart.h": _m("Estimations vs résultat officiel", "Estimates vs official result", "估计值与官方结果对比"),
    "hist.chart.sub": _m(
        "Part estimée par chaque méthode, renormalisée sur les {n} candidats officiels ; le trait noir est le résultat officiel.",
        "Share estimated by each method, renormalised over the {n} official candidates; the black tick is the official result.",
        "各方法估计的份额，在 {n} 位正式候选人上重新归一化；黑色竖线为官方结果。"),
    "hist.legend.official": _m("Officiel", "Official", "官方"),
    "hist.legend.uniform": _m("Parts égales ({v})", "Equal shares ({v})", "平均分配（{v}）"),
    "hist.tip.official": _m("Officiel {v} (rang {r})", "Official {v} (rank {r})", "官方 {v}（第 {r} 名）"),
    "hist.table.h": _m("Candidat par candidat", "Candidate by candidate", "逐位候选人"),
    "hist.table.sub": _m(
        "Erreur = estimation − officiel, en points. Δ soutien = effet du soutien des commentateurs par rapport à "
        "l'attention seule (estimation du direct quand elle est disponible).",
        "Error = estimate − official, in points. Δ support = effect of commenter support compared with attention "
        "alone (on the live estimate when available).",
        "误差 = 估计值 − 官方值（百分点）。Δ 支持度 = 相对于仅用关注度，评论者支持度带来的影响（有实时模型估计时以其为准）。"),
    "hist.col.official": _m("Officiel", "Official", "官方"),
    "hist.col.rank": _m("Rang", "Rank", "排名"),
    "hist.col.delta": _m("Δ soutien", "Δ support", "Δ 支持度"),
    "hist.col.polls": _m("Sondages (réf.)", "Polls (ref.)", "民调（参考）"),
    "hist.col.mean": _m("Erreur moyenne", "Mean error", "平均误差"),
    "hist.stance_effect": _m("Effet du soutien des commentateurs : erreur moyenne {a} → {b} ({dir} de {d}).",
                             "Effect of commenter support: mean error {a} → {b} ({dir} of {d}).",
                             "评论者支持度的影响：平均误差 {a} → {b}（{dir} {d}）。"),
    "hist.vs_polls": _m(
        "<b>Face aux sondages seuls :</b> erreur moyenne {p} (sondages) contre {c} (estimation du direct). Ajouter "
        "YouTube : {dir} ({d}).",
        "<b>Against polls alone:</b> mean error {p} (polls) vs {c} (live estimate). Adding YouTube: {dir} ({d}).",
        "<b>与仅用民调相比：</b>平均误差 {p}（民调）对 {c}（实时模型估计）。加入 YouTube：{dir}（{d}）。"),
    "hist.combined_effect": _m(
        "<b>Ce qu'ajoute l'analyse des commentaires :</b> erreur moyenne de l'estimation du direct {a} sans le "
        "soutien, {b} avec : {dir} ({d}).",
        "<b>What comment analysis adds:</b> live estimate mean error {a} without support, {b} with it: {dir} ({d}).",
        "<b>评论分析带来的作用：</b>实时模型估计的平均误差不含支持度为 {a}，含支持度为 {b}：{dir}（{d}）。"),
    "hist.dir.better": _m("amélioration", "improvement", "改善"),
    "hist.dir.worse": _m("dégradation", "worsening", "变差"),
    "hist.dir.same": _m("sans changement", "no change", "无变化"),
    "hist.how.h": _m("Comment fonctionne ce backtest", "How this backtest works", "本回测的原理"),
    "hist.how.window": _m(
        "<b>Fenêtre et seuil.</b> Vidéos publiées entre le {start} et le {cutoff}, début du silence électoral. Rien de "
        "postérieur n'est utilisé.",
        "<b>Window and cutoff.</b> Videos published between {start} and {cutoff}, the start of the pre-election "
        "silence period. Nothing later is used.",
        "<b>窗口与截止时间。</b>使用 {start} 至 {cutoff}（选举静默期开始）之间发布的视频，之后的内容一概不用。"),
    "hist.how.attribution": _m(
        "<b>Attribution.</b> Une vidéo est attribuée aux candidats de 2022 que nomment son titre et sa description "
        "(liste de 2022) ; l'attention d'une vidéo sur plusieurs candidats est répartie selon le poids de chaque "
        "correspondance.",
        "<b>Attribution.</b> A video is attributed to the 2022 candidates named in its title and description (2022 "
        "list); a video about several candidates has its attention divided in proportion to each candidate's "
        "match weight.",
        "<b>归属。</b>视频归属于其标题和描述中提到的 2022 年候选人（2022 年名单）；涉及多位候选人的视频，其关注度按匹配权重分配。"),
    "hist.how.attention": _m(
        "<b>Attention.</b> Mêmes réglages que le tableau en direct, mais la portée est le nombre de commentaires "
        "publiés avant le seuil : vues et likes d'époque ne sont pas récupérables (les totaux d'aujourd'hui incluent "
        "l'après-élection). L'engagement est donc désactivé. Les vidéos dont le décompte est tronqué sont écartées.",
        "<b>Attention.</b> Same settings as the live dashboard, but reach is the number of comments posted before the "
        "cutoff: views and likes as of then can't be recovered (today's totals include the post-election period). "
        "Engagement is therefore turned off. Videos whose count is truncated are excluded.",
        "<b>关注度。</b>设置与实时仪表板相同，但覆盖面以截止前发布的评论数衡量：当时的观看数和点赞数已无法获取（如今的总数"
        "包含选举之后）。因此不计互动指标。评论计数被截断的视频被排除。"),
    "hist.how.stance": _m(
        "<b>Soutien des commentateurs.</b> Commentaires publiés avant le seuil, ceux modifiés après sont exclus. "
        "Classifieur {backend} ; un avis par commentateur et par candidat (majorité de ses commentaires).",
        "<b>Commenter support.</b> Comments posted before the cutoff; those edited afterwards are excluded. "
        "Classifier {backend}; one view per commenter per candidate (the majority of their comments).",
        "<b>评论者支持度。</b>使用截止前发布的评论，之后被编辑过的评论排除。分类器 {backend}；每位评论者对每位候选人计一个"
        "观点（取其多数评论的立场）。"),
    "hist.how.shares": _m(
        "<b>Méthodes YouTube seules (sans sondage).</b> Attention YouTube : part d'attention. Attention × soutien : "
        "attention<sup>α</sup> × (soutien ramené vers la moyenne ÷ soutien moyen)<sup>β</sup> avec α = {alpha}, "
        "β = {beta} fixés à l'avance et {prior} pseudo-commentateurs. Toutes les méthodes sont renormalisées à 100 % "
        "sur les candidats officiels ; un candidat sans vidéo garde 0.",
        "<b>YouTube-only methods (no polls).</b> YouTube attention: the attention share. Attention × support: "
        "attention<sup>α</sup> × (support shrunk towards the mean ÷ mean support)<sup>β</sup> with α = {alpha}, "
        "β = {beta} fixed in advance and {prior} pseudo-commenters. Every method is renormalised to 100% over the "
        "official candidates; a candidate without videos keeps 0.",
        "<b>仅 YouTube 的方法（不用民调）。</b>YouTube 关注度：即关注度份额。关注度 × 支持度：关注度<sup>α</sup> × "
        "（向均值收缩的支持度 ÷ 平均支持度）<sup>β</sup>，其中 α = {alpha}、β = {beta} 预先固定，伪评论者 {prior} 位。"
        "所有方法都在正式候选人上重新归一化为 100%；没有视频的候选人份额为 0。"),
    "hist.how.polls_baseline": _m(
        "<b>Sondages seuls (référence).</b> Moyenne pondérée de {n} sondages du premier tour dont la publication est "
        "datée au plus tard la veille du seuil, avec un terrain dans la semaine précédente (état au {as_of}, {file}) : mêmes candidats dans chaque "
        "sondage, dernier sondage par institut, poids selon l'ancienneté et la taille de l'échantillon. Sont exclus "
        "les sondages du 8 avril (sans heure de publication) et ceux sans date de publication connue.",
        "<b>Polls only (baseline).</b> Weighted average of {n} first-round polls with a recorded publication date "
        "by the day before the cutoff, with fieldwork in the preceding week (as of {as_of}, {file}): the same candidates in every poll, the "
        "latest poll per institute, weighted by age and sample size. Polls from 8 April (no publication time) and "
        "polls without a recorded publication date are left out.",
        "<b>仅民调（基准）。</b>有记录的发布日期不晚于截止前一天、实地调查在此前一周内的 {n} 份第一轮民调的加权平均（截至 {as_of}，{file}）："
        "每份民调候选人相同，每家机构取最新一份，按时效和样本量加权。4月8日的民调（无发布时间）以及没有记录发布日期的民调均被排除。"),
    "hist.how.combined": _m(
        "<b>L'estimation du direct, rejouée.</b> Même formule que l'onglet en direct : attention<sup>α</sup> × "
        "(soutien ramené vers la moyenne ÷ soutien moyen)<sup>β</sup>, avec α et β ajustés sur ces sondages "
        "antérieurs au seuil (α = {alpha}, β = {beta}, {n} candidats sondés ayant des vidéos), puis ramenée à "
        "l'échelle des sondages. La variante « attention seule » refait l'ajustement avec β = 0 (α = {alpha0}) : "
        "l'écart entre les deux mesure l'apport des commentaires.",
        "<b>The live estimate, replayed.</b> Same formula as the live tab: attention<sup>α</sup> × (support shrunk "
        "towards the mean ÷ mean support)<sup>β</sup>, with α and β fitted on these pre-cutoff polls (α = {alpha}, "
        "β = {beta}, {n} polled candidates with videos), then scaled to the polls. The \"attention only\" variant "
        "refits with β = 0 (α = {alpha0}): the gap between the two is what the comments add.",
        "<b>重放实时模型估计。</b>公式与实时标签页相同：关注度<sup>α</sup> × （向均值收缩的支持度 ÷ 平均支持度）"
        "<sup>β</sup>，α 和 β 用这些截止前的民调拟合（α = {alpha}，β = {beta}，{n} 位有视频的受访候选人），再换算到民调"
        "的尺度。“仅关注度”版本以 β = 0 重新拟合（α = {alpha0}）：两者之差即评论带来的作用。"),
    "hist.how.fit": _m("<b>Ajustement ou test ?</b> {text}", "<b>Fit or test?</b> {text}", "<b>拟合还是检验？</b>{text}"),
    "hist.fit.false": _m("Paramètres fixés à l'avance : test rétrospectif, aucun réglage sur le résultat.",
                         "Parameters fixed in advance: a retrospective test, with no tuning on the result.",
                         "参数预先固定：这是回顾性检验，没有根据结果调参。"),
    "hist.fit.true": _m("<b>Paramètres choisis avec le résultat de 2022 : ceci est un ajustement, pas un test.</b>",
                        "<b>Parameters chosen using the 2022 result: this is a fit, not a test.</b>",
                        "<b>参数是参照 2022 年结果选定的：这是拟合，不是检验。</b>"),
    "hist.fit.none": _m("Aucun backtest enregistré.", "No saved backtest.", "没有已保存的回测。"),
    "hist.how.one": _m(
        "<b>Une élection, un test.</b> Un seul scrutin rétrospectif ne prouve pas que la méthode prévoit : c'est une "
        "vérification, pas une validation.",
        "<b>One election, one test.</b> A single retrospective election does not prove the method can forecast: it's "
        "a check, not a validation.",
        "<b>一次选举，一次检验。</b>单次回顾性选举不能证明该方法具备预测能力：这只是核查，而非验证。"),
    "hist.how.diff": _m(
        "<b>Différences avec le tableau en direct.</b> Portée = commentaires avant le seuil (pas les vues), engagement "
        "désactivé, liste de candidats de 2022, comparaison au résultat officiel plutôt qu'aux sondages.{polls}",
        "<b>Differences from the live dashboard.</b> Reach = comments before the cutoff (not views), engagement turned "
        "off, 2022 candidate list, comparison with the official result rather than polls.{polls}",
        "<b>与实时仪表板的区别。</b>覆盖面 = 截止前的评论数（而非观看数），不计互动，使用 2022 年候选人名单，与官方结果而非"
        "民调比较。{polls}"),
    "hist.how.polls_yes": _m(
        " Les sondages antérieurs au seuil servent de référence et calibrent l'estimation, comme ceux de 2027 dans "
        "l'onglet en direct ; le résultat officiel ne sert qu'à noter.",
        " Polls from before the cutoff are the baseline and calibrate the estimate, as 2027 polls do on the live tab; "
        "the official result is only used for scoring.",
        "截止前的民调作为基准并用于校准估计，与实时标签页中 2027 年民调的作用相同；官方结果只用于评分。"),
    "hist.how.polls_no": _m(" Aucun sondage n'est utilisé.", " No polls are used.", "未使用任何民调。"),

    # ------------------------------------------------------------------ sentences the pipeline writes in French
    # (DATA_PHRASES): the French text must stay word for word what run_ranker.py / backtest_report.py write.
    "data.not_collected": _m("la collecte ne couvre que {days} jours (relancer avec --days {w})",
                             "the collection only covers {days} days (re-run with --days {w})",
                             "采集仅覆盖 {days} 天（请用 --days {w} 重新运行）"),
    "data.stance_collection_only": _m(
        "le soutien des commentateurs n'est calculé que sur la collecte entière ({days} jours) ; relancer avec "
        "--stance-labels pour chaque fenêtre",
        "commenter support is only computed over the whole collection ({days} days); re-run with --stance-labels "
        "for each window",
        "评论者支持度仅基于整个采集期（{days} 天）计算；请用 --stance-labels 为每个窗口重新运行"),
    "data.no_backtest_path": _m("aucun backtest enregistré ({path} introuvable)", "no saved backtest ({path} not found)",
                                "没有已保存的回测（找不到 {path}）"),
    "data.no_backtest": _m("aucun backtest enregistré", "no saved backtest", "没有已保存的回测"),
    "data.backtest_unreadable": _m("fichier de backtest illisible : {err}", "unreadable backtest file: {err}",
                                   "回测文件无法读取：{err}"),
    "data.backtest_no_windows": _m("fichier de backtest sans fenêtres", "backtest file has no windows", "回测文件中没有窗口"),
    "data.no_candidate_videos": _m("aucune vidéo sur un candidat dans la fenêtre", "no videos about a candidate in the window",
                                   "窗口内没有涉及候选人的视频"),
    "data.no_precutoff_comments_window": _m("aucun commentaire antérieur au seuil sur les vidéos de la fenêtre",
                                            "no comments before the cutoff on the window's videos",
                                            "窗口内的视频在截止前没有评论"),
    "data.no_precutoff_comments": _m(
        "aucun commentaire antérieur au seuil ({n} fourni(s), tous publiés ou modifiés après le seuil, ou non datés)",
        "no comments before the cutoff ({n} supplied, all posted or edited after the cutoff, or undated)",
        "截止前没有评论（提供了 {n} 条，均在截止后发布或编辑，或没有时间戳）"),
    "data.comments_not_collected": _m("commentaires non collectés (stance.py fetch --before)",
                                      "comments not collected (stance.py fetch --before)",
                                      "未采集评论（stance.py fetch --before）"),
    "data.no_position": _m("aucun commentateur n'a pris position dans la fenêtre",
                           "no commenter took a position in the window", "窗口内没有评论者表态"),
    "data.no_polls": _m("aucun sondage antérieur au seuil fourni (--polls)", "no pre-cutoff polls supplied (--polls)",
                        "未提供截止前的民调（--polls）"),
    "data.polls_incomplete": _m("sondages incomplets : {names} absent(s)", "incomplete polls: {names} missing",
                                "民调不完整：缺少 {names}"),
    "data.not_calibrated": _m(
        "moins de {min} candidats sondés ont des vidéos ({n}) : α et β ne peuvent pas être ajustés sur les sondages",
        "fewer than {min} polled candidates have videos ({n}): α and β can't be fitted on the polls",
        "有视频的受访候选人少于 {min} 位（{n} 位）：无法用民调拟合 α 和 β"),
    "data.report_predates_replay": _m(
        "rapport enregistré avant l'estimation du direct (relancer backtest_report.py)",
        "report saved before the live estimate was added (re-run backtest_report.py)",
        "报告保存于加入实时模型估计之前（请重新运行 backtest_report.py）"),
    "data.fit_note": _m(
        "Aucun paramètre n'est choisi avec le résultat de 2022 : c'est un test rétrospectif, pas un ajustement.",
        "No parameter is chosen using the 2022 result: this is a retrospective test, not a fit.",
        "没有任何参数是参照 2022 年结果选定的：这是回顾性检验，而非拟合。"),

    # ------------------------------------------------------------------ stance trends from stored weekly totals (#34)
    "tr.period.1": _m("Dernière semaine", "Last week", "上一周"),
    "tr.period.2": _m("2 dernières semaines", "Last 2 weeks", "最近 2 周"),
    "tr.period.4": _m("4 dernières semaines", "Last 4 weeks", "最近 4 周"),
    "tr.window.dates": _m("{label} : du {start} au {end} (semaines complètes, lundi → dimanche, heure de Paris)",
                          "{label}: {start} to {end} (complete weeks, Monday to Sunday, Paris time)",
                          "{label}：{start} 至 {end}（完整周，周一至周日，巴黎时间）"),
    "tr.window.none": _m("{label} : aucune semaine terminée enregistrée", "{label}: no finished week stored yet",
                         "{label}：尚未存储已结束的周"),
    "tr.window.empty": _m("<b>Aucune semaine complète dans cette période.</b> Une semaine est figée le lundi qui suit sa fin, si sa collecte est complète.",
                          "<b>No complete week in this period.</b> A week is frozen on the Monday after it ends, if its collection is complete.",
                          "<b>此时间段内没有完整的周。</b>一周在结束后的周一定格，前提是其采集完整。"),
    "tr.window.partial": _m("<b>Période partiellement couverte</b> : {k} semaine(s) complète(s) sur {n}.",
                            "<b>Period partly covered</b>: {k} of {n} weeks complete.",
                            "<b>时间段仅部分覆盖</b>：{n} 周中有 {k} 周完整。"),
    "tr.window.left_out": _m("Semaines écartées : {weeks}.", "Weeks left out: {weeks}.", "未计入的周：{weeks}。"),
    "tr.cov.incomplete": _m("collecte incomplète", "collection had gaps", "采集有缺口"),
    "tr.cov.dates_only": _m("collecte non vérifiée", "collection not verified", "采集未经核实"),
    "tr.cov.missing": _m("non collectée", "not collected", "未采集"),
    "tr.cov.partial": _m("en cours", "still running", "进行中"),
    "tr.section": _m("Évolution hebdomadaire du soutien", "Weekly support trends", "每周支持度趋势"),
    "tr.generated": _m("Généré le {at} · à partir des totaux hebdomadaires enregistrés (aucune collecte à la publication)",
                       "Generated {at} · from the stored weekly totals (no collection when publishing)",
                       "生成于 {at} · 基于已存储的每周汇总（发布时不进行采集）"),
    "tr.banner": _m("Ce tableau compte les <b>commentateurs YouTube</b> qui parlent de chaque candidat, et la part d'entre eux qui le soutiennent. Ce n'est <b>pas un sondage</b> ni une intention de vote : les commentateurs ne sont pas un échantillon représentatif des électeurs.",
                    "This dashboard counts the <b>YouTube commenters</b> who talk about each candidate, and the share of them who support that candidate. It is <b>not a poll</b> or a voting intention: commenters are not a representative sample of voters.",
                    "本看板统计谈论每位候选人的 <b>YouTube 评论者</b>人数，以及其中支持该候选人的比例。这<b>不是民调</b>，也不是投票意向：评论者并非选民的代表性样本。"),
    "tr.disclosure": _m("Ces indicateurs sont calculés par ce projet à partir de commentaires publics ; <b>ils ne proviennent pas de YouTube</b> et ne sont pas des statistiques YouTube.",
                        "These figures are calculated by this project from public comments; <b>they are not from YouTube</b> and are not YouTube metrics.",
                        "这些指标由本项目根据公开评论计算得出；<b>并非来自 YouTube</b>，也不是 YouTube 的统计数据。"),
    "tr.tile.lead": _m("Le plus commenté", "Most commented", "评论最多"),
    "tr.tile.lead_n": _m("{v} des commentateurs", "{v} of commenters", "占评论者 {v}"),
    "tr.tile.total": _m("Commentateurs (par semaine)", "Commenters (per week)", "评论者（按周计）"),
    "tr.tile.total_n": _m("{n} semaine(s) : {weeks}", "{n} week(s): {weeks}", "{n} 周：{weeks}"),
    "tr.tile.current": _m("Semaine en cours", "This week", "本周"),
    "tr.tile.current_n": _m("commentateurs depuis le lundi {d} (provisoire)", "commenters since Monday {d} (provisional)",
                            "自周一 {d} 起的评论者（暂定）"),
    "tr.tile.current_none": _m("pas encore collectée", "not collected yet", "尚未采集"),
    "tr.cshare.h": _m("Commentateurs uniques par candidat", "Unique commenters per candidate", "各候选人的独立评论者"),
    "tr.cshare.sub": _m("Part des commentateurs qui parlent de chaque candidat sur la période (un commentateur compte une fois par semaine et par candidat), intervalle à 90 %.",
                        "Share of the commenters who talk about each candidate over the period (a commenter counts once per week and candidate), with a 90% interval.",
                        "该时间段内谈论每位候选人的评论者占比（每位评论者每周每位候选人计一次），附 90% 区间。"),
    "tr.cshare.tip": _m("{n} commentateurs · {v}<br>IC 90 % [{lo} ; {hi}]<br>{e} ont pris position · soutien {s}",
                        "{n} commenters · {v}<br>90% CI [{lo}, {hi}]<br>{e} took a position · support {s}",
                        "{n} 位评论者 · {v}<br>90% 置信区间 [{lo}, {hi}]<br>{e} 人表态 · 支持 {s}"),
    "tr.call.up": _m("en hausse", "up", "上升"),
    "tr.call.down": _m("en baisse", "down", "下降"),
    "tr.call.stable": _m("stable", "stable", "持平"),
    "tr.call.insufficient": _m("données insuffisantes", "not enough data", "数据不足"),
    "tr.week_of": _m("semaine du {d}", "week of {d}", "{d} 当周"),
    "tr.movers.h": _m("Qui monte, qui baisse", "Who is going up, who is going down", "谁在上升，谁在下降"),
    "tr.movers.sub": _m("Variation de la part de soutien (lissée) entre la semaine du {a} et celle du {b} : hausse ou baisse au-delà de ±{tau} pts ; moins de {min} commentateurs ayant pris position dans l'une des deux semaines → données insuffisantes.",
                        "Change in (shrunk) support share between the week of {a} and the week of {b}: up or down beyond ±{tau} pts; fewer than {min} commenters taking a position in either week → not enough data.",
                        "{a} 当周与 {b} 当周之间（收缩后的）支持比例变化：超过 ±{tau} 个百分点为上升或下降；任一周表态评论者少于 {min} 人 → 数据不足。"),
    "tr.movers.none": _m("Il faut deux semaines complètes consécutives pour comparer.", "Two consecutive complete weeks are needed to compare.",
                         "需要连续两个完整的周才能比较。"),
    "tr.movers.stale": _m("<b>Pas d'appel pour la semaine du {week}</b> : semaine du {blocked} — {why}. La comparaison ci-dessous est celle des dernières semaines complètes consécutives.",
                          "<b>No call for the week of {week}</b>: week of {blocked} — {why}. The comparison below uses the latest consecutive complete weeks.",
                          "<b>{week} 当周没有判断</b>：{blocked} 当周 — {why}。以下比较使用最近连续两个完整的周。"),
    "tr.movers.thin": _m("<b>Données insuffisantes :</b> {names}.", "<b>Not enough data:</b> {names}.", "<b>数据不足：</b>{names}。"),
    "tr.movers.empty": _m("Aucun candidat n'a assez de commentateurs ayant pris position.", "No candidate has enough commenters taking a position.",
                          "没有候选人拥有足够多的表态评论者。"),
    "tr.movers.tip": _m("soutien {a} → {b}<br>{e1} puis {e2} commentateurs ayant pris position",
                        "support {a} → {b}<br>{e1} then {e2} commenters taking a position",
                        "支持 {a} → {b}<br>表态评论者 {e1} 人，随后 {e2} 人"),
    "tr.spark.h": _m("Soutien semaine par semaine", "Support week by week", "逐周支持度"),
    "tr.spark.sub": _m("Part de soutien lissée de chaque candidat, avec son intervalle à 90 %. Le point creux est la semaine en cours (provisoire) ; une semaine incomplète interrompt la courbe.",
                       "Each candidate's shrunk support share, with its 90% interval. The hollow point is this week (provisional); a week that isn't complete breaks the line.",
                       "每位候选人收缩后的支持比例，附 90% 区间。空心点为本周（暂定）；不完整的周会使曲线中断。"),
    "tr.spark.running": _m("(en cours)", "(in progress)", "（进行中）"),
    "tr.spark.tip": _m("soutien {s} [{lo} ; {hi}]<br>{e} commentateurs ayant pris position",
                       "support {s} [{lo}, {hi}]<br>{e} commenters taking a position", "支持 {s} [{lo}, {hi}]<br>{e} 位表态评论者"),
    "tr.spark.gaps": _m("Semaines non affichées : {weeks}.", "Weeks not shown: {weeks}.", "未显示的周：{weeks}。"),
    "tr.calls.h": _m("Nos appels vs le dernier sondage", "Our calls vs the latest poll", "我们的判断与最新民调对比"),
    "tr.calls.sub": _m('Chaque lundi, les appels de la semaine qui vient de se terminer sont enregistrés, puis comptent à partir du jour où ils apparaissent pour la première fois sur ce tableau : ils sont comparés au premier sondage dont le terrain commence après ce jour, face au précédent sondage du même institut avec les mêmes candidats (mouvement au-delà de ±{tau} pt). Deux repères : « stable » (aucun changement) et « inertie » (le sondage continue dans le sens de son mouvement précédent). Les appels sont conservés {keep} jours.',
                        "Each Monday, the calls for the week that just ended are logged. They count from the day they first appear on this dashboard: they are compared with the first poll whose fieldwork starts after that day, against the same firm's previous poll with the same candidates (a move is beyond ±{tau} pt). Two baselines: “stable” (no change) and “momentum” (the poll keeps moving the way it last moved). Calls are kept for {keep} days.",
                        '每周一记录刚结束那一周的判断。判断从首次出现在本看板的那天起计：与实地调查在那天之后开始的第一份民调比较，对照同一机构、同一候选人阵容的上一份民调（变化超过 ±{tau} 个百分点才算变动）。两个基准：“持平”（无变化）和“惯性”（民调延续上一次的变动方向）。判断保留 {keep} 天。'),
    "tr.calls.ours": _m("Nos appels", "Our calls", "我们的判断"),
    "tr.calls.checked": _m("{n} appel(s) vérifié(s)", "{n} call(s) checked", "已核对 {n} 个判断"),
    "tr.calls.stable": _m("Repère « stable »", "“Stable” baseline", "“持平”基准"),
    "tr.calls.momentum": _m("Repère « inertie »", "“Momentum” baseline", "“惯性”基准"),
    "tr.calls.same": _m("mêmes appels", "same calls", "相同判断"),
    "tr.calls.none": _m("<b>Aucun appel enregistré ces 4 dernières semaines.</b> Un appel est enregistré le lundi où la semaine terminée et la précédente sont toutes deux complètes.",
                        "<b>No call logged in the last 4 weeks.</b> A call is logged on a Monday when the week that just ended and the week before are both complete.",
                        "<b>最近 4 周没有记录任何判断。</b>当刚结束的一周及其前一周都完整时，会在周一记录判断。"),
    "tr.calls.pending": _m('<b>En attente du prochain sondage</b> : appels publics depuis le {at} (générés le {made}, semaines du {a} → {b}).',
                            '<b>Waiting for the next poll</b>: calls public since {at} (generated {made}, weeks of {a} → {b}).',
                            '<b>等待下一份民调</b>：判断自 {at} 起公开（生成于 {made}，{a} → {b} 当周）。'),
    "tr.calls.unpublished": _m("<b>Nouveaux appels, publiés avec cette mise à jour</b> (générés le {made}, semaines du {a} → {b}) : ils ne compteront que face aux sondages dont le terrain commence après leur première publication.",
                               "<b>New calls, published with this update</b> (generated {made}, weeks of {a} → {b}): they only count against polls whose fieldwork starts after they were first published.",
                               "<b>新判断，随本次更新发布</b>（生成于 {made}，{a} → {b} 当周）：仅与实地调查在其首次发布之后开始的民调比较。"),
    "tr.retro.summary": _m("<b>Vérification rétrospective (calculée après coup)</b> — même règle appliquée aux semaines enregistrées : {n} appel(s) vérifié(s) · nos appels {rule} · « stable » {stable} · « inertie » {momentum}",
                           "<b>Retrospective check (computed after the fact)</b> — the same rule applied to the stored weeks: {n} call(s) checked · our calls {rule} · “stable” {stable} · “momentum” {momentum}",
                           "<b>回溯检验（事后计算）</b>— 对已存储的周应用同一规则：已核对 {n} 个判断 · 我们的判断 {rule} · “持平” {stable} · “惯性” {momentum}"),
    "tr.retro.note": _m("Ces appels n'ont pas été publiés à l'avance : ils ne comptent pas comme un test, seulement comme un aperçu.",
                        "These calls were not published in advance: they don't count as a test, only as a preview.",
                        "这些判断并未事先发布：不算作检验，仅供参考。"),
    "tr.how.h": _m("Méthode des tendances", "How the trends work", "趋势方法"),
    "tr.how.weeks": _m("Chaque semaine (lundi → dimanche, heure de Paris) est collectée une fois après sa fin. Si la collecte est complète, la semaine est <b>figée</b> et n'est plus recomptée ; si elle a des lacunes, elle est écartée des classements et des appels. La semaine en cours est mise à jour chaque jour.",
                       "Each week (Monday to Sunday, Paris time) is collected once after it ends. If the collection is complete, the week is <b>frozen</b> and never recounted; if it had gaps, the week is left out of the rankings and calls. This week is updated daily.",
                       "每周（周一至周日，巴黎时间）在结束后采集一次。若采集完整，该周即被<b>定格</b>，不再重新统计；若有缺口，则不计入排名和判断。本周每天更新。"),
    "tr.how.count": _m("Une semaine compte les commentaires publiés pendant la semaine sur les vidéos de la semaine et des 7 jours précédents. Un commentateur compte une fois par candidat et par semaine.",
                       "A week counts the comments posted during the week on videos from that week and the 7 days before. A commenter counts once per candidate and week.",
                       "每周统计该周内发布在当周及前 7 天视频下的评论。每位评论者每位候选人每周计一次。"),
    "tr.how.shrink": _m("Part de soutien lissée : (soutiens + 20 × 50 %) / (soutiens + critiques + 20), pour qu'un petit échantillon ne produise pas de fausse tendance.",
                        "Shrunk support share: (supportive + 20 × 50%) / (supportive + critical + 20), so a small sample doesn't produce a false trend.",
                        "收缩后的支持比例：(支持 + 20 × 50%) / (支持 + 批评 + 20)，避免小样本产生虚假趋势。"),
    "tr.how.rule": _m("Règle {v} fixée à l'avance (TREND_RULE.md) : seuils, appariement des sondages et repères ne changent pas après coup. Un appel compare toujours deux semaines complètes consécutives.",
                      "Rule {v} fixed in advance (TREND_RULE.md): thresholds, poll matching and baselines don't change after the fact. A call always compares two consecutive complete weeks.",
                      "规则 {v} 事先确定（TREND_RULE.md）：阈值、民调匹配和基准不会事后更改。判断始终比较连续两个完整的周。"),
    "tr.how.retention": _m("On ne conserve que des totaux, sans texte de commentaire ni identifiant de commentateur, et chaque semaine comme chaque appel est supprimé {keep} jours après sa collecte (conditions de l'API YouTube).",
                           "Only totals are kept, with no comment text or commenter IDs, and each week and each call is deleted {keep} days after it was collected (YouTube API terms).",
                           "仅保留汇总数据，不含评论文本或评论者标识；每一周和每个判断在采集后 {keep} 天删除（YouTube API 条款）。"),
    "tr.table.unchecked": _m("non vérifié", "not checked", "未核对"),
    "tr.table.head": _m('Appels publics depuis le {at} (générés le {made}, semaines du {a} → {b}) · sondage {firm} du {start} au {end}{hyp}, comparé à celui du {prev}',
                         'Calls public since {at} (generated {made}, weeks of {a} → {b}) · {firm} poll from {start} to {end}{hyp}, compared with the one of {prev}',
                         '自 {at} 起公开的判断（生成于 {made}，{a} → {b} 当周）· {firm} 民调，{start} 至 {end}{hyp}，对照 {prev} 的民调'),
    "tr.table.notice": _m("notice", "notice", "说明"),
    "tr.table.call": _m("Notre appel", "Our call", "我们的判断"),
    "tr.table.poll": _m("Sondage", "Poll", "民调"),
    "tr.table.move": _m("Mouvement", "Move", "变动"),
    "tr.table.result": _m("Résultat", "Result", "结果"),
    "tr.table.momentum": _m("Inertie", "Momentum", "惯性"),
    "tr.table.not_polled": _m("absent du sondage", "not in the poll", "未在民调中"),

    # ------------------------------------------------------------------ candidate reference card (#12)
    "cand.h": _m("Candidats", "Candidates", "候选人"),
    "cand.sub": _m(
        "Liste de référence vérifiée le {date}. Parti et candidature d'après la presse (liens [1], [2]) ; la position "
        "reprend la façon dont l'article lié décrit le candidat ou son parti, ce n'est pas un classement fait par ce "
        "tableau de bord.",
        "Reference list, last verified {date}. Party and candidacy come from news reports (links [1], [2]); the "
        "position is how the linked article describes the candidate or their party, not a classification made by "
        "this dashboard.",
        "参考名单，最近核实于 {date}。政党与参选情况来自新闻报道（链接 [1]、[2]）；“立场”沿用所链接文章对候选人或其政党的"
        "描述，并非本仪表板的分类。"),
    "cand.scenario": _m("Configuration de sondage retenue ({n} candidats) : {list}.",
                        "Selected poll line-up ({n} candidates): {list}.", "所选民调候选人组合（{n} 位）：{list}。"),
    "cand.scenario_flat": _m("Configuration de sondage retenue : {n} candidats.", "Selected poll line-up: {n} candidates.",
                             "所选民调候选人组合：{n} 位。"),
    "cand.no_polls": _m("Aucune configuration de sondage pour cette période.", "No poll line-up for this window.",
                        "该时段没有民调候选人组合。"),
    "cand.coverage": _m("{n} candidats n'ont aucune vidéo YouTube sur cette période et restent dans le tableau.",
                        "{n} candidates have no YouTube video in this window and stay in the table.",
                        "{n} 位候选人在该时段没有 YouTube 视频，仍保留在表中。"),
    "cand.coverage_na": _m("Couverture YouTube indisponible pour cette période.",
                           "YouTube coverage isn't available for this window.", "该时段没有 YouTube 覆盖数据。"),
    "cand.col.party": _m("Parti", "Party", "政党"),
    "cand.col.position": _m("Position (selon la presse)", "Position (as the press puts it)", "立场（据媒体描述）"),
    "cand.col.status": _m("Candidature", "Candidacy", "参选情况"),
    "cand.col.scenario": _m("Dans le sondage", "In the poll", "在民调中"),
    "cand.col.youtube": _m("YouTube (période)", "YouTube (window)", "YouTube（该时段）"),
    "cand.col.sources": _m("Sources", "Sources", "来源"),
    "cand.independent": _m("Sans étiquette", "Independent", "无党派"),
    "cand.note.outside_primary": _m("hors de la primaire du PS", "running outside the PS primary", "未参加社会党初选"),
    "cand.note.primary_winner": _m("vainqueur de la primaire PS–Place publique (11 oct. 2026)",
                                   "won the PS–Place publique primary (11 Oct 2026)",
                                   "赢得社会党–公共广场初选（2026年10月11日）"),
    "cand.note.separate_after_primary": _m("candidate seule après l'abandon de la primaire de la gauche unitaire",
                                           "running separately after the united-left primary was abandoned",
                                           "左翼联合初选取消后单独参选"),
    "cand.note.independent_run": _m("candidature indépendante", "independent run", "以独立身份参选"),
    "cand.note.own_movement": _m("son propre mouvement", "own movement", "自建运动"),
    "cand.pos.far_left": _m("Extrême gauche", "Far left", "极左"),
    "cand.pos.radical_left": _m("Gauche radicale", "Radical left", "激进左翼"),
    "cand.pos.left": _m("Gauche", "Left", "左翼"),
    "cand.pos.centre_left": _m("Centre gauche", "Centre-left", "中左"),
    "cand.pos.ecologist": _m("Écologiste", "Ecologist", "生态主义"),
    "cand.pos.centre": _m("Centre", "Centre", "中间派"),
    "cand.pos.centre_right": _m("Centre droit", "Centre-right", "中右"),
    "cand.pos.right": _m("Droite", "Right", "右翼"),
    "cand.pos.sovereigntist": _m("Souverainiste", "Sovereigntist", "主权主义"),
    "cand.pos.far_right": _m("Extrême droite", "Far right", "极右"),
    "cand.pos.unaligned": _m("Ni droite ni gauche (revendiqué)", "Neither left nor right (self-described)",
                             "自称不分左右"),
    "cand.status.declared": _m("Déclaré(e), {date}", "Declared, {date}", "已宣布参选，{date}"),
    "cand.status.declared_nodate": _m("Déclaré(e)", "Declared", "已宣布参选"),
    "cand.status.withdrawn": _m("Retiré(e), {date}", "Withdrawn, {date}", "已退出，{date}"),
    "cand.status.withdrawn_nodate": _m("Retiré(e)", "Withdrawn", "已退出"),
    "cand.status.unlisted": _m("Absent de la liste de référence", "Not in the reference list", "不在参考名单中"),
    "cand.caveat.eligibility_pending": _m(
        "Éligibilité suspendue à un arrêt attendu de la Cour de cassation (au plus tard début janvier 2027).",
        "Eligibility depends on a pending Court of Cassation ruling (expected by early January 2027).",
        "能否参选取决于最高法院尚未作出的裁决（预计最迟于2027年1月初）。"),
    "cand.yt.videos": _m("{n} vidéos · {share}", "{n} videos · {share}", "{n} 个视频 · {share}"),
    "cand.yt.none": _m("aucune vidéo (gardé)", "no videos (kept)", "无视频（保留）"),

    # ------------------------------------------------------------------ methodology panels on the live tab (#12)
    "meth.link": _m("Mode de calcul", "How it's calculated", "计算方法"),
    "meth.h": _m("Comment les chiffres sont obtenus", "How the numbers are made", "数字是如何得出的"),
    "meth.sub": _m("Les réglages indiqués sont ceux de cette publication.", "The settings shown are the ones this build used.",
                   "所列设置即本次发布实际使用的设置。"),
    "meth.att.h": _m("Part d'attention YouTube", "YouTube attention share", "YouTube 关注度份额"),
    "meth.att.inputs": _m(
        "<b>Données.</b> Les vidéos publiées dans la période par les {ch} chaînes du panel ({v} vidéos sur un candidat), "
        "via l'API YouTube Data : titre, description, mots-clés, vues, likes et nombre de commentaires. La portée "
        "utilise <code>{reach}</code>.",
        "<b>Inputs.</b> Videos published in the window by the {ch} channels of the panel ({v} videos about a "
        "candidate), from the YouTube Data API: title, description, tags, views, likes and comment count. Reach uses "
        "<code>{reach}</code>.",
        "<b>输入。</b>面板中 {ch} 个频道在该时段发布的视频（{v} 个涉及候选人的视频），来自 YouTube Data API：标题、描述、"
        "标签、观看数、点赞数和评论数。覆盖面使用 <code>{reach}</code>。"),
    "meth.att.attribution": _m(
        "<b>Attribution.</b> Un candidat compte quand le titre le nomme (poids {title} ; mots-clés : {tags}). Les noms "
        "de parti ou de proches (par ex. « Bardella » pour Marine Le Pen, à moitié) ne comptent que dans le titre. La "
        "description ({chars} premiers caractères, poids {desc}) ne compte que si le titre ne nomme personne, et ne "
        "transmet alors que {share} de l'attention.",
        "<b>Attribution.</b> A candidate counts when the title names them (weight {title}; tags: {tags}). Party or "
        "proxy names (e.g. \"Bardella\" for Marine Le Pen, at half strength) only count in the title. The description "
        "(first {chars} characters, weight {desc}) only counts when the title names nobody, and then passes on only "
        "{share} of the attention.",
        "<b>归属。</b>标题点名的候选人计入（权重 {title}；标签：{tags}）。政党或代理名称（如“Bardella”按一半强度计入 "
        "Marine Le Pen）只在标题中计入。描述（前 {chars} 个字符，权重 {desc}）仅在标题未点名任何人时计入，且只传递 {share} "
        "的关注度。"),
    "meth.att.multi": _m(
        "<b>Vidéos sur plusieurs candidats.</b> L'attention d'une vidéo est partagée entre les candidats nommés selon "
        "le poids de chaque correspondance ; une vidéo ne distribue jamais plus que sa correspondance la plus forte.",
        "<b>Videos about several candidates.</b> A video's attention is split between the candidates it names in "
        "proportion to each match's weight; a video never gives away more than its strongest match.",
        "<b>涉及多位候选人的视频。</b>视频的关注度按各匹配的权重在所点名的候选人之间分配；一个视频分出的总量不超过其最强匹配。"),
    "meth.att.weight": _m(
        "<b>Poids d'une vidéo.</b> Portée = (vues projetées à maturité : vues ÷ (1 − e<sup>−âge/{tau} j</sup>))"
        "<sup>{k}</sup> ; × surperformance par rapport à la médiane de la chaîne (bornée à {oclip}, puissance {beta}) ; "
        "× qualité d'engagement ((likes + 2 × commentaires) ÷ vues, par rapport à la médiane de la chaîne, bornée à "
        "{eclip}, puissance {gamma}) ; × fraîcheur 0,5<sup>âge/{half} j</sup> ; × poids de chaîne (nombre de vidéos de "
        "la chaîne)<sup>−{damp}</sup>, pour qu'une chaîne très prolifique ne domine pas.",
        "<b>Weight of a video.</b> Reach = (views projected to maturity: views ÷ (1 − e<sup>−age/{tau} d</sup>))"
        "<sup>{k}</sup>; × over-performance against the channel's median (clipped to {oclip}, power {beta}); × "
        "engagement quality ((likes + 2 × comments) ÷ views, against the channel's median, clipped to {eclip}, power "
        "{gamma}); × recency 0.5<sup>age/{half} d</sup>; × channel weight (videos from the channel)<sup>−{damp}</sup>, "
        "so a very prolific channel doesn't dominate.",
        "<b>单个视频的权重。</b>覆盖面 =（推算到成熟期的观看数：观看数 ÷ (1 − e<sup>−天数/{tau}</sup>)）<sup>{k}</sup>；"
        "× 相对频道中位数的超额表现（截断于 {oclip}，幂 {beta}）；× 互动质量（(点赞 + 2 × 评论) ÷ 观看数，相对频道中位数，"
        "截断于 {eclip}，幂 {gamma}）；× 时效 0.5<sup>天数/{half}</sup>；× 频道权重（该频道视频数）<sup>−{damp}</sup>，"
        "避免高产频道占主导。"),
    "meth.att.dedup": _m("<b>Doublons.</b> Un même titre republié à {days} jours d'écart ou moins ne compte qu'une fois "
                         "(la copie la plus vue est gardée).",
                         "<b>Duplicates.</b> The same title re-uploaded within {days} days counts once (the copy with the "
                         "most reach is kept).",
                         "<b>重复。</b>{days} 天内重复上传的同一标题只计一次（保留覆盖面最大的那份）。"),
    "meth.att.share": _m(
        "<b>Des scores aux parts.</b> Score d'un candidat = somme sur les vidéos de (part attribuée × poids). Part = "
        "score ÷ somme des scores de tous les candidats de la période : le dénominateur est l'attention attribuée aux "
        "candidats suivis, pas toute l'actualité. Intervalle à 90 % : {boot} rééchantillonnages des vidéos.",
        "<b>From scores to shares.</b> A candidate's score = the sum over videos of (attributed share × weight). Share "
        "= score ÷ the sum of every candidate's score in the window: the denominator is the attention attributed to "
        "tracked candidates, not all news. 90% interval: {boot} bootstrap resamples of the videos.",
        "<b>从评分到份额。</b>候选人评分 = 各视频（归属份额 × 权重）之和。份额 = 评分 ÷ 该时段所有候选人评分之和：分母是"
        "归属于所跟踪候选人的关注度，而非全部新闻。90% 区间：对视频做 {boot} 次自助重抽样。"),
    "meth.att.limits": _m(
        "<b>Limites.</b> L'attention n'est pas du soutien (une polémique attire aussi des vues), elle suit l'actualité, "
        "et le choix des chaînes du panel pèse sur le résultat.",
        "<b>Limits.</b> Attention isn't support (controversy draws views too), it follows the news cycle, and the "
        "choice of channels in the panel shapes the result.",
        "<b>局限。</b>关注度不等于支持（争议同样带来观看），它随新闻周期波动，而面板频道的选择也会影响结果。"),
    "meth.st.h": _m("Soutien ou critique dans les commentaires", "Support or criticism in comments", "评论中的支持与批评"),
    "meth.st.inputs": _m(
        "<b>Données.</b> Les commentaires de premier niveau des vidéos qui nomment un candidat (API YouTube Data), "
        "classés par pertinence, avec un nombre de pages limité par vidéo (3 pages de 100 par défaut).",
        "<b>Inputs.</b> Top-level comments of the videos that name a candidate (YouTube Data API), ordered by "
        "relevance, with a capped number of pages per video (3 pages of 100 by default).",
        "<b>输入。</b>点名候选人的视频下的一级评论（YouTube Data API），按相关性排序，每个视频的页数有上限（默认 3 页，每页 "
        "100 条）。"),
    "meth.st.target": _m(
        "<b>Cible.</b> Les candidats que le commentaire nomme ; s'il n'en nomme aucun, le candidat principal de la "
        "vidéo, seulement s'il domine clairement son attribution (au moins la moitié). Sous un débat partagé, un "
        "commentaire qui ne nomme personne est ignoré. Un commentaire qui nomme plusieurs candidats est classé "
        "séparément pour chacun.",
        "<b>Target.</b> The candidates the comment names; if it names none, the video's main candidate, only when "
        "that candidate clearly leads its attribution (at least half). Under an evenly split debate, a comment naming "
        "nobody is skipped. A comment naming several candidates is classified separately for each one.",
        "<b>对象。</b>评论点名的候选人；若未点名，则取视频的主要候选人，但仅当其明显主导该视频的归属（至少一半）。在势均力敌"
        "的辩论视频下，未点名任何人的评论被跳过。点名多位候选人的评论会针对每位分别分类。"),
    "meth.st.nli": _m(
        "<b>Classifieur : NLI sémantique.</b> Un modèle multilingue d'inférence (mDeBERTa-v3, XNLI) compare trois "
        "hypothèses : « ce commentaire soutient / critique / ne prend pas position sur X ». Si l'écart entre "
        "les deux meilleures est inférieur à 0,15, le commentaire est classé neutre.",
        "<b>Classifier: semantic NLI.</b> A multilingual inference model (mDeBERTa-v3, XNLI) compares three "
        "hypotheses: \"this comment supports / criticises / takes no position on X\". If the top two are "
        "less than 0.15 apart, the comment counts as neutral.",
        "<b>分类器：语义 NLI。</b>多语言推理模型（mDeBERTa-v3，XNLI）比较三个假设：“该评论支持 / 批评 / 未对 X 表态”。"
        "若前两名得分相差不足 0.15，则视为中立。"),
    "meth.st.lexicon": _m(
        "<b>Classifieur : lexique.</b> Des mots-indices en français, avec gestion de la négation, hors ligne. C'est un "
        "classifieur de référence ; ses performances par rapport au NLI restent à mesurer sur des données annotées.",
        "<b>Classifier: lexicon.</b> French cue words with negation handling, offline. This is the baseline "
        "classifier. Its performance relative to NLI still needs to be measured on labelled data.",
        "<b>分类器：词典。</b>离线使用法语提示词并处理否定。这是基线分类器，与 NLI 的表现差异仍需通过标注数据评估。"),
    "meth.st.dedup": _m(
        "<b>Un avis par personne.</b> Chaque commentateur compte une fois par candidat : la majorité de ses "
        "commentaires, égalité → neutre. Cent commentaires d'une même personne pèsent comme un seul.",
        "<b>One view per person.</b> Each commenter counts once per candidate: the majority of their comments, a tie "
        "→ neutral. A hundred comments from one person weigh as much as one.",
        "<b>每人一个观点。</b>每位评论者对每位候选人只计一次：取其多数评论的立场，平局 → 中立。同一人的一百条评论只算一条。"),
    "meth.st.denominator": _m(
        "<b>Dénominateur.</b> Part de soutien = commentateurs favorables ÷ (favorables + opposés) ; les neutres ou "
        "ambigus sont affichés mais exclus de la part. Intervalle de Wilson à 95 %. Un candidat avec moins de {min} "
        "commentateurs ayant pris position est listé mais pas classé.",
        "<b>Denominator.</b> Support share = supportive commenters ÷ (supportive + opposed); neutral or unclear "
        "commenters are shown but left out of the share. 95% Wilson interval. A candidate with fewer than {min} "
        "commenters who took a side is listed but not ranked.",
        "<b>分母。</b>支持份额 = 支持的评论者 ÷（支持 + 反对）；中立或含糊者会显示但不计入份额。95% Wilson 区间。表态评论者少"
        "于 {min} 位的候选人会列出但不参与排名。"),
    "meth.st.not_yet": _m(
        "<b>Pas encore fait.</b> Les déclarations explicites de vote (« je vote X ») ne sont pas séparées de "
        "l'approbation générale, et aucune vérification sur un échantillon annoté à la main n'est encore publiée "
        "(<code>stance.py evaluate</code>).",
        "<b>Not done yet.</b> Explicit voting statements (\"I'm voting for X\") aren't separated from general "
        "approval, and no check against a hand-labelled sample has been published yet (<code>stance.py evaluate</code>).",
        "<b>尚未完成。</b>明确的投票表态（“我投 X”）尚未与一般性认可区分，也尚未发布基于人工标注样本的核验"
        "（<code>stance.py evaluate</code>）。"),
    "meth.st.limits": _m(
        "<b>Limites.</b> Les commentateurs YouTube ne sont pas un échantillon d'électeurs ; robots, raids et ironie "
        "sont fréquents, et la modération varie selon les chaînes.",
        "<b>Limits.</b> YouTube commenters aren't a sample of voters; bots, brigading and sarcasm are common, and "
        "moderation varies between channels.",
        "<b>局限。</b>YouTube 评论者并非选民样本；机器人、刷评和反讽很常见，各频道的审核标准也不同。"),
    "meth.st.unavailable": _m("Les commentaires n'ont pas été analysés pour cette période.",
                              "Comments weren't analysed for this window.", "该时段未分析评论。"),
    "meth.est.h": _m("Score YouTube exploratoire", "Exploratory YouTube score", "YouTube 探索性评分"),
    "meth.est.formula": _m(
        "<b>Formule.</b> estimation ∝ attention<sup>α</sup> × (soutien ramené vers la moyenne ÷ soutien moyen)"
        "<sup>β</sup>. {normalization}",
        "<b>Formula.</b> estimate ∝ attention<sup>α</sup> × (support shrunk towards the mean ÷ mean support)"
        "<sup>β</sup>. {normalization}",
        "<b>公式。</b>估计 ∝ 关注度<sup>α</sup> × （向均值收缩的支持度 ÷ 平均支持度）<sup>β</sup>。{normalization}"),
    "meth.est.poll_field": _m(
        "La comparaison utilise les candidats du sondage et reprend le total de leurs intentions de vote.",
        "The comparison uses the poll's candidates and scales the scores to their total in the poll.",
        "比较仅纳入民调列出的候选人，并将评分缩放至这些候选人在民调中的支持率总和。"),
    "meth.est.all_candidates": _m(
        "Les scores sont normalisés à 100 % sur l'ensemble des candidats de l'estimation.",
        "Scores are normalised to 100% across all candidates in the estimate.",
        "在估计涵盖的所有候选人中，评分归一化至 100%。"),
    "meth.est.inputs": _m(
        "<b>Données.</b> La part d'attention ci-dessus et le soutien parmi les commentateurs uniques, ramené vers le "
        "soutien moyen avec {prior} pseudo-commentateurs : un petit échantillon bouge à peine l'estimation.",
        "<b>Inputs.</b> The attention share above and support among unique commenters, shrunk towards mean support "
        "with {prior} pseudo-commenters: a small sample barely moves the estimate.",
        "<b>输入。</b>上方的关注度份额，以及唯一评论者中的支持度（以 {prior} 位伪评论者向平均支持度收缩）：小样本几乎不会改变"
        "估计。"),
    "meth.est.calibrated": _m(
        "<b>Calibrage.</b> Une recherche sur grille minimise l'erreur absolue moyenne sur tous les candidats de la "
        "moyenne des sondages. Ici, {n} candidats sondés ont de l'attention et α = {alpha}, β = {beta}.",
        "<b>Calibration.</b> A grid search minimises mean absolute error across all candidates in the poll average. "
        "Here, {n} polled candidates have YouTube attention and α = {alpha}, β = {beta}.",
        "<b>校准。</b>网格搜索将民调平均中所有候选人的平均绝对误差最小化。此处有 {n} 位民调候选人获得 YouTube 关注，"
        "α = {alpha}，β = {beta}。"),
    "meth.est.uncalibrated": _m(
        "<b>Calibrage.</b> Il faut au moins 4 candidats sondés ayant des vidéos pour ajuster α et β ; sinon α = β = 1, "
        "estimation non calibrée.",
        "<b>Calibration.</b> Fitting α and β needs at least 4 polled candidates with videos; otherwise α = β = 1, an "
        "uncalibrated estimate.",
        "<b>校准。</b>拟合 α 和 β 至少需要 4 位有视频的受访候选人；否则 α = β = 1，为未校准估计。"),
    "meth.est.field": _m(
        "<b>Candidats sans données YouTube.</b> Tout candidat sondé garde sa ligne : sans vidéo, son score vaut 0 et "
        "il est signalé, et aucun verdict n'est donné ; sans commentaires analysés, il reçoit le soutien moyen (pas "
        "d'ajustement).{missing}",
        "<b>Candidates without YouTube data.</b> Every polled candidate keeps a row: without videos, their score is 0, "
        "they're flagged and no verdict is given; without analysed comments, they get the mean support (no "
        "adjustment).{missing}",
        "<b>没有 YouTube 数据的候选人。</b>每位受访候选人都保留一行：没有视频则评分为 0 并标注，且不给出结论；没有已分析评论"
        "则取平均支持度（不作调整）。{missing}"),
    "meth.est.missing": _m(" Ici : {names}.", " Here: {names}.", "此处：{names}。"),
    "meth.est.interval": _m(
        "<b>Incertitude.</b> Intervalle à 90 % issu de 2 000 tirages : attention selon son intervalle bootstrap, "
        "soutien selon sa loi bêta a posteriori.",
        "<b>Uncertainty.</b> 90% interval from 2,000 draws: attention from its bootstrap interval, support from its "
        "Beta posterior.",
        "<b>不确定性。</b>90% 区间来自 2,000 次抽样：关注度按其自助区间，支持度按其 Beta 后验分布。"),
    "meth.est.validation": _m(
        "<b>Validation.</b> L'erreur « laisser-un-de-côté » sur le même sondage n'est qu'un diagnostic, pas un test de "
        "prévision. L'onglet Rétrospectives présente les comparaisons historiques de 2022 disponibles.",
        "<b>Validation.</b> Leave-one-out within the same poll average is a diagnostic, not a forecast test. "
        "The Historical tab shows the available 2022 backtest comparisons.",
        "<b>验证。</b>同一民调平均中的留一误差仅用于诊断。回测标签页展示已有的 2022 年历史比较。"),
    "meth.est.unavailable_when": _m(
        "<b>Indisponible quand</b> aucun candidat n'a d'attention YouTube dans la période.",
        "<b>Unavailable when</b> no candidate has YouTube attention in the window.",
        "<b>不可用的情况：</b>该时段没有任何候选人获得 YouTube 关注。"),
    "meth.est.unavailable": _m("Pas de score exploratoire pour cette période (pas de sondage ou pas d'attention).",
                               "No exploratory score for this window (no poll or no attention).",
                               "该时段没有探索性评分（没有民调或没有关注度）。"),
}

DATA_PHRASES = [k for k in MESSAGES if k.startswith("data.")]
_PH = re.compile(r"\{(\w+)\}")


def normalize(code: str | None) -> str | None:
    """A supported language code for `code` (case-insensitive; 'zh', 'zh-Hans' → 'zh-CN'), or None."""
    if not code:
        return None
    c = code.strip().lower()
    if c in ("zh", "zh-cn", "zh-hans", "zh-hans-cn"):
        return "zh-CN"
    return c if c in ("en", "fr") else None


def _value(v, lang: str) -> str:
    """An argument as text. {"$t": key, "args": {...}} is a nested message; {"$day": "YYYY-MM-DD"} a date,
    which the browser formats for the language (the server leaves it as ISO)."""
    if isinstance(v, dict):
        if "$t" in v:
            return t(v["$t"], lang, **(v.get("args") or {}))
        if "$day" in v:
            return str(v["$day"])
    return "" if v is None else str(v)


def t(key: str, lang: str = DEFAULT, **args) -> str:
    """The message `key` in `lang` (English if missing), with `{name}` filled verbatim from `args`."""
    m = MESSAGES.get(key)
    s = (m.get(lang) or m[DEFAULT]) if m else key
    return _PH.sub(lambda g: _value(args.get(g.group(1)), lang), s)


def placeholders(s: str) -> set[str]:
    return set(_PH.findall(s))


def _phrase_regex(template: str) -> re.Pattern:
    parts, out, pos = template, [], 0
    for g in _PH.finditer(parts):
        out.append(re.escape(parts[pos:g.start()]) + f"(?P<{g.group(1)}>.+?)")
        pos = g.end()
    return re.compile("^" + "".join(out) + re.escape(parts[pos:]) + "$", re.S)


_PHRASE_RX = [(k, _phrase_regex(MESSAGES[k]["fr"])) for k in DATA_PHRASES]


def translate_data(text: str | None, lang: str = DEFAULT) -> str | None:
    """A French sentence from the pipeline in `lang`, keeping its values; unknown text unchanged."""
    if not text:
        return text
    for key, rx in _PHRASE_RX:
        m = rx.match(text)
        if m:
            return t(key, lang, **m.groupdict())
    return text


def catalog() -> dict:
    """What the page embeds: the languages, every message, and which messages are pipeline phrases."""
    return {"langs": LANGS, "default": DEFAULT, "messages": MESSAGES, "phrases": DATA_PHRASES}
