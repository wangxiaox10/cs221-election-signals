"""
candidate_ranker.py — rank French 2027 presidential candidates from YouTube video metadata,
then (optionally) calibrate the ranking against opinion polls.

Input: a list of video dicts in YouTube Data API v3 shape (videos.list with part=snippet,statistics):
    {"id": ..., "snippet": {"title", "description", "tags", "channelTitle", "publishedAt"},
     "statistics": {"viewCount", "likeCount", "commentCount"}}

Pipeline
  1. Normalise text (lowercase, strip accents) and match candidates with word-boundary
     patterns, negative patterns (e.g. "jean-marie le pen") and proxy aliases (e.g. Bardella → Le Pen).
  2. The title decides who a video is about; the description head counts only when the title names
     no candidate; tags are off by default (SEO-stuffed); proxies only count in titles.
  3. Split each video's attention among the candidates it mentions (debates don't count 8x).
  4. Video attention = log reach × channel-relative over-performance × engagement quality,
     with age correction (young videos haven't finished accumulating views).
  5. Exponential recency decay + per-channel damping so one prolific channel can't dominate.
  6. Near-duplicate removal (same clip re-uploaded / cross-posted).
  7. Bootstrap over videos → share confidence intervals and rank probabilities.
  8. Calibration to polls: share_c ∝ score_c^alpha, alpha fitted on polls, leave-one-out error,
     compared against naive baselines.

Pure stdlib + numpy.
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone

import numpy as np


# --------------------------------------------------------------------------- text matching

def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower().replace("’", "'")
    text = re.sub(r"[-_]", " ", text)          # "dupont-aignan" == "dupont aignan"
    return re.sub(r"\s+", " ", text).strip()


def _pattern(alias: str) -> re.Pattern:
    words = normalize(alias).split()
    return re.compile(r"(?<![a-z0-9])" + r"\s+".join(map(re.escape, words)) + r"(?![a-z0-9])")


@dataclass
class Candidate:
    name: str
    aliases: list[str]                                   # strong matches, weight 1.0
    negative: list[str] = field(default_factory=list)    # phrases to blank out before matching
    proxies: dict[str, float] = field(default_factory=dict)  # alias -> weight (< 1)

    def __post_init__(self):
        self._pos = [_pattern(a) for a in self.aliases]
        self._neg = [_pattern(a) for a in self.negative]
        self._prox = [(_pattern(a), w) for a, w in self.proxies.items()]

    def match(self, text: str, proxies: bool = True) -> float:
        """Return match strength in [0, 1] for already-normalised text."""
        for p in self._neg:
            text = p.sub(" ", text)
        if any(p.search(text) for p in self._pos):
            return 1.0
        if not proxies:
            return 0.0
        return max((w for p, w in self._prox if p.search(text)), default=0.0)


DEFAULT_CANDIDATES = [
    Candidate("Marine Le Pen", ["marine le pen", "le pen", "mlp"],
              negative=["jean marie le pen", "marion marechal le pen"],
              proxies={"bardella": 0.5, "rassemblement national": 0.3}),
    Candidate("Jean-Luc Mélenchon", ["melenchon", "jlm"], proxies={"france insoumise": 0.3, "lfi": 0.3}),
    Candidate("Édouard Philippe", ["edouard philippe"], proxies={"horizons": 0.2}),
    Candidate("Gabriel Attal", ["attal"]),
    Candidate("Bruno Retailleau", ["retailleau"]),
    Candidate("Raphaël Glucksmann", ["glucksmann"], proxies={"place publique": 0.3}),
    Candidate("Éric Zemmour", ["zemmour"], proxies={"reconquete": 0.3}),
    Candidate("Dominique de Villepin", ["villepin"]),
    Candidate("Xavier Bertrand", ["xavier bertrand"]),
    Candidate("Fabien Roussel", ["fabien roussel"]),
    Candidate("Marine Tondelier", ["tondelier"]),
    Candidate("David Lisnard", ["lisnard"]),
    Candidate("Nicolas Dupont-Aignan", ["dupont aignan", "nda"]),
    Candidate("Teddy Riner", ["teddy riner"]),
]


# --------------------------------------------------------------------------- config

@dataclass
class RankerConfig:
    field_weights: dict = field(default_factory=lambda: {"title": 3.0, "tags": 0.0, "description": 1.0})
    # tags default to 0: news channels stuff them for SEO (a sports clip tagged "jean luc melenchon")
    description_chars: int = 600       # only the head: channel boilerplate / link lists live below
    half_life_days: float = 14.0       # recency decay
    view_saturation_days: float = 3.0  # tau in views_final ≈ views / (1 - exp(-age/tau))
    reach_exponent: float = 0.35       # reach = views ** k. log() is too flat (5k views ≈ 0.6× 900k);
                                       # k=1 lets one viral clip dominate. 0.3–0.5 is a sane range.
    outperf_beta: float = 0.5          # weight of channel-relative over-performance
    outperf_clip: tuple = (0.25, 4.0)
    engagement_gamma: float = 0.3      # weight of engagement quality
    engagement_clip: tuple = (0.5, 2.0)
    channel_damping: float = 0.75      # channel weight = n_videos ** -damping (1.0 = every channel equal total)
    split_attention: bool = True       # share a multi-candidate video's attention
    description_only_share: float = 0.3  # attention passed on when only the description names a candidate
    reach_field: str = "viewCount"     # statistics key used as reach; a backtest can use a time-correct count
    dedup_window_days: float = 3.0
    n_bootstrap: int = 500
    seed: int = 0


# --------------------------------------------------------------------------- core

def _parse_time(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _num(stats: dict, key: str) -> float:
    try:
        return float(stats.get(key, 0) or 0)
    except (TypeError, ValueError):
        return 0.0


class CandidateRanker:
    def __init__(self, candidates=None, config: RankerConfig | None = None):
        self.candidates = candidates or DEFAULT_CANDIDATES
        self.cfg = config or RankerConfig()

    # ---- step 1-3: who does each video talk about, and how strongly
    def attribution(self, snippet: dict) -> dict[str, float]:
        fw = self.cfg.field_weights
        fields = {
            "title": normalize(snippet.get("title", "")),
            "tags": normalize(" | ".join(snippet.get("tags", []) or [])),
            "description": normalize((snippet.get("description", "") or "")[: self.cfg.description_chars]),
        }
        # The title says who a video is about. Descriptions often name other politicians in passing
        # (recaps, guest lists, related links), so they only count when the title names no candidate,
        # and party/proxy names (Bardella, LFI...) only count in the title and tags.
        strength, raw = {}, {}
        for c in self.candidates:
            m = c.match(fields["title"])
            s = fw["title"] * m
            if fw["tags"]:
                mt = c.match(fields["tags"])
                m, s = max(m, mt), s + fw["tags"] * mt
            if s > 0:
                strength[c.name], raw[c.name] = m, s
        factor = 1.0
        if not raw:
            for c in self.candidates:
                m = c.match(fields["description"], proxies=False)
                if m > 0:
                    strength[c.name], raw[c.name] = m, fw["description"] * m
            factor = self.cfg.description_only_share
        if not raw:
            return {}
        # A video gives away at most its strongest match's strength: a title naming only "Bardella"
        # (proxy 0.5) passes half its attention to Le Pen, not all of it.
        total = max(strength.values()) * factor
        if self.cfg.split_attention:
            norm = sum(raw.values())
            return {k: total * v / norm for k, v in raw.items()}
        return {k: strength[k] * factor for k in raw}

    # ---- step 6
    def dedup(self, videos: list[dict]) -> list[dict]:
        """Drop near-duplicates (same title within dedup_window_days), keeping the copy with the most
        reach. Reach is `cfg.reach_field`, never viewCount unless that is the reach field: in a backtest
        today's view counts include post-cutoff traffic (#14). Ties go to the earliest upload, then id."""
        best: dict[str, dict] = {}
        out = []
        reach = self.cfg.reach_field
        for v in sorted(videos, key=lambda v: (-_num(v.get("statistics", {}), reach),
                                               v["snippet"]["publishedAt"], str(v.get("id")))):
            key = re.sub(r"[^a-z0-9 ]", "", normalize(v["snippet"].get("title", "")))[:80]
            t = _parse_time(v["snippet"]["publishedAt"])
            prev = best.get(key)
            if prev and abs((_parse_time(prev["snippet"]["publishedAt"]) - t).days) <= self.cfg.dedup_window_days:
                continue
            best[key] = v
            out.append(v)
        return out

    # ---- step 4-5: per-video weight
    def video_table(self, videos: list[dict], now: datetime | None = None) -> list[dict]:
        cfg = self.cfg
        now = now or datetime.now(timezone.utc)
        rows = []
        for v in self.dedup(videos):
            attr = self.attribution(v["snippet"])
            if not attr:
                continue
            st = v.get("statistics", {})
            views = _num(st, cfg.reach_field)
            age = max((now - _parse_time(v["snippet"]["publishedAt"])).total_seconds() / 86400, 0.05)
            mature = views / (1 - math.exp(-age / cfg.view_saturation_days))
            eng = (_num(st, "likeCount") + 2 * _num(st, "commentCount")) / max(views, 1.0)
            rows.append(dict(id=v.get("id"), channel=v["snippet"].get("channelTitle", "?"), attr=attr,
                             age=age, log_reach=math.log1p(mature), eng=eng,
                             title=v["snippet"].get("title", ""), views=views,
                             published=v["snippet"]["publishedAt"]))

        # channel baselines (robust: medians)
        by_ch = defaultdict(list)
        for r in rows:
            by_ch[r["channel"]].append(r)
        for ch, rs in by_ch.items():
            med_reach = float(np.median([r["log_reach"] for r in rs]))
            med_eng = float(np.median([r["eng"] for r in rs])) or 1e-9
            ch_w = len(rs) ** -cfg.channel_damping
            for r in rs:
                outperf = np.clip(math.exp(r["log_reach"] - med_reach), *cfg.outperf_clip) ** cfg.outperf_beta
                engq = np.clip(r["eng"] / med_eng, *cfg.engagement_clip) ** cfg.engagement_gamma
                recency = 0.5 ** (r["age"] / cfg.half_life_days)
                reach = math.expm1(r["log_reach"]) ** cfg.reach_exponent
                r["recency"] = recency
                r["weight"] = reach * outperf * engq * recency * ch_w
        return rows

    # ---- aggregate
    def scores(self, rows: list[dict]) -> dict[str, float]:
        s = defaultdict(float)
        for r in rows:
            for name, a in r["attr"].items():
                s[name] += a * r["weight"]
        return dict(s)

    def rank(self, videos: list[dict], now: datetime | None = None, rows: list[dict] | None = None) -> list[dict]:
        rows = rows if rows is not None else self.video_table(videos, now)
        if not rows:
            return []
        base = self.scores(rows)
        names = sorted(base, key=base.get, reverse=True)
        rng = np.random.default_rng(self.cfg.seed)
        boot = np.zeros((self.cfg.n_bootstrap, len(names)))
        for b in range(self.cfg.n_bootstrap):
            sample = [rows[i] for i in rng.integers(0, len(rows), len(rows))]
            sc = self.scores(sample)
            vec = np.array([sc.get(n, 0.0) for n in names])
            boot[b] = vec / vec.sum() if vec.sum() else vec
        ranks = (-boot).argsort(axis=1).argsort(axis=1) + 1
        total = sum(base.values())
        out = []
        for j, n in enumerate(names):
            out.append(dict(candidate=n, score=base[n], share=base[n] / total if total > 0 else 0.0,
                            ci90=(float(np.percentile(boot[:, j], 5)), float(np.percentile(boot[:, j], 95))),
                            p_top1=float((ranks[:, j] == 1).mean()),
                            median_rank=int(np.median(ranks[:, j])),
                            n_videos=sum(1 for r in rows if n in r["attr"])))
        return out


# --------------------------------------------------------------------------- poll calibration

def _power_shares(scores: np.ndarray, alpha: float) -> np.ndarray:
    x = np.power(np.maximum(scores, 1e-12), alpha)
    return x / x.sum()


def _spearman(a, b) -> float:
    ra, rb = np.argsort(np.argsort(a)), np.argsort(np.argsort(b))
    return float(np.corrcoef(ra, rb)[0, 1])


def _kendall(a, b) -> float:
    n, s = len(a), 0
    for i in range(n):
        for j in range(i + 1, n):
            s += np.sign(a[i] - a[j]) * np.sign(b[i] - b[j])
    return float(s / (n * (n - 1) / 2))


MIN_CALIBRATION_OVERLAP = 3     # candidates shared by the ranking and the poll that calibrate() needs


def calibrate(ranking: list[dict], polls: dict[str, float], alphas=np.linspace(0.2, 3.0, 57)) -> dict:
    """
    polls: {candidate: percent} from one poll, or an average of recent polls (recommended).
    Only candidates present in both are used; poll shares are renormalised over that set,
    so the comparison is "share among these candidates".
    """
    common = [r["candidate"] for r in ranking if r["candidate"] in polls]
    if len(common) < MIN_CALIBRATION_OVERLAP:
        raise ValueError(f"need >= {MIN_CALIBRATION_OVERLAP} candidates in common with the poll")
    sc = np.array([next(r["score"] for r in ranking if r["candidate"] == c) for c in common])
    pl = np.array([polls[c] for c in common], dtype=float)
    pl = pl / pl.sum() * 100

    def mae(pred, truth):
        return float(np.mean(np.abs(pred - truth)))

    def fit(idx):
        return min(alphas, key=lambda a: mae(_power_shares(sc, a)[idx] * 100, pl[idx]))

    alpha = fit(np.arange(len(common)))
    pred = _power_shares(sc, alpha) * 100

    # leave-one-out: fit alpha without candidate i, predict candidate i
    loo = []
    for i in range(len(common)):
        idx = np.array([j for j in range(len(common)) if j != i])
        loo.append(abs(_power_shares(sc, fit(idx))[i] * 100 - pl[i]))

    baselines = {
        "uniform": mae(np.full(len(common), 100 / len(common)), pl),
        "raw_share(alpha=1)": mae(_power_shares(sc, 1.0) * 100, pl),
    }
    return dict(
        alpha=float(alpha),
        mae_points=mae(pred, pl),
        loo_mae_points=float(np.mean(loo)),
        spearman=_spearman(sc, pl),
        kendall_tau=_kendall(sc, pl),
        baselines_mae=baselines,
        table=[dict(candidate=c, predicted=float(p), poll=float(t), error=float(p - t))
               for c, p, t in sorted(zip(common, pred, pl), key=lambda x: -x[2])],
    )


def print_report(ranking, calib=None):
    print(f"{'#':>2} {'candidate':<24} {'share':>6} {'90% CI':>15} {'P(#1)':>6} {'videos':>6}")
    for i, r in enumerate(ranking, 1):
        lo, hi = r["ci90"]
        print(f"{i:>2} {r['candidate']:<24} {r['share']*100:5.1f}% [{lo*100:5.1f},{hi*100:5.1f}] "
              f"{r['p_top1']:6.2f} {r['n_videos']:>6}")
    if calib:
        print(f"\nalpha={calib['alpha']:.2f}  MAE={calib['mae_points']:.2f} pts  "
              f"LOO-MAE={calib['loo_mae_points']:.2f} pts  spearman={calib['spearman']:.2f}  "
              f"kendall={calib['kendall_tau']:.2f}")
        print("baselines MAE:", {k: round(v, 2) for k, v in calib["baselines_mae"].items()})
        for row in calib["table"]:
            print(f"   {row['candidate']:<24} pred {row['predicted']:5.1f}  poll {row['poll']:5.1f}  "
                  f"err {row['error']:+5.1f}")
