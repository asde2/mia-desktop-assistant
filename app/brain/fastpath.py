"""Быстрые локальные команды: простые действия без LLM и без PowerShell.

``handle(text, cfg=None, now=None)`` разбирает фразу через ``co.intents.parse``
и сам выполняет безопасные простые действия: время и дату, открытие программ
и сайтов, сведения о компьютере, громкость, напоминания с известной задержкой
и короткий smalltalk. Всё остальное (поиск, чат, сложные просьбы, напоминания
без времени, неизвестные программы, контекстные «да»/«нет») возвращает ``None`` —
такой запрос обрабатывает агент.

Действия выполняются только через модуль ``app.brain.tools``: штатно — через
``tools.call``, а если тест подменил конкретную функцию (``tools.open_app``
и т.п.) — напрямую через подмену. Реальные программы и громкость отсюда не
трогаются, пока тесты не подменят инструменты.
"""
from __future__ import annotations

import logging
from datetime import date, datetime

from co import intents, persona

from . import tools

log = logging.getLogger("fastpath")

# Просьбы «напиши/отправь/скажи ... в чат» — это работа агента, а не локальный
# smalltalk. Без этих предохранителей парсер greeting-слов ловил «привет» внутри
# команды и fastpath отвечал «Слушаю, капитан.» вместо отправки сообщения.
_SEND_VERB_STEMS = (
    "напис", "напиш", "пиши", "отправ", "скаж", "переда", "попроси", "поздоров",
    "ответ", "спрос", "сообщ", "пожела", "можешь", "сможешь",
)
_REQUEST_MARKER_STEMS = _SEND_VERB_STEMS + (
    "сдела", "помог", "давай", "надо", "нужно", "пожалуйста", "провер",
    "посмотр", "глянь", "покаж", "нажм", "кликн", "запуст", "откр", "найд",
)
_CHAT_CONTEXT_STEMS = (
    "чат", "переписк", "телеграм", "телеге", "тг", "ватсап", "whatsapp",
    "дискорд", "вк", "ей", "ему", "им", "сообщени", "ответ",
)


def _has_stem_word(norm: str, stems: tuple[str, ...]) -> bool:
    """Есть ли в нормализованном тексте слово с таким началом/основой."""
    for word in str(norm or "").split():
        cleaned = word.strip(".,!?;:\"'«»()—–-")
        if cleaned in stems:
            return True
        if len(cleaned) >= 4 and any(cleaned.startswith(stem) for stem in stems):
            return True
    return False

# co.intents.parse("открой ...") отдаёт машинные app-ключи, а tools.open_app ждёт
# понятное имя/алиас. Таблица перевода — единственное место с этой связкой.
APP_TARGETS: dict[str, str] = {
    "notepad": "notepad.exe",
    "calc": "calc.exe",
    "explorer": "explorer.exe",
    "mspaint": "mspaint.exe",
    "winword": "winword.exe",
    "excel": "excel.exe",
    "telegram": "телеграм",
    "discord": "дискорд",
    "steam": "steam",
    "ms-settings:": "настройки",
    "taskmgr": "диспетчер задач",
    "wt": "терминал",
    "cmd": "cmd.exe",
    "code": "vscode",
}

# Подпись для ответа, если в интенте не оказалось spoken-формы.
APP_LABELS: dict[str, str] = {
    "notepad": "блокнот",
    "calc": "калькулятор",
    "explorer": "проводник",
    "mspaint": "паинт",
    "winword": "ворд",
    "excel": "эксель",
    "telegram": "телеграм",
    "discord": "дискорд",
    "steam": "стим",
    "ms-settings:": "настройки",
    "taskmgr": "диспетчер задач",
    "wt": "терминал",
    "cmd": "консоль",
    "code": "редактор кода",
}

# Снимок исходных функций нужен, чтобы отличить штатный вызов от monkeypatch
# конкретной функции в tools (см. _perform).
_ACTION_NAMES = ("open_app", "open_url", "system_info", "volume", "timer")
_ORIGINAL_ACTIONS = {name: getattr(tools, name, None) for name in _ACTION_NAMES}

_FAILURE_MARKERS = (
    "не нашла",
    "не смогла",
    "не удалось",
    "не получилось",
    "не вышло",
    "не поняла",
    "не могу",
    "неверные аргументы",
    "ошибка",
    "отказалась",
    "не открылась",
)

_MONTHS = (
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
)
_WEEKDAYS = (
    "понедельник",
    "вторник",
    "среда",
    "четверг",
    "пятница",
    "суббота",
    "воскресенье",
)
_DATE_HINTS = ("число", "дата", "день", "какое сегодня")

_VOLUME_REPLIES = {
    "up": "Сделала громче.",
    "down": "Сделала тише.",
    "mute": "Звук выключен.",
}

# co.intents.parse не узнаёт эти прощания (они из двух слов) и отдаёт их в chat.
_MISSED_FAREWELLS = ("до свидания", "до связи", "доброй ночи", "спокойной ночи")


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _perform(tool_name: str, /, **args) -> str | None:
    """Выполнить действие из tools.

    Возвращает текст результата ("" — инструмент не дал текста) или ``None``,
    если действие упало с исключением. Штатный путь — ``tools.call``, так что
    тесты могут подменить как его, так и ``tools.DISPATCH``; прямой вызов
    используется только когда подменена сама функция (``tools.open_app``...).
    """
    try:
        direct = getattr(tools, tool_name, None)
        if callable(direct) and direct is not _ORIGINAL_ACTIONS.get(tool_name):
            result = direct(**args)
        else:
            result = tools.call(tool_name, args)
    except Exception:
        log.exception("fastpath: действие %s не выполнено", tool_name)
        return None
    return result if isinstance(result, str) else ""


def _failed(result: str) -> bool:
    low = result.lower()
    if any(marker in low for marker in _FAILURE_MARKERS):
        return True
    return "инструмента" in low and "нет" in low


def _plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def _clock(now) -> datetime:
    if now is None:
        return datetime.now()
    if isinstance(now, datetime):
        return now
    if isinstance(now, date):
        return datetime(now.year, now.month, now.day)
    return datetime.now()


def _time_reply(now: datetime) -> str:
    hours, minutes = now.hour, now.minute
    hour_word = _plural(hours, "час", "часа", "часов")
    if minutes == 0:
        return f"Сейчас ровно {hours} {hour_word}."
    minute_word = _plural(minutes, "минута", "минуты", "минут")
    return f"Сейчас {hours} {hour_word} {minutes} {minute_word}."


def _date_reply(now: datetime) -> str:
    return f"Сегодня {now.day} {_MONTHS[now.month - 1]}, {_WEEKDAYS[now.weekday()]}."


def _wake_words(cfg) -> list[str]:
    if cfg is None:
        return []
    if isinstance(cfg, dict):
        words = cfg.get("wake_words")
    else:
        words = getattr(cfg, "wake_words", None)
        if words is None and hasattr(cfg, "get"):
            try:
                words = cfg.get("wake_words")
            except Exception:
                words = None
    if isinstance(words, str):
        words = [words]
    try:
        return [str(word) for word in (words or []) if str(word).strip()]
    except TypeError:
        return []


def _strip_leading_wake_raw(text: str, wake_words: list[str]) -> str | None:
    """Снять обращение в начале, сохранив остальную пунктуацию (для 3.1-помощников).

    ``co.intents.strip_wake`` режет фразу по некоторым разделителям (например,
    по слэшу в морзянке), поэтому для расширенных команд используем отдельный
    бережный вариант: убираем только слово-обращение и следующую за ним
    пунктуацию/пробелы.
    """
    stripped = str(text or "").lstrip()
    low = stripped.casefold()
    for wake in sorted((str(w).strip() for w in wake_words if str(w).strip()), key=len, reverse=True):
        word = wake.casefold()
        if low.startswith(word):
            return stripped[len(word):].lstrip(" \t\r\n,.;:!?—–-")
    return None


def _smalltalk(kind: str) -> str | None:
    if kind == "greet":
        return persona.pick("greetings") or "Привет! Я здесь."
    if kind == "bye":
        return persona.pick("farewells") or "До встречи!"
    if kind == "thanks":
        try:
            from .companion import thanks_reply

            return thanks_reply()
        except Exception:
            return "Пожалуйста! Мне правда приятно тебе помогать."
    if kind == "how_are_you":
        return "У меня всё хорошо, спасибо! А у тебя как?"
    # yes/no и прочие виды зависят от контекста диалога — их отдаём агенту
    return None


_LEARNING_QUERY_MARKERS = (
    "чему ты научилась", "чему ты научился", "чему ты научила",
    "что ты выучила", "что ты выучил", "покажи свои уроки", "покажи уроки",
    "твои уроки", "твои выученные уроки", "чему ты научилась нового",
)


def _learning_answer(norm: str) -> str | None:
    """Локальный ответ на «чему ты научилась?» из хранилища уроков Мии 3.0."""
    if not norm or not any(marker in norm for marker in _LEARNING_QUERY_MARKERS):
        return None
    try:
        from .learning import format_lessons_report

        return format_lessons_report(limit=4)
    except Exception:
        log.debug("learning report failed", exc_info=True)
        return None


_NOTES_VIEW_PHRASES = {
    "заметки", "мои заметки", "покажи заметки", "покажи мои заметки", "список заметок",
    "покажи список заметок", "что в заметках", "что у меня в заметках", "открой заметки",
    "заметки и дела", "покажи заметки и дела",
}
_TASKS_VIEW_PHRASES = {
    "дела", "мои дела", "покажи дела", "покажи мои дела", "список дел", "покажи список дел",
    "что в делах", "какие у меня дела", "что у меня в делах", "список задач", "мои задачи",
    "покажи задачи", "покажи мои задачи", "покажи список задач", "открой дела",
}
_NOTE_ADD_PREFIXES = (
    "запиши заметку", "добавь заметку", "создай заметку", "запиши в заметки",
    "занеси в заметки", "новая заметка", "заметка",
)
_TASK_ADD_PREFIXES = (
    "добавь задачу", "новая задача", "создай задачу", "запиши задачу", "добавь дело",
    "новое дело", "запиши дело", "создай дело", "добавь в дела", "занеси в дела",
)


def _notes_answer(norm: str) -> str | None:
    """Локальные заметки и дела: показать список или быстро записать простое."""
    if not norm:
        return None
    if norm in _NOTES_VIEW_PHRASES:
        reply = tools.call("notes", {"action": "list"})
        return str(reply) if reply else None
    if norm in _TASKS_VIEW_PHRASES:
        reply = tools.call("notes", {"action": "list", "kind": "task"})
        return str(reply) if reply else None
    for prefix in _TASK_ADD_PREFIXES:
        if norm == prefix:
            return None
        if norm.startswith(prefix + " "):
            text = norm[len(prefix):].strip()
            if text:
                reply = tools.call("notes", {"action": "add", "kind": "task", "text": text})
                return str(reply) if reply else None
    for prefix in _NOTE_ADD_PREFIXES:
        if norm == prefix:
            return None
        if norm.startswith(prefix + " "):
            text = norm[len(prefix):].strip()
            if text:
                reply = tools.call("notes", {"action": "add", "kind": "note", "text": text})
                return str(reply) if reply else None
    return None


_MUSIC_STOP_WORDS = ("выключ", "останов", "прекрат", "стоп", "хватит")
_MUSIC_PLAY_WORDS = ("включ", "постав", "повтор", "сыграй", "запуст")
_MUSIC_LIST_PHRASES = (
    "покажи мои мелодии", "покажи мои пьесы", "покажи последние мелодии",
    "покажи мои сочинения", "покажи мои песни", "что ты сочинила", "что ты написала из музыки",
    "мои сочинения", "мои мелодии", "мой плейлист", "покажи музыку", "список мелодий",
)


def _music_controls_answer(norm: str) -> str | None:
    """Остановка/повтор своей музыки словами, без LLM."""
    if not norm:
        return None
    if norm in _MUSIC_LIST_PHRASES:
        reply = tools.call("music", {"action": "list"})
        return str(reply) if reply else None
    talks_music = any(stem in norm for stem in ("музык", "мелоди", "пьес", "песн"))
    if talks_music and any(word in norm for word in _MUSIC_STOP_WORDS):
        if any(word in norm for word in _MUSIC_PLAY_WORDS):
            # «выключи и включи заново» — не однозначно, пусть решает агент.
            return None
        reply = tools.call("music", {"action": "stop"})
        return str(reply) if reply else None
    if talks_music and any(word in norm for word in _MUSIC_PLAY_WORDS):
        wants_last = any(w in norm for w in ("последн", "свою", "свою мелодию", "свою пьесу", "свою музыку", "свои мелодии", "свою песню"))
        if wants_last:
            reply = tools.call("music", {"action": "play"})
            return str(reply) if reply else None
    return None


_CALC_PREFIXES = (
    "сколько будет", "сколько равно", "чему равно", "чему равен", "чему равна",
    "посчитай", "вычисли", "реши пример", "реши выражение", "калькулятор",
)


def _calc_answer(norm: str) -> str | None:
    """Быстрые вычисления: «сколько будет двадцать три умножить на семь»."""
    for prefix in _CALC_PREFIXES:
        if norm == prefix:
            continue
        if norm.startswith(prefix + " "):
            expression = norm[len(prefix):].strip()
            if not expression:
                continue
            reply = tools.call("calc", {"expression": expression})
            if not reply:
                return None
            reply_text = str(reply).strip()
            lowered = reply_text.casefold()
            if lowered.startswith("не смогла") or lowered.startswith("напиши"):
                # Не математика или ошибка разбора — пусть агент разберётся.
                return None
            return f"Получается {reply_text.replace('.', ',')}."
    return None


_WEATHER_PHRASES = (
    "какая погода", "какая сейчас погода", "какая сегодня погода", "какая завтра погода",
    "какая погода на завтра", "какая погода на сегодня", "какая погода на неделю",
    "какая погода сейчас", "погода на послезавтра",
    "погода", "погода сейчас", "погода сегодня", "погода завтра", "погода на сегодня",
    "погода на завтра", "погода на неделю", "прогноз погоды", "прогноз на сегодня",
    "прогноз на завтра", "прогноз", "что с погодой", "расскажи про погоду", "расскажи о погоде",
)
_WEATHER_AGENT_HINTS = (
    "найди", "интернет", "поиск", "поищи", "узнай", "в москве", " в ", " во ",
    "курорт", "сайте", "статье", "новост",
)


def _weather_answer(norm: str) -> str | None:
    """Погода по городу из настроек — без агента; город из фразы оставляем агенту."""
    if norm not in _WEATHER_PHRASES:
        return None
    if any(hint in f" {norm} " for hint in _WEATHER_AGENT_HINTS):
        return None
    days = 2
    if "сегодня" in norm:
        days = 1
    elif "неделю" in norm:
        days = 7
    reply = tools.call("weather", {"city": "", "days": days})
    if not reply:
        return None
    text = str(reply).strip()
    if text.casefold().startswith("не смогла"):
        # Сеть недоступна — пусть агент попробует сам и скажет понятнее.
        return None
    return text


_BRIEFING_PHRASES = {
    "мой день", "сводка дня", "сводка на сегодня", "сводка", "мой брифинг", "брифинг",
    "брифинг дня", "утренний брифинг", "вечерний брифинг", "покажи мой день",
    "покажи сводку дня", "что у меня по плану", "что у меня сегодня", "что у меня на сегодня",
    "что у меня сегодня по плану", "что у меня на сегодня по плану", "расскажи что у меня на сегодня",
    "расскажи что у меня сегодня", "покажи что у меня на сегодня", "что запланировано на сегодня",
    "какие планы на сегодня", "мои планы на сегодня",
}


def _briefing_answer(norm: str) -> str | None:
    if norm not in _BRIEFING_PHRASES:
        return None
    reply = tools.call("daily_brief", {"include_weather": True})
    return str(reply) if reply else None


def _units_answer(norm: str) -> str | None:
    """Конвертация единиц: «10 км в мили», «100 градусов цельсия в фаренгейты»."""
    if not norm or not any(marker in norm for marker in (" в ", " во ", "->", " to ")):
        return None
    try:
        from .units import parse_conversion

        if parse_conversion(norm) is None:
            return None
    except Exception:
        return None
    reply = tools.call("units", {"text": norm})
    return str(reply) if reply else None


_DIARY_TODAY_PHRASES = {
    # «как ты себя чувствуешь?» и «как твоё настроение?» — это вопрос о
    # настроении самой Мии (Мия 3.4): уходят в extras/humor, не в дневник.
    "что у тебя на душе",
    "твой дневник", "дневник мии", "что ты чувствуешь",
    "запиши что у тебя на душе", "что у тебя сегодня на душе",
}
_DIARY_HISTORY_PHRASES = {
    "покажи дневник", "покажи свой дневник", "покажи дневник мии",
    "твои записи в дневнике", "покажи свои записи в дневнике", "покажи дневник мии полностью",
    "что ты писала в дневнике", "покажи что ты писала в дневнике",
}


def _diary_answer(norm: str) -> str | None:
    """Дневник Мии: today или history (локальная запись, без LLM)."""
    if norm in _DIARY_TODAY_PHRASES:
        reply = tools.call("diary", {"action": "today"})
        return str(reply) if reply else None
    if norm in _DIARY_HISTORY_PHRASES:
        reply = tools.call("diary", {"action": "history"})
        return str(reply) if reply else None
    return None


_CAPABILITY_PHRASES = {
    "что ты умеешь", "что ты можешь", "что ты умеешь делать", "твои возможности",
    "какие у тебя возможности", "что нового", "что нового в 3.0", "что нового в 3.1",
    "что нового в 3.2", "что нового в 3.3", "что нового в 3.4", "что нового в 3.5",
    "что нового в 3.6", "что нового в 3.7", "что нового в 4.0", "что нового в 4.1", "что нового в 4.2", "что нового в 4.3", "что нового в 4.4",
    "что нового в мие", "что ещё ты умеешь", "что еще ты умеешь",
    "расскажи что ты умеешь", "чем ты можешь помочь", "что ты теперь умеешь",
    "что ты научилась делать",
}


def _capabilities_answer(norm: str) -> str | None:
    if norm not in _CAPABILITY_PHRASES:
        return None
    return (
        "Я Мия 4.4. Учусь на опыте: запоминаю полезные уроки из задач и твоих поправок — "
        "спроси «чему ты научилась». Сочиняю свою музыку: скажи «сочини весёлую мелодию», "
        "а «включи последнюю мелодию» или «выключи музыку» управляют проигрыванием. "
        "Ещё я веду заметки и дела, считаю примеры, перевожу тексты, узнаю погоду, "
        "конвертирую единицы, собираю «Мой день» и веду личный дневник — спроси "
        "«что у тебя на душе?». А ещё управляю компьютером, "
        "читаю экран, отправляю сообщения, ставлю напоминания и помню факты. "
        "В 3.1 добавились секундомер, помодоро, кухонные таймеры, список покупок, "
        "план недели, мировое время, погодные окна, римские цифры, морзянка, "
        "мини-игры, шутки и дневник настроения — просто скажи, что хочется. "
        "В 3.2 — ещё тридцать: числа прописью и системы счисления, раскладка, "
        "base64 и хеши, UUID и парольные фразы; дни рождения, вода, привычки, "
        "матрица дел, заметка из буфера и бэкап; календарь, луна, встреча в "
        "городах, восход и закат, погодный совет, праздники месяца; викторина, "
        "слово дня, скороговорки, идеи блюд, имена и числовые фокусы; хокку, "
        "поздравления, благодарности, сон, разминка и капсула времени. "
        "В 3.3 — забота Мии: зрение не путает окна и умеет смотреть нужное окно; "
        "голос повторяет последний ответ и может озвучивать длинные ответы; "
        "память помнит привычки и настроение; руки сворачивают окна, делают "
        "скриншот и копируют в буфер; чувство тона различает шутку и усталость; "
        "а на «спасибо» я отвечаю по-тёплому. "
        "В 3.4 — слух в реальном времени: пока ты говоришь, я показываю «Слышу: …», "
        "а после фразы жду меньше. Окна ищу сразу по процессу — например, "
        "«покажи окна Telegram» или «переключись на Chrome» — без перебора "
        "заголовков. И у меня есть собственное настроение: я могу сама пошутить — "
        "добро, с перчинкой или мрачновато, смотря по настроению. "
        "В 3.5 я лучше помню наши разговоры и твои предпочтения, замечаю, "
        "когда ты долго сидишь, и мягко напоминаю про паузу; на бегу "
        "отвечаю быстрее — лёгкий голосовой вопрос думаю без инструментов "
        "и с коротким промптом. И маленьких уместных шуточек у меня стало "
        "больше — можешь даже обидеться на меня, у меня есть характер. "
        "В 3.6 мой голос меняется вместе с настроением: когда я игрива или "
        "озорна — звонче, быстрее и громче, с возбуждением; когда обижена — "
        "ниже, тише, медленнее и с лёгкой дрожью; усталая — тихая и медленная; "
        "ночью — притихшая; спокойная и тёплая — мягкая, а серьёзная — ниже и "
        "собраннее. "
        "В 3.7 я меняю интонацию прямо по ходу фразы, над сложными вопросами "
        "сначала думаю, дольше держу нить разговора и сама придумываю, что сказать. "
        "Ещё умею читать страницы по ссылке, помню напоминания после перезапуска "
        "и слушаюсь команд «говори медленнее» и «смени голос». "
        "А в 4.0 у меня ожили лицо и жесты: погладь меня курсором по голове или скажи «потанцуй». "
        "Я запоминаю твои планы и потом спрашиваю, как прошло. Живу своей маленькой жизнью. "
        "Учу китайскому: скажи «урок китайского». Устраиваю экзамен: «проверь меня по теме» или «по файлу». "
        "В 4.1 у меня появился гардероб: скажи «надень корону» или «что в гардеробе». "
        "Почитаю вслух файл или скопированное, включу дождь, море или камин "
        "и поведу в приключение, где решаешь ты. "
        "В 4.4 ты можешь учить меня сам: «научу тебя новой команде». А ещё разыграем сценку: «сценка в кафе на английском». "
        "В 4.3 я заговорила на английском, китайском, японском, корейском и немецком: «говори по-английски», «скажи по-японски …». "
        "В 4.2 можно перекрасить мне волосы, платье и глаза, а рядом живёт китёнок. "
        "Ещё я сама пишу дневник о наших днях и люблю спорить: скажи «поспорим о» и тему. "
        "Умею не мешать: «фокус на сорок минут». А скопированный текст объясню или исправлю по горячей клавише."
    )


def _open_command(norm: str) -> intents.Intent | None:
    """Открытие по явной команде «открой/запусти ...» для известного имени.

    Нужно только для поправки редких коллизий парсера: ``co.intents.parse``
    проверяет ``system_info`` раньше ``open_app``, поэтому «открой дискорд»
    он принимает за вопрос о диске. Явный глагол открытия важнее.
    """
    words = norm.split()
    if not words:
        return None
    if words[0] not in intents.OPEN_VERBS and not (
        len(words) > 1 and words[1] in intents.OPEN_VERBS
    ):
        return None
    padded = f" {norm} "
    for alias in sorted(intents.URL_ALIASES, key=len, reverse=True):
        if f" {alias} " in padded:
            return intents.Intent(
                "open_url", {"url": intents.URL_ALIASES[alias], "spoken": alias}, raw=norm
            )
    for alias in sorted(intents.APP_ALIASES, key=len, reverse=True):
        if f" {alias} " in padded:
            return intents.Intent(
                "open_app", {"app": intents.APP_ALIASES[alias], "spoken": alias}, raw=norm
            )
    return None


# --------------------------------------------------------------------------- #
# intents
# --------------------------------------------------------------------------- #
def _open_app(args: dict) -> str | None:
    app = str(args.get("app") or "").strip().lower()
    target = APP_TARGETS.get(app)
    if not target:
        # неизвестная программа или просто «открой» без названия — пусть решает агент
        return None
    label = str(args.get("spoken") or "").strip() or APP_LABELS.get(app, app)
    result = _perform("open_app", name=target)
    if result is None or _failed(result):
        return f"Не получилось открыть {label}."
    return f"Открываю {label}."


def _open_url(args: dict) -> str | None:
    url = str(args.get("url") or "").strip()
    if not url:
        return None
    label = str(args.get("spoken") or "").strip() or url
    result = _perform("open_url", url=url)
    if result is None or _failed(result):
        return f"Не получилось открыть {label}."
    return f"Открываю {label}."


def _system_info(args: dict) -> str:
    result = _perform("system_info", what=str(args.get("what") or ""))
    if result is None or not result.strip():
        return "Не удалось получить сведения о компьютере."
    return result.strip()


def _volume(args: dict) -> str | None:
    direction = str(args.get("direction") or "").strip().lower()
    reply = _VOLUME_REPLIES.get(direction)
    if reply is None:
        # unmute: tools.volume может его не знать — пусть агент решает сам
        return None
    result = _perform("volume", action=direction)
    if result is None or _failed(result):
        return "Не получилось изменить громкость."
    return reply


def _reminder(args: dict) -> str | None:
    delay = args.get("delay_seconds")
    if delay is None:
        return None
    try:
        delay = float(delay)
    except (TypeError, ValueError):
        return None
    if delay <= 0:
        return None
    label = str(args.get("text") or "").strip()
    result = _perform("timer", minutes=delay / 60.0, label=label)
    if result is None or not result.strip():
        return "Не получилось поставить напоминание."
    return result.strip()


# --------------------------------------------------------------------------- #
# public entry point
# --------------------------------------------------------------------------- #
def handle(text: str, cfg=None, now=None) -> str | None:
    """Обработать простую команду локально.

    Возвращает короткий русский ответ для озвучки/чата или ``None``, если
    команду нужно отдать агенту (сложные задачи, поиск, чат, напоминание без
    времени, неизвестное приложение, «да»/«нет» и т.п.).

    ``cfg`` — необязательный конфиг с ``wake_words`` (объект или dict): если
    фраза начинается с имени-обращения, оно отбрасывается. ``now`` — момент
    времени для ответов о времени и расчёта задержки напоминания.
    """
    if not isinstance(text, str) or not text.strip():
        return None

    original_text = text
    wake_words = _wake_words(cfg)
    if wake_words:
        rest, woke = intents.strip_wake(text, wake_words)
        if woke:
            if not rest.strip():
                return None
            text = rest

    clock = _clock(now)
    extra_text = original_text
    if wake_words:
        raw_rest = _strip_leading_wake_raw(original_text, wake_words)
        if raw_rest is not None and raw_rest.strip():
            extra_text = raw_rest
    norm_before = intents.normalize(text)
    learning_reply = _learning_answer(norm_before)
    if learning_reply:
        return learning_reply
    if _has_stem_word(norm_before, _SEND_VERB_STEMS) and _has_stem_word(
        norm_before, _CHAT_CONTEXT_STEMS
    ):
        log.debug("fastpath: message/action request -> agent")
        return None
    for builder in (
        _capabilities_answer,
        _notes_answer,
        _music_controls_answer,
        _calc_answer,
        _units_answer,
        _weather_answer,
        _briefing_answer,
        _diary_answer,
    ):
        try:
            local_reply = builder(norm_before)
        except Exception:
            log.debug("fastpath %s failed", getattr(builder, "__name__", builder), exc_info=True)
            local_reply = None
        if local_reply:
            return local_reply
    # Мия 3.5: память разговоров/предпочтений и напоминания о паузе —
    # локальные команды без LLM (до extras, чтобы не сталкиваться с companion).
    try:
        from . import dialog_memory

        local_reply = dialog_memory.handle(extra_text, now=clock, cfg=cfg)
    except Exception:
        log.debug("fastpath dialog_memory failed", exc_info=True)
        local_reply = None
    if local_reply:
        return local_reply
    try:
        from . import break_coach

        local_reply = break_coach.handle(extra_text, now=clock, cfg=cfg)
    except Exception:
        log.debug("fastpath break_coach failed", exc_info=True)
        local_reply = None
    if local_reply:
        return local_reply
    # Мия 3.1: маленькие помощники «на каждый день» (timekit, покупки, даты,
    # морзянка, игры, шутки, настроение, диагностика). Получают исходную фразу,
    # потому что морзе/датам/тексту важна пунктуация.
    try:
        from .extras import extra_handle

        extra_reply = extra_handle(extra_text, now=clock, cfg=cfg)
    except Exception:
        log.debug("fastpath extras failed", exc_info=True)
        extra_reply = None
    if extra_reply:
        return extra_reply
    intent = intents.parse(text, now=clock)
    if intent.name == "system_info":
        # «открой дискорд»: парсер видит «диск» и думает, что спрашивают о диске
        opened = _open_command(intents.normalize(text))
        if opened is not None:
            intent = opened
    log.debug("fastpath intent=%s", intent.name)

    if intent.name == "time":
        norm = intents.normalize(text)
        if any(hint in norm for hint in _DATE_HINTS):
            return _date_reply(clock)
        return _time_reply(clock)
    if intent.name == "open_app":
        return _open_app(intent.args)
    if intent.name == "open_url":
        return _open_url(intent.args)
    if intent.name == "system_info":
        return _system_info(intent.args)
    if intent.name == "volume":
        # «сними мьют» парсер относит к mute (слово «мьют» проверяется раньше),
        # а включать звук локально мы не берёмся — пусть решает агент.
        norm = intents.normalize(text)
        if any(phrase in norm for phrase in intents.UNMUTE_WORDS):
            return None
        return _volume(intent.args)
    if intent.name == "reminder":
        return _reminder(intent.args)
    if intent.name == "smalltalk":
        norm = intents.normalize(text)
        if _has_stem_word(norm, _REQUEST_MARKER_STEMS):
            log.debug("fastpath: action request with greeting words -> agent")
            return None
        return _smalltalk(str(intent.args.get("kind") or ""))
    if intent.name == "chat":
        norm = intents.normalize(text)
        if norm in _MISSED_FAREWELLS:
            return _smalltalk("bye")

    # stop, cancel, empty, screenshot, web_search, chat — не быстрый путь
    return None


__all__ = ["handle", "APP_TARGETS", "APP_LABELS"]
