"""K-ville safety wording (Product Document §19 Rules; level 2.4)."""

from __future__ import annotations

import re

from bb import config


class Unsafe(ValueError):
    pass


def _cfg() -> dict:
    return config.load("kville")["safety"]


def banned_hits(text: str, cfg: dict | None = None) -> list[str]:
    pats = (cfg or _cfg())["banned_patterns"]
    norm = re.sub(r"\s+", " ", text.replace("’", "'"))
    return [p for p in pats if re.search(p, norm, re.IGNORECASE)]


def check_text(text: str, cfg: dict | None = None) -> None:
    hits = banned_hits(text, cfg)
    if hits:
        raise Unsafe(f"banned wording ({hits[0]})")


def check_push(text: str, card_pct: int, cfg: dict | None = None) -> str:
    """A K-ville push: prefix, banned phrases, and every percentage equals the card's."""
    cfg = cfg or _cfg()
    if not text.startswith(cfg["push_prefix"]):
        raise Unsafe(f"push must start {cfg['push_prefix']!r}")
    check_text(text, cfg)
    pcts = [int(x) for x in re.findall(r"(\d{1,3})\s*%", text)]
    if not pcts:
        raise Unsafe("push carries no number")
    if pcts[0] != card_pct:
        raise Unsafe(f"push says {pcts[0]}%, card says {card_pct}%")
    return text


def push_text(night_label: str, card_pct: int, why: str, cfg: dict | None = None) -> str:
    """The only K-ville push template: checked before it is returned."""
    cfg = cfg or _cfg()
    text = f"{cfg['push_prefix']} {night_label}: {card_pct}% chance of grace by the shift start. {why}"
    return check_push(text, card_pct, cfg)
