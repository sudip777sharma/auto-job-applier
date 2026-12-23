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


# The state a city's name means when a list offers the same name in more than one ("Bangalore, Tamil Nadu").
_STATE = {
    "bengaluru": "karnataka", "mumbai": "maharashtra", "chennai": "tamil nadu", "kolkata": "west bengal", "gurugram": "haryana", "pune": "maharashtra",
    "hyderabad": "telangana", "noida": "uttar pradesh", "delhi": "delhi", "thiruvananthapuram": "kerala", "kochi": "kerala", "mysuru": "karnataka",
    "ahmedabad": "gujarat", "vadodara": "gujarat", "jaipur": "rajasthan", "indore": "madhya pradesh", "coimbatore": "tamil nadu",
    "bhubaneswar": "odisha", "rourkela": "odisha", "nagpur": "maharashtra", "chandigarh": "chandigarh", "lucknow": "uttar pradesh",
    "visakhapatnam": "andhra pradesh", "mangaluru": "karnataka",
}


def state_of(city: str) -> str | None:
    """"Karnataka" for "Bangalore"."""
    state = _STATE.get(canonical(city))
    return state.title() if state else None


def other_names(city: str) -> list[str]:
    """The city's other names, to type when a list doesn't know this one: "Bengaluru" for "Bangalore"."""
    name = canonical(city)
    return [n for group in _GROUPS if group[0] == name for n in group if n != _words(city).strip() and len(n) > 3]


def pick_city(city: str, choices: list[str], country: str = "india") -> str | None:
    """The one choice that is this city, or None when that isn't certain. "Bangalore (East)" is a part of it, not it."""
    named = [(c, [canonical(p) for p in re.split(r"[,|]", c) if p.strip()]) for c in choices if "(" not in c]
    hits = [(c, parts) for c, parts in named if parts and parts[0] == canonical(city)]
    for wanted in (_STATE.get(canonical(city)), country):
        if len(hits) > 1 and wanted:
            hits = [h for h in hits if wanted in h[1][1:]] or hits
    return hits[0][0] if len(hits) == 1 else None


_OTHER_PLACES = frozenset({"india", "hyderabad", "noida", "ahmedabad", "jaipur", "indore", "coimbatore", "bhubaneswar", "nagpur", "chandigarh",
                           "lucknow", "surat", "nashik", "remote", "hybrid", "onsite", "karnataka", "maharashtra", "telangana", "tamil nadu",
                           "west bengal", "odisha", "rourkela", "ncr", "delhi ncr", "united states", "usa", "uk", "united kingdom", "singapore"})


def is_place(text: str) -> bool:
    """Is this whole text the name of a place, so not a company's?"""
    parts = [p for p in (_words(x).strip() for x in re.split(r"[,/]", text)) if p]
    return bool(parts) and all(p in _CANON or p in _OTHER_PLACES for p in parts)


_INDIAN_CITIES = frozenset(_CANON) | frozenset(_STATE) | frozenset({"surat", "nashik", "navi mumbai", "thane", "greater noida", "secunderabad", "ncr"})
_NAMED = re.compile(r"\b(" + "|".join(sorted((re.escape(n) for n in _INDIAN_CITIES), key=len, reverse=True)) + r")\b", re.I)


def places_in(text: str) -> list[str]:
    """The Indian cities a text names, in the order it names them."""
    return list(dict.fromkeys(m.group(1).lower() for m in _NAMED.finditer(text or "")))


def country_of(place_text: str | None) -> str | None:
    """"India" for "Hyderabad, Telangana" or "Remote, India"; None when the text doesn't say."""
    if not place_text:
        return None
    return "India" if re.search(r"\bindia\b", place_text, re.I) or places_in(place_text) else None
