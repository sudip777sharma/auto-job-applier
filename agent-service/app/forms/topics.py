"""What a question on a form is about, however the company words it.

Built from what 214 real forms on Greenhouse and Lever ask (tests/data/real_questions.json): "Current CTC?",
"What is your current fixed annual CTC (in INR)?" and "Please help us with your current compensation?" are one
question to a person, and were three to this app, so it asked for the same thing again and again.

Pure functions on the text of the question. Nothing here answers anything: the planner looks up what the user
saved, and a question that no rule knows is compared by meaning with earlier ones (app/profile/recall.py) or asked.
"""

from __future__ import annotations

import re
from enum import StrEnum

from app.matching.places import places_in
from app.profile.models import FactKey


class Ask(StrEnum):
    """Questions whose answer follows from this job and what the user saved, not from one saved fact alone."""

    HEARD = "heard_about"  # the app found the job on the company's own job page
    WORKED_HERE = "worked_here"  # the user's employers are known
    BASED_IN = "based_in"  # "Are you currently based in Pune?"
    WORK_COUNTRY = "work_country"  # "What location do you intend to work out of?", with countries to choose from
    PLACE_OK = "place_ok"  # "The work location is Hyderabad. Would you be comfortable working?"
    PAY = "current_and_expected_pay"
    PAY_NOTICE = "pay_and_notice"
    EMPLOYED = "employed_now"  # "Are you currently working?", when the user's present company is known


def plain(text: str) -> str:
    text = (text or "").lower().replace("*", " ").replace("’", "'").replace("ctc.", "ctc ")
    text = re.sub(r"[^\w\s+#.]", " ", text)  # keep c++, c#, node.js
    return re.sub(r"\s+", " ", text).strip().rstrip(".").strip()


def without_hints(text: str) -> str:
    """The question without what stands in brackets: "(e.g. U.S. F-1, H-1B)", "(in LPA)", also with brackets inside it.
    An explanation that is cut off ("(For purposes of this question, ...") ends the text."""
    text = text or ""
    while (shorter := re.sub(r"\([^()]*\)", " ", text)) != text:
        text = shorter
    head = text.split("(", 1)[0]
    return head if len(head.split()) >= 4 else text


# ------------------------------------------------------------------ a choice that only agrees

_AGREES = re.compile(r"^(?:yes )?(?:i )?(?:have (?:read|reviewed)|(?:hereby |fully )?(?:agree|consent|accept|acknowledged?|confirm(?:ed)?|understand|certify))\b"
                     r"|^acknowledge confirm$|^yes i (?:have|agree|consent|accept|acknowledge|confirm)\b|^(?:agreed|accepted|understood)$")
_NOT_A_CHOICE = frozenset({"", "select", "select one", "select an option", "choose", "choose one", "please select", "please choose"})


def only_agrees(options) -> str | None:
    """The one choice of a list that offers nothing but agreeing ("I Agree", "Acknowledge/Confirm"), or None."""
    real = [o for o in options if plain(o) not in _NOT_A_CHOICE and re.search(r"\w", o)]
    return real[0] if len(real) == 1 and (_AGREES.search(plain(real[0])) or re.search(r"\b(notice|policy|terms)\b", plain(real[0]))) else None


def lists_genders(options) -> bool:
    """Male and Female among the choices: whatever the question calls it, it asks for the gender."""
    said = {plain(o) for o in options or ()}
    return bool(said & {"male", "man"}) and bool(said & {"female", "woman"})


# ------------------------------------------------------------------ yes, no, or not saying

_DECLINES = re.compile(r"\b(?:decline|prefer not|rather not|(?:do not|don t|dont) (?:wish|want) to|not to (?:say|answer|disclose|specify|state)|choose not|no answer|"
                       r"not (?:specified|disclosed|declared)|undisclosed)\b")
_NO = re.compile(r"^(?:no|never|none|not applicable|n a|na|nope|false)\b|^i (?:am|have|do|did|was|will|would) (?:not|never)\b|^i (?:m|ve) (?:not|never)\b|"
                 r"^i (?:haven|don|won|didn|wasn) t\b|^not (?:a|an|transgender|currently|hispanic)\b|\bnever (?:been |worked|had)\b|\bi am not\b")
_YES = re.compile(r"^(?:yes|yeah|yep|true|y)\b|^i (?:am|have|do|agree|consent|acknowledge|confirm|identify|was|will|accept|understand)\b|^(?:agree|accept)\b")


def stance(text: str) -> str | None:
    """"yes", "no" or "declines" for a choice that says one of them in its own words, else None."""
    t = plain(text)
    if _DECLINES.search(t):
        return "declines"
    return "no" if _NO.search(t) else "yes" if _YES.search(t) else None


# What makes one "yes" different from another: "Yes, but I will need sponsorship".
_WITH_A_CATCH = re.compile(r"\b(?:but|require|need|sponsor\w*|visa|previous\w*|former\w*|contractor|intern|limited|expires?|only if|depend\w*)\b")


def same_stance(value: str, options) -> str | None:
    """The one choice that says yes, no or nothing as ``value`` does, or None when it isn't clear."""
    wanted = stance(value)
    if wanted is None:
        return None
    hits = [o for o in options if stance(o) == wanted]
    if len(hits) > 1:  # "No" beside "N/A"; "Yes, no restriction" beside "Yes, but I will need sponsorship"
        word = {"yes": "yes", "no": "no"}.get(wanted, "")
        plain_ones = [o for o in hits if plain(o) == word] or [o for o in hits if not _WITH_A_CATCH.search(plain(o))]
        hits = plain_ones if len(plain_ones) == 1 else [o for o in hits if word and plain(o).split(" ")[0] == word]
    return hits[0] if len(hits) == 1 else None


# ------------------------------------------------------------------ the subjects

_PAY = r"(?:ctc|c t c|salary|salaries|compensation|remuneration|cost to company|pay|package)"
_WANTED = r"(?:expect\w*|desired?|require(?:d|ment|ments)?|ask(?:ing)?|looking for|preferred)"
_NOW = r"(?:current(?:ly)?|present|existing|last(?: drawn)?|most recent|drawing)"
_ONE_PART = (re.compile(r"\b(?:fixed|base|basic)\b"), re.compile(r"\b(?:variable|var|bonus|incentives?|stocks?|equity|rsus?|esops?|joining)\b"))
_COMPANY_WORD = r"(?:company|companies|employer|organi[sz]ation|firm)"
_CONDITIONAL = re.compile(r"^if (?:you (?:answered|selected|chose|said|have)|so|yes|no|other|not|any|applicable|the answer|your answer)\b")
_ELSEWHERE = re.compile(r"\b(?:united states|u\.?s\.?a?|american?|united kingdom|u\.?k|canada|canadian|europe\w*|eu|australia|singapore|germany|ireland|netherlands|"
                        r"japan|israel|france|poland|dubai|uae|brazil|mexico|spain|sweden|switzerland)\b")

_AGE = re.compile(r"\b(?:18|eighteen)\b.{0,20}\b(?:years?|yrs?|older|above|age)\b|\b(?:over|above|at least) (?:18|eighteen)\b|\blegal working age\b")
_SPONSOR = re.compile(r"\bsponsor\w*\b|\brequire (?:a |an |any )?(?:employment |work )?(?:visa|work permit|immigration)\b|\bneed (?:a |an )?(?:visa|work permit)\b|"
                      r"\bpetition or application for employment based visa\b|\badditional right to work support\b")
_MAY_WORK = re.compile(r"\b(?:authori[sz]ed|eligible|entitled|permitted|allowed) to (?:lawfully |legally )?(?:work|be employed)\b|\bright to work\b|"
                       r"\blegally (?:work|authori[sz]ed|eligible)\b|\bauthori[sz]ation to work\b|\bwork authori[sz]ation\b|\bauthori[sz]ed to work\b")
_HEARD = re.compile(r"\b(?:hear|heard|learn|learned|learnt|know|find|found|discover(?:ed)?)\b(?: out)? (?:more )?(?:about|of)\b|"
                    r"\bwhere (?:did|have) you (?:first )?(?:hear|find|see|learn\w*)\b|\bsource of (?:application|hire|referral)\b|\bhow did you (?:find|discover)\b")
_HEARD_ASKS = re.compile(r"^(?:how|where|please (?:let|tell)|tell us how|source)\b")
_KNOWS = re.compile(r"\b(?:relatives?|family members?|family|friends?|blood relations?|close relationships?|personal relationships?|related to (?:any|some|an? (?:current|employee)|people)|know (?:any ?one|some ?one|any|anybody)|"
                    r"associated with (?:any ?one|some ?one)|acquaintances?|spouse)\b")
_EMPLOYED = re.compile(r"\b(?:work(?:s|ed|ing)?|employ(?:ed|ee|ees|er)?|at|with|staff|under consideration)\b")
_OFFICIAL = re.compile(r"\b(?:government|public (?:office|official)|politically|procurement|regulator\w*|military|competitors?)\b")
_WORKED = re.compile(r"\b(?:worked|employed|employee|employment|working|work|contracted|contractor|consulted|provided services|interned?)\b")
_BEFORE = re.compile(r"\b(?:ever|previously|previous|before|past|former|formerly|currently|current|prior|any capacity)\b")
_NOT_WORKED = re.compile(r"\b(?:authori[sz]\w*|eligible|relatives?|family|friends?|knows?|sponsor\w*|visa|legally|comfortable|willing|open to|why|interest\w*|years|skills?|projects?|"
                         r"government|conflict|agreements?|restrict\w*|notice|what|which|who|describe|remote(?:ly)?|location|country|hybrid|office)\b")
_OFFICE = re.compile(r"\bwfo\b|\bwork(?:ing)? from (?:the |our )?office\b|\bfrom (?:the |our )?office\b|\bhybrid\b|\bon ?site\b|\bin office\b|\breport to the office\b|"
                     r"\bdays? (?:a|per|in a)? ?(?:week|office)\b")
_SHIFT = re.compile(r"\b(?:shifts?|night|rotational|week ?offs?|weekends?|on ?call|pm ist|travel)\b")
_MOVE = re.compile(r"\brelocat(?:e|ion|ing)\b")
_MOVE_HELP = re.compile(r"\b(?:support|assistance|package|expenses?|reimburs\w*|costs?)\b|\bneed to relocate\b")
_TWO_QUESTIONS = re.compile(r"\bcurrent location\b.*\brelocat\w*\b")
_PLACE_ASKED = re.compile(r"\b(?:comfortable|okay|ok|open|willing|ready|able|fine)\b")
_LIVES_IN = re.compile(r"\bare you (?:currently |presently |already )?(?:based|located|residing|living|staying) (?:in|at)\b|\bdo you (?:currently |presently )?(?:live|reside|stay) in\b")
_EXPERIENCE = re.compile(r"\bexp(?:erience|erinece|reience|irience|erence)?\b")
_YEARS = re.compile(r"\b(?:years?|yrs?|yoe|total|overall)\b")
# "Years of experience in Python" isn't the total. "In software engineering", "in the industry" and "in overall" are.
_ALL_OF_IT = re.compile(r"\b(?:in|as|with|of|on)\s+(?:a |an |the |your )?(?:overall|total|it\b|industry|software (?:engineer(?:ing)?|develop(?:er|ment)|industry)|tech industry|"
                        r"software)\b")
_IN_SOMETHING = re.compile(r"\b(?:experience|exp|experinece)\b.*?\b(?:in|with|on|as|using|building|designing|managing|leading|working|doing|orchestrating|conducting|developing|have|like)\s+(?!you\b)(\w.*)$|"
                           r"^(?:total )?(?:years? of )?(?!work |total |overall |professional |relevant |it |industry )(\w+(?: \w+){0,3}) experience$|"
                           r"\b(?:years?|yrs?) of (?!experience|exp\b|total|overall|work|professional|full time|industry|software|relevant|your)(\w.*)\bexperience\b")
_SERVING = re.compile(r"\bserving\b.*\bnotice\b|\bnotice\b.*\bserving\b|\bserving np\b")
_LAST_DAY = re.compile(r"\blast working (?:day|date)\b|\blwd\b")
_WORKS_NOW = re.compile(r"^(?:are you |is the candidate )?(?:currently |presently |still )?(?:working|employed)(?: currently| now| at present| at the moment| anywhere| with any company| in (?:a|any) (?:company|organi[sz]ation))*$|"
                        r"^(?:are you )?currently (?:a )?(?:working professional|in a job)$")
_JOINS = re.compile(r"\bhow (?:soon|early|quickly) (?:can |could |will )?you (?:can |could |be able to )?(?:join|start)\b|\bwhen (?:can|could|would) you (?:be able to )?(?:join|start)\b|"
                    r"\b(?:available|availability) to (?:join|start)\b|\b(?:earliest|preferred|possible|expected)(?: possible)? (?:start|joining)(?:ing)? date\b|\bjoining time\b")

_PERSONAL = (
    (FactKey.TRANSGENDER, re.compile(r"\btransgender\b|\btrans experience\b")),
    (FactKey.SEXUAL_ORIENTATION, re.compile(r"\bsexual orientation\b|\blgbt\w*\b|\bheterosexual\b")),
    (FactKey.PRONOUNS, re.compile(r"\bpronouns?\b")),
    (FactKey.HISPANIC_LATINO, re.compile(r"^(?:are you|do you identify as|i identify as|i am)\b.*\b(?:hispanic|latin[oax]\w*)\b|^hispanic(?: or)? latin[oax]\w*$|^hispanic ethnicity$")),
    (FactKey.ETHNICITY, re.compile(r"\brac(?:e|ial)\b|\bethnic\w*\b")),
    (FactKey.VETERAN, re.compile(r"\bveteran\w*\b")),
    (FactKey.DISABILITY, re.compile(r"\bdisabilit\w+\b|\bdisabled\b")),
    (FactKey.GENDER, re.compile(r"\bgender\b|^(?:your )?sex$|^what is your sex$")),
)


def personal_topic(label: str) -> FactKey | None:
    """Gender, ethnicity, veteran status and the like: only what the user saved is ever used."""
    t = plain(without_hints(label)) or plain(label)
    if re.search(r"\b(?:requirements?|reassign|benefits|policy|consent|accommodat\w+)\b", t):
        return None
    whole = plain(label)
    return next((key for key, rx in _PERSONAL if rx.search(t) or (rx.search(whole) and len(t) < 40)), None)


def _name(t: str, whole: str) -> FactKey | None:
    if len(t) > 90 or re.search(r"\b(?:company|employer|employee|organi[sz]ation|emergency|manager|reference|father|mother|spouse|added|typing|type your|agree\w*|school|college|university|"
                                r"project|college|referr\w+|file|user)\b", t) or not re.search(r"\b(?:sur)?name\b", t):
        return None
    if re.search(r"\b(?:last|family|sur) ?name\b", t) and not re.search(r"\bfirst\b", t):
        return FactKey.LAST_NAME
    if re.search(r"\b(?:first|given)\b.{0,12}\bname\b", t) and not re.search(r"\b(?:last|family)\b", t):
        return FactKey.FIRST_NAME
    if re.search(r"\bfull\b.{0,12}\bname\b|\blegal name\b|\bname as (?:per|on|it appears)\b", t):
        return FactKey.FULL_NAME
    return FactKey.FIRST_NAME if re.fullmatch(r"(?:what is |what s )?(?:your )?preferred name", t) else None


def _pay(t: str, whole: str) -> FactKey | Ask | None:
    if not re.search(rf"\b{_PAY}\b", t) or re.search(r"\b(?:currency|holding|offers?|frequency|transparency|bank)\b", t):
        return None
    wants = bool(re.search(rf"\b{_WANTED}\b", t))
    has = bool(re.search(rf"\b{_NOW}\b", t))
    parts = [bool(rx.search(whole)) for rx in _ONE_PART]
    if parts[0] != parts[1] and not re.search(r"\b(?:total|annual ctc|overall)\b", whole):
        return None  # only the fixed part, or only the bonus: not the whole pay
    if wants and has:
        return Ask.PAY
    if has and re.search(r"\bnotice period\b", t):
        return Ask.PAY_NOTICE
    if wants:
        return FactKey.EXPECTED_CTC
    if has or re.fullmatch(r"(?:your |annual |total )*ctc", t):
        return FactKey.CURRENT_CTC
    return None


def _notice(t: str, whole: str) -> FactKey | None:
    if _LAST_DAY.search(whole) and not re.search(r"\bnotice period\b.*\bif\b", whole):
        return FactKey.LAST_WORKING_DAY
    if re.search(r"^(?:are|is|do|have) you\b", t) and _SERVING.search(t):
        return FactKey.SERVING_NOTICE
    if re.search(r"\bnotice(?: period)?\b", t) and not re.search(r"\b(?:privacy|policy|protection|data|conviction|terms|read|acknowledge\w*|willing|buy ?out|negotiable|comments|non compete)\b", t):
        return FactKey.NOTICE_PERIOD_DAYS
    return FactKey.NOTICE_PERIOD_DAYS if _JOINS.search(t) else None


NO_INTERNSHIPS = re.compile(r"\b(?:excluding|exclude|excl|without|not (?:counting|including)|other than|apart from|except)\b.{0,40}\bintern(?:ship)?s?\b")


def _experience(t: str, techs: bool, whole: str = "") -> FactKey | None:
    if NO_INTERNSHIPS.search(whole or t):
        return None  # less than the total: worked out from the dates of the jobs (app/profile/years.py)
    if not _EXPERIENCE.search(t) or techs or re.search(r"\b(?:relevant|greater|minimum|at least|do you have|have you|describe|explain|tell|share|management|managing|similar)\b", t.replace("experience do you have", "experience you have")):
        return None
    if re.fullmatch(r"(?:(?:total|overall|work|professional|it|years? of|number of|no of|in years|years?|your|what is|how many|do you have|you have|have|please|enter|mention) ?)*"
                    r"(?:experience|exp|experinece)(?: (?:in|years?|total|overall|amount|it|do|you|have|years|so|far|till|date|of|the|industry|software|engineering|development))*", t) and \
            _YEARS.search(t):
        return FactKey.TOTAL_EXPERIENCE_YEARS
    if not _YEARS.search(t):
        return None
    if _ALL_OF_IT.search(t) and not re.search(r"\b(?:full ?stack|frontend|backend|data|cloud|devops|security|testing|product development|people|team)\b", t):
        return FactKey.TOTAL_EXPERIENCE_YEARS
    return None if _IN_SOMETHING.search(t) else FactKey.TOTAL_EXPERIENCE_YEARS


def _place(t: str, whole: str, places: list[str]) -> FactKey | Ask | None:
    if _MOVE_HELP.search(t) or _TWO_QUESTIONS.search(t) or re.search(rf"\b(?:sponsor\w*|visa|legal(?:ly)?|authori[sz]\w*|citizen\w*|citizenship|tax|permanent resident\w*|"
                                                                    rf"interview|shortlisted|round|{_PAY})\b", t):
        return None
    if re.search(r"\b(?:prefer\w*|preference)\b.*\b(?:locations?|office|offices|city|cities)\b|\b(?:locations?|office|offices|city|cities)\b.*\b(?:prefer\w*|preference)\b|"
                 r"\bwhat cities are you available\b|\bwhich (?:location|city|office) are you applying\b", t):
        return FactKey.PREFERRED_LOCATIONS
    if re.search(r"\b(?:anticipate|intend|plan|planning)\b.*\bwork\w*\b", t) and not re.search(r"\bremote\w*\b", t):
        return Ask.WORK_COUNTRY
    if re.search(r"^(?:are|will|would|do|can|if|have|this|the|how|why)\b", t):
        return None
    if re.search(r"\bcountry\b", t) and re.search(r"\b(?:residen\w+|reside|live|living|based|located|current)\b", t):
        return FactKey.COUNTRY
    if re.search(r"\b(?:state|province|region)\b", t) and re.search(r"\b(?:residen\w+|reside|live|living|based|located|current|home)\b", t) and not re.search(r"\bcity\b", t):
        return FactKey.STATE
    if re.search(r"\b(?:current|present|home|residential)\b.{0,12}\b(?:locations?|city|place)\b|\b(?:city|locations?|where|place)\b.*\b(?:live|living|reside\w*|residing|residence|based|located|staying)\b|"
                 r"\bbased out of\b", t) and not re.search(r"\b(?:role|position|job|company|office|team|applying|work from)\b", t):
        return FactKey.CURRENT_CITY
    return None


def _employer(t: str) -> FactKey | None:
    if len(t) > 80 or re.search(r"\b(?:why|leav\w*|left|notice|agreements?|restrict\w*|joined|join|how long|reporting|describe|team|years|size|obligat\w+|pay|ctc|salary)\b", t):
        return None
    head = r"(?:who is |what is |what s |name of |the name of |please |enter |mention |your |the |a )*"
    if re.fullmatch(rf"{head}(?:{_NOW}|previous|or|last|payroll|\s)+{_COMPANY_WORD}(?: you are part of| you re part of)?(?: name)?(?: you are part of| you re part of)?", t):
        return FactKey.CURRENT_COMPANY
    if re.fullmatch(rf"{head}(?:{_NOW}|previous|or|last|\s)+(?:job |official |work )?(?:title|designation|role|position)(?: name)?", t):
        return FactKey.CURRENT_TITLE
    return None


_LINKS = ((FactKey.LINKEDIN_URL, re.compile(r"\blinked ?in\b")), (FactKey.GITHUB_URL, re.compile(r"\bgit ?hub\b")),
          (FactKey.PORTFOLIO_URL, re.compile(r"\b(?:portfolio|personal (?:web)?site|personal web ?page)\b")))


def _link(t: str) -> FactKey | None:
    if len(t) > 90 or re.search(r"\b(?:hear|heard|message|describe|how|experience|worked|recruiter)\b", t):
        return None
    return next((k for k, rx in _LINKS if rx.search(t)), None)


def _names_this_company(t: str, company: str) -> bool:
    words = [w for w in plain(company).split() if len(w) > 2 and w not in {"the", "inc", "ltd", "limited", "private", "pvt", "data", "labs", "technologies", "software", "group", "india"}]
    return bool(words and words[0] in t.split()) or bool(re.search(r"\b(?:here|us|our (?:company|organi[sz]ation|group)|this (?:company|organi[sz]ation)|the company|with us)\b", t))


def subject(label: str, *, company: str = "", techs: bool = False) -> FactKey | Ask | None:
    """What the question asks for, or None when no rule is sure. ``techs``: it names a technology ("years of Java")."""
    whole = plain(label)
    t = plain(without_hints(label)) or whole
    if not t:
        return None
    if key := _link(t):
        return key
    if _SPONSOR.search(t):
        return FactKey.VISA_SPONSORSHIP
    if _MAY_WORK.search(t) and not re.search(r"\bsource of\b", t):
        return FactKey.WORK_AUTHORIZATION
    if _AGE.search(t):
        return FactKey.OVER_18
    if _HEARD.search(t) and _HEARD_ASKS.search(t):
        return Ask.HEARD
    if re.search(rf"\b{_PAY}\b", t) and (key := _pay(t, whole)):
        return key
    if key := _notice(t, whole):
        return key
    if _WORKS_NOW.search(t):
        return Ask.EMPLOYED
    if _CONDITIONAL.search(t) or (_OFFICIAL.search(t) and not re.search(r"\bname\b", t)):
        return None  # "If you answered yes, ...": what stands above it decides
    if key := _name(t, whole):
        return key
    if _KNOWS.search(t) and _EMPLOYED.search(t) and re.search(r"^(?:do|are|have|is|to|does|did|were)\b", t):
        return FactKey.KNOWS_SOMEONE
    if key := _experience(t, techs, whole):
        return key
    if key := _employer(t):
        return key
    if _WORKED.search(t) and _BEFORE.search(t) and not _NOT_WORKED.search(t) and _names_this_company(t, company) and re.search(r"^(?:have|are|do|were|did|has)\b", t):
        return Ask.WORKED_HERE
    places = places_in(label)
    if _TWO_QUESTIONS.search(t):
        return None
    if _LIVES_IN.search(t) and places and not _MOVE.search(t) and not re.search(r"\binterview\b", t):
        return Ask.BASED_IN
    if _MOVE.search(t) and not _MOVE_HELP.search(t):
        return FactKey.WILLING_TO_RELOCATE
    if _OFFICE.search(t) and not _SHIFT.search(whole) and re.search(r"\b(?:are|would|can|will|is|do) (?:you|this|that)\b", t) and not re.search(r"\b(?:prefer|remote(?:ly)?)\b", t):
        return FactKey.OFFICE_WORK
    if places and _PLACE_ASKED.search(t) and re.search(r"\b(?:work\w*|location)\b", t) and not _SHIFT.search(whole) and re.search(r"\b(?:are|would|can|will) you\b", t):
        return Ask.PLACE_OK
    return _place(t, whole, places)


# Short labels that ask for one thing under many names. An answer saved under one of them is the answer to all.
_PLACE_OF_STUDY = r"(?:school|college|university|institut(?:e|ion)|alma mater)"
_ONE_THING = (
    ("school", re.compile(rf"^(?:please )?(?:(?:enter|mention|name of|your|the|highest|last|latest|current) )*{_PLACE_OF_STUDY}(?: (?:or |and )?{_PLACE_OF_STUDY})*(?: name| attended| you attended| graduated from)*$|"
                          rf"^(?:which|what) {_PLACE_OF_STUDY} (?:did|do|have) you (?:attend|attended|graduate from|go to|study (?:at|in))$|^where did you (?:study|graduate|go to college)$")),
    ("discipline", re.compile(r"^(?:your |the )*(?:discipline|major|field of study|area of study|speciali[sz]ation|branch|stream|course of study)(?: of (?:study|degree))?$|^what (?:is|was) your (?:major|field of study|discipline|speciali[sz]ation)$")),
    ("degree", re.compile(r"^(?:your |the |highest |latest )*(?:degree|level of education|educational qualification|degree (?:type|name|obtained|earned))(?: completed| obtained| earned)?$")),
)


def one_thing(question: str) -> str | None:
    """"school" for "University", "College name" and "Which university did you attend?", else None."""
    t = plain(without_hints(question))
    return next((name for name, rx in _ONE_THING if rx.search(t)), None)


def names_another_country(label: str, home: str) -> bool:
    """"Are you authorized to work in the United States?" for someone in India. Examples in brackets don't count."""
    t = re.sub(r"\b(?:e\.? ?g|for example|such as)\b.*", " ", plain(without_hints(label)))
    t = re.sub(r"\boutside (?:of )?the (?:us|united states)\b", " ", t)
    return any(plain(m) != plain(home) for m in _ELSEWHERE.findall(t) if m not in {"us"}) or bool(re.search(r"\bin the us\b|\bin the u\.s\b", t))
