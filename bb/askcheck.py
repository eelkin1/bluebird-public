"""    "stop always thinking about snow first. Answer what i ask ... Make sure this stuff is answering whats being asked,
    not only thinking about snow, and labelling its numbers." """

from __future__ import annotations

import re

from bb import config

NUMBER = {"half an": 0.5, "a half": 0.5, "an": 1, "a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "eight": 8, "ten": 10, "twelve": 12}
_N = r"(\d+(?:\.\d+)?|half an|a half|an|a|one|two|three|four|five|six|eight|ten|twelve)"
_UNIT = r"(inch(?:es)?|in\b|\"|”|mph|°\s?F?|degrees|feet|foot|ft\b)"
MORE = r"(?:\+|\s?plus|\s+or\s+more|\s+or\s+(?:higher|stronger|colder|warmer|hotter|below|above))"
LINE = re.compile(rf"(?:\b(?:over|above|below|under|more than|at least)\s+)?\b{_N}\s*\+?\s*(?:or more\s+)?{_UNIT}", re.I)
# "3 inches or more", "3+ inches", "an inch of snow or more", "at least 2 inches": the line of a chance, not an amount
AS_LINE = re.compile(rf"\b(?:{_N}\s*(?:\+|or more)\s*{_UNIT}|{_N}\s*{_UNIT}(?:\s+of\s+(?:new\s+)?\w+)?\s*{MORE}|(?:at least|over|more than|reach(?:es|ing)?|top(?:s|ping)?)\s+{_N}\s*{_UNIT})", re.I)
INCHES = re.compile(rf"\b{_N}\s*(?:inch(?:es)?|in\b|\"|”)", re.I)
PCT = re.compile(r"\d+(?:\.\d+)?\s?%")
ODDS = re.compile(r"\d+(?:\.\d+)?\s?%|\b(no chance|ruled out|almost certain|certain to)\b", re.I)
CLOCK = re.compile(r"\b\d{1,2}(:\d{2})?\s?(am|pm)\b|\b(morning|afternoon|evening|overnight|midnight|noon|midday|dawn|night)\b", re.I)
DAYS = re.compile(r"\b(mon|tue|wed|thu|fri|sat|sun)[a-z]*\b|\b(today|tonight|tomorrow|christmas(?: eve| day)?)\b", re.I)
DAY_ODDS = re.compile(rf"(?:{DAYS.pattern})[^%;]{{0,24}}?\d\s?%", re.I)
ALL_DAYS = re.compile(r"\b(every|all|none of|neither)( of)?( the| these| those)?( \w+)? (days?|nights?)\b", re.I)          # "Every night is under 10%"
OTHER_DAYS = re.compile(r"\b(other|rest|remaining)\b[^.;%]{0,40}\b(days?|nights?|weeks?)\b|\b(the rest|the others|everything else)\b", re.I)
SAME = re.compile(r"\b(unchanged|hasn['’]t (changed|moved)|haven['’]t (changed|moved)|no change|the same|held steady|steady)\b", re.I)
MOVED = re.compile(r"\b(up|down|rose|risen|fell|fallen|dropped|climbed|moved|was|were|from)\b", re.I)
EARLIER = re.compile(r"\b(this morning|earlier|yesterday|last night|before|since|at \d{1,2}(:\d{2})?\s?(am|pm))\b", re.I)
CANT = re.compile(r"\b(no|not a|without a|can['’]t give|can['’]t put|don['’]t have a?n?|couldn['’]t)\b[^.]{0,60}\b(number|chance|odds|total|percentage|figure|compare)\b", re.I)
_GO = r"(?:drive|leave|go|travel|fly|head|set (?:out|off)|depart|come|wait|cancel|postpone|stay)"
ASKS_ADVICE = re.compile(rf"\bshould (?:i|we|they|he|she|(?:my|our|the) \w+)\b[^.?!]{{0,40}}\b{_GO}\b|\b(?:is|will) it (?:be )?(?:safe|ok|okay|wise|smart)\b"
                         rf"|\b(?:safe|safest|best) (?:time |day )?(?:for \w+ )?to {_GO}\b", re.I)
ASKS_ODDS = re.compile(r"\b(odds|chances?|likelihood|probability|percent\w*|how (?:much|likely|many))\b", re.I)
SAME_AGAIN = re.compile(r"^\W*(?:on|at|in|by|for) [^:%]{2,60}: ", re.I)                    # "On Monday, at Oakport: unlikely (35%)" after the same line's Sunday
HIGH_WIND = re.compile(r"\bhigh(?:est)?(?= (?:winds?|gusts?|surf|seas|waves?|water)\b)", re.I)        # "high winds" is no temperature
WHAT_ELSE = re.compile(r"\b(members?|runs?|storms?|warning|watch|advisory|power|roads?|delays?|surge|tide|humidity)\b", re.I)


def _c() -> dict:
    return config.load("askcheck")


def kinds(text: str) -> list[str]:
    text = HIGH_WIND.sub("strong", str(text or ""))
    return [k for k, pat in _c()["kinds"].items() if re.search(pat, text, re.I)]


def _value(n: str) -> float:
    n = n.lower()
    return float(NUMBER[n]) if n in NUMBER else float(n)


def _sentences(text: str) -> list[str]:
    """Sentences and lines; a decimal point or "10 a.m." doesn't end one."""
    t = re.sub(r"\b([ap])\.m\.", r"\1m", str(text or ""), flags=re.I)
    return [s.strip() for s in re.split(r"(?<=[.!?])[*_)\"”]*\s+(?=[*_\"“(]*[A-Z0-9])|\n+", t) if s and s.strip()]


def parts(question: str, said: str = "") -> list[dict]:
    """What the question asks for."""
    c = _c()
    text = " ".join(str(question or "").split())
    named = [k for k in kinds(text) if k != "sky"]
    if not named and re.search(c["not_a_forecast"], text, re.I):     # "Why do the models disagree?" asks for reasons, not a number
        return []
    if said and not named and not re.search(c["wants"]["change"], text, re.I):
        before = parts(said)
        return before + ([] if any(p["want"] == "general" for p in before) else [{"want": "general"}])
    advice = [s for s in _sentences(text) if ASKS_ADVICE.search(s)]
    if advice:
        # a sentence that asks what to do asks for no odds unless it says so; the rest of the question is read as ever
        rest = " ".join(s for s in _sentences(text) if s not in advice or ASKS_ODDS.search(s))
        more = _asked(rest, kinds(rest)) if any(re.search(pat, rest, re.I | re.M) for pat in c["wants"].values()) else []
        return [{"want": "advice"}] + more + [{"want": "about", "kind": k} for k in named if k not in {p.get("kind") for p in more}]
    return _asked(text, named)


def _asked(text: str, named: list[str]) -> list[dict]:
    c, out, named = _c(), [], [k for k in named if k != "sky"]
    for want in ("chance", "amount", "timing", "daily", "change"):
        if not re.search(c["wants"][want], text, re.I | re.M):
            continue
        near = [s for s in _sentences(text) if re.search(c["wants"][want], s, re.I | re.M)]
        here = [k for s in near for k in kinds(s) if k != "sky"] or named
        if want == "amount" and set(here) & {"rain", "snow", "ice"}:      # "how much did it rain, and is this normal?"
            here = [k for k in here if k != "temp"]
        for k in dict.fromkeys(here):
            out.append({"want": want, "kind": k})
    lines = [m for m in LINE.finditer(text) if AS_LINE.search(text[max(0, m.start() - 12): m.end() + 24])]
    for m in lines:
        sent = next((s for s in _sentences(text) if m.group(0) in s), text)
        k = next(iter([x for x in kinds(sent) if x != "sky"]), None)
        if k:
            out = [p for p in out if not (p["want"] == "chance" and p["kind"] == k and "line" not in p)]
            out.append({"want": "chance", "kind": k, "line": " ".join(m.group(0).replace("+", " ").split())})
    if re.search(c["wants"]["general"], text, re.I):
        out.append({"want": "general"})
    if not out:                                       # "How's it looking for snow?": the chance of it
        out = [{"want": "chance", "kind": k} for k in named]
    return out


def _has(kind: str, text: str) -> bool:
    return kind in kinds(text)


def _says_line(line: str, sentence: str) -> bool:
    m = LINE.search(line)
    want = _value(m.group(1))
    unit = "in" if re.match(r"in|\"|”", m.group(2), re.I) else m.group(2)[:2].lower()
    return any(abs(_value(x.group(1)) - want) < 1e-6 and ("in" if re.match(r"in|\"|”", x.group(2), re.I) else x.group(2)[:2].lower()) == unit
               for x in LINE.finditer(sentence))


def _about(k: str, sents: list[str], i: int) -> bool:
    """Sentence i is about kind k: it names it, or it names no weather and the one before it did."""
    return _has(k, sents[i]) or (i > 0 and not kinds(sents[i]) and _has(k, sents[i - 1]))


def _covered(p: dict, sents: list[str], alone: bool = False) -> bool:
    want, k = p["want"], p.get("kind")
    mine = [s for i, s in enumerate(sents) if k and (_about(k, sents, i) or alone and want in ("amount", "timing") and not kinds(s) and re.search(r"\d", s))]
    if want == "advice":
        return True
    if want == "about":
        return any(_has(k, s) for s in sents)
    if want == "general":
        text = " ".join(sents)
        return all(any(_has(k, text) for k in ([need] if isinstance(need, str) else need)) for need in _c()["general_needs"])
    if want == "chance":
        if p.get("line"):
            return any(ODDS.search(s) and _says_line(p["line"], s) for s in mine)
        return any(ODDS.search(s) for s in mine)
    if want == "amount":
        return any(INCHES.search(AS_LINE.sub(" ", s)) for s in mine)
    if want == "timing":
        return any(CLOCK.search(s) for s in mine)
    if want == "daily":
        said = [s for s in sents if s in mine or alone and not kinds(s)]          # "Wednesday is next at 65%" needs no "low"
        if any(ALL_DAYS.search(s) and PCT.search(s) for s in said):
            return True
        if any(OTHER_DAYS.search(s) and PCT.search(s) for s in said) and any(DAYS.search(s) and PCT.search(s) for s in said):
            return True
        return sum(bool(DAYS.search(s) and ODDS.search(s)) for s in mine) >= 2 or any(len(DAY_ODDS.findall(s)) >= 2 for s in mine)
    if want == "change":
        return any((SAME.search(s) and PCT.search(s)) or (len(PCT.findall(s)) >= 2 and MOVED.search(s) and EARLIER.search(s)) for s in mine)
    return True


SAY = {"chance": "the chance of {k} as a percentage", "amount": "how much {k}, as an amount or a range",
       "timing": "when the {k} starts or stops", "daily": "the chance of {k} for each day, day by day",
       "change": "what the chance of {k} was before and what it is now", "general": "the general weather: temperatures, rain or snow, and wind",
       "advice": "what to do, as a plain call", "about": "what the {k} will do"}
NAME = {"temp": "a freeze, cold or heat", "thunder": "thunderstorms", "flood": "flooding", "sky": "cloud or sun"}


def ask_words(p: dict) -> str:
    if p.get("line"):
        return f"the chance of {p['line']} or more of {p['kind']}" if p["kind"] in ("rain", "snow", "ice") else f"the chance of {p['line']} ({NAME.get(p['kind'], p['kind'])})"
    return SAY[p["want"]].format(k=NAME.get(p.get("kind"), p.get("kind")))


def unlabelled(answer: str) -> list[str]:
    """Sentences with a percentage that never say what it is a chance of."""
    s = _sentences(answer)
    out, last = [], -9                        # `last`: the newest sentence that names its weather, or leans on one that does
    for i, x in enumerate(s):
        # "That's 35%", "the European says 45%", "an inch or more: 20%" lean on the sentence before
        leans = i - last == 1 and (re.search(r"^\W*(that|it|those|this)\b|\bit(['’]s| is| was)\b|\b(european|american|canadian|weathernext)\b", x, re.I) or SAME_AGAIN.search(x) or LINE.search(x) or OTHER_DAYS.search(x))
        if PCT.search(x) and not kinds(x) and not WHAT_ELSE.search(x) and not leans:
            out.append(x[:160])
        elif kinds(x) or leans and PCT.search(x):
            last = i
    return out


def check(question: str, answer: str, said: str = "", want: list[dict] | None = None, details: str = "") -> dict:
    """{ok, parts, missing [part], cant [part], unlabelled [sentence], lead}."""
    asked = want if want is not None else parts(question, said)
    sents = _sentences(answer)
    alone = len({p.get("kind") for p in asked}) == 1
    whole = sents + _sentences(details)
    gone = [p for p in asked if not _covered(p, whole, alone)]
    cant = [p for p in gone if any(CANT.search(s) for s in whole)]
    named = {p["kind"] for p in asked if p.get("kind")}
    first = next((s for s in sents if PCT.search(s) and kinds(s)), None)
    general = any(p["want"] in ("general", "advice") for p in asked) and not any(p.get("line") for p in asked)
    lead = first[:160] if named and first and not general and not (named & set(kinds(first))) else None
    un = unlabelled(answer)
    return {"ok": not gone and not un and not lead, "parts": asked, "missing": [p for p in gone if p not in cant], "cant": cant,
            "unlabelled": un, "lead": lead}


def why(c: dict) -> str:
    """What to change, in one paragraph for the writer."""
    out = []
    gone = c["missing"] + c["cant"]
    if gone:
        out.append("He asked for " + "; ".join(ask_words(p) for p in gone) + ", and the answer doesn't give it. Put it in, first; "
                   "if no tool gives that number, say so in plain words and give the nearest thing you do have")
    if c["lead"]:
        out.append(f"The first number is about weather he didn't ask about (\"{c['lead']}\"): lead with what he asked")
    for s in c["unlabelled"][:3]:
        out.append(f"Say what this is the chance of: \"{s}\"")
    return ". ".join(out)
