"""Мия 3.2: эрудиция и слова — викторина, слово дня, скороговорки.

Публичный API:
    TriviaError, QuizQuestion, QuizSession, QUIZ_QUESTIONS, QUIZ_LENGTH
    WordEntry, WORD_OF_DAY, TONGUE_TWISTERS
    start_quiz, answer_quiz, stop_quiz, quiz_score, current_quiz
    word_of_day, next_word_of_day, format_word
    pick_tongue_twister, format_tongue_twister
    reset_state, handle

Всё локально, без сети; состояние (текущая викторина, недавние скороговорки,
смещение слова дня) живёт в памяти процесса.  ``handle`` не бросает исключений
наружу и не логирует текст пользователя.
"""
from __future__ import annotations

import random
import re
from collections import deque
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Iterable

__all__ = [
    "TriviaError",
    "QuizQuestion",
    "QuizSession",
    "QUIZ_QUESTIONS",
    "QUIZ_LENGTH",
    "WordEntry",
    "WORD_OF_DAY",
    "TONGUE_TWISTERS",
    "start_quiz",
    "answer_quiz",
    "stop_quiz",
    "quiz_score",
    "current_quiz",
    "word_of_day",
    "next_word_of_day",
    "format_word",
    "pick_tongue_twister",
    "format_tongue_twister",
    "reset_state",
    "handle",
]


class TriviaError(ValueError):
    """Ошибка викторины или слова дня."""


# ===========================================================================
# 1. Викторина
# ===========================================================================

@dataclass(frozen=True)
class QuizQuestion:
    question: str
    options: tuple[str, str, str, str]
    correct: int  # индекс правильного варианта 0..3


@dataclass
class QuizSession:
    questions: list[QuizQuestion]
    index: int = 0
    correct: int = 0
    answered: int = 0

    @property
    def total(self) -> int:
        return len(self.questions)


QUIZ_LENGTH = 5
_LABELS = ("А", "Б", "В", "Г")

QUIZ_QUESTIONS: list[QuizQuestion] = [
    QuizQuestion("Какая планета Солнечной системы самая большая?",
                 ("Сатурн", "Юпитер", "Земля", "Нептун"), 1),
    QuizQuestion("Сколько сторон у шестиугольника?",
                 ("5", "6", "7", "8"), 1),
    QuizQuestion("Какой газ преобладает в атмосфере Земли?",
                 ("Кислород", "Азот", "Углекислый газ", "Аргон"), 1),
    QuizQuestion("Какое животное — самое крупное на Земле?",
                 ("Африканский слон", "Синий кит", "Жираф", "Кашалот"), 1),
    QuizQuestion("В какой стране находится Эйфелева башня?",
                 ("Италия", "Испания", "Франция", "Германия"), 2),
    QuizQuestion("Сколько минут в одном часе?",
                 ("30", "45", "60", "90"), 2),
    QuizQuestion("Какое озеро — самое глубокое в мире?",
                 ("Байкал", "Виктория", "Танганьика", "Верхнее"), 0),
    QuizQuestion("Какой химический элемент обозначается символом O?",
                 ("Золото", "Кислород", "Осмий", "Олово"), 1),
    QuizQuestion("Кто написал роман «Война и мир»?",
                 ("Фёдор Достоевский", "Лев Толстой", "Антон Чехов", "Иван Тургенев"), 1),
    QuizQuestion("Сколько дней в високосном году?",
                 ("365", "366", "364", "367"), 1),
    QuizQuestion("Какая птица не умеет летать?",
                 ("Орёл", "Пингвин", "Воробей", "Голубь"), 1),
    QuizQuestion("Какой океан — самый большой на Земле?",
                 ("Атлантический", "Индийский", "Тихий", "Северный Ледовитый"), 2),
    QuizQuestion("Какая нота следует после «до»?",
                 ("Ми", "Ре", "Фа", "Соль"), 1),
    QuizQuestion("Сколько цветов в радуге?",
                 ("5", "6", "7", "8"), 2),
    QuizQuestion("Какое дерево традиционно считают символом России?",
                 ("Дуб", "Берёза", "Сосна", "Клён"), 1),
    QuizQuestion("Кто первым в мире вышел в открытый космос?",
                 ("Юрий Гагарин", "Алексей Леонов", "Нил Армстронг", "Валентина Терешкова"), 1),
    QuizQuestion("Какое время года наступает после весны?",
                 ("Зима", "Осень", "Лето", "Весна"), 2),
    QuizQuestion("Сколько градусов в прямом угле?",
                 ("45", "60", "90", "180"), 2),
    QuizQuestion("Какой металл остаётся жидким при комнатной температуре?",
                 ("Железо", "Ртуть", "Золото", "Алюминий"), 1),
    QuizQuestion("Кто написал сказку «Золотой ключик, или Приключения Буратино»?",
                 ("Корней Чуковский", "Алексей Толстой", "Самуил Маршак", "Ганс Христиан Андерсен"), 1),
    QuizQuestion("В какой стране зародились Олимпийские игры?",
                 ("Италия", "Греция", "Египет", "Китай"), 1),
]

_quiz: QuizSession | None = None
_last_result: tuple[int, int] | None = None
_rng = random.Random()


def current_quiz() -> QuizSession | None:
    """Текущая активная сессия викторины (или None)."""
    return _quiz


def _question_text(session: QuizSession) -> str:
    question = session.questions[session.index]
    lines = [f"Вопрос {session.index + 1} из {session.total}. {question.question}"]
    for label, option in zip(_LABELS, question.options):
        lines.append(f"{label}) {option}")
    return "\n".join(lines)


def start_quiz(*, rng: random.Random | None = None, count: int = QUIZ_LENGTH) -> str:
    """Начать новую викторину из 5 случайных вопросов и вернуть первый вопрос."""
    global _quiz, _last_result
    rand = rng if rng is not None else _rng
    total = max(1, min(int(count), len(QUIZ_QUESTIONS)))
    chosen = rand.sample(QUIZ_QUESTIONS, total)
    _quiz = QuizSession(questions=chosen)
    _last_result = None
    intro = "Викторина! Отвечайте буквой (А–Г), цифрой или текстом варианта."
    return intro + "\n" + _question_text(_quiz)


def _norm_answer_text(value: str) -> str:
    return re.sub(r"\s+", " ", value.lower().replace("ё", "е")).strip(" \t\r\n?!.,;:()\"'«»")


def _parse_quiz_answer(session: QuizSession, raw: str) -> int | None:
    question = session.questions[session.index]
    token = raw.strip().lower().replace("ё", "е").strip(" \t\r\n?!.,;:()\"'«»")
    mapping = {"а": 0, "б": 1, "в": 2, "г": 3,
               "a": 0, "b": 1, "c": 2, "d": 3,
               "1": 0, "2": 1, "3": 2, "4": 3}
    if token in mapping:
        return mapping[token]
    normalized = _norm_answer_text(token)
    for index, option in enumerate(question.options):
        if normalized == _norm_answer_text(option):
            return index
    match = re.match(r"^([абвгabcd1-4])\s*[)\]:]\s*(.+)$", token)
    if match:
        index = mapping.get(match.group(1))
        if index is not None and 0 <= index < len(question.options):
            if _norm_answer_text(match.group(2)) == _norm_answer_text(question.options[index]):
                return index
    return None


def answer_quiz(text: str, *, rng: random.Random | None = None) -> str | None:
    """Принять ответ на текущий вопрос. None — если ответ не распознан/нет викторины."""
    global _quiz, _last_result
    session = _quiz
    if session is None:
        return None
    choice = _parse_quiz_answer(session, text)
    if choice is None:
        return None
    question = session.questions[session.index]
    is_correct = choice == question.correct
    session.answered += 1
    if is_correct:
        session.correct += 1
        feedback = "Верно!"
    else:
        label = _LABELS[question.correct]
        feedback = f"Неверно. Правильный ответ: {label}) {question.options[question.correct]}."
    session.index += 1
    if session.index >= session.total:
        _last_result = (session.correct, session.total)
        result = f"{feedback}\nРезультат: {session.correct} из {session.total}."
        _quiz = None
        return result
    return f"{feedback}\n{_question_text(session)}"


def stop_quiz() -> str | None:
    """Остановить активную викторину и вернуть результат (или None)."""
    global _quiz, _last_result
    session = _quiz
    if session is None:
        return None
    _last_result = (session.correct, session.total)
    _quiz = None
    return f"Викторина остановлена. Результат: {session.correct} из {session.total}."


def quiz_score() -> str:
    """Текущий счёт активной викторины или последний результат."""
    session = _quiz
    if session is not None:
        return (
            f"Счёт викторины: {session.correct} из {session.answered} "
            f"(вопрос {session.index + 1} из {session.total})."
        )
    if _last_result is not None:
        return f"Последний результат викторины: {_last_result[0]} из {_last_result[1]}."
    return "Сейчас викторина не идёт. Скажите «викторина», чтобы начать."


# ===========================================================================
# 2. Слово дня
# ===========================================================================

@dataclass(frozen=True)
class WordEntry:
    word: str
    translation: str
    pronunciation: str
    example: str
    example_ru: str


WORD_OF_DAY: list[WordEntry] = [
    WordEntry("curious", "любопытный", "кьюриэс",
              "She is curious about space.", "Она интересуется космосом."),
    WordEntry("adventure", "приключение", "эдвэнчэ",
              "Our trip to the mountains was a real adventure.", "Наша поездка в горы была настоящим приключением."),
    WordEntry("brave", "смелый", "брэйв",
              "It was brave of him to speak first.", "Было смело с его стороны заговорить первым."),
    WordEntry("calm", "спокойный", "кам",
              "Try to stay calm before the exam.", "Постарайся оставаться спокойным перед экзаменом."),
    WordEntry("cheerful", "весёлый", "чиэафул",
              "She greeted us with a cheerful smile.", "Она встретила нас весёлой улыбкой."),
    WordEntry("delight", "восторг, удовольствие", "дилайт",
              "The children screamed with delight.", "Дети завизжали от восторга."),
    WordEntry("effort", "усилие", "эфэт",
              "Learning a language takes daily effort.", "Изучение языка требует ежедневных усилий."),
    WordEntry("gentle", "нежный, мягкий", "джэнтл",
              "He is very gentle with animals.", "Он очень нежен с животными."),
    WordEntry("honest", "честный", "онист",
              "An honest answer is always better.", "Честный ответ всегда лучше."),
    WordEntry("imagine", "воображать", "имэджин",
              "Imagine a quiet beach at sunset.", "Представь тихий пляж на закате."),
    WordEntry("journey", "путешествие", "джёни",
              "The train journey took three hours.", "Поездка на поезде заняла три часа."),
    WordEntry("kindly", "доброжелательно, любезно", "кайндли",
              "She kindly showed us the way.", "Она любезно показала нам дорогу."),
    WordEntry("modest", "скромный", "модэст",
              "He is modest about his achievements.", "Он скромно отзывается о своих достижениях."),
    WordEntry("notice", "замечать", "ноутис",
              "Did you notice the new sign?", "Ты заметил новую вывеску?"),
    WordEntry("patient", "терпеливый", "пэйшэнт",
              "Be patient, the bus will come soon.", "Наберись терпения, автобус скоро придёт."),
    WordEntry("quiet", "тихий", "куайэт",
              "We found a quiet corner in the library.", "Мы нашли тихий уголок в библиотеке."),
    WordEntry("remind", "напоминать", "римайнд",
              "Please remind me to call mom.", "Пожалуйста, напомни мне позвонить маме."),
    WordEntry("sincere", "искренний", "синсиэ",
              "Thank you for your sincere support.", "Спасибо за твою искреннюю поддержку."),
    WordEntry("treasure", "сокровище", "трэжэ",
              "Time with family is a real treasure.", "Время с семьёй — настоящее сокровище."),
    WordEntry("wander", "бродить", "уондэ",
              "We like to wander through old streets.", "Нам нравится бродить по старым улицам."),
    WordEntry("eager", "стремящийся, нетерпеливый", "игэ",
              "She is eager to learn new things.", "Она стремится узнавать новое."),
    WordEntry("fragile", "хрупкий", "фрэджайл",
              "Be careful, the vase is fragile.", "Осторожно, ваза хрупкая."),
    WordEntry("grateful", "благодарный", "грэйтфул",
              "I am grateful for your help.", "Я благодарен за твою помощь."),
    WordEntry("hesitate", "колебаться, стесняться", "хэзитэйт",
              "Don't hesitate to ask questions.", "Не стесняйся задавать вопросы."),
    WordEntry("improve", "улучшать", "импрув",
              "Reading every day helps improve your vocabulary.", "Ежедневное чтение помогает улучшить словарный запас."),
    WordEntry("neighbour", "сосед", "нэйбэ",
              "Our neighbour waters the flowers every morning.", "Наш сосед поливает цветы каждое утро."),
    WordEntry("patience", "терпение", "пэйшэнс",
              "Patience is the key to good cooking.", "Терпение — ключ к хорошей готовке."),
    WordEntry("reliable", "надёжный", "рилайэбл",
              "She is a reliable friend.", "Она надёжный друг."),
]

_word_date: str | None = None
_word_offset = 0


def _date_key(now: datetime | date | None) -> str:
    if now is None:
        moment = datetime.now()
    else:
        moment = now
    if isinstance(moment, datetime):
        return moment.date().isoformat()
    if isinstance(moment, date):
        return moment.isoformat()
    raise TriviaError("now должно быть datetime или date.")


def _ordinal(now: datetime | date | None) -> int:
    if now is None:
        moment: datetime | date = datetime.now()
    else:
        moment = now
    if isinstance(moment, datetime):
        return moment.date().toordinal()
    if isinstance(moment, date):
        return moment.toordinal()
    raise TriviaError("now должно быть datetime или date.")


def word_of_day(now: datetime | date | None = None, offset: int = 0) -> WordEntry:
    """Слово дня: детерминированно зависит от даты now (и смещения offset)."""
    ordinal = _ordinal(now)
    if isinstance(offset, bool) or not isinstance(offset, int):
        raise TriviaError("Смещение слова дня должно быть целым числом.")
    return WORD_OF_DAY[(ordinal + offset) % len(WORD_OF_DAY)]


def next_word_of_day(now: datetime | date | None = None) -> WordEntry:
    """Следующее слово дня по индексу; в новый день начинается с первого."""
    global _word_date, _word_offset
    key = _date_key(now)
    if _word_date != key:
        _word_date = key
        _word_offset = 0
    else:
        _word_offset = (_word_offset + 1) % len(WORD_OF_DAY)
    return word_of_day(now, _word_offset)


def _reset_word_today(now: datetime | date | None) -> WordEntry:
    global _word_date, _word_offset
    _word_date = _date_key(now)
    _word_offset = 0
    return word_of_day(now, 0)


def format_word(entry: WordEntry) -> str:
    """Строка ответа «Слово дня: ...»."""
    return (
        f"Слово дня: {entry.word} — {entry.translation}. "
        f"Произношение: примерно «{entry.pronunciation}». "
        f"Пример: {entry.example} — {entry.example_ru}"
    )


# ===========================================================================
# 3. Скороговорки
# ===========================================================================

TONGUE_TWISTERS: list[str] = [
    "На дворе трава, на траве дрова: раз дрова, два дрова, три дрова.",
    "Шла Саша по шоссе и сосала сушку.",
    "Карл у Клары украл кораллы, а Клара у Карла украла кларнет.",
    "Ехал Грека через реку, видит Грека — в реке рак. Сунул Грека руку в реку — рак за руку Греку цап.",
    "От топота копыт пыль по полю летит.",
    "Мама мыла Милу мылом, Мила мыло не любила.",
    "Кукушка кукушонку купила капюшон. Надел кукушонок капюшон — как в капюшоне он смешон.",
    "Бык тупогуб, тупогубенький бычок, у быка была губа тупа.",
    "Сшит колпак не по-колпаковски, надо колпак переколпаковать.",
    "Жужжит жужелица, жужжит и кружится.",
    "Четыре чёрненьких чумазеньких чертёнка чертили чёрными чернилами чертёж.",
    "У четырёх черепашек по четыре черепашонка.",
    "Ткёт ткач ткани на платки Тане.",
    "У осы не усы, не усища, а усики.",
    "Проворонила ворона воронёнка.",
    "У ежа — ежата, у ужа — ужата.",
    "Везёт Сенька Саньку с Сонькой на санках.",
    "Мышки сушки насушили, мышки мышек пригласили.",
    "Тридцать три трубача трубят тревогу с утра.",
    "Шесть мышат в шалаше шуршат.",
]

_recent_twisters: deque[str] = deque(maxlen=3)


def pick_tongue_twister(rng: random.Random | None = None, exclude: Iterable[str] = ()) -> str:
    """Выбрать скороговорку случайно, не повторяя исключённые (недавние)."""
    excluded = {str(item) for item in exclude}
    pool = [item for item in TONGUE_TWISTERS if item not in excluded]
    if not pool:
        pool = list(TONGUE_TWISTERS)
    rand = rng if rng is not None else random.Random()
    return rand.choice(pool)


def format_tongue_twister(text: str, *, more: bool = False) -> str:
    prefix = "Ещё одна скороговорка:" if more else "Скороговорка:"
    return f"{prefix} {text}"


def _next_twister() -> str:
    text = pick_tongue_twister(_rng, exclude=_recent_twisters)
    _recent_twisters.append(text)
    return text


# ===========================================================================
# Сброс состояния и handle
# ===========================================================================

def reset_state(seed: int | None = None) -> None:
    """Сбросить викторину, недавние скороговорки, слово дня и генератор случайности."""
    global _quiz, _last_result, _rng, _word_date, _word_offset
    _rng = random.Random(seed)
    _quiz = None
    _last_result = None
    _recent_twisters.clear()
    _word_date = None
    _word_offset = 0


def _norm_command(raw: str) -> str:
    text = re.sub(r"\s+", " ", raw.lower().replace("ё", "е")).strip()
    return text.strip(" ?!.,;:\"'«»")


_QUIZ_START_RE = re.compile(
    r"^(?:давай(?:те)?\s+|ну\s+|а\s+)?"
    r"(?:(?:проведи(?:те)?|провести|устрой(?:те)?|устроить|запусти(?:те)?|запустить|начни(?:те)?|начать|хочу)\s+)?"
    r"(?:сыграть\s+|сыграем\s+|поиграть\s+|поиграем\s+)?"
    r"(?:в\s+)?(?:викторину|викторина|квиз)(?:\s+по\s+эррудиции)?$"
)
_QUIZ_START_ALT_RE = re.compile(r"^(?:давай(?:те)?\s+|ну\s+)?(?:сыграем|сыграть|поиграем|поиграть)\s+в\s+(?:викторину|квиз)$")
_QUIZ_STOP_RE = re.compile(
    r"^(?:стоп|хватит|достаточно|закончи(?:ть)?|заверши(?:ть)?|останови(?:ть)?|прекрати(?:ть)?|надоело)"
    r"(?:\s+(?:эту\s+|уже\s+)?(?:викторина|викторину|викторины|игру|игра|квиз))?$"
)
_QUIZ_SCORE_RE = re.compile(
    r"^(?:какой\s+|покажи\s+|скажи\s+)?(?:у\s+меня\s+|мой\s+)?"
    r"(?:сч[её]т|результат|баллы?|очки)\s+(?:в\s+)?(?:викторине|викторины|квиза|игры|игре)$"
    r"|^сколько\s+(?:у\s+меня\s+)?(?:очков|баллов|правильных\s+ответов)(?:\s+в\s+викторине)?$"
)
_MORE_WORD_RE = re.compile(
    r"^(?:(?:скажи|назови|дай|покажи|подскажи)\s+)?(?:ещё|еще|другое|следующее|давай\s+ещё|давай\s+еще)\s+"
    r"(?:слово(?:\s+дня)?|словечко)(?:\s+по-английски)?$"
)
_WORD_RE = re.compile(
    r"^(?:(?:скажи|назови|покажи|подскажи)\s+)?(?:какое\s+(?:сегодня\s+)?слово(?:\s+дня)?|сегодняшнее\s+слово\s+дня|слово\s+дня)(?:\s+по-английски|\s+на\s+сегодня)?$"
    r"|^word\s+of\s+the\s+day$"
)
_MORE_TWISTER_RE = re.compile(
    r"^(?:(?:расскажи(?:-ка)?|скажи|давай|прочитай)\s+)?(?:ещё|еще|другую|следующую)(?:\s+одну)?\s+скороговорк(?:у|а|и)?(?:\s*,?\s*пожалуйста)?$"
)
_TWISTER_RE = re.compile(
    r"^(?:(?:расскажи(?:-ка)?|скажи|прочитай|давай(?:\s+расскажи)?)\s+)?скороговорк(?:у|а|и)?(?:\s*,?\s*пожалуйста)?$"
)


def _dispatch(raw: str, now: datetime | None) -> str | None:
    global _last_trivia
    norm = _norm_command(raw)

    # --- викторина: управление ---
    if _QUIZ_SCORE_RE.match(norm) or norm in {"счёт викторины", "счет викторины", "счёт в викторине", "какой счёт в викторине"}:
        return quiz_score()
    if _QUIZ_STOP_RE.match(norm):
        if _quiz is not None:
            reply = stop_quiz()
            _last_trivia = None
            return reply
        if re.search(r"викторин|квиз|игр", norm):
            return "Сейчас викторина не идёт. Скажите «викторина», чтобы начать."
        return None
    if _QUIZ_START_RE.match(norm) or _QUIZ_START_ALT_RE.match(norm):
        _last_trivia = "quiz"
        return start_quiz(rng=_rng)
    if _quiz is not None:
        reply = answer_quiz(raw)
        if reply is not None:
            _last_trivia = "quiz"
            return reply

    # --- слово дня ---
    if _MORE_WORD_RE.match(norm):
        _last_trivia = "word"
        return format_word(next_word_of_day(now))
    if _WORD_RE.match(norm):
        _last_trivia = "word"
        return format_word(_reset_word_today(now))

    # --- скороговорки ---
    if _MORE_TWISTER_RE.match(norm):
        _last_trivia = "twister"
        return format_tongue_twister(_next_twister(), more=True)
    if _TWISTER_RE.match(norm):
        _last_trivia = "twister"
        return format_tongue_twister(_next_twister(), more=False)

    return None


_last_trivia: str | None = None


def handle(text: str, *, now: datetime | None = None, cfg: Any = None) -> str | None:
    """Обработать фразу викторины/слова дня/скороговорки или вернуть ``None``."""
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw:
        return None
    try:
        return _dispatch(raw, now)
    except TriviaError as exc:
        return str(exc)
    except Exception:  # noqa: BLE001 — handle не должен ронять вызывающий код
        return None
