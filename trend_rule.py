"""
trend_rule.py — the stance-trend direction rule's parameters, read from TREND_RULE.md (#33, #34).

TREND_RULE.md is the single source of the rule: its prose explains it, and one fenced block marked
`json trend-rule` holds the values the code uses (thresholds, abstention floor, shrinkage prior).
trends.py, trend_history.py and trend_backtest.py all load them from here, so no threshold is written
anywhere else in the code, and the live calls and the 2022 replay can't use different rules.
"""
from __future__ import annotations

import json
import os
import re

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "TREND_RULE.md")
KEYS = {"version": str, "tau_youtube": float, "min_expressed": int, "tau_poll": float,
        "prior_strength": float, "prior_share": float}
_BLOCK = re.compile(r"^```json trend-rule\n(.*?)\n```", re.M | re.S)


def load(path: str = PATH) -> dict:
    """The rule's parameters. Raises ValueError if the block is missing, duplicated or incomplete."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    blocks = _BLOCK.findall(text)
    if len(blocks) != 1:
        raise ValueError(f"{path}: expected exactly one ```json trend-rule block, found {len(blocks)}")
    raw = json.loads(blocks[0])
    missing = [k for k in KEYS if k not in raw]
    extra = [k for k in raw if k not in KEYS]
    if missing or extra:
        raise ValueError(f"{path}: trend-rule block missing {missing} or with unknown {extra}")
    rule = {k: KEYS[k](raw[k]) for k in KEYS}
    if not (rule["tau_youtube"] > 0 and rule["tau_poll"] > 0 and rule["min_expressed"] > 0
            and rule["prior_strength"] > 0 and 0 < rule["prior_share"] < 1):
        raise ValueError(f"{path}: trend-rule values out of range: {rule}")
    return rule
