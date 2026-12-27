"""Lightweight English + Hinglish allergen keyword safety net."""

from __future__ import annotations

import re

ALLERGEN_SYNONYMS: dict[str, tuple[str, ...]] = {
    "peanut": ("peanut", "groundnut", "moongphali", "mungfali"),
    "tree_nut": ("cashew", "almond", "walnut", "pistachio", "kaju", "badam"),
    "dairy": ("dairy", "milk", "lactose", "paneer", "cheese", "doodh"),
    "gluten": ("gluten", "wheat", "maida", "atta"),
    "shellfish": ("shellfish", "prawn", "shrimp", "crab", "lobster", "jhinga"),
    "soy": ("soy", "soya", "tofu"),
    "egg": ("egg", "anda", "ande"),
}

_NEGATION_TRIGGER = re.compile(
    r"\b(allerg\w*|no|without|avoid|free|intoleran\w*|nahi|nahin|bina)\b",
    re.IGNORECASE,
)


def detect_allergen_keywords(message: str) -> list[str]:
    """Return sorted canonical allergen names mentioned alongside a negation/allergy trigger."""
    if not message or not _NEGATION_TRIGGER.search(message):
        return []
    found: set[str] = set()
    for canonical, words in ALLERGEN_SYNONYMS.items():
        if any(re.search(rf"\b{re.escape(word)}s?\b", message, re.IGNORECASE) for word in words):
            found.add(canonical)
    return sorted(found)
