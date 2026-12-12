"""Picks which chat model answers a message: the fast one for everyday chat, the main one for hard work."""
import re

HARD = re.compile(
    r"code|कोड|bug|बग|error|एरर|script|स्क्रिप्ट|research|रिसर्च|विश्लेषण|analy[sz]e|compare|तुलना|"
    r"plan|योजना|essay|function|\bapi\b|sql|regex|debug|algorithm|एल्गोरिथ्म", re.I)


def choose(settings: dict, text: str, has_images: bool) -> str:
    main, fast = settings["model"], settings.get("fast_model") or ""
    if not settings.get("auto_route") or not fast or fast == main:
        return main
    hard = has_images or len(text) > 500 or "```" in text or bool(HARD.search(text))
    return main if hard else fast
