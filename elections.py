"""
elections.py — registry of the elections the backtest learns from (#19), at the level of political blocs.

Why blocs: the candidates differ between elections (and a 2024 legislative first round has no national
candidates at all), so per-candidate models can't be trained on one election and applied to another.
Every candidate, list or nuance maps to a *fine* bloc, and every fine bloc to a *coarse* bloc. The
2024 legislative results only resolve the coarse level for the left (the Union de la gauche / NFP ran
LFI, PS, greens and PCF together), so cross-election comparisons use `level="coarse"`.

    fine bloc      coarse bloc
    far_left   ┐
    lfi        │
    left       ├─ left           PS, PCF, PS–Place publique, Taubira, Montebourg
    greens     │
    left_union ┘                 NFP / UG (2024 legislative)
    centre     ── centre         Macron's camp (LREM, Renaissance, Ensemble), Horizons
    right      ── right          LR and allies (UDI in 2022)
    rn         ┐
    reconquete ├─ far_right      Reconquête, Poisson (PCD, joined Zemmour in 2022)
    far_right_union ┘            UXD (Ciotti's LR allied with the RN, 2024 legislative)
    sovereignist ┐
    other        ┴─ other        DLF, UPR, Les Patriotes; Lassalle, Cheminade, animalists, unlisted remainder

Placing a politician in a bloc is a modelling choice, not a statement about them; the debatable ones
are marked "choice:" below. Change them here, nowhere else.

Results are % of votes cast (suffrages exprimés), France entière, from the ministry of the Interior or
the Conseil constitutionnel, with the source next to each election. Where only the main lists or
nuances could be verified, the remainder is recorded as "_other" (bloc other) and the election is
flagged `results_complete=False`, so nobody mistakes the remainder for a real bloc.

    python elections.py check          # sums, bloc coverage, cutoffs
    python elections.py blocs pres2022 # official result per bloc
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timezone

from candidate_ranker import normalize

FINE_TO_COARSE = {
    "far_left": "left", "lfi": "left", "left": "left", "greens": "left", "left_union": "left",
    "centre": "centre",
    "right": "right",
    "rn": "far_right", "reconquete": "far_right", "far_right_union": "far_right",
    "sovereignist": "other", "other": "other",
}
COARSE = ("left", "centre", "right", "far_right", "other")
FINE = tuple(FINE_TO_COARSE)
LEVELS = ("fine", "coarse")


def to_level(bloc: str, level: str = "fine") -> str:
    if bloc not in FINE_TO_COARSE:
        raise ValueError(f"unknown bloc {bloc!r}")
    if level not in LEVELS:
        raise ValueError(f"level must be one of {LEVELS}")
    return bloc if level == "fine" else FINE_TO_COARSE[bloc]


@dataclass(frozen=True)
class Election:
    key: str
    kind: str                       # presidential | european | legislative
    vote_date: date                 # metropolitan France, first round
    cutoff: datetime                # start of the pre-vote silence (Saturday 00:00 Paris): nothing after counts
    campaign_start: date            # earliest sensible snapshot (the 2024 legislative campaign was 3 weeks)
    results: dict[str, float]       # name -> % of votes cast; "_other" = unverified remainder
    results_source: str
    blocs: dict[str, str]           # candidate / list / nuance name -> fine bloc (results and polls)
    party_blocs: dict[str, str] = field(default_factory=dict)   # poll rows with a party but no candidate
    results_complete: bool = True
    polls_source: str = ""          # how to get the polls for this election
    note: str = ""

    def bloc_of(self, name: str | None, party: str | None = None) -> str | None:
        """Fine bloc of a candidate (accent/case-insensitive), else of its party, else None."""
        by_name = {normalize(k): v for k, v in self.blocs.items()}
        if name and normalize(name) in by_name:
            return by_name[normalize(name)]
        by_party = {normalize(k): v for k, v in self.party_blocs.items()}
        if party and normalize(party) in by_party:
            return by_party[normalize(party)]
        return None

    def result_blocs(self, level: str = "fine") -> dict[str, float]:
        """Official result summed per bloc, in % of votes cast."""
        out: dict[str, float] = {}
        for name, pct in self.results.items():
            b = "other" if name == "_other" else self.bloc_of(name)
            if b is None:
                raise ValueError(f"{self.key}: result entry {name!r} has no bloc")
            b = to_level(b, level)
            out[b] = out.get(b, 0.0) + pct
        return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def _silence(y: int, m: int, d: int) -> datetime:
    """Saturday 00:00 Paris in summer time (UTC+2), i.e. Friday 22:00 UTC. All four votes are in CEST."""
    return datetime(y, m, d, 22, 0, tzinfo=timezone.utc)


# --------------------------------------------------------------------------- 2017 presidential, 1st round

_VOTES_2017 = {   # Conseil constitutionnel, 26 April 2017; total votes cast 36 054 394 (the counts sum to it)
    "Emmanuel Macron": 8_656_346, "Marine Le Pen": 7_678_491, "François Fillon": 7_212_995,
    "Jean-Luc Mélenchon": 7_059_951, "Benoît Hamon": 2_291_288, "Nicolas Dupont-Aignan": 1_695_000,
    "Jean Lassalle": 435_301, "Philippe Poutou": 394_505, "François Asselineau": 332_547,
    "Nathalie Arthaud": 232_384, "Jacques Cheminade": 65_586,
}
PRES2017 = Election(
    key="pres2017", kind="presidential", vote_date=date(2017, 4, 23), cutoff=_silence(2017, 4, 21),
    campaign_start=date(2016, 10, 23),
    results={k: round(v / 36_054_394 * 100, 2) for k, v in _VOTES_2017.items()},
    results_source="Conseil constitutionnel, résultats définitifs du 1er tour, 26/04/2017 (info.gouv.fr)",
    blocs={
        "Emmanuel Macron": "centre", "Marine Le Pen": "rn", "François Fillon": "right",
        "Jean-Luc Mélenchon": "lfi", "Benoît Hamon": "left",
        "Nicolas Dupont-Aignan": "sovereignist",     # choice: DLF; allied with Le Pen in the 2017 runoff
        "Jean Lassalle": "other", "Philippe Poutou": "far_left", "François Asselineau": "sovereignist",
        "Nathalie Arthaud": "far_left", "Jacques Cheminade": "other",
    },
    polls_source="no open machine-readable source found; hand-enter into polls_pres2017.csv (polls.py CSV format)",
)

# --------------------------------------------------------------------------- 2022 presidential, 1st round

_BLOCS_2022 = {
    "Emmanuel Macron": "centre", "Marine Le Pen": "rn", "Jean-Luc Mélenchon": "lfi", "Éric Zemmour": "reconquete",
    "Valérie Pécresse": "right", "Yannick Jadot": "greens", "Jean Lassalle": "other", "Fabien Roussel": "left",
    "Nicolas Dupont-Aignan": "sovereignist", "Anne Hidalgo": "left", "Philippe Poutou": "far_left",
    "Nathalie Arthaud": "far_left",
    # tested in polls only
    "Arnaud Montebourg": "left", "Christiane Taubira": "left", "Olivier Faure": "left", "François Hollande": "left",
    "Ségolène Royal": "left", "Sandrine Rousseau": "greens", "Eric Piolle": "greens",
    "Xavier Bertrand": "right", "Michel Barnier": "right", "Eric Ciotti": "right", "Philippe Juvin": "right",
    "Laurent Wauquiez": "right", "François Baroin": "right", "Bruno Retailleau": "right", "Rachida Dati": "right",
    "Denis Payre": "right",
    "Jean-Christophe Lagarde": "right",          # choice: UDI, allied with LR (backed Pécresse)
    "Jean-Frédéric Poisson": "reconquete",       # choice: PCD, joined Zemmour's campaign in 2022
    "François Asselineau": "sovereignist", "Florian Philippot": "sovereignist",
    "Hélène Thouy": "other", "Jacques Cheminade": "other",
}
PRES2022 = Election(
    key="pres2022", kind="presidential", vote_date=date(2022, 4, 10), cutoff=_silence(2022, 4, 8),
    campaign_start=date(2021, 10, 10),
    results={   # same figures as backtest_2022.OFFICIAL_2022 (ministry of the Interior)
        "Emmanuel Macron": 27.84, "Marine Le Pen": 23.15, "Jean-Luc Mélenchon": 21.95, "Éric Zemmour": 7.07,
        "Valérie Pécresse": 4.78, "Yannick Jadot": 4.63, "Jean Lassalle": 3.13, "Fabien Roussel": 2.28,
        "Nicolas Dupont-Aignan": 2.06, "Anne Hidalgo": 1.75, "Philippe Poutou": 0.77, "Nathalie Arthaud": 0.56,
    },
    results_source="ministère de l'Intérieur, résultats définitifs du 1er tour, 11/04/2022 (info.gouv.fr)",
    blocs=_BLOCS_2022,
    party_blocs={"« ext. gauche »": "far_left", "ext. gauche": "far_left", "EE-LV": "greens",
                 "Les Républicains": "right"},
    polls_source="NSPPolls presidentielle.json (polls.load_nsppolls)",
)

# --------------------------------------------------------------------------- 2024 European

EU2024 = Election(
    key="eu2024", kind="european", vote_date=date(2024, 6, 9), cutoff=_silence(2024, 6, 7),
    campaign_start=date(2023, 12, 9),
    results={   # the 8 lists above 2 %; 30 other lists share the remainder
        "Jordan Bardella": 31.37, "Valérie Hayer": 14.60, "Raphaël Glucksmann": 13.83, "Manon Aubry": 9.89,
        "François-Xavier Bellamy": 7.25, "Marie Toussaint": 5.50, "Marion Maréchal": 5.47,
        "Léon Deffontaines": 2.36, "_other": 9.73,
    },
    results_complete=False,
    results_source="ministère de l'Intérieur, résultats définitifs, 10/06/2024 (via Slate, Public Sénat); "
                   "lists under 2 % not yet entered",
    blocs={   # lists by head of list, as polls name them
        "Jordan Bardella": "rn", "Valérie Hayer": "centre", "Raphaël Glucksmann": "left", "Manon Aubry": "lfi",
        "François-Xavier Bellamy": "right", "Marie Toussaint": "greens", "Marion Maréchal": "reconquete",
        "Léon Deffontaines": "left", "Nathalie Arthaud": "far_left", "Selma Labib": "far_left",
        "Florian Philippot": "sovereignist", "François Asselineau": "sovereignist",
        "Nicolas Dupont-Aignan": "sovereignist", "Jean Lassalle": "other", "Hélène Thouy": "other",
    },
    polls_source="hand-enter into polls_eu2024.csv (polls.py CSV format, candidate = head of list)",
)

# --------------------------------------------------------------------------- 2024 legislative, 1st round

LEG2024 = Election(
    key="leg2024", kind="legislative", vote_date=date(2024, 6, 30), cutoff=_silence(2024, 6, 28),
    campaign_start=date(2024, 6, 9),      # dissolution on the evening of the European vote
    results={   # ministry nuances; RN + UXD = 33.15 (ministry); the smaller nuances are not entered yet
        "RN": 29.25, "UXD": 3.90, "UG": 27.99, "ENS": 20.04, "LR": 6.57, "_other": 12.25,
    },
    results_complete=False,
    results_source="ministère de l'Intérieur, résultats définitifs du 1er tour, 01/07/2024 (via LCP, Public "
                   "Sénat, Slate, Maire-info); DVD, DVG, DVC, REG, ECO, EXG, REC, DIV, DSV, HOR, UDI… not yet "
                   "entered: use the ministry's data.gouv.fr file, not Wikipedia, which regroups nuances",
    blocs={"RN": "rn", "UXD": "far_right_union", "UG": "left_union", "NFP": "left_union", "ENS": "centre",
           "Ensemble": "centre", "LR": "right", "REC": "reconquete", "EXG": "far_left", "DVG": "left",
           "ECO": "greens", "DVC": "centre", "HOR": "centre", "UDI": "right", "DVD": "right",
           "DSV": "sovereignist", "REG": "other", "DIV": "other"},
    polls_source="hand-enter into polls_leg2024.csv (polls.py CSV format, candidate = nuance/alliance)",
    note="only the coarse level is comparable: polls and results give the NFP as one bloc",
)

# --------------------------------------------------------------------------- 2027 presidential (no result yet)

PRES2027 = Election(
    key="pres2027", kind="presidential", vote_date=date(2027, 4, 18), cutoff=_silence(2027, 4, 16),
    campaign_start=date(2026, 10, 18), results={}, results_complete=False,
    results_source="",
    blocs={   # candidate_ranker.DEFAULT_CANDIDATES, plus Bardella for the RN scenarios
        "Marine Le Pen": "rn", "Jordan Bardella": "rn", "Jean-Luc Mélenchon": "lfi",
        "Édouard Philippe": "centre", "Gabriel Attal": "centre", "Bruno Retailleau": "right",
        "Raphaël Glucksmann": "left", "Éric Zemmour": "reconquete", "Sarah Knafo": "reconquete",
        "Dominique de Villepin": "other",          # choice: own movement, outside LR and the centre; revisit
        "Xavier Bertrand": "right", "Fabien Roussel": "left", "Marine Tondelier": "greens",
        "David Lisnard": "right", "Nicolas Dupont-Aignan": "sovereignist", "Teddy Riner": "other",
    },
    polls_source="polls_2027.csv",
)

ELECTIONS = {e.key: e for e in (PRES2017, PRES2022, EU2024, LEG2024, PRES2027)}
HISTORICAL = ("pres2017", "pres2022", "eu2024", "leg2024")


def get(key: str) -> Election:
    try:
        return ELECTIONS[key]
    except KeyError:
        raise ValueError(f"unknown election {key!r}; choose from {', '.join(ELECTIONS)}") from None


def check() -> list[str]:
    """Consistency problems in the registry (empty list = fine)."""
    problems = []
    for e in ELECTIONS.values():
        if e.cutoff.date() >= e.vote_date:
            problems.append(f"{e.key}: cutoff {e.cutoff} is not before the vote")
        if e.campaign_start >= e.vote_date:
            problems.append(f"{e.key}: campaign_start after the vote")
        if not e.results:
            continue
        total = sum(e.results.values())
        if abs(total - 100) > 0.1:
            problems.append(f"{e.key}: results sum to {total:.2f} %")
        for name in e.results:
            if name != "_other" and e.bloc_of(name) is None:
                problems.append(f"{e.key}: {name!r} has no bloc")
        if ("_other" in e.results) == e.results_complete:
            problems.append(f"{e.key}: results_complete={e.results_complete} but _other "
                            f"{'present' if '_other' in e.results else 'absent'}")
        for name, b in e.blocs.items():
            if b not in FINE_TO_COARSE:
                problems.append(f"{e.key}: {name!r} -> unknown bloc {b!r}")
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(description="Election registry (blocs, cutoffs, official results)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    b = sub.add_parser("blocs"); b.add_argument("election", choices=ELECTIONS)
    b.add_argument("--level", choices=LEVELS, default="coarse")
    args = ap.parse_args(argv)
    if args.cmd == "check":
        problems = check()
        for e in ELECTIONS.values():
            flag = ("  (no result yet)" if not e.results else
                    "" if e.results_complete else "  (partial results: remainder in 'other')")
            print(f"{e.key:<9} {e.kind:<12} vote {e.vote_date}  cutoff {e.cutoff:%Y-%m-%d %H:%M} UTC  "
                  f"campaign from {e.campaign_start}{flag}")
        for p in problems:
            print("PROBLEM:", p, file=sys.stderr)
        sys.exit(1 if problems else 0)
    e = get(args.election)
    if not e.results:
        sys.exit(f"{e.key} has no results yet")
    for bloc, pct in e.result_blocs(args.level).items():
        print(f"  {bloc:<16} {pct:6.2f} %")
    print(f"source: {e.results_source}")


if __name__ == "__main__":
    main()
