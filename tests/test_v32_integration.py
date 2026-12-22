"""Приёмка Мии 3.2: 30 новых идей команды через extras/fastpath/инструмент."""
from __future__ import annotations

import re
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import app
from app.brain import almanac, capsule, creative, deskhelp, diagnostics, extras
from app.brain import fastpath, games, learning as learning_mod, mood as mood_mod
from app.brain import namegen, notes as notes_mod, organizer, personal, prompt
from app.brain import timing, tools, trivia, weather, wellbeing
from app.brain import diary as diary_mod, kitchenideas

NOW = datetime(2026, 12, 21, 12, 0)
CFG = SimpleNamespace(
    city="Москва", weather_enabled=True, translate_enabled=True,
    self_learning_enabled=True, diary_enabled=True, wake_words=["мия"],
)


@pytest.fixture()
def env(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(notes_mod, "NOTES_PATH", tmp_path / "notes.json")
    monkeypatch.setattr(diary_mod, "DIARY_PATH", tmp_path / "diary.json")
    monkeypatch.setattr(learning_mod, "LESSONS_PATH", tmp_path / "lessons.json")
    monkeypatch.setattr(organizer, "SHOPPING_PATH", tmp_path / "shopping.json")
    monkeypatch.setattr(organizer, "EXPORT_DIR", tmp_path / "exports")
    monkeypatch.setattr(timing, "FOCUS_PATH", tmp_path / "focus.json")
    monkeypatch.setattr(mood_mod, "MOOD_PATH", tmp_path / "mood.json")
    monkeypatch.setattr(personal, "BIRTHDAYS_PATH", tmp_path / "birthdays.json")
    monkeypatch.setattr(personal, "WATER_PATH", tmp_path / "water.json")
    monkeypatch.setattr(personal, "HABITS_PATH", tmp_path / "habits.json")
    monkeypatch.setattr(wellbeing, "GRATITUDE_PATH", tmp_path / "gratitude.json")
    monkeypatch.setattr(wellbeing, "SLEEP_PATH", tmp_path / "sleep.json")
    monkeypatch.setattr(capsule, "CAPSULE_PATH", tmp_path / "capsules.json")
    backup_cfg = tmp_path / "backup_config"
    backup_cfg.mkdir()
    (backup_cfg / "config.json").write_text('{"version": 4}', encoding="utf-8")
    (backup_cfg / "memory.json").write_text('{"facts": []}', encoding="utf-8")
    (backup_cfg / "secret.json").write_text('{"api_key": "SUPER_SECRET"}', encoding="utf-8")
    (backup_cfg / "history.jsonl").write_text('{"role":"user","content":"private"}\n', encoding="utf-8")
    monkeypatch.setattr(deskhelp, "CONFIG_DIR", backup_cfg)
    monkeypatch.setattr(deskhelp, "BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(deskhelp, "MUSIC_LIBRARY_PATH", tmp_path / "music_library.json")

    state = {"clipboard": "Купить билеты на концерт в пятницу", "timer_calls": []}

    def fake_timer(minutes, label):
        state["timer_calls"].append((float(minutes), label))
        return f"Напоминание через {minutes:g} мин — {label}."

    monkeypatch.setattr(timing, "_call_timer", fake_timer)
    monkeypatch.setattr(weather, "window_answer", lambda city, hours=3, **kw: (
        f"В {city} лучшее окно для прогулки: с 15:00 до 18:00, облачно, вероятность осадков до 0%."
    ))
    monkeypatch.setattr(weather, "sun_answer", lambda city="", **kw: (
        f"В {city} сегодня восход в 08:57, закат в 15:57. Долгота дня — 7 ч 0 мин."
    ))
    monkeypatch.setattr(weather, "get_weather", lambda city, days=1, **kw: {
        "city": city,
        "current": {"temp": 2.0, "feels_like": 0.0, "humidity": 80,
                    "wind_speed": 3.0, "code": 3, "description": "облачно"},
        "daily": [{"precipitation_probability": 10}],
    })
    monkeypatch.setattr(diagnostics, "collect_counts", lambda: {
        "lessons": 0, "notes": 0, "tasks": 0, "diary": 0, "music": 2,
    })
    monkeypatch.setattr(diagnostics, "_key_present", lambda cfg: True)

    real_call = tools.call

    def fake_call(name, args=None, **kwargs):
        if name == "clipboard" and isinstance(args, dict) and args.get("action") == "get":
            return state["clipboard"]
        return real_call(name, args, **kwargs)

    monkeypatch.setattr(tools, "call", fake_call)

    timing.STOPWATCH.reset()
    games.reset_state()
    extras.reset_state()
    games.reset_game()
    games.reset_riddles()
    trivia.reset_state(seed=1)
    kitchenideas.reset_state(seed=1)
    namegen.reset_state(seed=1)
    if hasattr(creative, "reset_state"):
        creative.reset_state()
    return SimpleNamespace(tmp_path=tmp_path, state=state, backup_cfg=backup_cfg)


def ask(phrase: str, now: datetime = NOW, cfg=CFG) -> str | None:
    return extras.extra_handle(phrase, now=now, cfg=cfg)


def test_extras_registry_knows_21_helpers() -> None:
    assert len(extras.MODULE_NAMES) == 25
    assert len(set(extras.MODULE_NAMES)) == 25
    assert len(extras.available_features()) == 25
    for name in (
        "numberkit", "coder", "personal", "deskhelp", "almanac", "trivia",
        "kitchenideas", "namegen", "mathplay", "creative", "wellbeing", "capsule",
        "hands", "dialog_memory", "companion", "humor",
    ):
        assert name in extras.MODULE_NAMES and name in extras.FEATURE_LABELS


def test_all_thirty_ideas_through_dispatcher(env) -> None:
    """Все 30 идей 3.2 отвечают через единый extras.extra_handle."""
    cases: list[tuple[str, str | tuple[str, ...]]] = [
        # 1–6: числа и кодеры
        ("2500 прописью", "две тысячи пятьсот"),
        ("переведи 255 в шестнадцатеричную", "ff"),
        ("переведи раскладку ghbdtn", "привет"),
        ("закодируй в base64 привет", "0L/RgNC40LLQtdGC"),
        ("посчитай sha256 от текста привет", "e58f1e8c55fa105b"),
        ("сгенерируй uuid", "UUID:"),
        # 7–12: личное и продуктивность
        ("запомни день рождения мамы 5 мая", "5 мая"),
        ("выпил стакан воды", ("вод", "стакан")),
        ("заведи привычку делать зарядку", ("Завела привычку", "привычк")),
        ("матрица дел", ("Матрица", "матрица", "Открытых дел нет")),
        ("сохрани буфер в заметки", "Сохранила в заметки"),
        ("сделай бэкап", "Бэкап готов"),
        # 13–18: календарь и небо
        ("календарь на декабрь 2026", "Декабрь 2026"),
        ("какая сегодня луна?", "освещённость"),
        ("во сколько в Токио, если в Москве 15:00?", "21:00"),
        ("когда сегодня восход и закат в Москве?", ("закат", "восход")),
        ("нужен ли зонт?", ("Зонт", "зонт")),
        ("какие праздники в декабре?", "День рождения Мии"),
        # 19–24: эрудиция, кухня, игры
        ("проведи викторину", ("Вопрос 1 из 5", "Викторина")),
        ("какое сегодня слово?", "Слово дня:"),
        ("расскажи скороговорку", "Скороговорка"),
        ("что приготовить из курицы и риса?", ("Идеи блюд", "плов")),
        ("придумай имя для кота", ("Имена для кота", "имя")),
        ("простое ли число 97?", "простое число"),
        # 25–30: творчество и забота
        ("сочини хокку про осень", ("Осень", "осень")),
        ("поздравь маму с днём рождения", "днём рождения"),
        ("запиши благодарность: спасибо маме за поддержку", ("Благодар", "Записала", "спасибо")),
        ("я лёг в 23:30, встал в 7:15", ("7 ч 45", "45")),
        ("разомни глаза", ("вдаль", "20", "глаз")),
        ("запечатай капсулу времени через 7 дней: Привет из будущего", ("апсул",)),
    ]
    assert len(cases) == 30
    for index, (phrase, expected) in enumerate(cases, 1):
        reply = ask(phrase)
        assert isinstance(reply, str) and reply.strip(), f"идея #{index} ({phrase!r}) не ответила"
        if isinstance(expected, tuple):
            assert any(word in reply for word in expected), f"#{index} {phrase!r} → {reply!r}"
        else:
            assert expected in reply, f"#{index} {phrase!r} → {reply!r}"
    # Викторина: ответ на вопрос доходит до trivia, несмотря на активную сессию.
    answer = ask("а")
    assert answer and any(word in answer for word in ("Верно", "Неверно", "Правильный ответ", "Результат"))
    stop = ask("стоп викторина")
    assert stop and "викторин" in stop.casefold()


def test_uuid_and_passphrase_formats(env) -> None:
    uid = ask("сгенерируй uuid")
    assert uid and re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", uid)
    phrase_reply = ask("сгенерируй парольную фразу из 5 слов")
    assert phrase_reply and "5 слов" in phrase_reply and "менеджер" in phrase_reply
    after_colon = phrase_reply.split(":", 1)[1].split("|", 1)[0]
    words = re.findall(r"[A-Za-zА-Яа-яЁё]+", after_colon)
    assert len(words) >= 5


def test_birthdays_water_habits_details(env) -> None:
    assert "Запомнила" in ask("запомни день рождения мамы 5 мая")
    assert "5 мая" in ask("у кого скоро день рождения?") or "5 мая" in ask("у кого дни рождения?")
    when = ask("сколько дней до дня рождения мамы?")
    assert when and "мая" in when and ("дн" in when.lower())
    assert "Запомнила" in ask("день рождения Ани 14 марта 1998")
    assert "Забыла" in ask("забудь день рождения мамы")
    assert "5 мая" not in (ask("покажи дни рождения") or "")

    first = ask("выпил стакан воды")
    assert first and ("1 из 8" in first or "250" in first)
    ask("выпил 300 мл воды")
    status = ask("сколько воды я выпил сегодня?")
    assert status and "2,2" in status and "550" in status and "8" in status
    assert "10" in ask("цель по воде 10 стаканов")
    ask("сбрось воду за сегодня")
    empty = ask("сколько воды я выпил сегодня?")
    assert empty and ("0" in empty or "ничего" in empty.casefold())

    assert "Завела привычку" in ask("заведи привычку делать зарядку")
    marked = ask("я сделал зарядку")
    assert marked and ("Отметила" in marked or "Уже отмечено" in marked)
    again = ask("отметь привычку делать зарядку")
    assert again and "Уже отмечено" in again
    status_h = ask("мои привычки сегодня")
    assert status_h and "✓" in status_h and "зарядку" in status_h
    assert "Серия привычки" in ask("серия привычки зарядку")
    assert "Удалила привычку" in ask("удали привычку зарядку")


def test_matrix_clipboard_and_backup_details(env) -> None:
    store = notes_mod.NotesStore()
    store.add("Позвонить маме", kind="task", priority="high", due="2026-12-21")
    store.add("Почитать книгу", kind="task", priority="normal", due="2026-12-30")
    matrix = ask("матрица дел")
    assert matrix and "Позвонить маме" in matrix and "Важно" in matrix
    assert "Почитать книгу" in matrix

    assert "Купить билеты" in (ask("сохрани буфер в заметки") or "")
    saved = notes_mod.NotesStore().list(kind="note", include_done=True)
    assert any("Купить билеты" in str(item.get("text", "")) for item in saved)
    env.state["clipboard"] = ""
    assert "пуст" in (ask("сделай заметку из буфера") or "").casefold()
    env.state["clipboard"] = "x" * 400
    long_reply = ask("сохрани буфер в заметки")
    assert long_reply and "обрезан" in long_reply.casefold()
    assert "x" * 100 not in long_reply

    backup = ask("сделай бэкап")
    assert backup and "Бэкап готов" in backup and "секреты не включены" in backup
    zips = list((env.tmp_path / "backups").glob("mia-backup-*.zip"))
    assert len(zips) == 1
    with zipfile.ZipFile(zips[0]) as archive:
        names = archive.namelist()
        assert any(name.endswith("config.json") for name in names)
        assert any(name.endswith("memory.json") for name in names)
        assert not any("secret.json" in name for name in names)
        assert not any("history.jsonl" in name for name in names)
        assert any("manifest.txt" in name for name in names)
        assert b"SUPER_SECRET" not in zips[0].read_bytes()


def test_gratitude_sleep_and_stretch_details(env) -> None:
    saved = ask("запиши благодарность: спасибо маме за поддержку")
    assert saved and ("Записала" in saved or "благодар" in saved.casefold())
    week = ask("покажи благодарности за неделю")
    assert week and "маме" in week and "поддержку" in week
    assert ask("спасибо") is None  # простое спасибо не перехватываем

    slept = ask("я лёг в 23:30, встал в 7:15")
    assert slept and "7 ч 45" in slept
    today_sleep = ask("сколько я спал сегодня?")
    assert today_sleep and "7 ч 45" in today_sleep
    stats = ask("статистика сна за неделю")
    assert stats and ("Средн" in stats or "средн" in stats) and "7" in stats
    advice = ask("во сколько лечь, чтобы встать в 7:00?")
    assert advice and "22:00" in advice and "23:30" in advice

    eyes = ask("разомни глаза")
    assert eyes and "20" in eyes and ("вдаль" in eyes or "даль" in eyes)
    body = ask("разомни шею и плечи")
    assert body and ("плеч" in body or "наклон" in body) and "остановись" in body.casefold()
    assert "медицин" not in body.casefold()


def test_capsule_time_lifecycle(env) -> None:
    created = ask("запечатай капсулу времени через 7 дней: Привет из будущего")
    assert created and "апсул" in created and "Привет" not in created
    early = ask("открой капсулу времени")
    assert early and "откроется" in early and "Привет из будущего" not in early
    listed = ask("покажи все капсулы")
    assert listed and "Привет" not in listed
    due = NOW + timedelta(days=8)
    opened = ask("открой капсулу времени", now=due)
    assert opened and "Привет из будущего" in opened
    again = ask("открой капсулу времени", now=due)
    assert again and "Привет из будущего" not in again
    bad = ask("запечатай капсулу времени через 0 дней: никак")
    assert bad and ("от 1 до 3650" in bad or "Срок" in bad) and "никак" not in bad


def test_quiz_full_round_and_stop(env) -> None:
    start = ask("проведи викторину")
    assert start and "Вопрос 1 из 5" in start
    texts = [start]
    for i in range(5):
        reply = ask("а")
        assert reply, f"нет ответа на шаг {i}"
        texts.append(reply)
        if "Результат" in reply:
            break
    joined = "\n".join(texts)
    assert "Результат:" in joined or "из 5" in joined
    score_text = ask("счёт викторины")
    assert score_text and any(word in score_text.casefold() for word in ("результат", "счёт", "счет"))
    assert ask("проведи викторину")
    stopped = ask("стоп викторина")
    assert stopped and "викторин" in stopped.casefold()


def test_almanac_and_timefacts_collision_is_resolved(env) -> None:
    assert "День рождения Мии" in ask("какой сегодня праздник?")
    assert "На этой неделе" in ask("какие праздники на этой неделе?")
    assert "декабре" in ask("какие праздники в декабре?")
    assert "праздников" in ask("какие праздники в апреле?")
    assert "Январь 2027" in ask("календарь на следующий месяц")
    assert "UTC+9" in ask("который час в Токио?")
    assert "UTC+9" in ask("во сколько в Токио, если в Москве 15:00?")
    assert "Москве" in ask("во сколько позвонить в Токио, чтобы там было 10:00?")
    moon = ask("растущая или убывающая луна?")
    assert moon and ("растущ" in moon or "убыва" in moon)
    assert "погод" in (ask("какая сегодня погода?") or "").casefold() or ask("какая сегодня погода?") is None
    late = ask("какие праздники в декабре?", now=datetime(2027, 1, 5, 12, 0))
    assert late and "декабре" in late


def test_bare_followup_goes_to_last_helper(env) -> None:
    first_names = ask("придумай имя для кота")
    first_food = ask("что приготовить на ужин?")
    assert first_names and "Имена для кота" in first_names
    assert first_food and "Идеи блюд" in first_food
    more_food = ask("ещё")
    assert more_food and ("Идеи блюд" in more_food or "Ещё идеи" in more_food)
    ask("придумай имя для кота")
    more_names = ask("ещё")
    assert more_names and ("Имена" in more_names or "Ещё имена" in more_names)
    extras.reset_state()
    assert ask("ещё") is None


def test_fastpath_tool_prompt_and_version(env) -> None:
    assert "две тысячи пятьсот" in fastpath.handle("Мия, 2500 прописью", cfg=CFG, now=NOW)
    assert "Декабрь 2026" in fastpath.handle("Мия, календарь на декабрь 2026", cfg=CFG, now=NOW)
    assert "Зонт" in fastpath.handle("Мия, нужен ли зонт?", cfg=CFG, now=NOW)
    assert fastpath.handle("расскажи историю про китов", cfg=CFG, now=NOW) is None

    out = tools.call("extras", {"text": "2500 прописью"})
    assert "две тысячи пятьсот" in out
    unknown = tools.call("extras", {"text": "абракадабра квантовая"})
    assert "не поняла" in unknown and "что ты умеешь" in unknown
    best = tools.call("extras", {"text": "проверь себя"})
    assert "Диагностика Мии 4.4" in best

    ptext = prompt.system_prompt("Мия", "").casefold()
    for word in ("3.6", "капсул", "покупк", "викторин", "днём рождения", "зонт", "прописью"):
        assert word in ptext, f"в промпте нет {word}"
    capabilities = fastpath.handle("что ты умеешь?", cfg=CFG)
    assert capabilities and "Мия 4.4" in capabilities
    for word in ("секундомер", "покупок", "викторина", "капсула", "бэкап", "поздравления"):
        assert word in capabilities.casefold(), f"в подсказке нет {word}"
    for phrase in ("что нового в 3.0?", "что нового в 3.1?", "что нового в 3.2?", "что нового в 3.3?", "что нового в 3.4?", "что нового в 3.5?", "что нового в 3.6?"):
        assert fastpath.handle(phrase, cfg=CFG) == capabilities
    assert app.APP_VERSION == "4.4" and app.__version__.startswith("4.4")
