"""Снятие обращения к Мие без порчи математических операторов в тексте.

``app.voice.wake.strip_wake`` возвращает нормализованный остаток (без знаков
препинания и символов вроде ``+ * / -``), что удобно для голосовых команд, но
для автоответчика губит примеры «сколько будет 2+2?». Здесь обращение
находится тем же fuzzy-механизмом, а вырезается из исходной строки с
сохранением регистра и знаков.
"""
from __future__ import annotations

import re

from ..voice import wake as wake_mod


def _patterns(wake_words) -> list[re.Pattern[str]]:
    unique: set[str] = set()
    for word in wake_words or ():
        value = " ".join(str(word or "").strip().casefold().replace("ё", "е").split())
        if value:
            unique.add(value)
    patterns: list[re.Pattern[str]] = []
    for word in sorted(unique, key=len, reverse=True):
        parts = [re.escape(part) for part in re.split(r"[\s\-]+", word) if part]
        if not parts:
            continue
        body = r"[\s\-]+".join(parts)
        patterns.append(re.compile(rf"(?<!\w){body}(?!\w)", re.IGNORECASE))
    return patterns


def strip_wake_preserving(text: str, wake_words=None) -> tuple[bool, str]:
    """Return ``(found, remainder)`` preserving original characters in the rest."""
    raw = str(text or "")
    if not raw.strip():
        return False, ""
    words = list(wake_words) if wake_words else list(wake_mod.DEFAULT_WAKE)
    found, normalized_rest = wake_mod.strip_wake(raw, words)
    if not found:
        return False, ""
    for pattern in _patterns(words):
        match = pattern.search(raw)
        if not match:
            continue
        before = re.sub(r"[\s,;:!?—–\-]+$", "", raw[: match.start()])
        after = re.sub(r"^[\s,;:!?—–\-]+", "", raw[match.end() :])
        rest = f"{before} {after}" if before and after else (before or after)
        rest = re.sub(r"\s+", " ", rest).strip()
        return True, rest
    # Fuzzy-вариант (например, «Мияя») — запасной нормализованный остаток.
    return True, normalized_rest


__all__ = ["strip_wake_preserving"]
