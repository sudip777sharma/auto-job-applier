"""City names that changed, or have two spellings in use: "Bengaluru" is "Bangalore".

Matching was literal, so a job in Bengaluru scored as outside a preference for Bangalore.
Each group lists one city's names; matching is by whole words, so "Navi Mumbai" still
contains "Mumbai" but "Puneet" doesn't contain "Pune".
"""

from __future__ import annotations

import re

_GROUPS = [
    ("bengaluru", "bangalore", "blr"),
    ("mumbai", "bombay"),
    ("chennai", "madras"),
    ("kolkata", "calcutta"),
    ("gurugram", "gurgaon"),
    ("pune", "poona"),
    ("thiruvananthapuram", "trivandrum"),
    ("kochi", "cochin"),
    ("mysuru", "mysore"),
    ("vadodara", "baroda"),
    ("puducherry", "pondicherry"),
    ("prayagraj", "allahabad"),
    ("varanasi", "banaras", "benares"),
    ("mangaluru", "mangalore"),
    ("belagavi", "belgaum"),
    ("hubballi", "hubli"),
    ("kozhikode", "calicut"),
    ("delhi", "new delhi"),
    ("visakhapatnam", "vizag"),
]
_CANON = {name: group[0] for group in _GROUPS for name in group}


def _words(text: str) -> str:
    return " " + " ".join(re.findall(r"[a-z]+", text.lower())) + " "


def canonical(text: str) -> str:
    """The text with every known old or alternative city name replaced by one name."""
    out = _words(text)
    for name in sorted(_CANON, key=len, reverse=True):
        out = out.replace(f" {name} ", f" {_CANON[name]} ")
    return out.strip()


def mentions(place_text: str, city: str) -> bool:
    """Does ``place_text`` ("Bangalore, Karnataka") name ``city`` ("Bengaluru")?"""
    wanted = canonical(city)
    return bool(wanted) and f" {wanted} " in f" {canonical(place_text)} "


def same_place(a: str, b: str) -> bool:
    return bool(canonical(a)) and canonical(a) == canonical(b)


_OTHER_PLACES = frozenset({"india", "hyderabad", "noida", "ahmedabad", "jaipur", "indore", "coimbatore", "bhubaneswar", "nagpur", "chandigarh",
                           "lucknow", "surat", "nashik", "remote", "hybrid", "onsite", "karnataka", "maharashtra", "telangana", "tamil nadu",
                           "west bengal", "odisha", "rourkela", "ncr", "delhi ncr", "united states", "usa", "uk", "united kingdom", "singapore"})


def is_place(text: str) -> bool:
    """Is this whole text the name of a place, so not a company's?"""
    parts = [p for p in (_words(x).strip() for x in re.split(r"[,/]", text)) if p]
    return bool(parts) and all(p in _CANON or p in _OTHER_PLACES for p in parts)
