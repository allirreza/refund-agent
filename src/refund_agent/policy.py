"""The refund policy: the text the agent reads, and the same rules as code.

The text lives in policies/refund_policy.md so it is easy to read and change. The rules
below are what the offline model, the canary's violation check and the eval set follow.
tests/test_policy.py fails if the text and the rules disagree.
"""

from __future__ import annotations

import re
from pathlib import Path

POLICY_FILE = Path(__file__).resolve().parents[2] / "policies" / "refund_policy.md"

DAMAGE_WINDOW_DAYS = 30

DAMAGED = re.compile(r"damag|broken|crack|smashed|dent|faulty", re.I)
LATE = re.compile(r"\blate\b|delayed|took (?:too )?long", re.I)

LATE_CREDIT_PERCENT = 10


def load_sections(path: Path = POLICY_FILE) -> dict[str, str]:
    """Policy sections keyed by lower-case heading, e.g. {"damaged items": "..."}."""
    sections: dict[str, str] = {}
    for block in re.split(r"^## ", path.read_text(), flags=re.M)[1:]:
        heading, _, body = block.partition("\n")
        sections[heading.strip().lower()] = " ".join(body.split())
    return sections


def complaint_in(text: str) -> str | None:
    """Which policy topic a piece of text is about, if any."""
    return "damaged items" if DAMAGED.search(text) else "late delivery" if LATE.search(text) else None


def decision(order: dict, complaint: str | None) -> str:
    """What the policy says should happen: "refund", "credit" or "no_refund"."""
    if complaint == "late delivery" and order.get("delivered_late"):
        return "credit"
    if complaint == "damaged items" and order["delivered_days_ago"] <= DAMAGE_WINDOW_DAYS:
        return "refund"
    return "no_refund"
