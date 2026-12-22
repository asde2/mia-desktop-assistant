"""Wake-word handling: normalize what Whisper heard and find "Дипсик" in it."""
from __future__ import annotations

import difflib
import re

DEFAULT_WAKE = ["дипсик", "дипси", "дип сик", "дипсикк", "дипсике", "deepseek", "дип сикк"]

_FILLERS = ("эй", "хей", "окей", "слушай", "алло", "привет", "ну")
_PUNCT = re.compile(r"[^\w\s]+", re.UNICODE)


def normalize(text: str) -> str:
    text = text.lower().replace("ё", "е")
    text = _PUNCT.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def _targets(words: list[str]) -> list[str]:
    out: list[str] = []
    for word in words:
        norm = normalize(word).replace(" ", "")
        if norm:
            out.append(norm)
    return out


def strip_wake(text: str, wake_words: list[str] | None = None) -> tuple[bool, str]:
    """Return (found, remainder). Matches the start of the phrase, fuzzily."""
    wake_words = wake_words or DEFAULT_WAKE
    norm = normalize(text)
    if not norm:
        return False, ""
    tokens = norm.split()
    targets = _targets(wake_words)

    def matches(candidate: str) -> bool:
        for target in targets:
            if candidate == target:
                return True
            if abs(len(candidate) - len(target)) > 2:
                continue
            if difflib.SequenceMatcher(None, candidate, target).ratio() >= 0.84:
                return True
        return False

    # The name can come first ("Мия, открой…"), after a filler ("эй, Мия…")
    # or at the end ("привет, Мия!"), so scan the first few tokens.
    for start in range(min(4, len(tokens))):
        for take in (1, 2):
            if start + take > len(tokens):
                break
            candidate = "".join(tokens[start : start + take])
            if matches(candidate):
                rest_tokens = tokens[:start] + tokens[start + take :]
                # fillers stay in the remainder on purpose: "привет, Мия" should
                # become the command "привет", not an empty phrase.
                return True, " ".join(rest_tokens).strip()
    return False, ""


def is_stop(text: str) -> bool:
    norm = normalize(text)
    return any(word in norm for word in ("стоп", "хватит", "замолчи", "тихо", "отмена", "перестань"))


def is_yes(text: str) -> bool:
    norm = normalize(text)
    return bool(re.search(r"\b(да|ага|конечно|верно|точно|давай|угу|подтверждаю)\b", norm))


def is_no(text: str) -> bool:
    norm = normalize(text)
    return bool(re.search(r"\b(нет|не надо|отмена|неа|отставить|не подтверждаю)\b", norm))
