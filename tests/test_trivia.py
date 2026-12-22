"""Тесты эрудиции и слов: app/brain/trivia.py (викторина, слово дня, скороговорки)."""
from __future__ import annotations

import random
import re
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from app.brain import trivia as tr

NOW = datetime(2026, 12, 21, 10, 30, 0)
LABELS = ("А", "Б", "В", "Г")


# ---------------------------------------------------------------------------
# Банки
# ---------------------------------------------------------------------------

def test_banks_are_valid():
    assert len(tr.QUIZ_QUESTIONS) >= 15
    assert len(tr.QUIZ_QUESTIONS) == len({q.question for q in tr.QUIZ_QUESTIONS})
    for q in tr.QUIZ_QUESTIONS:
        assert isinstance(q, tr.QuizQuestion)
        assert q.question.strip().endswith("?")
        assert len(q.options) == 4
        assert len(set(q.options)) == 4
        assert isinstance(q.correct, int) and 0 <= q.correct < 4

    assert 25 <= len(tr.WORD_OF_DAY) <= 30
    assert len(tr.WORD_OF_DAY) == len({w.word for w in tr.WORD_OF_DAY})
    for entry in tr.WORD_OF_DAY:
        assert isinstance(entry, tr.WordEntry)
        for field in ("word", "translation", "pronunciation", "example", "example_ru"):
            assert getattr(entry, field).strip()
        assert re.fullmatch(r"[a-z]+", entry.word)
        assert re.search(r"[А-Яа-яЁё]", entry.translation)

    assert len(tr.TONGUE_TWISTERS) >= 15
    assert len(set(tr.TONGUE_TWISTERS)) == len(tr.TONGUE_TWISTERS)
    assert all(isinstance(t, str) and len(t) > 15 for t in tr.TONGUE_TWISTERS)


# ---------------------------------------------------------------------------
# Слово дня
# ---------------------------------------------------------------------------

def test_word_of_day_is_deterministic_by_date():
    a = tr.word_of_day(NOW)
    b = tr.word_of_day(datetime(2026, 12, 21, 23, 59))
    assert a == b
    assert tr.word_of_day(NOW) == tr.word_of_day(NOW.date())
    tomorrow = tr.word_of_day(NOW + timedelta(days=1))
    assert tomorrow != a
    # Через полный цикл слово повторяется.
    cycle = tr.word_of_day(NOW + timedelta(days=len(tr.WORD_OF_DAY)))
    assert cycle == a
    assert tr.word_of_day(NOW, 1) == tomorrow


def test_format_word_contract():
    entry = tr.WORD_OF_DAY[0]
    line = tr.format_word(entry)
    assert line.startswith("Слово дня: curious — любопытный.")
    assert "Произношение:" in line and "Пример:" in line
    assert entry.example in line and entry.example_ru in line


@pytest.mark.parametrize(
    "phrase",
    ["слово дня", "Слово дня!", "какое сегодня слово", "какое сегодня слово?",
     "слово дня по-английски", "скажи слово дня", "назови слово дня"],
)
def test_handle_word_of_day(phrase):
    tr.reset_state(seed=1)
    expected = tr.format_word(tr.word_of_day(NOW))
    assert tr.handle(phrase, now=NOW) == expected


def test_handle_word_of_day_more_and_reset():
    tr.reset_state(seed=1)
    first = tr.handle("слово дня", now=NOW)
    more1 = tr.handle("ещё слово дня", now=NOW)
    more2 = tr.handle("другое слово дня", now=NOW)
    more3 = tr.handle("ещё слово", now=NOW)
    assert first == tr.format_word(tr.word_of_day(NOW, 0))
    assert more1 == tr.format_word(tr.word_of_day(NOW, 1))
    assert more2 == tr.format_word(tr.word_of_day(NOW, 2))
    assert more3 == tr.format_word(tr.word_of_day(NOW, 3))
    assert len({first, more1, more2, more3}) == 4
    # Сброс возвращает первое слово дня.
    tr.reset_state(seed=1)
    assert tr.handle("другое слово", now=NOW) == first
    tr.reset_state(seed=1)
    assert tr.handle("слово дня", now=NOW) == first
    # Новый день — снова первое слово.
    next_day = NOW + timedelta(days=1)
    assert tr.handle("ещё слово дня", now=next_day) == tr.format_word(tr.word_of_day(next_day, 0))


def test_word_of_day_rejects_bad_now_and_offset():
    with pytest.raises(tr.TriviaError):
        tr.word_of_day("2026-12-21")  # type: ignore[arg-type]
    with pytest.raises(tr.TriviaError):
        tr.word_of_day(NOW, "1")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Скороговорки
# ---------------------------------------------------------------------------

def test_pick_tongue_twister_rng_and_exclude():
    first = tr.pick_tongue_twister(random.Random(5))
    second = tr.pick_tongue_twister(random.Random(5))
    assert first == second and first in tr.TONGUE_TWISTERS
    pool = tr.pick_tongue_twister(random.Random(1), exclude=[first])
    assert pool != first and pool in tr.TONGUE_TWISTERS
    assert tr.format_tongue_twister("Тест.") == "Скороговорка: Тест."
    assert tr.format_tongue_twister("Тест.", more=True) == "Ещё одна скороговорка: Тест."


@pytest.mark.parametrize("phrase", ["расскажи скороговорку", "Скороговорку!", "скороговорка",
                                    "расскажи скороговорку, пожалуйста"])
def test_handle_twister(phrase):
    tr.reset_state(seed=2)
    reply = tr.handle(phrase)
    assert reply is not None
    assert reply.startswith("Скороговорка: ")
    assert reply[len("Скороговорка: "):] in tr.TONGUE_TWISTERS


def test_handle_twister_no_recent_repeats_and_more():
    tr.reset_state(seed=11)
    replies = [tr.handle("расскажи скороговорку")]
    for _ in range(5):
        replies.append(tr.handle("ещё скороговорку"))
    texts = [r[len("Скороговорка: "):] if r.startswith("Скороговорка: ") else r[len("Ещё одна скороговорка: "):]
             for r in replies]
    assert all(t in tr.TONGUE_TWISTERS for t in texts)
    for index, text in enumerate(texts):
        assert text not in texts[max(0, index - 3):index]
    assert replies[1].startswith("Ещё одна скороговорка: ")


def test_twister_deterministic_with_seed():
    def scenario():
        tr.reset_state(seed=77)
        return [tr.handle("расскажи скороговорку"), tr.handle("ещё скороговорку"),
                tr.handle("ещё скороговорку")]
    assert scenario() == scenario()


# ---------------------------------------------------------------------------
# Викторина
# ---------------------------------------------------------------------------

def _correct_letter(session: tr.QuizSession) -> str:
    q = session.questions[session.index]
    return LABELS[q.correct]


def _wrong_letter(session: tr.QuizSession) -> str:
    q = session.questions[session.index]
    return LABELS[(q.correct + 1) % 4]


@pytest.mark.parametrize(
    "phrase",
    ["викторина", "Викторина!", "проведи викторину", "сыграем в викторину",
     "давай сыграем в викторину", "давай поиграем в викторину", "квиз", "хочу викторину"],
)
def test_handle_starts_quiz(phrase):
    tr.reset_state(seed=42)
    reply = tr.handle(phrase)
    assert reply is not None
    assert "Вопрос 1 из 5." in reply
    session = tr.current_quiz()
    assert session is not None and session.total == 5 and session.index == 0
    question = session.questions[0]
    assert question.question in reply
    for label, option in zip(LABELS, question.options):
        assert f"{label}) {option}" in reply
    assert len({q.question for q in session.questions}) == 5


@pytest.mark.parametrize("form", ["letter", "number", "text"])
def test_handle_accepts_all_answer_forms_and_next_question(form):
    tr.reset_state(seed=42)
    tr.handle("викторина")
    session = tr.current_quiz()
    q = session.questions[0]
    if form == "letter":
        answer = LABELS[q.correct].lower()
    elif form == "number":
        answer = str(q.correct + 1)
    else:
        answer = q.options[q.correct].upper()
    reply = tr.handle(answer)
    assert reply is not None
    assert reply.startswith("Верно!")
    assert "Вопрос 2 из 5." in reply
    session = tr.current_quiz()
    assert session is not None and session.index == 1 and session.correct == 1


def test_handle_wrong_answer_shows_correct_variant():
    tr.reset_state(seed=42)
    tr.handle("викторина")
    session = tr.current_quiz()
    q = session.questions[0]
    reply = tr.handle(LABELS[(q.correct + 1) % 4])
    assert reply is not None
    assert reply.startswith("Неверно.")
    assert f"Правильный ответ: {LABELS[q.correct]}) {q.options[q.correct]}." in reply
    assert "Вопрос 2 из 5." in reply
    assert tr.current_quiz().correct == 0


def test_handle_decorated_and_latin_answers():
    tr.reset_state(seed=42)
    tr.handle("викторина")
    session = tr.current_quiz()
    q = session.questions[0]
    label = LABELS[q.correct]
    reply = tr.handle(f"{label}) {q.options[q.correct].lower()}")
    assert reply is not None and reply.startswith("Верно!")
    tr.reset_state(seed=42)
    tr.handle("викторина")
    q = tr.current_quiz().questions[0]
    latin = "abcd"[q.correct]
    reply = tr.handle(latin)
    assert reply is not None and reply.startswith("Верно!")


def test_handle_unrecognized_answer_does_not_break_quiz():
    tr.reset_state(seed=42)
    tr.handle("викторина")
    session = tr.current_quiz()
    q0 = session.questions[0]
    assert tr.handle("Вариант непонятный") is None
    assert tr.handle("привет") is None
    assert tr.handle("абракадабра") is None
    assert tr.current_quiz() is session
    assert session.index == 0 and session.answered == 0
    # После этого правильный ответ всё ещё принимается.
    assert tr.handle(LABELS[q0.correct]).startswith("Верно!")


def test_quiz_score_command_and_reset():
    tr.reset_state(seed=42)
    tr.handle("викторина")
    assert tr.handle("счёт викторины") is not None
    tr.handle(LABELS[tr.current_quiz().questions[0].correct])
    score = tr.handle("счёт викторины")
    assert score is not None and "1 из 1" in score
    tr.reset_state(seed=42)
    assert "не идёт" in tr.handle("счёт викторины")


def test_quiz_full_game_result_and_after_finish():
    tr.reset_state(seed=42)
    tr.handle("викторина")
    expected_correct = 0
    replies: list[str] = []
    for step in range(5):
        session = tr.current_quiz()
        assert session is not None
        q = session.questions[session.index]
        if step % 2 == 0:
            reply = tr.handle(LABELS[q.correct])
            expected_correct += 1
            assert reply.startswith("Верно!")
        else:
            reply = tr.handle(q.options[q.correct])
            expected_correct += 1
            assert reply.startswith("Верно!")
        replies.append(reply)
        if step < 4:
            assert f"Вопрос {step + 2} из 5." in reply
    final = replies[-1]
    assert f"Результат: {expected_correct} из 5." in final
    assert expected_correct == 5
    assert tr.current_quiz() is None
    assert "Последний результат викторины: 5 из 5." == tr.handle("счёт викторины")
    assert tr.handle("а") is None
    assert tr.handle("хватит") is None


def test_quiz_mixed_wrong_answers_score():
    tr.reset_state(seed=42)
    tr.handle("викторина")
    for step in range(5):
        session = tr.current_quiz()
        q = session.questions[session.index]
        reply = tr.handle(_correct_letter(session) if step < 3 else _wrong_letter(session))
        if step == 4:
            assert "Результат: 3 из 5." in reply
        else:
            assert "Вопрос " in reply


def test_stop_quiz_commands():
    for stop_phrase in ("стоп викторина", "хватит", "закончить викторину", "стоп"):
        tr.reset_state(seed=42)
        tr.handle("викторина")
        tr.handle(_correct_letter(tr.current_quiz()))
        reply = tr.handle(stop_phrase)
        assert reply is not None
        assert "Результат: 1 из 5." in reply
        assert tr.current_quiz() is None
        assert "1 из 5" in tr.handle("счёт викторины")
        # после остановки обычные ответы уже не наши
        assert tr.handle("а") is None
    tr.reset_state(seed=42)
    assert tr.handle("хватит") is None
    assert "не идёт" in tr.handle("стоп викторина")


def test_quiz_restart_and_answer_coverage():
    tr.reset_state(seed=42)
    tr.handle("викторина")
    tr.handle(_correct_letter(tr.current_quiz()))
    restart = tr.handle("викторина")
    assert "Вопрос 1 из 5." in restart
    assert tr.current_quiz().index == 0 and tr.current_quiz().correct == 0


def test_start_answer_stop_quiz_pure_api():
    tr.reset_state(seed=42)
    assert tr.answer_quiz("а") is None
    assert tr.stop_quiz() is None
    first = tr.start_quiz(rng=random.Random(5))
    assert "Вопрос 1 из 5." in first
    session = tr.current_quiz()
    assert session is not None
    # Все четыре способа записать один и тот же правильный вариант.
    q = session.questions[0]
    for form in (LABELS[q.correct].lower(), str(q.correct + 1), q.options[q.correct],
                 q.options[q.correct].lower() + "."):
        session.index = 0
        session.correct = 0
        session.answered = 0
        reply = tr.answer_quiz(form)
        assert reply is not None and reply.startswith("Верно!")
    assert tr.stop_quiz() is not None
    assert tr.current_quiz() is None


def test_start_quiz_deterministic_with_rng():
    tr.reset_state(seed=1)
    a = tr.start_quiz(rng=random.Random(9))
    qa = [q.question for q in tr.current_quiz().questions]
    tr.reset_state(seed=1)
    b = tr.start_quiz(rng=random.Random(9))
    qb = [q.question for q in tr.current_quiz().questions]
    assert a == b and qa == qb
    assert len(qa) == 5


# ---------------------------------------------------------------------------
# Чужие фразы и устойчивость
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "phrase",
    ["", "   ", "привет", "какая погода?", "сколько времени?", "2 + 2",
     "расскажи анекдот", "посчитай слова в тексте", "а", "1", "ещё", "другое",
     "счёт", "результат", None, 42],
)
def test_handle_foreign_returns_none(phrase):
    tr.reset_state(seed=1)
    assert tr.handle(phrase, now=NOW) is None  # type: ignore[arg-type]


def test_handle_never_raises_on_weird_input():
    tr.reset_state(seed=1)
    for phrase in ["викторина " + "!" * 300, "слово дня " + "?" * 100,
                   "расскажи скороговорку " + "а" * 500, "\x00", "стоп " * 100]:
        reply = tr.handle(phrase, now=NOW)
        assert reply is None or isinstance(reply, str)
    tr.reset_state(seed=1)
    tr.handle("викторина", now=NOW)
    assert isinstance(tr.handle("а" * 1000, now=NOW), (str, type(None)))


def test_module_is_local_without_network_logging_or_eval():
    source = Path(tr.__file__).read_text(encoding="utf-8")
    for banned in ("requests", "urllib", "socket", "httpx", "logging", "print(", "eval(", "exec("):
        assert banned not in source
    assert "compile(" not in source.replace("re.compile(", "")
