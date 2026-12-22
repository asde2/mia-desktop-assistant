"""Мия 3.1: мини-игры — «камень, ножницы, бумага» и русские загадки.

Всё локально: сеть не нужна, состояние живёт в памяти процесса (счёт игры и
текущая загадка).  Для тестов есть :func:`reset_state`, а классы
:class:`RockPaperScissors` и :class:`RiddleGame` принимают ``rng``.
"""
from __future__ import annotations

import logging
import random
import re
import threading
from collections import deque
from typing import Any

log = logging.getLogger("games")

RNG: random.Random = random.Random()
RECENT_LIMIT = 5

CHOICES = ("камень", "ножницы", "бумага")
_BEATS = {"камень": "ножницы", "ножницы": "бумага", "бумага": "камень"}
_CHOICE_TOKENS = {
    "камень": "камень", "камня": "камень", "каменю": "камень",
    "stone": "камень", "rock": "камень",
    "ножницы": "ножницы", "ножниц": "ножницы", "ножницами": "ножницы",
    "scissors": "ножницы",
    "бумага": "бумага", "бумагу": "бумага", "бумагой": "бумага", "бумаге": "бумага",
    "paper": "бумага",
}

_RPS_SEQ = "камень ножницы бумага"
_NO_RIDDLE_HINT = "Сейчас нет загадки. Скажи «загадай загадку»."
_NO_GUESS_HINT = "Напиши ответ после слова «ответ», например: «ответ лук»."
_WRONG_GUESS = "Не угадала. Попробуй ещё или скажи „сдаюсь“."

_SCORE_TRIGGERS = frozenset({
    "счет", "счет игры", "покажи счет", "покажи счет игры", "какой счет",
    "какой счет игры", "счет в игре", "покажи результат игры", "результат игры",
    "счет кнб", "счет камень ножницы бумага", "покажи счет кнб",
})
_RESET_TRIGGERS = frozenset({
    "сбрось счет", "сбрось счет игры", "обнули счет", "сбрось результат",
    "сбрось результат игры", "начни игру заново", "новая игра",
    "начни заново игру", "сброс счета", "сбрось очки",
})
_RIDDLE_ASK_EXACT = frozenset({
    "загадка", "загадки", "загадай загадку", "загадай мне загадку",
    "загадай еще загадку", "загадай мне еще загадку", "загадай новую загадку",
    "загадай мне новую загадку", "загадай ка загадку", "загадай ка мне загадку",
    "давай загадку", "дай загадку", "хочу загадку", "можно загадку",
    "еще загадку", "новую загадку", "давай еще загадку", "давай загадаем загадку",
    "сыграем в загадки", "давай поиграем в загадки", "поиграем в загадки",
})
_RIDDLE_ASK_RE = re.compile(
    r"^(?:(?:а\s+)?(?:загадай|давай|дай|хочу|можно|сыграем|поиграем)\b.*\bзагадк[ауи]\b"
    r"|(?:еще|новую)\s+загадку)$"
)
_GUESS_RE = re.compile(r"^(?:ответ|отгадка|мой\s+ответ)\s+(?P<guess>.+)$")
_NO_GUESS_WORDS = frozenset({"ответ", "отгадка", "мой ответ"})

_POLITE_RE = re.compile(r"\b(?:пожалуйста|пожалуй|плиз)\b")


class GamesError(ValueError):
    """Ошибка игровой команды (с понятным пользователю текстом)."""


def _norm_cmd(text: Any) -> str:
    raw = str(text or "").casefold().replace("ё", "е")
    raw = re.sub(r"[^a-zа-я0-9]+", " ", raw)
    raw = _POLITE_RE.sub(" ", raw)
    return " ".join(raw.split())


# ----------------------------------------------------- камень-ножницы-бумага
def normalize_choice(value: Any) -> str | None:
    """«Ножницы!» / «бумагу» / «rock» → канонический ход или ``None``."""
    if not isinstance(value, str):
        return None
    s = _norm_cmd(value)
    if s in _CHOICE_TOKENS:
        return _CHOICE_TOKENS[s]
    return None


def parse_rps(text: Any) -> tuple[bool, str | None] | None:
    """Распознать «камень ножницы бумага [мой ход]».

    Возвращает ``(True, ход_пользователя_или_None)`` либо ``None``, если это
    не запрос игры.  Ход пользователя можно указать после фразы («камень
    ножницы бумага, я выбираю ножницы») или до неё.
    """
    if not isinstance(text, str):
        return None
    s = _norm_cmd(text)
    if _RPS_SEQ not in s:
        return None
    rest = " ".join(s.replace(_RPS_SEQ, " ").split())
    user_choice: str | None = None
    for token in rest.split():
        if token in _CHOICE_TOKENS:
            user_choice = _CHOICE_TOKENS[token]
            break
    return True, user_choice


def judge(user_move: str, mia_move: str) -> str:
    """Исход раунда с точки зрения пользователя: ``win`` / ``loss`` / ``draw``."""
    user = normalize_choice(user_move)
    mia = normalize_choice(mia_move)
    if user is None or mia is None:
        raise GamesError("Не знаю такого хода. Можно: камень, ножницы или бумага.")
    if user == mia:
        return "draw"
    return "win" if _BEATS[user] == mia else "loss"


class RockPaperScissors:
    """Сессия «камень, ножницы, бумага» со счётом побед/поражений/ничьих.

    ``wins``/``losses`` считаются с точки зрения пользователя:
    ``wins`` — его победы, ``losses`` — победы Мии.  ``rng=None`` означает
    использовать модульный :data:`RNG` в момент хода.
    """

    CHOICES = CHOICES

    def __init__(self, rng: random.Random | None = None) -> None:
        self._rng = rng
        self._lock = threading.RLock()
        self.wins = 0
        self.losses = 0
        self.draws = 0
        self.last_round: dict[str, Any] | None = None

    @property
    def rng(self) -> random.Random:
        return RNG if self._rng is None else self._rng

    @property
    def rounds(self) -> int:
        return self.wins + self.losses + self.draws

    # Синонимы на случай, если удобнее думать со стороны игрока/Мии.
    @property
    def player_wins(self) -> int:
        return self.wins

    @property
    def mia_wins(self) -> int:
        return self.losses

    @property
    def ties(self) -> int:
        return self.draws

    def reset(self) -> str:
        with self._lock:
            self.wins = self.losses = self.draws = 0
            self.last_round = None
            return self.score_text()

    def score_text(self) -> str:
        with self._lock:
            return f"Счёт: {self.wins}:{self.losses}, ничьих {self.draws}."

    def play(self, user_choice: str | None = None, mia_choice: str | None = None) -> str:
        """Сыграть раунд и вернуть готовый ответ со счётом."""
        with self._lock:
            rng = self.rng
            if user_choice is None:
                user = rng.choice(CHOICES)
            else:
                user = normalize_choice(user_choice)
                if user is None:
                    raise GamesError("Не знаю такого хода. Можно: камень, ножницы или бумага.")
            if mia_choice is None:
                mia = rng.choice(CHOICES)
            else:
                mia = normalize_choice(mia_choice)
                if mia is None:
                    raise GamesError("Не знаю такого хода. Можно: камень, ножницы или бумага.")

            outcome = judge(user, mia)
            if outcome == "win":
                self.wins += 1
                tail = "ты победил!"
            elif outcome == "loss":
                self.losses += 1
                tail = "я победила!"
            else:
                self.draws += 1
                tail = "ничья!"
            self.last_round = {
                "user": user, "mia": mia, "outcome": outcome,
                "score": f"{self.wins}:{self.losses}", "draws": self.draws,
            }
            return f"Ты: {user}, я: {mia} — {tail} {self.score_text()}"


# ----------------------------------------------------------------- загадки
def _riddle(num: int, question: str, answer: str, aliases: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "id": num, "question": question, "text": question,
        "answer": answer, "aliases": list(aliases),
    }


RIDDLES: list[dict[str, Any]] = [
    _riddle(1, "Сидит девица в темнице, а коса на улице.", "морковь", ("морковка",)),
    _riddle(2, "Без окон, без дверей полна горница людей.", "огурец"),
    _riddle(3, "Зимой и летом одним цветом.", "ель", ("ёлка", "елка", "сосна")),
    _riddle(4, "Два конца, два кольца, посередине гвоздик.", "ножницы", ("ножнички",)),
    _riddle(5, "Висит груша — нельзя скушать.", "лампочка", ("лампа",)),
    _riddle(6, "Не лает, не кусает, а в дом не пускает.", "замок", ("замочек",)),
    _riddle(7, "Всегда во рту, а не проглотишь.", "язык"),
    _riddle(8, "Течёт, течёт — не вытечет; бежит, бежит — не выбежит.", "река", ("речка", "ручей")),
    _riddle(9, "Над тобой и надо мной пролетел мешок с водой.", "облако", ("туча",)),
    _riddle(
        10,
        "Ночью по небу гуляю, тускло землю освещаю. Скучно, скучно мне одной, а зовут меня...",
        "луна", ("месяц",),
    ),
    _riddle(11, "Сто одёжек и все без застёжек.", "капуста"),
    _riddle(12, "Белая морковка зимой растёт.", "сосулька", ("ледышка", "лёд")),
    _riddle(
        13,
        "Сердитый недотрога живёт в глуши лесной. Иголок очень много, а нитки — ни одной.",
        "ёж", ("ежик", "ёжик"),
    ),
    _riddle(14, "Без рук, без ног, а ворота отворяет.", "ветер", ("ветерок",)),
]
RIDDLE_BANK = RIDDLES


def answer_matches(riddle: dict[str, Any], guess: str) -> bool:
    """Проверить ответ: регистр, «ё/е» и пунктуация не важны; вхождение допустимо."""
    g = _norm_cmd(guess)
    if not g:
        return False
    candidates = [riddle.get("answer", "")] + list(riddle.get("aliases") or [])
    for candidate in candidates:
        a = _norm_cmd(candidate)
        if a and a in g:
            return True
    return False


class RiddleGame:
    """Сессия загадок: одна активная загадка, без повторов подряд и недавних."""

    def __init__(self, rng: random.Random | None = None, bank: list[dict[str, Any]] | None = None) -> None:
        self._rng = rng
        self.bank = list(bank) if bank is not None else list(RIDDLES)
        self._lock = threading.RLock()
        self.active: dict[str, Any] | None = None
        self.last_id: Any = None
        self.recent: deque[Any] = deque(maxlen=max(0, min(RECENT_LIMIT, len(self.bank) - 1)))
        self.asked = 0
        self.solved = 0

    @property
    def rng(self) -> random.Random:
        return RNG if self._rng is None else self._rng

    def reset(self) -> None:
        with self._lock:
            self.active = None
            self.last_id = None
            self.recent.clear()
            self.asked = 0
            self.solved = 0

    def next_riddle(self) -> dict[str, Any]:
        with self._lock:
            if not self.bank:
                raise GamesError("Загадки закончились.")
            recent_ids = set(self.recent)
            candidates = [
                r for r in self.bank
                if r.get("id") not in recent_ids and r.get("id") != self.last_id
            ]
            if not candidates:
                self.recent.clear()
                candidates = [r for r in self.bank if r.get("id") != self.last_id] or list(self.bank)
            pick = self.rng.choice(candidates)
            self.recent.append(pick.get("id"))
            self.last_id = pick.get("id")
            self.active = pick
            self.asked += 1
            return pick

    def ask(self) -> str:
        riddle = self.next_riddle()
        return f"Загадка: {riddle['question']}"

    def check(self, guess: str) -> str | None:
        with self._lock:
            if self.active is None:
                return None
            if answer_matches(self.active, guess):
                answer = self.active["answer"]
                self.active = None
                self.solved += 1
                return f"Верно, это {answer}! Молодец."
            return _WRONG_GUESS

    def give_up(self) -> str | None:
        with self._lock:
            if self.active is None:
                return None
            answer = self.active["answer"]
            self.active = None
            return f"Правильный ответ: {answer}. В следующий раз обязательно получится!"


# ------------------------------------------------------------ общее состояние
_LOCK = threading.RLock()
_RPS = RockPaperScissors()
_RIDDLES = RiddleGame()


def reset_state() -> None:
    """Сбросить счёт игры и текущую загадку (для тестов и новой сессии)."""
    with _LOCK:
        _RPS.reset()
        _RIDDLES.reset()


def reset_game() -> str:
    with _LOCK:
        return _RPS.reset()


def reset_riddles() -> None:
    with _LOCK:
        _RIDDLES.reset()


def _is_ask_riddle(cmd: str) -> bool:
    return cmd in _RIDDLE_ASK_EXACT or bool(_RIDDLE_ASK_RE.match(cmd))


def handle(text: str, *, now=None, cfg=None) -> str | None:
    """Обработать игровую команду; ``None`` — фраза не наша."""
    try:
        if not isinstance(text, str) or not text.strip():
            return None
        cmd = _norm_cmd(text)
        with _LOCK:
            if cmd in _RESET_TRIGGERS:
                _RPS.reset()
                return "Счёт сброшен. Сыграем ещё?"
            if cmd in _SCORE_TRIGGERS:
                return _RPS.score_text()

            rps = parse_rps(text)
            if rps is not None:
                _, user_choice = rps
                return _RPS.play(user_choice)

            if _is_ask_riddle(cmd):
                return _RIDDLES.ask()

            guess_match = _GUESS_RE.match(cmd)
            if guess_match:
                guess = guess_match.group("guess").strip()
                if not guess:
                    return _NO_GUESS_HINT if _RIDDLES.active is not None else None
                if _RIDDLES.active is None:
                    # «ответ на письмо…» без активной загадки — не наше дело.
                    return _NO_RIDDLE_HINT if cmd.startswith("отгадка") else None
                return _RIDDLES.check(guess)

            if cmd in _NO_GUESS_WORDS:
                if _RIDDLES.active is not None:
                    return _NO_GUESS_HINT
                return _NO_RIDDLE_HINT if cmd == "отгадка" else None

            if cmd == "сдаюсь":
                if _RIDDLES.active is not None:
                    return _RIDDLES.give_up()
                return _NO_RIDDLE_HINT

            return None
    except Exception as exc:  # noqa: BLE001 — handle никогда не бросает наружу
        log.debug("games handle failed: %s", type(exc).__name__)
        return None


__all__ = [
    "GamesError", "RNG", "CHOICES", "RIDDLES", "RIDDLE_BANK", "RockPaperScissors",
    "RiddleGame", "normalize_choice", "parse_rps", "judge", "answer_matches",
    "reset_state", "reset_game", "reset_riddles", "handle",
]
