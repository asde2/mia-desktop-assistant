"""Мия 4.0: язык тела: какое лицо и жест подходят к фразе.

Команда для страницы с 3D-моделью: («face» | «gesture», имя, миллисекунды).
"""
from __future__ import annotations

import re

_TAG_MOVES: dict[str, tuple[str, str]] = {
    "удивлённо": ("face", "shock"), "удивленно": ("face", "shock"),
    "смеётся": ("face", "happy"), "смеется": ("face", "happy"), "смеясь": ("face", "happy"),
    "радостно": ("face", "happy"), "весело": ("face", "happy"),
    "задумчиво": ("gesture", "think"), "вздыхает": ("gesture", "comfort"),
}
_STYLE_MOVES: dict[str, tuple[str, str]] = {
    "playful": ("face", "happy"), "mischievous": ("face", "happy"), "sultry": ("face", "shy"),
    "warm": ("gesture", "nod"), "sad": ("gesture", "comfort"), "tired": ("gesture", "comfort"),
    "offended": ("face", "pout"), "angry": ("face", "pout"),
}
_COMMANDS = (
    (re.compile(r"^(?:потанцуй|станцуй|давай танцевать|танцуй)\b"), ("gesture", "dance", 14000), "Смотри, как умею!", "playful"),
    (re.compile(r"^(?:помаши|помаши мне|помаши ручкой|помаши рукой)$"), ("gesture", "wave", 3500), "Ни хао-о!", "playful"),
    (re.compile(r"^(?:поклонись|сделай поклон)$"), ("gesture", "bow", 1900), "Прошу.", "warm"),
    (re.compile(r"^(?:улыбнись|улыбнись мне)$"), ("face", "happy", 4000), "Вот так?", "warm"),
    (re.compile(r"^(?:поспи|иди спать|ложись спать)$"), ("gesture", "sleep", 600000), "Вань ань… Разбудишь, если что.", "night"),
    (re.compile(r"^(?:проснись|просыпайся)$"), ("gesture", "", 0), "М-м? Я не спала! Почти.", "warm"),
)
PET_LINES = (
    ("М-м, приятно. Ещё чуть-чуть…", "warm"), ("Хи-хи, щекотно!", "playful"),
    ("Осторожно, плавнички!", "playful"), ("Ну всё, я растаяла.", "warm"),
    ("Хао ба, пять минут на глажку разрешаю.", "mischievous"),
)
PET_ENOUGH = (("Айя, хватит, причёску растреплешь!", "mischievous"), ("Так, у меня сейчас плавник отвалится от нежности.", "mischievous"))
PET_OFFENDED = ("Не подлизывайся. Я ещё немножко обижена.", "offended")


def move_for(style: str | None, tag: str | None, seconds: float) -> tuple[str, str, int] | None:
    """Движение для фразы длиной ``seconds``; None — говорить без особого жеста."""
    move = _TAG_MOVES.get(str(tag or "").casefold()) or _STYLE_MOVES.get(str(style or ""))
    if move is None:
        return None
    limit = {"shock": 1100, "nod": 1300}.get(move[1], 6000)
    return move[0], move[1], int(max(700, min(limit, seconds * 1000)))


def command(text: str) -> tuple[tuple[str, str, int], str, str] | None:
    """(движение, ответ, стиль голоса) для «потанцуй», «помаши», «поспи»."""
    norm = re.sub(r"[^\w\s]+", " ", str(text or "").casefold().replace("ё", "е"))
    norm = " ".join(re.sub(r"\b(?:мия|миа|пожалуйста)\b", " ", norm).split())
    for pattern, move, answer, style in _COMMANDS:
        if pattern.match(norm):
            return move, answer, style
    return None


_EFFECTS = (
    (re.compile(r"^(?:пусть (?:идет|пойдет) снег|включи снег|сделай снег|хочу снег)$"), "snow", 60000, "Смотри, снег! Прямо на рабочем столе."),
    (re.compile(r"^(?:салют|включи салют|сделай салют|конфетти|празднуем)$"), "confetti", 1200, "Ура-а-а!"),
)


def effect_command(text: str) -> tuple[str, int, str] | None:
    """(эффект, миллисекунды, ответ) для «пусть идёт снег» и «салют»."""
    norm = re.sub(r"[^\w\s]+", " ", str(text or "").casefold().replace("ё", "е"))
    norm = " ".join(re.sub(r"\b(?:мия|миа|пожалуйста)\b", " ", norm).split())
    return next(((name, ms, answer) for pattern, name, ms, answer in _EFFECTS if pattern.match(norm)), None)


__all__ = ["move_for", "command", "effect_command", "PET_LINES", "PET_ENOUGH", "PET_OFFENDED"]
