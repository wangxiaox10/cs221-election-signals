"""
stance.py — support vs opposition towards candidates in YouTube comments.

Attention isn't support: a video about a candidate can draw mostly hostile comments. Plain
sentiment is the wrong measure too (a positive comment can praise the journalist attacking the
candidate), so this measures *target-dependent stance*: does the comment support, oppose or say
nothing about a named candidate?

Pipeline
  1. fetch     top-level comments of the videos that name a candidate (commentThreads.list,
               1 quota unit per 100 comments, page cap per video)
  2. target    the candidates the comment names; otherwise the video's main candidate
               (skipped when a debate splits attention and the comment names nobody)
  3. classify  pluggable: "lexicon" (French cue words with negation, offline, a weak floor) or
               "nli" (zero-shot multilingual NLI via `transformers`, optional dependency)
  4. aggregate per candidate over unique commenters (one stance per author per candidate),
               with a Wilson interval on the support share
  5. evaluate  export a sample to label by hand, then report accuracy / macro-F1 per backend

Usage
    python stance.py fetch --videos videos.json --out comments.json          # needs YOUTUBE_API_KEY
    python stance.py fetch --videos v.json --candidates 2022 --before 2022-04-08T22:00:00Z --out c.json
    python stance.py classify --videos v.json --comments c.json --candidates 2022 --out s.json
    python stance.py classify --videos videos.json --comments comments.json --out stance.json
    python stance.py export-sample --videos videos.json --comments comments.json --n 300 --out label_me.csv
    python stance.py evaluate --labels label_me.csv --backend lexicon
    python run_ranker.py --load videos.json --stance stance.json --html dashboard.html

Caveats: commenters are not a representative sample of voters; brigading, bots and sarcasm are
common; channels moderate differently. Use stance as one more input, not as a vote estimate.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import random
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime

from candidate_ranker import CandidateRanker, normalize

LABELS = ("support", "oppose", "neutral")


# --------------------------------------------------------------------------- fetch (network)

def api_error_reasons(error) -> set[str]:
    """YouTube API error reasons ("commentsDisabled", "quotaExceeded", ...) from an HTTPError body."""
    try:
        body = json.loads(error.read().decode("utf-8") or "{}")
    except (AttributeError, ValueError, UnicodeDecodeError):
        return set()
    return {e.get("reason", "") for e in body.get("error", {}).get("errors", [])} - {""}


def _parse_ts(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def fetch_comments(video_ids: list[str], max_pages: int = 3, order: str = "relevance",
                   disabled: list | None = None, before: datetime | None = None,
                   incomplete: list | None = None, edited: list | None = None,
                   after: datetime | None = None) -> list[dict]:
    """Top-level comments of each video. A video with comments disabled (API reason
    "commentsDisabled") is skipped and appended to `disabled`; any other API failure
    (quotaExceeded, forbidden, ...) is raised rather than read as "no comments".

    With `before` (a timezone-aware cutoff), for backtests and dated snapshots (#16): only comments
    published strictly before it are returned, and ordering is forced to "time", because "relevance"
    ranks by today's likes and replies, so which comments fit in the page cap would itself use
    post-cutoff information. Comments are paged newest first, so a video whose walk hits `max_pages`
    may be missing pre-cutoff comments: it is appended to `incomplete`.

    The API returns a comment's *current* text, so a comment posted before the cutoff but edited at or
    after it (`updatedAt >= before`) carries post-cutoff text. Those are dropped and appended to
    `edited` as {"videoId", "commentId", "publishedAt", "updatedAt"} so the exclusions can be reported.

    With `after` (timezone-aware, for weekly collection, #32): only comments published at or after it
    are returned, ordering is forced to "time", and a video's walk stops at the first page that reaches
    older comments. A video is then `incomplete` only if `max_pages` ran out before reaching `after`.
    """
    from urllib.error import HTTPError
    from run_ranker import get
    for bound, name in ((before, "before"), (after, "after")):
        if bound is not None:
            if bound.tzinfo is None:
                raise ValueError(f"{name} must be timezone-aware")
            order = "time"
    out = []
    for vid in video_ids:
        token, pages, reached = None, 0, False
        while True:
            if pages >= max_pages:
                if incomplete is not None:
                    incomplete.append(vid)
                break
            try:
                page = get("commentThreads", part="snippet", videoId=vid, maxResults=100, order=order,
                           textFormat="plainText", **({"pageToken": token} if token else {}))
            except HTTPError as e:
                reasons = api_error_reasons(e)
                if "commentsDisabled" in reasons:
                    if disabled is not None:
                        disabled.append(vid)
                    break
                raise RuntimeError(f"commentThreads for {vid}: HTTP {e.code} {', '.join(sorted(reasons))}".rstrip()) from e
            pages += 1
            for th in page.get("items", []):
                c = th["snippet"]["topLevelComment"]["snippet"]
                if after is not None:
                    if not c.get("publishedAt"):
                        continue                               # undated: can't place it in a week
                    if _parse_ts(c["publishedAt"]) < after:
                        reached = True                         # newest first: the rest is older still
                        continue
                if before is not None:
                    if not (c.get("publishedAt") and _parse_ts(c["publishedAt"]) < before):
                        continue
                    updated = c.get("updatedAt") or c["publishedAt"]
                    if _parse_ts(updated) >= before:            # text edited after the cutoff
                        if edited is not None:
                            edited.append({"videoId": vid, "commentId": th["id"],
                                           "publishedAt": c["publishedAt"], "updatedAt": updated})
                        continue
                out.append({"videoId": vid, "commentId": th["id"], "text": c.get("textOriginal") or c.get("textDisplay", ""),
                            "author": (c.get("authorChannelId") or {}).get("value") or c.get("authorDisplayName", ""),
                            "publishedAt": c.get("publishedAt"), "updatedAt": c.get("updatedAt"),
                            "likeCount": c.get("likeCount", 0)})
            token = page.get("nextPageToken")
            if not token or reached:
                break
    return out


# --------------------------------------------------------------------------- targeting

def targets(comment_text: str, video_attr: dict[str, float], ranker: CandidateRanker,
            main_share: float = 0.5) -> list[str]:
    """Candidates the comment is about: those it names, else the video's main candidate (only when
    one candidate leads the video's attribution outright and holds at least `main_share` of it)."""
    text = normalize(comment_text)
    named = [c.name for c in ranker.candidates if c.match(text, proxies=False) > 0]
    if named:
        return named
    if not video_attr:
        return []
    ranked = sorted(video_attr.items(), key=lambda kv: -kv[1])
    (top, share), runner_up = ranked[0], (ranked[1][1] if len(ranked) > 1 else 0.0)
    total = sum(video_attr.values()) or 1
    # fall back only to a unique leading candidate: an evenly split debate gives no target
    return [top] if share > runner_up and share / total >= main_share else []


# --------------------------------------------------------------------------- classifiers

def _cues(words):
    return [re.compile(r"(?<![a-z0-9])" + re.escape(normalize(w)) + r"(?![a-z0-9])") for w in words]


class LexiconClassifier:
    """French cue words with simple negation. Transparent and offline, but weak: treat it as a floor
    and a test double, and check it against hand labels before trusting it.

    Target-aware: when a comment names several candidates, only the clauses about the requested
    candidate are scored. A clause that names nobody continues the previous clause's subject
    ("Mélenchon est un menteur et un danger"); clauses before any name, or naming several
    candidates at once, are ambiguous and count for nobody.
    """
    name = "lexicon"

    def __init__(self, candidates=None):
        self.candidates = candidates if candidates is not None else CandidateRanker().candidates
        self.by_name = {c.name: c for c in self.candidates}
    SUPPORT = _cues(["bravo", "merci", "soutien", "je soutiens", "je vote pour", "je voterai pour", "voter pour",
                     "allez", "courage", "le seul", "la seule", "enfin quelqu un", "excellent", "excellente",
                     "brillant", "brillante", "j adore", "vive", "on est avec",
                     "competent", "competente", "sincere", "convaincu", "convaincue", "go", "top"])
    OPPOSE = _cues(["jamais", "honte", "honteux", "menteur", "menteuse", "mensonge", "dehors", "degage", "nul",
                    "nulle", "catastrophe", "danger", "dangereux", "dangereuse", "ridicule", "escroc", "demission",
                    "pathetique", "clown", "pire", "voter contre", "tout sauf", "incompetent", "incompetente",
                    "hypocrite", "minable", "facho", "imposteur", "lamentable", "arnaque", "corrompu", "corrompue",
                    "voterai pas pour", "voterais pas pour", "votez pas pour", "voterai jamais", "plus jamais"])
    EMOJI_SUPPORT = ("👏", "💪", "❤", "🔥", "✊", "🇫🇷")
    EMOJI_OPPOSE = ("👎", "🤡", "🤮", "💩", "🤥")
    NEGATION = re.compile(r"(?<![a-z])(ne|n|pas|aucun|aucune)(?![a-z])")
    CLAUSE = re.compile(r"[,.;:!?]| mais | et ")

    def _hits(self, text: str, cues) -> tuple[int, int]:
        """(plain hits, negated hits): a cue preceded by a negation in the same clause (within
        25 characters) counts as negated. Cues that already contain a negation are never flipped."""
        plain = neg = 0
        for p in cues:
            if "pas" in p.pattern or "jamais" in p.pattern:
                plain += len(p.findall(text))
                continue
            for m in p.finditer(text):
                window = text[max(0, m.start() - 25):m.start()]
                clause = self.CLAUSE.split(window)[-1]
                if self.NEGATION.search(clause):
                    neg += 1
                else:
                    plain += 1
        return plain, neg

    SPLIT = re.compile(r"[,.;:!?]+| mais | et ")

    def segments(self, text: str, target: str) -> list[str]:
        """The normalised parts of `text` attributable to `target`."""
        t = normalize(text)
        if target not in self.by_name:
            return [t]
        clauses = [c for c in self.SPLIT.split(t) if c.strip()]
        named = [[c.name for c in self.candidates if c.match(cl, proxies=False) > 0] for cl in clauses]
        if len({n for ns in named for n in ns}) <= 1:
            return [t]                       # one candidate (or none) named: the whole comment is about it
        out, subject = [], None
        for clause, names in zip(clauses, named):
            if names:
                subject = names
            if subject == [target]:
                out.append(clause)
        return out

    def classify(self, text: str, target: str) -> tuple[str, float]:
        parts = self.segments(text, target)
        if not parts:
            return "neutral", 0.0
        t = " , ".join(parts)               # keep clause boundaries for the negation window
        sp, sn = self._hits(t, self.SUPPORT)
        op, on = self._hits(t, self.OPPOSE)
        s = sp + on + sum(t.count(e) for e in self.EMOJI_SUPPORT)         # "pas nul" leans support
        o = op + sn + sum(t.count(e) for e in self.EMOJI_OPPOSE)          # "je ne voterai pas pour" opposes
        if s == o:
            return "neutral", 0.0
        label = "support" if s > o else "oppose"
        return label, abs(s - o) / (s + o)


class NLIClassifier:
    """Zero-shot stance with a multilingual NLI model (needs `pip install transformers torch`)."""
    name = "nli"
    TEMPLATES = {"support": "Ce commentaire soutient {t}.", "oppose": "Ce commentaire critique {t}.",
                 "neutral": "Ce commentaire ne prend pas position sur {t}."}

    def __init__(self, model: str = "MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7",
                 min_margin: float = 0.15):
        from transformers import pipeline   # optional dependency, imported lazily
        self.pipe = pipeline("zero-shot-classification", model=model)
        self.min_margin = min_margin

    def classify(self, text: str, target: str) -> tuple[str, float]:
        hyps = {k: v.format(t=target) for k, v in self.TEMPLATES.items()}
        res = self.pipe(text[:1000], candidate_labels=list(hyps.values()), hypothesis_template="{}", multi_label=False)
        scores = dict(zip(res["labels"], res["scores"]))
        ranked = sorted(((scores[h], k) for k, h in hyps.items()), reverse=True)
        (s1, k1), (s2, _) = ranked[0], ranked[1]
        return (k1, s1) if s1 - s2 >= self.min_margin else ("neutral", s1)


def get_classifier(name: str, candidates=None, **kw):
    """`candidates` is the roster the lexicon uses to split clauses by target; NLI doesn't need it."""
    if name == "lexicon":
        return LexiconClassifier(candidates, **kw)
    return {"nli": NLIClassifier}[name](**kw)


# --------------------------------------------------------------------------- candidate rosters

def roster(name: str):
    """Candidate list by election: "2027" (live, candidate_ranker.DEFAULT_CANDIDATES) or "2022"
    (backtest_2022.CANDIDATES_2022). Historical stance must use the historical roster end to end:
    with the live list, a video about a 2022-only candidate (Pécresse) is skipped at fetch time and
    its comments get no target."""
    if name == "2027":
        from candidate_ranker import DEFAULT_CANDIDATES
        return DEFAULT_CANDIDATES
    if name == "2022":
        from backtest_2022 import CANDIDATES_2022
        return CANDIDATES_2022
    raise ValueError(f"unknown roster {name!r}; choose from {', '.join(ROSTERS)}")


ROSTERS = ("2027", "2022")


# --------------------------------------------------------------------------- aggregation

def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 1.0
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def label_comments(videos: list[dict], comments: list[dict], classifier, ranker: CandidateRanker | None = None):
    """Yield (comment, target, label, confidence) for every comment that has a target."""
    ranker = ranker or CandidateRanker()
    attr = {v["id"]: ranker.attribution(v["snippet"]) for v in videos}
    for c in comments:
        for t in targets(c["text"], attr.get(c["videoId"], {}), ranker):
            label, conf = classifier.classify(c["text"], t)
            yield c, t, label, conf


def aggregate(labelled) -> dict:
    """One stance per (author, candidate): the majority of their comments, ties → neutral."""
    per_author = defaultdict(Counter)
    n_comments = Counter()
    for c, t, label, _ in labelled:
        per_author[(c["author"], t)][label] += 1
        n_comments[t] += 1
    counts = defaultdict(Counter)
    for (author, t), cnt in per_author.items():
        top = cnt.most_common()
        stance = top[0][0] if len(top) == 1 or top[0][1] > top[1][1] else "neutral"
        counts[t][stance] += 1
    out = {}
    for t, cnt in counts.items():
        s, o, n = cnt["support"], cnt["oppose"], cnt["neutral"]
        total = s + o + n
        lo, hi = wilson(s, s + o)
        out[t] = {"authors": total, "comments": n_comments[t], "support": s, "oppose": o, "neutral": n,
                  "support_share": s / (s + o) if s + o else None, "support_share_ci95": [lo, hi],
                  "net_support": (s - o) / total if total else 0.0}
    return dict(sorted(out.items(), key=lambda kv: -kv[1]["authors"]))


def label_records(labelled) -> list[dict]:
    """Per-(comment, target) labels as plain records, so they can be saved once and re-aggregated per
    lookback window without classifying again (#24)."""
    return [{"videoId": c["videoId"], "author": c["author"], "publishedAt": c.get("publishedAt"),
             "target": t, "label": label} for c, t, label, _ in labelled]


def aggregate_labels(records: list[dict], video_ids=None) -> dict:
    """aggregate() over saved label records, optionally only those on `video_ids`."""
    keep = video_ids if video_ids is None else set(video_ids)
    return aggregate(({"author": r["author"]}, r["target"], r["label"], None)
                     for r in records if keep is None or r["videoId"] in keep)


def support_ranking(candidates: dict, attention_order: list[str] | None = None, min_expressed: int = 30) -> list[dict]:
    """Rank candidates by commenter support, support / (support + oppose) over unique commenters.

    Only candidates with at least `min_expressed` (>= 1) commenters who took a side get a support rank;
    sparser samples are listed but flagged ("sparse": 1 to min_expressed - 1, "none": 0), so a
    single supportive comment can't read as strong evidence. Ranked rows are ordered by support
    share, ties broken by the lower bound of the 95 % Wilson interval. `attention_order` (the
    attention ranking, best first) adds each candidate's attention rank for comparison.
    """
    if isinstance(min_expressed, bool) or not isinstance(min_expressed, int) or min_expressed < 1:
        raise ValueError(f"min_expressed must be an integer of at least 1, got {min_expressed!r}")
    att = {n: i + 1 for i, n in enumerate(attention_order or [])}
    rows = []
    for name, r in candidates.items():
        expressed = r["support"] + r["oppose"]
        lo, hi = wilson(r["support"], expressed)
        rows.append({"candidate": name, "support": r["support"], "oppose": r["oppose"], "neutral": r["neutral"],
                     "authors": r["authors"], "expressed": expressed,
                     "support_share": r["support"] / expressed if expressed else None, "ci95": [lo, hi],
                     "sample": "none" if expressed == 0 else ("ok" if expressed >= min_expressed else "sparse"),
                     "attention_rank": att.get(name), "support_rank": None})
    ranked = sorted((r for r in rows if r["sample"] == "ok"), key=lambda r: (-r["support_share"], -r["ci95"][0]))
    for i, r in enumerate(ranked, 1):
        r["support_rank"] = i
    rest = sorted((r for r in rows if r["sample"] != "ok"),
                  key=lambda r: (r["sample"] == "none", -r["expressed"], r["attention_rank"] or 10 ** 6))
    return ranked + rest


# --------------------------------------------------------------------------- labelling & evaluation

def export_sample(videos, comments, n: int, path: str, seed: int = 0, ranker=None):
    ranker = ranker or CandidateRanker()
    attr = {v["id"]: ranker.attribution(v["snippet"]) for v in videos}
    title = {v["id"]: v["snippet"].get("title", "") for v in videos}
    rows = [(c, t) for c in comments for t in targets(c["text"], attr.get(c["videoId"], {}), ranker)]
    random.Random(seed).shuffle(rows)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["comment_id", "video_title", "target", "text", "label"])
        for c, t in rows[:n]:
            w.writerow([c["commentId"], title.get(c["videoId"], ""), t, c["text"], ""])
    return min(n, len(rows))


def evaluate_labels(path: str, classifier) -> dict:
    gold, pred = [], []
    with open(path, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            g = normalize(row.get("label", ""))
            if g not in LABELS:
                continue
            gold.append(g)
            pred.append(classifier.classify(row["text"], row["target"])[0])
    if not gold:
        raise ValueError(f"no rows labelled support / oppose / neutral in {path}")
    f1s = {}
    for lab in LABELS:
        tp = sum(g == p == lab for g, p in zip(gold, pred))
        fp = sum(p == lab and g != lab for g, p in zip(gold, pred))
        fn = sum(g == lab and p != lab for g, p in zip(gold, pred))
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        f1s[lab] = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    confusion = {g: dict(Counter(p for gg, p in zip(gold, pred) if gg == g)) for g in LABELS}
    return {"n": len(gold), "accuracy": sum(g == p for g, p in zip(gold, pred)) / len(gold),
            "macro_f1": sum(f1s.values()) / 3, "f1": f1s, "confusion": confusion,
            "majority_baseline": Counter(gold).most_common(1)[0][1] / len(gold)}


# --------------------------------------------------------------------------- CLI

def _load(path):
    data = json.load(open(path, encoding="utf-8"))
    return data["videos"] if isinstance(data, dict) and "videos" in data else data


def load_comments(path):
    """A comments file: a plain list (live fetch) or {"before", "incomplete_videos", "comments"} (--before)."""
    data = json.load(open(path, encoding="utf-8"))
    return data["comments"] if isinstance(data, dict) and "comments" in data else data


def _cutoff(value: str) -> datetime:
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise argparse.ArgumentTypeError("--before needs a timezone, e.g. 2022-04-08T22:00:00Z")
    return t


def main(argv=None):
    ap = argparse.ArgumentParser(description="Comment stance towards candidates")
    sub = ap.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--candidates", choices=ROSTERS, default="2027",
                        help="candidate roster for attribution and targets (default 2027; use 2022 for the backtest)")
    f = sub.add_parser("fetch", parents=[common]); f.add_argument("--videos", required=True); f.add_argument("--out", default="comments.json")
    f.add_argument("--max-pages", type=int, default=3, help="per video, 100 comments per page")
    f.add_argument("--before", type=_cutoff, metavar="ISO_TIME",
                   help="keep only comments published before this time (timezone required); pages "
                        "newest first and flags videos whose walk hit --max-pages before reaching it")
    c = sub.add_parser("classify", parents=[common]); c.add_argument("--videos", required=True); c.add_argument("--comments", required=True)
    c.add_argument("--backend", default="lexicon", choices=("lexicon", "nli")); c.add_argument("--out", default="stance.json")
    c.add_argument("--labels-out", help="also save per-comment labels, for per-window aggregation on the dashboard")
    e = sub.add_parser("export-sample", parents=[common]); e.add_argument("--videos", required=True); e.add_argument("--comments", required=True)
    e.add_argument("--n", type=int, default=300); e.add_argument("--out", default="label_me.csv")
    v = sub.add_parser("evaluate", parents=[common]); v.add_argument("--labels", required=True)
    v.add_argument("--backend", default="lexicon", choices=("lexicon", "nli"))
    args = ap.parse_args(argv)
    candidates = roster(args.candidates)
    ranker = CandidateRanker(candidates)

    if args.cmd == "fetch":
        import os
        if "YOUTUBE_API_KEY" not in os.environ:
            sys.exit("set YOUTUBE_API_KEY first")
        ids = [x["id"] for x in _load(args.videos) if ranker.attribution(x["snippet"])]
        disabled: list[str] = []
        incomplete: list[str] = []
        edited: list[dict] = []
        comments = fetch_comments(ids, args.max_pages, disabled=disabled, before=args.before,
                                  incomplete=incomplete, edited=edited)
        payload = comments if args.before is None else {
            "before": args.before.isoformat(), "max_pages": args.max_pages, "candidates": args.candidates,
            "incomplete_videos": incomplete, "edited_after_cutoff": edited, "comments": comments}
        json.dump(payload, open(args.out, "w", encoding="utf-8"), ensure_ascii=False)
        print(f"{len(comments)} comments from {len(ids)} videos → {args.out}"
              f"{f' ({len(disabled)} with comments disabled)' if disabled else ''}"
              f"{f'; {len(incomplete)} videos hit --max-pages before reaching the cutoff' if args.before and incomplete else ''}"
              f"{f'; {len(edited)} pre-cutoff comments dropped because they were edited after it' if edited else ''}",
              file=sys.stderr)
    elif args.cmd == "classify":
        clf = get_classifier(args.backend, candidates=candidates)
        records = label_records(label_comments(_load(args.videos), load_comments(args.comments), clf, ranker))
        result = aggregate_labels(records)
        if args.labels_out:
            json.dump({"_backend": clf.name, "_candidates": args.candidates, "labels": records},
                      open(args.labels_out, "w", encoding="utf-8"), ensure_ascii=False)
        json.dump({"_backend": clf.name, "_candidates": args.candidates, "candidates": result}, open(args.out, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=2)
        print(f"{'candidate':<26} {'authors':>7} {'support':>8} {'oppose':>7} {'support share (95% CI)':>24}")
        for name, r in result.items():
            ss = "—" if r["support_share"] is None else (
                f"{r['support_share']*100:4.0f} % [{r['support_share_ci95'][0]*100:.0f}–{r['support_share_ci95'][1]*100:.0f}]")
            print(f"{name:<26} {r['authors']:7} {r['support']:8} {r['oppose']:7} {ss:>24}")
    elif args.cmd == "export-sample":
        n = export_sample(_load(args.videos), load_comments(args.comments), args.n, args.out, ranker=ranker)
        print(f"{n} rows → {args.out}; fill the label column with support / oppose / neutral", file=sys.stderr)
    else:
        r = evaluate_labels(args.labels, get_classifier(args.backend, candidates=candidates))
        print(json.dumps(r, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
