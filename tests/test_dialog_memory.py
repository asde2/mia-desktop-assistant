"""Мия 3.5: память о разговорах и предпочтениях (app/brain/dialog_memory.py).

Все тесты работают только с tmp_path: DIALOG_MEMORY_PATH подменяется
autouse-фикстурой, реальный config/ не трогается; сеть/LLM не нужны.
"""
from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.brain import dialog_memory as dm
from app.config import ROOT

_DEFAULT_PATH = dm.DIALOG_MEMORY_PATH
NOW = datetime(2026, 12, 21, 12, 0)


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch):
    path = tmp_path / "dialog_memory.json"
    monkeypatch.setattr(dm, "DIALOG_MEMORY_PATH", path)
    return path


def cfg(enabled: bool = True):
    return SimpleNamespace(dialog_memory_enabled=enabled)


def at(minutes: int) -> datetime:
    return NOW + timedelta(minutes=minutes)


def seed_basic() -> None:
    assert dm.record_turn("Я люблю кофе", "Отлично, запомню.", now=at(0))
    assert dm.record_turn("Купи билеты в кино на выходные", "Хорошо, напомню.", now=at(1))
    assert dm.record_turn("Я обычно пью чай вечером", "Буду знать.", now=at(2))


# ------------------------------------------------------------------ storage
def test_default_path_is_config_dialog_memory_json():
    assert _DEFAULT_PATH == ROOT / "config" / "dialog_memory.json"


def test_empty_storage_state_stats_and_read_only(store):
    assert not store.exists()
    state = dm.load_state()
    assert state == {
        "version": dm.STATE_VERSION,
        "turns": [],
        "preferences": [],
        "total_turns": 0,
        "created_ts": 0.0,
        "updated_ts": 0.0,
    }
    assert dm.stats()["turns"] == 0 and dm.stats()["preferences"] == 0 and dm.stats()["total"] == 0
    assert dm.find_relevant("кофе") == {"preferences": [], "turns": []}
    assert dm.build_context("кофе") == ""
    assert not store.exists(), "чтение не должно создавать файл"
    assert dm.MAX_TURNS == 500, "ходы хранятся до 500 записей"
    assert dm.MAX_PREFERENCES is None, "количество предпочтений не ограничивается"


def test_record_turn_saves_clean_turn_preferences_and_meta(store):
    assert dm.record_turn("  Я   ЛЮБЛЮ кофе!!! ", "  Отлично,\n я запомню.  ", now=NOW) is True
    assert store.exists()
    data = json.loads(store.read_text(encoding="utf-8"))
    assert set(data) == {"version", "turns", "preferences", "total_turns", "created_ts", "updated_ts"}
    assert data["version"] == dm.STATE_VERSION
    ts = NOW.timestamp()

    state = dm.load_state()
    assert state["total_turns"] == 1
    assert state["created_ts"] == pytest.approx(ts, abs=0.01)
    assert state["updated_ts"] == pytest.approx(ts, abs=0.01)
    assert len(state["turns"]) == 1
    turn = state["turns"][0]
    assert set(turn) == {"ts", "user", "assistant", "prefs"}
    assert turn["user"] == "Я ЛЮБЛЮ кофе!!!"
    assert turn["assistant"] == "Отлично, я запомню."
    assert turn["ts"] == pytest.approx(ts, abs=0.01)
    assert turn["prefs"] == ["любишь кофе"]
    assert state["preferences"] == [
        {"ts": pytest.approx(ts, abs=0.01), "text": "любишь кофе", "kind": "like", "source": "я люблю кофе"}
    ]
    # только реплики user/assistant, никаких system-сообщений
    assert all("system" not in json.dumps(t, ensure_ascii=False).lower() for t in state["turns"])


def test_record_turn_respects_cfg_flag(store):
    assert dm.record_turn("Я люблю кофе", "Запомнила.", now=NOW, cfg=cfg(False)) is False
    assert not store.exists()
    assert dm.stats()["total"] == 0
    # без cfg и с включённым флагом — пишет
    assert dm.record_turn("Я люблю кофе", "Запомнила.", now=NOW, cfg=cfg(True)) is True
    assert dm.record_turn("Я люблю чай", "Запомнила.", now=at(1), cfg=None) is True
    assert dm.stats()["total"] == 2


@pytest.mark.parametrize(
    ("user", "assistant"),
    [
        ("", "Ответ"),
        ("   ", "Ответ"),
        ("Вопрос", ""),
        ("Вопрос", "   \n "),
        (None, "Ответ"),
        ("Вопрос", None),
        (42, "Ответ"),
        ("Вопрос", ["ответ"]),
    ],
)
def test_record_turn_rejects_empty_or_non_string(store, user, assistant):
    assert dm.record_turn(user, assistant, now=NOW) is False
    assert not store.exists()


@pytest.mark.parametrize(
    ("user", "assistant"),
    [
        ("Мой пароль qwerty123", "Хорошо."),
        ("Я люблю кофе", "Вот твой токен: abc-123"),
        ("Мой пин-код 4321", "Запомнила."),
        ("Номер карты 4111 1111 1111 1111", "Ок."),
        ("Я люблю кофе, кодовое слово 12345678", "Поняла."),
    ],
)
def test_record_turn_skips_turns_with_secrets(store, user, assistant):
    assert dm.record_turn(user, assistant, now=NOW) is False
    assert not store.exists()
    assert dm.load_state()["preferences"] == []


def test_record_turn_secret_assistant_skips_secret_preference(store):
    # предпочтение само по себе безвредно, но в ответе ассистента секрет —
    # ход пропускается целиком, предпочтение не сохраняется.
    assert dm.record_turn("Я люблю кофе", "Твой пароль: qwerty", now=NOW) is False
    assert dm.stats() == {
        "turns": 0, "preferences": 0, "total": 0, "total_turns": 0,
        "created_ts": 0.0, "updated_ts": 0.0,
    }


@pytest.mark.parametrize(
    "text",
    [
        "мой пароль qwerty", "пароль от почты", "пин-код 1234", "мой пин 4321", "пинкод 9999",
        "ключ api sk-123", "секретная фраза", "мой токен abc", "номер карты 4111",
        "банковская карта", "паспорт 1234 567890", "банк списал", "cvv 123", "CVC 456",
        "4111 1111 1111 1111", "4111-1111-1111-1111", "4111111111111111",
        "заказ 123456789", "код 123456", "код 1234", "смс 9876", "password: hunter2",
        "credit card number",
    ],
)
def test_has_secret_detects_markers_and_digit_sequences(text):
    assert dm.has_secret(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "", "   ", None, 42, "я люблю кофе", "Я люблю картошку фри", "я люблю лежать на спине",
        "у меня 2 кота", "я люблю число 42", "я люблю фильмы 90-х", "мне 30 лет",
        "позвони по номеру 8 800 555 35 35", "пингвин", "я люблю картины",
        "я люблю карточные игры", "мы встретимся в 2026 году",
    ],
)
def test_has_secret_does_not_flag_ordinary_text(text):
    assert dm.has_secret(text) is False


# ---------------------------------------------------------- extract_preferences
@pytest.mark.parametrize(
    ("phrase", "expected_text", "expected_kind"),
    [
        ("Я люблю кофе.", "любишь кофе", "like"),
        ("Я обожаю собак!", "обожаешь собак", "like"),
        ("Мне нравится зелёный чай.", "тебе нравится зеленый чай", "like"),
        ("Я предпочитаю тишину.", "предпочитаешь тишину", "preference"),
        ("Я выбираю чай.", "выбираешь чай", "preference"),
        ("Я обычно предпочитаю кофе.", "обычно предпочитаешь кофе", "preference"),
        ("Я обычно пью чай по утрам.", "обычно пьешь чай по утрам", "habit"),
        ("Я всегда ем на завтрак кашу.", "всегда ешь на завтрак кашу", "habit"),
        ("Я люблю, когда утром тихо.", "любишь, когда утром тихо", "like"),
        ("Я люблю свою семью.", "любишь свою семью", "like"),
        ("Я обычно готовлю ужин.", "обычно готовишь ужин", "habit"),
        ("Я обычно смотрю фильмы.", "обычно смотришь фильмы", "habit"),
        ("Я обычно мою посуду.", "обычно моешь посуду", "habit"),
        ("Я обычно пью чай и читаю книгу.", "обычно пьешь чай и читаешь книгу", "habit"),
        ("Я всегда любил кофе.", "всегда любишь кофе", "habit"),
        ("Я обычно пил чай по утрам.", "обычно пьешь чай по утрам", "habit"),
        ("Я люблю кофе потому что бодрит.", "любишь кофе", "like"),
        ("Я люблю кофе, хотя стараюсь пить меньше.", "любишь кофе", "like"),
    ],
)
def test_extract_preferences_positive_phrases(phrase, expected_text, expected_kind):
    prefs = dm.extract_preferences(phrase)
    assert prefs, phrase
    assert prefs[0]["text"] == expected_text, prefs
    assert prefs[0]["kind"] == expected_kind, prefs
    assert set(prefs[0]) == {"text", "kind", "source"}
    assert prefs[0]["source"]


@pytest.mark.parametrize(
    ("phrase", "expected_text", "expected_kind"),
    [
        ("Я не люблю рано вставать.", "не любишь рано вставать", "dislike"),
        ("Я не очень люблю кофе.", "не очень любишь кофе", "dislike"),
        ("Терпеть не могу очереди.", "терпеть не можешь очереди", "dislike"),
        ("Мне не нравится этот фильм.", "тебе не нравится этот фильм", "dislike"),
        ("Я не ем мясо.", "не ешь мясо", "dislike"),
        ("Я не пью алкоголь.", "не пьешь алкоголь", "dislike"),
        ("Я ненавижу понедельники.", "ненавидишь понедельники", "dislike"),
        ("Я не люблю, когда шумно.", "не любишь, когда шумно", "dislike"),
        ("Я никогда не пью кофе.", "никогда не пьешь кофе", "dislike"),
        ("Я не пью.", "не пьешь", "dislike"),
        ("Я не ем.", "не ешь", "dislike"),
    ],
)
def test_extract_preferences_negations_become_dislike(phrase, expected_text, expected_kind):
    prefs = dm.extract_preferences(phrase)
    assert prefs, phrase
    assert prefs[0]["text"] == expected_text, prefs
    assert prefs[0]["kind"] == expected_kind, prefs
    assert all(p["kind"] == "dislike" for p in prefs), "отрицание не должно давать like"


@pytest.mark.parametrize(
    "phrase",
    [
        "Ты любишь кофе?", "Ты обожаешь собак?", "Я люблю кофе?", "Я не люблю?",
        "Я люблю?", "Я не люблю кофе?", "Что я люблю?", "Кто любит кофе?",
        "Ты меня любишь?", "Я не знаю, люблю ли я кофе", "Я люблю кофе? а ты любишь чай?",
        "Скажи, что я люблю?", "Люблю ли я кофе?",
    ],
)
def test_extract_preferences_ignores_questions(phrase):
    assert dm.extract_preferences(phrase) == []


@pytest.mark.parametrize(
    "phrase",
    [
        "Я люблю тебя.", "Я тебя люблю.", "Я очень люблю тебя, ты лучший.",
        "Я обожаю тебя!", "Я не люблю тебя.", "Я люблю тебя и кофе.",
        "Мне нравится тебя обнимать?", "Терпеть не могу тебя.",
    ],
)
def test_extract_preferences_skips_self_love_banality(phrase):
    assert dm.extract_preferences(phrase) == []


@pytest.mark.parametrize(
    "phrase",
    [
        "", "   ", "привет", "я люблю", "я обычно", "я всегда", "я предпочитаю",
        "я не люблю", "я люблю это", "я люблю всё", "я люблю, когда", "я люблю очень",
        "я не пью?", "мне нравится", "я обожаю", "я ненавижу",
    ],
)
def test_extract_preferences_skips_garbage_fragments(phrase):
    assert dm.extract_preferences(phrase) == []


def test_extract_preferences_multiple_clauses_and_conjunctions():
    prefs = dm.extract_preferences(
        "Я люблю кофе, но не люблю чай. Я обычно пью какао вечером."
    )
    assert [(p["text"], p["kind"]) for p in prefs] == [
        ("любишь кофе", "like"),
        ("не любишь чай", "dislike"),
        ("обычно пьешь какао вечером", "habit"),
    ]
    assert [p["text"] for p in dm.extract_preferences("Я люблю кофе и обожаю чай.")] == [
        "любишь кофе", "обожаешь чай",
    ]
    # «я люблю кофе, а ты?» — утверждение о себе извлекается, вопрос о собеседнике нет
    assert [p["text"] for p in dm.extract_preferences("Я люблю кофе, а ты?")] == ["любишь кофе"]


def test_extract_preferences_normalizes_spaces_yo_and_truncates():
    prefs = dm.extract_preferences("Я   ЛЮБЛЮ   зелёный   чай")
    assert prefs and prefs[0]["text"] == "любишь зеленый чай"
    long_phrase = "Я люблю " + " ".join(["очень"] * 80) + " кофе"
    long_prefs = dm.extract_preferences(long_phrase)
    assert long_prefs and len(long_prefs[0]["text"]) <= dm.PREF_MAX_LEN
    assert long_prefs[0]["text"].startswith("любишь")


def test_extract_preferences_never_leaks_secrets():
    assert dm.extract_preferences("Я люблю кофе, мой пароль qwerty") == []
    assert dm.extract_preferences("Я люблю напиток с кодом 12345678") == []
    # захардкоженное «пароль» в «люблю» тоже не сохраняем
    assert dm.extract_preferences("Я люблю пароли") == []


# ------------------------------------------------------ dedup / retention
def test_record_turn_deduplicates_preferences_and_updates_ts(store):
    assert dm.record_turn("Я люблю кофе", "Запомнила.", now=at(0))
    assert dm.record_turn("Я ЛЮБЛЮ КОФЕ!", "Уже знаю.", now=at(5))
    state = dm.load_state()
    assert state["total_turns"] == 2
    assert len(state["turns"]) == 2
    assert len(state["preferences"]) == 1
    pref = state["preferences"][0]
    assert pref["text"] == "любишь кофе" and pref["kind"] == "like"
    assert pref["ts"] == pytest.approx(at(5).timestamp(), abs=0.01)
    assert state["updated_ts"] == pytest.approx(at(5).timestamp(), abs=0.01)
    assert state["created_ts"] == pytest.approx(at(0).timestamp(), abs=0.01)
    # второй ход тоже ссылается на предпочтение
    assert state["turns"][1]["prefs"] == ["любишь кофе"]

    assert dm.record_turn("Я люблю чай", "Хорошо.", now=at(6))
    assert dm.record_turn("я предпочитаю зелёный чай", "Поняла.", now=at(7))
    assert dm.record_turn("Я предпочитаю зеленый чай!", "Да-да.", now=at(8))
    state = dm.load_state()
    assert [p["text"] for p in state["preferences"]] == [
        "любишь кофе", "любишь чай", "предпочитаешь зеленый чай",
    ]
    assert state["preferences"][-1]["ts"] == pytest.approx(at(8).timestamp(), abs=0.01)


def test_all_unique_preferences_are_kept_without_count_cap(store):
    total = 25
    for i in range(total):
        assert dm.record_turn(f"Я люблю напиток номер {i}", "Запомнила.", now=at(i))
    state = dm.load_state()
    assert len(state["preferences"]) == total
    assert state["preferences"][0]["text"] == "любишь напиток номер 0"
    assert state["preferences"][-1]["text"] == "любишь напиток номер 24"
    assert dm.stats()["preferences"] == total
    # recall-ответ показывает до 20 предпочтений и честно говорит, что помнит больше
    reply = dm.handle("какие у меня предпочтения?", now=NOW)
    assert reply and "напиток номер 24" in reply and "напиток номер 0" not in reply
    assert "и ещё 5" in reply
    assert len([line for line in reply.splitlines() if line.startswith("- Ты")]) >= 20
    # старые записи не удаляются обычными операциями
    assert dm.record_turn("Я люблю кофе", "Ага.", now=at(30))
    assert len(dm.load_state()["preferences"]) == total + 1


def test_turns_are_capped_and_old_preferences_survive(store, monkeypatch):
    monkeypatch.setattr(dm, "MAX_TURNS", 3)
    assert dm.record_turn("Я люблю кофе", "Запомнила.", now=at(0))
    for i in range(1, 5):
        assert dm.record_turn(f"Сообщение номер {i}", "Ответ номер {i}.", now=at(i))
    state = dm.load_state()
    assert [t["user"] for t in state["turns"]] == ["Сообщение номер 2", "Сообщение номер 3", "Сообщение номер 4"]
    assert state["total_turns"] == 5
    assert len(state["preferences"]) == 1 and state["preferences"][0]["text"] == "любишь кофе"
    assert dm.stats() == {
        "turns": 3, "preferences": 1, "total": 5, "total_turns": 5,
        "created_ts": pytest.approx(at(0).timestamp(), abs=0.01),
        "updated_ts": pytest.approx(at(4).timestamp(), abs=0.01),
    }


def test_turns_fields_are_truncated_and_cleaned(store):
    long_user = "Я люблю кофе " + "а" * 500
    long_assistant = "Ответ " + "б" * 600
    assert dm.record_turn(long_user, long_assistant, now=NOW)
    state = dm.load_state()
    turn = state["turns"][0]
    assert len(turn["user"]) <= dm.TURN_USER_MAX == 300
    assert len(turn["assistant"]) <= dm.TURN_ASSISTANT_MAX == 400
    assert "\n" not in turn["user"] and "\n" not in turn["assistant"]
    assert all(len(p["text"]) <= dm.PREF_MAX_LEN for p in state["preferences"])


# ------------------------------------------------------------- search/context
def test_find_relevant_matches_words_stems_and_empty_query(store):
    assert dm.record_turn("Я люблю кофе", "Запомнила.", now=at(0))
    assert dm.record_turn("Я работаю программистом", "Понятно.", now=at(1))
    assert dm.record_turn("Я люблю собак", "Здорово.", now=at(2))

    coffee = dm.find_relevant("кофе")
    assert [p["text"] for p in coffee["preferences"]] == ["любишь кофе"]
    assert all("кофе" in t["user"] for t in coffee["turns"]) and coffee["turns"]

    dogs = dm.find_relevant("расскажи про собаками")
    assert [p["text"] for p in dogs["preferences"]] == ["любишь собак"]

    work = dm.find_relevant("программист")
    assert work["preferences"] == []
    assert [t["user"] for t in work["turns"]] == ["Я работаю программистом"]

    miss = dm.find_relevant("совершенно нерелевантный запрос")
    assert miss == {"preferences": [], "turns": []}

    latest = dm.find_relevant("", limit=2)
    assert [p["text"] for p in latest["preferences"]] == ["любишь собак", "любишь кофе"]
    assert [t["user"] for t in latest["turns"]] == ["Я люблю собак", "Я работаю программистом"]
    assert dm.find_relevant("кофе", limit=0) == {"preferences": [], "turns": []}


def test_find_relevant_returns_copies_and_no_secrets(store):
    seed_basic()
    result = dm.find_relevant("кофе")
    result["preferences"].clear()
    result["turns"].clear()
    assert dm.find_relevant("кофе")["preferences"], "результат не должен разделять списки с хранилищем"
    # искусственно добавленные секреты не должны возвращаться
    data = json.loads(store.read_text(encoding="utf-8"))
    data["preferences"].append({"ts": at(9).timestamp(), "text": "любишь пароль qwerty", "kind": "like", "source": "мой пароль qwerty"})
    data["preferences"].append({"ts": at(10).timestamp(), "text": "любишь кофе с секретом", "kind": "like", "source": "секрет"})
    data["turns"].append({"ts": at(11).timestamp(), "user": "мой пароль qwerty", "assistant": "ок", "prefs": []})
    store.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    state = dm.load_state()
    assert all("пароль" not in p["text"] for p in state["preferences"])
    assert all("секрет" not in p["text"] for p in state["preferences"])
    assert all("пароль" not in t["user"] for t in state["turns"])
    found = dm.find_relevant("пароль qwerty секрет")
    assert "пароль" not in json.dumps(found, ensure_ascii=False).lower()
    assert "qwerty" not in json.dumps(found, ensure_ascii=False).lower()


def test_relevance_finds_like_preferences_even_without_source(store):
    store.write_text(
        json.dumps(
            {"preferences": [{"ts": 1.0, "text": "любишь кофе", "kind": "like", "source": ""}]},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    assert [p["text"] for p in dm.find_relevant("что я люблю?")["preferences"]] == ["любишь кофе"]
    ctx = dm.build_context("что я люблю?", now=NOW)
    assert "Ты говорил(а), что любишь кофе." in ctx


def test_build_context_relevant_preferences_and_reminders(store):
    seed_basic()
    ctx = dm.build_context("Посоветуй, что выпить: кофе?", now=NOW)
    assert ctx.startswith(dm.CONTEXT_HEADER)
    assert "Ты говорил(а), что любишь кофе." in ctx
    assert "собак" not in ctx  # нерелевантное не подмешиваем
    assert len(ctx) <= dm.CONTEXT_MAX == 1200

    dogs_ctx = dm.build_context("Расскажи про собак", now=NOW)
    assert "любишь кофе" not in dogs_ctx
    assert "собак" not in dogs_ctx  # про собак пользователь в этом сценарии не говорил

    # релевантный ход-просьба попадает как краткое напоминание
    cinema_ctx = dm.build_context("что там с билетами в кино?", now=NOW)
    assert "Из прошлых разговоров: «Купи билеты в кино на выходные»." in cinema_ctx

    # пустой запрос — последние предпочтения и последние темы
    empty_ctx = dm.build_context("", now=NOW)
    assert "любишь кофе" in empty_ctx and "обычно пьешь чай вечером" in empty_ctx
    assert "билеты в кино" in empty_ctx

    # нерелевантный запрос — пусто (память не навязывается)
    assert dm.build_context("расскажи шутку", now=NOW) == ""
    assert dm.build_context("как дела?", now=NOW) == ""
    # отключено настройкой — пусто
    assert dm.build_context("кофе", now=NOW, cfg=cfg(False)) == ""


def test_build_context_preference_rendering_and_empty_cases(store):
    assert dm.build_context("кофе", now=NOW) == ""
    assert dm.build_context("", now=NOW) == ""
    assert dm.record_turn("Я предпочитаю зелёный чай", "Поняла.", now=at(0))
    ctx = dm.build_context("какой чай я предпочитаю?", now=NOW)
    assert "Ты предпочитаешь зеленый чай." in ctx
    assert ctx.startswith(dm.CONTEXT_HEADER)

    dm.forget_all()
    # только ходы без предпочтений — контекст всё равно содержит напоминание о теме
    assert dm.record_turn("Напомни мне позвонить маме в субботу", "Хорошо, напомню.", now=at(1))
    ctx2 = dm.build_context("", now=NOW)
    assert ctx2.startswith(dm.CONTEXT_HEADER)
    assert "Из прошлых разговоров: «Напомни мне позвонить маме в субботу»." in ctx2
    assert "Ты предпочитаешь" not in ctx2 and "Ты говорил(а), что" not in ctx2


def test_build_context_is_bounded_and_uses_five_preferences(store):
    for i in range(10):
        phrase = f"Я люблю кофе вариант {i} " + "очень вкусный и ароматный " * 10
        assert dm.record_turn(phrase, "Запомнила.", now=at(i))
    ctx = dm.build_context("кофе", now=NOW)
    assert ctx.startswith(dm.CONTEXT_HEADER)
    assert len(ctx) <= 1200
    assert len([line for line in ctx.splitlines() if line.startswith("- Ты")]) <= 5
    assert "кофе" in ctx
    # первое (самое старое) предпочтение в контекст не влезает — но оно не забыто
    assert len(dm.load_state()["preferences"]) == 10
    assert dm.load_state()["preferences"][0]["text"].startswith("любишь кофе вариант 0")


# ------------------------------------------------------------------- handle
RECALL_PHRASES = [
    "что ты помнишь о наших разговорах?",
    "что ты помнишь о наших разговорах",
    "что я тебе рассказывал?",
    "что я тебе говорил?",
    "что я тебе говорила раньше?",
    "какие у меня предпочтения?",
    "что ты знаешь о моих предпочтениях?",
    "что ты помнишь о моих предпочтениях?",
    "что я люблю?",
    "что я обычно предпочитаю?",
    "что мне нравится?",
    "покажи, что ты помнишь о разговорах",
    "покажи, что ты помнишь о наших разговорах",
    "о чём мы говорили?",
    "о чем мы говорили раньше?",
    "что мы обсуждали?",
    "напомни, о чём мы говорили",
    "расскажи, что ты помнишь о наших разговорах",
    "Мия, что ты помнишь о наших разговорах?",
    "а какие у меня предпочтения?",
    "какие у меня предпочтения, пожалуйста?",
]


@pytest.mark.parametrize("phrase", RECALL_PHRASES)
def test_handle_recall_questions_return_summary(store, phrase):
    seed_basic()
    reply = dm.handle(phrase, now=NOW)
    assert isinstance(reply, str) and reply.strip(), phrase
    assert "Вот что я помню о твоих предпочтениях:" in reply
    assert "Ты говорил(а), что любишь кофе." in reply
    assert "Ты говорил(а), что обычно пьешь чай вечером." in reply
    assert "Последние темы наших разговоров:" in reply
    assert "Купи билеты в кино на выходные" in reply
    assert len(reply) > 100


def test_handle_recall_empty_is_honest(store):
    for phrase in ("о чём мы говорили?", "что ты помнишь о наших разговорах?", "какие у меня предпочтения?", "что я люблю?"):
        assert dm.handle(phrase, now=NOW) == dm.EMPTY_RECALL_REPLY == "Пока я почти ничего не запомнила из разговоров…"
    assert dm.EMPTY_RECALL_REPLY.startswith("Пока я почти ничего не запомнила из разговоров")


CLEAR_PHRASES = [
    "очисти память разговоров",
    "забудь наши разговоры",
    "удали память о разговорах",
    "очисти, пожалуйста, память разговоров",
    "Мия, забудь наши разговоры",
    "стереть историю разговоров",
    "удали историю наших разговоров",
    "очисти всю память о разговорах",
    "удали разговоры из памяти",
    "сотри память о наших разговорах",
]


@pytest.mark.parametrize("phrase", CLEAR_PHRASES)
def test_handle_clear_all_removes_everything(store, phrase):
    seed_basic()
    assert dm.stats()["total"] == 3 and dm.stats()["preferences"] == 2
    assert dm.handle(phrase, now=NOW) == dm.CLEAR_REPLY
    assert dm.CLEAR_REPLY == "Хорошо, забыла историю наших разговоров и предпочтения из неё."
    state = dm.load_state()
    assert state["turns"] == [] and state["preferences"] == []
    assert state["total_turns"] == 0 and state["created_ts"] == 0.0 and state["updated_ts"] == 0.0
    assert store.exists() and json.loads(store.read_text(encoding="utf-8"))["turns"] == []
    # после очистки recall честно пустой
    assert dm.handle("о чём мы говорили?", now=NOW) == dm.EMPTY_RECALL_REPLY
    # повторная очистка тоже безопасна
    assert dm.handle(phrase, now=NOW) == dm.CLEAR_REPLY


def test_handle_clear_all_on_empty_store_does_not_raise(store):
    assert dm.handle("забудь наши разговоры", now=NOW) == dm.CLEAR_REPLY
    assert dm.load_state()["turns"] == []


def test_handle_remove_single_preference(store):
    seed_basic()
    assert dm.handle("забудь, что я люблю кофе", now=NOW) == dm.REMOVED_PREF_REPLY
    state = dm.load_state()
    assert [p["text"] for p in state["preferences"]] == ["обычно пьешь чай вечером"]
    # ход, из которого извлекли забытое предпочтение, тоже убран, чтобы оно
    # не всплывало из цитаты; остальные темы (кино, чай) на месте
    assert [t["user"] for t in state["turns"]] == [
        "Купи билеты в кино на выходные", "Я обычно пью чай вечером",
    ]
    assert state["total_turns"] == 3
    assert "кофе" not in dm.handle("какие у меня предпочтения?", now=NOW).lower()
    assert dm.build_context("кофе", now=NOW) == ""

    assert dm.handle("удали предпочтение чай", now=NOW) == dm.REMOVED_PREF_REPLY
    assert dm.load_state()["preferences"] == []
    assert [t["user"] for t in dm.load_state()["turns"]] == ["Купи билеты в кино на выходные"]

    before = store.read_text(encoding="utf-8")
    assert dm.handle("забудь, что я люблю ананасы", now=NOW) == dm.NOT_FOUND_PREF_REPLY
    assert dm.NOT_FOUND_PREF_REPLY == "Не нашла такого предпочтения в памяти разговоров."
    assert store.read_text(encoding="utf-8") == before


def test_handle_remove_respects_negation_and_source(store):
    assert dm.record_turn("Я не люблю кофе", "Поняла.", now=at(0))
    assert dm.record_turn("Я люблю кофе", "Хорошо.", now=at(1))
    assert {p["text"] for p in dm.load_state()["preferences"]} == {"не любишь кофе", "любишь кофе"}
    assert dm.handle("забудь, что я не люблю кофе", now=NOW) == dm.REMOVED_PREF_REPLY
    assert [p["text"] for p in dm.load_state()["preferences"]] == ["любишь кофе"]
    assert dm.handle("забудь, что я люблю кофе", now=NOW) == dm.REMOVED_PREF_REPLY
    assert dm.load_state()["preferences"] == []


def test_handle_forget_all_preferences_only(store):
    seed_basic()
    assert dm.handle("забудь все мои предпочтения", now=NOW) == dm.CLEAR_PREFS_REPLY
    state = dm.load_state()
    assert state["preferences"] == []
    assert [t["user"] for t in state["turns"]] == [
        "Я люблю кофе", "Купи билеты в кино на выходные", "Я обычно пью чай вечером",
    ]
    assert all(t["prefs"] == [] for t in state["turns"])
    assert state["total_turns"] == 3
    # ходы остались, recall работает как темы
    reply = dm.handle("о чём мы говорили?", now=NOW)
    assert "Последние темы наших разговоров:" in reply and "билеты в кино" in reply
    assert "предпочтениях" not in reply


def test_handle_remove_preference_asks_if_no_target(store):
    seed_basic()
    assert dm.handle("удали предпочтение", now=NOW) == dm.ASK_PREF_REPLY
    assert dm.handle("забудь предпочтение", now=NOW) == dm.ASK_PREF_REPLY
    assert dm.handle("удали предпочтение о", now=NOW) == dm.ASK_PREF_REPLY
    assert len(dm.load_state()["preferences"]) == 2
    # «забудь, что я…» без содержания — тоже уточняем
    assert dm.handle("забудь, что я", now=NOW) == dm.ASK_PREF_REPLY


FOREIGN_PHRASES = [
    "что ты обо мне помнишь?",
    "что помнишь обо мне?",
    "как моё настроение?",
    "как я сегодня?",
    "расскажи шутку",
    "пошути",
    "что ты умеешь?",
    "запомни, что я люблю кофе",
    "запомни, я люблю кофе",
    "какие у меня привычки?",
    "мои привычки",
    "покажи мои привычки",
    "как дела?",
    "привет",
    "спасибо",
    "я люблю кофе",
    "я обычно пью чай",
    "ты любишь кофе?",
    "что ты помнишь?",
    "что ты знаешь?",
    "очисти историю браузера",
    "удали историю браузера",
    "удали заметку кофе",
    "удали все заметки",
    "расскажи анекдот про разговоры",
    "",
    "   ",
    None,
    42,
    ["устал"],
]


@pytest.mark.parametrize("phrase", FOREIGN_PHRASES)
def test_handle_foreign_phrases_return_none(store, phrase):
    seed_basic()
    before = store.read_text(encoding="utf-8")
    assert dm.handle(phrase, now=NOW) is None
    assert store.read_text(encoding="utf-8") == before, "чужая фраза не должна менять память"


def test_handle_never_raises_on_corrupt_store(store):
    store.write_text("{ это не json", encoding="utf-8")
    assert dm.handle("что ты помнишь о наших разговорах?", now=NOW) == dm.EMPTY_RECALL_REPLY
    assert dm.handle("забудь, что я люблю кофе", now=NOW) == dm.NOT_FOUND_PREF_REPLY
    assert dm.handle("забудь все мои предпочтения", now=NOW) == dm.CLEAR_PREFS_REPLY
    assert dm.handle("забудь наши разговоры", now=NOW) == dm.CLEAR_REPLY
    data = json.loads(store.read_text(encoding="utf-8"))
    assert data["turns"] == [] and data["preferences"] == []
    assert dm.stats()["total"] == 0


def test_handle_user_text_is_not_logged_and_never_raises(store, caplog):
    marker = "уникальный-маркер-54321"
    with caplog.at_level(logging.DEBUG):
        assert dm.record_turn(f"Я люблю кофе, {marker}", "Запомнила.", now=NOW) is True
        dm.handle(f"что ты помнишь о наших разговорах, {marker}?", now=NOW)
        dm.build_context(marker, now=NOW)
        dm.find_relevant(marker)
        dm.extract_preferences(f"Я люблю кофе, {marker}")
        dm.handle(f"забудь, что я люблю кофе, {marker}", now=NOW)
        dm.handle(f"забудь наши разговоры, {marker}", now=NOW)
    assert marker not in caplog.text
    assert marker not in repr(caplog.records)
    # секретный текст тоже не логируется
    marker2 = "секретный-маркер-77777"
    with caplog.at_level(logging.DEBUG):
        assert dm.record_turn(f"Мой пароль {marker2}", "Хорошо.", now=NOW) is False
        dm.handle(f"запомни, мой пароль {marker2}", now=NOW)
    assert marker2 not in caplog.text and marker2 not in repr(caplog.records)


def test_handle_strips_wake_word_and_polite_words(store):
    seed_basic()
    assert dm.handle("Мия, какие у меня предпочтения?", now=NOW) == dm.handle("какие у меня предпочтения?", now=NOW)
    assert dm.handle("Мия, забудь, пожалуйста, что я люблю кофе", now=NOW) == dm.REMOVED_PREF_REPLY
    assert [p["text"] for p in dm.load_state()["preferences"]] == ["обычно пьешь чай вечером"]


# ------------------------------------------------------- deletion API / stats
def test_forget_all_and_clear_all_return_removed_count(store):
    seed_basic()
    assert dm.stats()["turns"] == 3 and dm.stats()["preferences"] == 2
    removed = dm.forget_all()
    assert removed == 5  # 3 хода + 2 предпочтения
    state = dm.load_state()
    assert state == {
        "version": dm.STATE_VERSION, "turns": [], "preferences": [], "total_turns": 0,
        "created_ts": 0.0, "updated_ts": 0.0,
    }
    assert dm.forget_all() == 0
    assert dm.clear_all() == 0

    seed_basic()
    assert dm.clear_all() == 5
    assert dm.stats()["total"] == 0


def test_forget_preferences_api(store):
    seed_basic()
    assert dm.forget_preferences() == 2
    state = dm.load_state()
    assert state["preferences"] == [] and len(state["turns"]) == 3
    assert dm.forget_preferences() == 0


def test_remove_preference_api_by_word_and_phrase(store):
    assert dm.record_turn("Я обычно пью чай по утрам", "Запомнила.", now=at(0))
    assert dm.record_turn("Я люблю кофе", "Запомнила.", now=at(1))
    assert dm.remove_preference("") == 0 and dm.remove_preference("   ") == 0
    assert dm.remove_preference(None) == 0
    assert dm.remove_preference("ананас") == 0
    assert dm.remove_preference("кофе") == 1
    assert [p["text"] for p in dm.load_state()["preferences"]] == ["обычно пьешь чай по утрам"]
    assert dm.remove_preference("пить чай по утрам") == 1
    assert dm.load_state()["preferences"] == []


# ------------------------------------------- robustness / atomicity / threads
@pytest.mark.parametrize(
    "raw",
    [
        "{ это не json",
        "",
        "   \n",
        "[]",
        "null",
        '"строка"',
        "42",
        json.dumps({"turns": "oops", "preferences": 42, "total_turns": -5, "created_ts": "x", "updated_ts": None}),
        json.dumps({"turns": [None, 3, "x", [], {"ts": "bad", "user": 5, "assistant": ["x"]}]}),
        json.dumps({"preferences": [None, 3, {"text": 123}, {"text": ""}]}),
    ],
)
def test_load_state_tolerates_corrupt_and_foreign_types(store, raw):
    store.write_text(raw, encoding="utf-8")
    state = dm.load_state()
    assert state["version"] == dm.STATE_VERSION
    assert isinstance(state["turns"], list) and isinstance(state["preferences"], list)
    assert state["total_turns"] >= 0 and len(state["turns"]) <= dm.MAX_TURNS
    assert isinstance(state["created_ts"], float) and isinstance(state["updated_ts"], float)
    assert dm.stats()["turns"] == len(state["turns"])
    # после битого файла запись снова работает
    assert dm.record_turn("Я люблю кофе", "Запомнила.", now=NOW) is True
    assert [p["text"] for p in dm.load_state()["preferences"]] == ["любишь кофе"]


def test_load_state_normalizes_partial_entries(store):
    raw = {
        "turns": [
            {"ts": "bad", "user": "  Привет   мир  ", "assistant": "Здравствуй", "prefs": ["любишь кофе", {"text": "любишь чай"}, 5]},
            {"user": "Без ts", "assistant": "ок"},
            {"user": "мой пароль qwerty", "assistant": "ок"},
            {"user": "ок", "assistant": "вот твой токен abc"},
        ],
        "preferences": [
            {"text": "  Люблю   кофе ", "kind": "weird", "ts": "bad"},
            {"text": "люблю кофе", "kind": "like", "ts": 5, "source": "я люблю кофе"},
            {"text": "секрет пароль", "kind": "like", "ts": 6},
            {"text": "Люблю чай", "kind": "like", "ts": 3, "source": "я люблю чай"},
            {"text": "люблю ЧАЙ", "kind": "habit", "ts": 9, "source": "я обычно пью чай"},
        ],
    }
    store.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    state = dm.load_state()
    assert [t["user"] for t in state["turns"]] == ["Привет мир", "Без ts"]
    assert state["turns"][0]["prefs"] == ["любишь кофе", "любишь чай"]
    assert state["turns"][0]["assistant"] == "Здравствуй"
    # дедуп casefold/ё: «Люблю кофе» и «люблю кофе» — один факт, побеждает более свежий (ts=5)
    # «Люблю чай» и «люблю ЧАЙ» — один факт, побеждает ts=9 (kind=habit)
    assert [(p["text"], p["kind"]) for p in state["preferences"]] == [
        ("люблю кофе", "like"), ("люблю чай", "habit"),
    ]
    assert state["preferences"][0]["ts"] == 5.0
    assert state["preferences"][1]["ts"] == 9.0
    assert state["total_turns"] == 2
    # «люблю чай» с ts=3 заменено более свежей записью ts=9, поэтому минимум = 5.0
    assert state["created_ts"] == 5.0 and state["updated_ts"] == 9.0
    # секретные записи отброшены
    dumped = json.dumps(state, ensure_ascii=False).lower()
    assert "пароль" not in dumped and "токен" not in dumped and "секрет" not in dumped


def test_save_state_is_atomic_and_cleans_temp_on_failure(store, tmp_path, monkeypatch):
    assert dm.record_turn("Я люблю кофе", "Запомнила.", now=NOW)
    original = store.read_text(encoding="utf-8")
    before = set(tmp_path.iterdir())

    def boom(src, dst):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(dm.os, "replace", boom)
        assert dm.record_turn("Я люблю чай", "Запомнила.", now=at(1)) is False
        assert dm.save_state(dm.load_state()) is False

    assert store.read_text(encoding="utf-8") == original
    assert set(tmp_path.iterdir()) == before, "временные файлы должны быть убраны"
    assert [p["text"] for p in dm.load_state()["preferences"]] == ["любишь кофе"]
    # после восстановления запись снова проходит
    assert dm.record_turn("Я люблю чай", "Запомнила.", now=at(2)) is True
    assert {p["text"] for p in dm.load_state()["preferences"]} == {"любишь кофе", "любишь чай"}
    assert list(tmp_path.glob(".dialog_memory.*.tmp")) == []


def test_save_state_returns_false_on_broken_directory(store, tmp_path, monkeypatch):
    blocker = tmp_path / "blocked"
    blocker.write_text("я файл, а не папка", encoding="utf-8")
    with monkeypatch.context() as patch:
        patch.setattr(dm, "DIALOG_MEMORY_PATH", blocker / "dialog_memory.json")
        assert dm.save_state(dm.load_state()) is False
        assert dm.record_turn("Я люблю кофе", "Запомнила.", now=NOW) is False


def test_concurrent_record_turn_is_thread_safe(store):
    threads = 6
    per_thread = 5
    results: list[bool] = []
    lock = threading.Lock()

    def worker(t: int) -> None:
        local = []
        for i in range(per_thread):
            local.append(dm.record_turn(f"Поток {t} сообщение {i}", "Запомнила.", now=at(t * per_thread + i)))
        with lock:
            results.extend(local)

    workers = [threading.Thread(target=worker, args=(t,)) for t in range(threads)]
    for thread in workers:
        thread.start()
    for thread in workers:
        thread.join(timeout=30)
        assert not thread.is_alive()
    assert results == [True] * (threads * per_thread)
    state = dm.load_state()
    assert state["total_turns"] == threads * per_thread
    assert len(state["turns"]) == threads * per_thread
    users = {t["user"] for t in state["turns"]}
    assert users == {f"Поток {t} сообщение {i}" for t in range(threads) for i in range(per_thread)}
    json.loads(store.read_text(encoding="utf-8"))  # валидный JSON после гонки
    assert list(store.parent.glob(".dialog_memory.*.tmp")) == []


def test_concurrent_preferences_are_deduplicated(store):
    threads = 8
    barrier = threading.Barrier(threads)
    results: list[bool] = []
    lock = threading.Lock()

    def worker() -> None:
        barrier.wait(timeout=10)
        value = dm.record_turn("Я люблю кофе", "Запомнила.", now=NOW)
        with lock:
            results.append(value)

    workers = [threading.Thread(target=worker) for _ in range(threads)]
    for thread in workers:
        thread.start()
    for thread in workers:
        thread.join(timeout=30)
    assert results == [True] * threads
    state = dm.load_state()
    assert state["total_turns"] == threads
    assert len(state["turns"]) == threads
    assert [p["text"] for p in state["preferences"]] == ["любишь кофе"]
