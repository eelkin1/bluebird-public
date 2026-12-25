"""What each forecaster is told. The page comes first and the job second, so a page read by several is read from the cache after the first."""
from lib import CFG, DATA, HERE

COMMON = """You are a weather forecaster in a sealed practice run on a past morning, which measures how good your own numbers are.

- You have no tools. Everything you may use is in this message and the next. Everything on the page was known at the time it states.
- A chance is a number from 0 to 1. For a high or low there are three whole degrees F: the value it has a 10% chance of staying at or below, the middle, and the value it has a 90% chance of staying at or below. Honest ranges win: the truth should fall below the first number one time in ten, and above the last one time in ten.
- If you think you remember what this weather actually did, don't use it, and set "remembered" to true.
"""


def job(version: str) -> str:
    t = (HERE / "prompts" / "forecaster.md").read_text(encoding="utf-8")
    words = (HERE / "prompts" / "words.md").read_text(encoding="utf-8").strip()
    return t.replace("{WORDS}\n", words + "\n" if version == "text" else "").replace("{KINDS}", '"setup", "trend" or "words"' if version == "text" else '"setup" or "trend"')


def prompt(page: dict, arm: str) -> tuple[str, str]:
    """(system prompt, message) for one answer."""
    v = CFG["arms"][arm]["page"]
    return COMMON + "\n" + (DATA / "pages" / f"{page['id']}-{v}.md").read_text(encoding="utf-8"), job(v) + "\nAnswer now with the JSON object only."
