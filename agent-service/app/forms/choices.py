"""Which of a form's choices says what the user said: "No, I am not a veteran" for "No", "2+ Years" for 2.3 years.

Pure functions. Each returns one choice or none: a wrong pick on a form is worse than a question.
"""

from __future__ import annotations

import re

from app.forms.classifier import normalize_label
from app.forms.topics import plain, same_stance, stance
from app.matching.places import canonical, mentions, same_place
from app.profile.models import CandidateFact, CandidateProfile, FactKey

_PLACEHOLDERS = frozenset({"", "select", "select one", "select an option", "choose", "choose one", "please select", "please choose"})
PLACE_KEYS = frozenset({FactKey.CURRENT_CITY, FactKey.PREFERRED_LOCATIONS})
# Kept as "Yes" or "No"; a form may offer longer words for them.
YES_NO_KEYS = frozenset({FactKey.WORK_AUTHORIZATION, FactKey.VISA_SPONSORSHIP, FactKey.OFFICE_WORK, FactKey.SERVING_NOTICE, FactKey.KNOWS_SOMEONE,
                         FactKey.OVER_18, FactKey.WILLING_TO_RELOCATE, FactKey.TRANSGENDER, FactKey.HISPANIC_LATINO, FactKey.VETERAN, FactKey.DISABILITY})


def real_options(options) -> list[str]:
    """What can be chosen, without the line that only says "Select..."."""
    return [o for o in options if normalize_label(o) not in _PLACEHOLDERS and re.search(r"\w", o)]


# ------------------------------------------------------------------ numbers


_IN_WORDS = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "six": 6, "ten": 10, "fifteen": 15, "thirty": 30, "forty five": 45, "sixty": 60, "ninety": 90}
_AROUND = re.compile(r"^(?:(?:my|the|i have an?|it s|it is) )?(?:notice(?: period)?(?: is| of)? )?|(?: (?:of )?notice(?: period)?| from (?:now|resignation)| negotiable)+$")


def duration_days(text: str) -> int | None:
    """"60 days", "2 months" and "two months notice" in days; None for a range or a limit."""
    t = _AROUND.sub("", re.sub(r"[()'’.,:-]+", " ", normalize_label(text)).strip()).strip()
    t = re.sub(r"\s+", " ", t)
    t = re.sub(rf"^({'|'.join(sorted(_IN_WORDS, key=len, reverse=True))}) (?=(?:day|week|month)s?$)", lambda m: f"{_IN_WORDS[m.group(1)]} ", t)
    if re.search(r"\b(immediate|immediately|serving|0 days?)\b", t) and not re.search(r"\b(?:[1-9]\d*) days?\b", t):
        return 0
    m = re.fullmatch(r"(\d+)\s*(day|days|week|weeks|month|months)", t)
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2)
    return n * (1 if unit.startswith("day") else 7 if unit.startswith("week") else 30)


def _day_range(text: str) -> tuple[int, int] | None:
    """(15, 30) for "15 Days - 30 days"."""
    m = re.fullmatch(r"(\d+)\s*(day|days|week|weeks|month|months)?\s*(?:-|–|—|to)\s*(\d+)\s*(day|days|week|weeks|month|months)", text.strip().lower())
    if not m:
        return None
    per = lambda u: 1 if u.startswith("day") else 7 if u.startswith("week") else 30  # noqa: E731
    return int(m[1]) * per(m[2] or m[4]), int(m[3]) * per(m[4])


def notice_choice(days: int, options: list[str]) -> list[str]:
    exact = [o for o in options if duration_days(o) == days]
    if exact:
        return exact
    ranges = [(r, o) for o in options if (r := _day_range(o)) and r[0] <= days <= r[1]]
    return [min(ranges)[1]] if ranges else []  # 60 days: "45 - 60 days" rather than "60 - 90 days"


def experience_range(text: str) -> tuple[float, float] | None:
    # Not normalize_label: it strips '-' and '<', which carry the range here.
    t = re.sub(r"\s+", " ", text.lower()).strip()
    t = re.sub(r"\s*(years?|yrs?)\b(?: of experience)?", "", t).replace("–", "-").replace("—", "-").strip()
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:-|to)\s*(\d+(?:\.\d+)?)", t):
        return float(m.group(1)), float(m.group(2))
    if m := re.fullmatch(r"(?:more than |over |above |>=? ?)?(\d+(?:\.\d+)?)\s*\+", t):
        return float(m.group(1)), float("inf")
    if m := re.fullmatch(r"(?:more than|over|above|>|>=)\s*(\d+(?:\.\d+)?)", t):
        return float(m.group(1)) + 1e-9, float("inf")
    if m := re.fullmatch(r"(?:less than|under|below|<)\s*(\d+(?:\.\d+)?)", t):
        return 0.0, float(m.group(1)) - 1e-9
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)", t):
        return float(m.group(1)), float(m.group(1))
    return None


def years_choice(years: float, options: list[str]) -> list[str]:
    """The choice that holds this many years. In "1+, 2+, 3+" that is the last one reached; in "1, 2, 3" the full years."""
    ranges = [(o, r) for o in options if (r := experience_range(o))]
    hits = [(o, r) for o, r in ranges if r[0] <= years <= r[1]]
    if len(hits) > 1:
        closed = [h for h in hits if h[1][1] != float("inf") and years < h[1][1]] or [h for h in hits if h[1][1] != float("inf")]
        most = max(h[1][0] for h in (closed or hits))
        hits = [h for h in (closed or hits) if h[1][0] == most]
    if not hits and ranges and all(lo == hi for _, (lo, hi) in ranges) and years > 0:
        whole = [o for o, (lo, _) in ranges if lo == int(years)]
        return whole if int(years) >= 1 else []
    return [o for o, _ in hits]


def lakhs(value: object) -> float | None:
    """A yearly pay in lakhs of rupees: 15 for "15 LPA", 1500000 or "15 lakhs"; None when it isn't clear."""
    text = str(value).lower().replace(",", "")
    m = re.fullmatch(r"\D{0,6}?(\d+(?:\.\d+)?)\s*(lpa|lakhs?|lacs?|l|k|cr|crores?)?(?:\s*(?:per annum|p\.?a\.?|a year|inr|rs\.?))?\s*", text)
    if not m:
        return None
    n, unit = float(m[1]), m[2] or ""
    if unit in {"k"} or unit.startswith("cr"):
        return n / 100 if unit == "k" else n * 100
    if unit:
        return n
    return n / 100_000 if n >= 50_000 else n if n < 200 else None


def pay_range(option: str) -> tuple[float, float] | None:
    """(from, to) in lakhs for "10 - 15 LPA", "< 10 LPA" or "40+ LPA"; the upper end isn't part of it."""
    text = option.lower().replace(",", "")
    if not re.search(r"\b(lpa|lakhs?|lacs?)\b", text):
        return None
    numbers = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", text)]
    if len(numbers) == 2 and re.search(r"\d\s*(?:lpa|lakhs?|lacs?)?\s*(?:-|–|to)\s*\d", text):
        return numbers[0], numbers[1]
    if len(numbers) == 1:
        if re.search(r"<|less than|under|below|up ?to", text):
            return 0.0, numbers[0]
        if re.search(r"\+|>|more than|above|over", text):
            return numbers[0], float("inf")
    return None


# ------------------------------------------------------------------ the user's own personal answers

_MAN, _WOMAN = frozenset({"male", "man", "men", "m"}), frozenset({"female", "woman", "women", "f"})
_TRANS = frozenset({"trans", "transgender"})


def _words(text: str) -> set[str]:
    return set(plain(text).split())


def gender_choice(value: str, options: list[str], profile: CandidateProfile | None) -> list[str]:
    said = _words(value)
    for group, other in ((_MAN, _WOMAN), (_WOMAN, _MAN)):
        if not said & group or said & other:
            continue
        hits = [o for o in options if _words(o) & group and not _words(o) & other]
        if len(hits) > 1:
            hits = [o for o in hits if not _words(o) & _TRANS]
        if len(hits) == 1 and _words(hits[0]) & {"cis", "cisgender"}:
            # "Cis-man" also says something about being transgender, so that has to be known.
            known = profile.fillable(FactKey.TRANSGENDER) if profile else None
            return hits if known and stance(str(known.value)) == "no" else []
        return hits
    return []


def ethnicity_choice(value: str, options: list[str]) -> list[str]:
    """The same group, or the one wider group it belongs to: "Asian" for "South Asian (Indian / Nepali / ...)"."""
    head = lambda t: plain(re.split(r"[(:]", t)[0])  # noqa: E731
    mine = head(value)
    same = [o for o in options if head(o) == mine or (len(mine.split()) > 1 and mine in head(o))]
    if same or "asian" not in mine.split():
        return same
    return [o for o in options if re.match(r"asian\b", head(o)) and not re.search(r"\b(east|southeast|south east|central|west)\b", head(o))]


def _pronoun_choice(value: str, options: list[str]) -> list[str]:
    first = plain(value).split()[:1]
    return [o for o in options if first and plain(o).split()[:1] == first]


def city_choice(city: str, options: list[str], country: str = "India") -> list[str]:
    hits = [o for o in options if normalize_label(o) == normalize_label(city)] or [o for o in options if same_place(o, city)] or \
        [o for o in options if mentions(o, city)]
    if hits:
        return hits
    # "United States | Hyderabad, Telangana, India | Any other locations in India"
    return [o for o in options if re.search(r"\b(?:any )?other\b", o, re.I) and country.lower() in o.lower()]


def match_option(fact: CandidateFact, options, profile: CandidateProfile | None = None) -> tuple[str | None, str]:
    """Pick exactly one option for a fact, or explain why not."""
    real = [o for o in real_options(options) if normalize_label(o) != "--"]
    value = fact.value
    key = fact.key

    if key is FactKey.NOTICE_PERIOD_DAYS and isinstance(value, (int, float)):
        hits = notice_choice(int(value), real)
    elif key is FactKey.TOTAL_EXPERIENCE_YEARS and isinstance(value, (int, float)):
        hits = years_choice(float(value), real)
    elif key in {FactKey.CURRENT_CTC, FactKey.EXPECTED_CTC} and (pay := lakhs(value)) is not None and any(map(pay_range, real)):
        hits = [o for o in real if (r := pay_range(o)) and r[0] <= pay < r[1]]
    elif isinstance(value, bool):
        wanted = "yes" if value else "no"
        hits = [o for o in real if normalize_label(o) == wanted] or [x for x in [same_stance(wanted, real)] if x]
    elif isinstance(value, list):
        # First stated preference that the form offers.
        hits = []
        for preferred in value:
            hits = [o for o in real if normalize_label(o) == normalize_label(preferred)] or \
                ([o for o in real if same_place(o, preferred)] or [o for o in real if mentions(o, preferred)] if key in PLACE_KEYS else [])
            if hits:
                break
    else:
        text = str(value)
        hits = [o for o in real if normalize_label(o) == normalize_label(text)]
        if not hits and stance(text) == "declines":
            hits = [o for o in real if stance(o) == "declines"]
        if not hits and key is FactKey.GENDER:
            hits = gender_choice(text, real, profile)
        elif not hits and key is FactKey.ETHNICITY:
            hits = ethnicity_choice(text, real)
        elif not hits and key is FactKey.PRONOUNS:
            hits = _pronoun_choice(text, real)
        elif not hits and key in YES_NO_KEYS and (one := same_stance(text, real)):
            hits = [one]
        elif not hits and key is FactKey.CURRENT_CITY:
            hits = city_choice(text, real)
        elif not hits and key is FactKey.COUNTRY:
            # "India (+91)" for "India", but not "British Indian Ocean Territory (+246)".
            bare = lambda t: re.sub(r"\s+", " ", re.sub(r"\+?\d+", " ", normalize_label(t))).strip()  # noqa: E731
            hits = [o for o in real if bare(o) == bare(text)]
        elif not hits and key is FactKey.STATE:
            hits = [o for o in real if canonical(text) and canonical(text) == canonical(o.split(",")[0])]
            if not hits and not any("pradesh" in o.lower() or "maharashtra" in o.lower() for o in real):  # another country's states
                hits = [o for o in real if plain(o) in {"n a", "na", "not applicable", "other", "none", "outside the us", "apac", "asia pacific"}][:1]

    if len(hits) == 1:
        return hits[0], "exact option match"
    if not hits:
        return None, f"no option matches the verified value {value!r}"
    return None, f"value {value!r} matches several options {hits!r}"


def equivalent_option(value: str, options) -> str | None:
    """The page's own wording of an answer the user gave on another form, or None when it isn't offered."""
    real = real_options(options)
    hits = [o for o in real if normalize_label(o) == normalize_label(value)]
    if len(hits) == 1:
        return hits[0]
    if hits:
        return None
    if one := same_stance(value, real):
        return one
    if re.fullmatch(r"\d+(?:\.\d+)?(?:\s*(?:years?|yrs?))?", value.strip().lower()) and any(map(experience_range, real)):
        years = years_choice(float(re.findall(r"\d+(?:\.\d+)?", value)[0]), real)
        return years[0] if len(years) == 1 else None
    return None


# ------------------------------------------------------------------ "How did you hear about us?"

_OWN_SITE = re.compile(r"\b(?:career\w*|jobs?) (?:web ?)?(?:site|page|portal|board)\b|\bcompany (?:web ?)?site\b|\bcompany website\b|\bcorporate (?:web ?)?site\b|\bour website\b|\bcareers?\b$")
_WEBSITE = re.compile(r"\bweb ?site\b")
_OTHER = re.compile(r"^other\b|\bother$")
_NOT_OWN = re.compile(r"\b(?:job board|diversity|university|campus|fair|event|linkedin|indeed|glassdoor|naukri|referral|employee|friend|built ?in|other job|search|google)\b")


def heard_option(options, company: str = "") -> str | None:
    """The app found the job in the company's own list of open jobs: "Company website", "Careers page", else "Other"."""
    real = real_options(options)
    own = [o for o in real if _OWN_SITE.search(plain(o)) and not _NOT_OWN.search(plain(o))]
    if not own:
        first = plain(company).split()[:1]
        own = [o for o in real if _WEBSITE.search(plain(o)) and (not first or plain(o).split()[:1] in (first, ["company"], ["website"], ["our"]) or "website" == plain(o))]
    if len(own) >= 1:
        return own[0]
    other = [o for o in real if _OTHER.search(plain(o)) and "job board" not in plain(o)]
    return other[0] if len(other) == 1 else None
