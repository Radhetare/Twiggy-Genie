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


def detect_hinglish_hints(message: str) -> dict[str, str | int | bool]:
    """Detect common Hinglish food-ordering preferences to help the agent pick exact filters."""
    if not message:
        return {}
    lower = message.lower()
    hints: dict[str, str | int | bool] = {}

    if re.search(r"\b(kam\s+teekha|kam\s+spicy|halka|mild)\b", lower):
        hints["max_spice"] = 1
    elif re.search(r"\b(teekha|tikha|chatpata|masaledar|spicy)\b", lower):
        hints["min_spice"] = 3

    if re.search(r"\b(jaldi|fatafat|turant|quick)\b", lower):
        hints["max_prep_minutes"] = 15

    if re.search(r"\b(sasta|kam\s+daam|budget\s+mein|cheap)\b", lower):
        hints["budget_conscious"] = True

    if re.search(r"\bbina\s+(pyaaz|pyaz|onion|lehsun|garlic)\b", lower):
        hints["diet_hint"] = "jain"
    elif re.search(r"\b(shakahari|pure\s+veg)\b", lower):
        hints["diet_hint"] = "veg"

    # Detect if message itself is written in Hinglish so the assistant replies naturally.
    if re.search(
        r"\b(kuch|bina|nahi|nahin|karo|dikhao|chahiye|lao|bhej|mera|meri|mere|mein|aur|kya|kitna|jaldi|sasta|teekha|halka)\b",
        lower,
    ):
        hints["reply_in_hinglish"] = True

    return hints
