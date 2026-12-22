"""Мия 3.3: спутник — память о привычках и настроении, чувство тона, забота.

Модуль даёт агенту краткий контекст о настроении, привычках, сне, воде и
ближайших днях рождения (только чтение существующих хранилищ), учит тон
различать усталость, тяжёлое состояние, игру и ночь, сам отвечает на
короткие тёплые реплики и хранит тёплые ответы на «спасибо».

Правила:
* только stdlib и существующие хранилища; сеть не используется;
* пользовательский текст не логируется;
* ``handle`` никогда не бросает наружу и не перехватывает «спасибо»;
* тон — тёплый, живой, без эмодзи, без диагнозов и наставлений.

Тон и ``humor_allowed`` (см. :func:`assess_tone`):
* ``tired`` — явная усталость («устал(а)», «нет сил», «не выспался»,
  «хочу спать» и т.п.); шутки неуместны.
* ``low`` — явные слова о тяжёлом/грустном/тревожном ИЛИ запись настроения
  за сегодня ≤ 3 при нейтральном тексте; шутки неуместны.
* ``playful`` — смех, «лол», «смешно», «я шучу», «это шутка», эмодзи смеха;
  прямой игривый текст важнее низкой записи настроения (она лишь добавляет
  бережности в подсказке), поэтому ``humor_allowed=True`` даже ночью.
* ``neutral`` — без сигналов; ночью (23:00–05:59) шутки выключаются.
Отрицания («не устал», «не грустно», «не смешно», «не шучу», «не до шуток»)
не считаются сигналами; «не выспался/не выспалась» — наоборот, усталость.
"""
from __future__ import annotations

import logging
import math
import random
import re
from datetime import date, datetime
from typing import Any, Callable

from . import memory as memory_mod
from . import mood as mood_mod
from . import personal as personal_mod
from . import wellbeing as wellbeing_mod

log = logging.getLogger("companion")

RNG: random.Random = random.Random()

# Пути не дублируем: работаем через штатные хранилища и их module-level
# константы (mood.MOOD_PATH, personal.HABITS_PATH, ...), которые тесты
# подменяют на tmp_path.

_MONTHS_GEN = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)
_VALUE_LABELS = {
    1: "ужасное", 2: "тяжёлое", 3: "плохое", 4: "так себе", 5: "среднее",
    6: "нормальное", 7: "хорошее", 8: "хорошее", 9: "отличное", 10: "отличное",
}
_SECRET_MARKERS = (
    "парол", "пин", "ключ", "секрет", "токен", "карт", "паспорт", "банк",
    "cvv", "cvc",
)
_EMOJI_LAUGH = "😂🤣😄😁😆😉😊🙂😀"
_NEG_FILLERS = frozenset({
    "так", "уж", "очень", "слишком", "столь", "такой", "такая", "такое",
    "совсем", "вовсе", "прямо", "особо", "тут", "просто", "все", "то",
    "чтобы", "даже", "сильно", "особенно", "чересчур",
})

# ------------------------------------------------------------------- handle: тексты
TIRED_REPLY_DAY = (
    "Похоже, силы на исходе. Я рядом: если хочется, можно просто помолчать, "
    "сделать маленькую паузу или подышать вместе — без уговоров и лишних слов."
)
TIRED_REPLY_SLEEP = (
    "Похоже, тебе очень хочется спать. Я рядом: если есть возможность, дай себе "
    "немного отдыха — без чувства вины и лишних дел."
)
TIRED_REPLY_NIGHT = (
    "Уже поздно, и силы на исходе. Давай без подвигов: я рядом, можно просто "
    "отдохнуть, а если хочется — помолчим вместе."
)
PLAYFUL_REPLY = "Ха-ха, засчитано — люблю, когда у нас так легко!"

THANKS_REPLIES: tuple[str, ...] = (
    "Пожалуйста! Мне правда приятно тебе помогать.",
    "Не за что! Спасибо, что сказал(а) — это тепло.",
    "Обращайся! Я всегда рядом.",
    "Рада помочь! С тобой приятно делать дела вместе.",
    "Пожалуйста! Ты тоже делаешь мои дни добрее.",
    "Всегда рада! Если что — просто позови.",
)

_MEMORY_QUESTION_EXACT = frozenset({
    "что ты обо мне помнишь", "что помнишь обо мне",
    "расскажи что ты обо мне знаешь", "что ты знаешь о моих привычках",
    "что ты помнишь о моих привычках и настроении", "как я сегодня",
    "покажи что ты обо мне помнишь", "что ты знаешь о моем настроении",
    "что ты помнишь", "что помнишь", "что ты обо мне знаешь",
    "что ты знаешь обо мне", "расскажи что ты знаешь обо мне",
    "что ты помнишь про меня", "что ты знаешь про меня",
    "что ты помнишь о моем настроении", "что ты помнишь о моих привычках",
    "что ты знаешь о моих привычках и настроении",
    "как я сегодня себя чувствую", "покажи что ты знаешь обо мне",
    "напомни что ты обо мне помнишь", "напомни что ты знаешь обо мне",
    "расскажи что ты обо мне помнишь",
})
_MEMORY_PREFIXES = (
    "что ты помнишь", "что ты знаешь", "что помнишь", "что знаешь",
    "расскажи что ты", "покажи что ты", "напомни что ты",
)
_MEMORY_KEYS = ("обо мне", "про меня", "о моих", "о моем", "о моей", "о нашей", "привычк", "настроени")

_TASK_EXACT = frozenset({"надо", "нужно", "нужна", "нужен", "нужны", "давай", "давайте", "можешь", "можете"})
_TASK_STEMS = (
    "помог", "сдела", "расскаж", "покаж", "включ", "постав", "напиш", "откр",
    "найд", "посчита", "перевед", "убер", "провер", "подскаж", "напомн", "запиш",
    "сохран", "созда", "скаж", "ответ", "объясн", "придум", "сочин", "реши",
    "посмотр", "запуст", "выключ", "почист", "позвон", "отправ", "прочита",
    "перескаж", "попроси", "ищи", "включ",
)
_QUESTION_RE = re.compile(
    r"\b(?:что\s+делать|что\s+мне\s+делать|почему|зачем|отчего|как\s+мне|"
    r"что\s+мне|где|куда|когда|кто|какой|какая|какое|какие|сколько|"
    r"можно\s+ли|стоит\s+ли)\b"
)


# ------------------------------------------------------------------ helpers
def _as_datetime(now: Any = None) -> datetime:
    if now is None:
        return datetime.now()
    if isinstance(now, datetime):
        return now
    if isinstance(now, date):
        return datetime(now.year, now.month, now.day)
    if isinstance(now, (int, float)) and not isinstance(now, bool) and math.isfinite(float(now)):
        try:
            return datetime.fromtimestamp(float(now))
        except (OverflowError, OSError, ValueError):
            return datetime.now()
    if isinstance(now, str):
        text = now.strip()
        try:
            return datetime.fromisoformat(text)
        except ValueError:
            try:
                parsed = date.fromisoformat(text[:10])
                return datetime(parsed.year, parsed.month, parsed.day)
            except ValueError:
                pass
    return datetime.now()


def _norm_text(value: Any) -> str:
    raw = str(value or "").casefold().replace("ё", "е")
    return " ".join(re.findall(r"[a-zа-я0-9]+", raw))


def _one_line(value: Any) -> str:
    return " ".join(str(value or "").replace("\x00", " ").split())


def _shorten(value: Any, limit: int) -> str:
    text = _one_line(value)
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def _clamp(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def _plural(number: int, one: str, few: str, many: str) -> str:
    n = abs(int(number)) % 100
    if 11 <= n <= 14:
        return many
    n %= 10
    if n == 1:
        return one
    if 2 <= n <= 4:
        return few
    return many


def _glasses_phrase(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = 0.0
    if abs(number - round(number)) < 1e-9:
        count = int(round(number))
        return f"{count} {_plural(count, 'стакан', 'стакана', 'стаканов')}"
    return f"{number:g} стакана"


def _days_phrase(days: int) -> str:
    return f"через {days} {_plural(days, 'день', 'дня', 'дней')}"


def _value_label(value: int | None) -> str:
    if value is None:
        return ""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return ""
    label = _VALUE_LABELS.get(max(1, min(10, number)), "")
    return label


def _safe(call: Callable[[], Any], default: Any = None) -> Any:
    try:
        return call()
    except Exception:  # noqa: BLE001 — хранилища могут быть битыми/недоступными
        return default


# ------------------------------------------------------------------ tone
def _negated(tokens: list[str], index: int) -> bool:
    """Есть ли отрицание перед словом ``tokens[index]`` в этом же предложении."""
    j = index - 1
    steps = 0
    while j >= 0 and steps < 3:
        tok = tokens[j]
        if tok in {"не", "ни"}:
            return True
        if tok in _NEG_FILLERS:
            j -= 1
            steps += 1
            continue
        return False
    return False


def _is_laugh_token(token: str) -> bool:
    return bool(re.fullmatch(r"(?:а?ха)+", token)) or bool(re.fullmatch(r"(?:хи)+", token))


def _tone_signals(text: Any) -> tuple[list[str], bool]:
    """Вернуть (список сигналов, no_humor)."""
    raw = str(text or "").casefold().replace("ё", "е")
    signals: list[str] = []
    no_humor = False

    def add(tag: str, label: str | None = None) -> None:
        if tag not in signals:
            signals.append(tag)
        if label and label not in signals:
            signals.append(label)

    emoji_hit = any(ch in raw for ch in _EMOJI_LAUGH)
    clauses: list[list[str]] = []
    for chunk in re.split(r"[,\.!\?;:\n—–]+", raw):
        tokens = re.findall(r"[a-zа-я0-9]+", chunk)
        if tokens:
            clauses.append(tokens)

    laughter = emoji_hit
    for tokens in clauses:
        run = 0
        for tok in tokens:
            if _is_laugh_token(tok):
                run += 1
                if run >= 2 or len(tok) >= 4:
                    laughter = True
            else:
                run = 0
        for i, tok in enumerate(tokens):
            nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
            nxt2 = tokens[i + 2] if i + 2 < len(tokens) else ""

            # --- особые случаи, где «не» не отменяет сигнал
            if tok == "не" and nxt.startswith("выспал"):
                add("tired", "не выспался")
                continue
            if tok == "не" and nxt == "могу" and "больше" in tokens[i + 2:i + 4]:
                add("low", "не могу больше")
                continue
            if tok == "не" and nxt == "до" and nxt2 in {"шуток", "смеха", "шутей"}:
                no_humor = True
                continue
            if tok == "больше" and nxt == "не" and nxt2 == "могу":
                add("low", "не могу больше")
                continue

            # --- игривость
            if tok == "лол":
                add("playful", "лол")
            elif tok == "смешно":
                if not _negated(tokens, i):
                    add("playful", "смешно")
            elif tok == "шучу":
                if not _negated(tokens, i):
                    add("playful", "шучу")
            elif tok == "шутка":
                if not _negated(tokens, i) and (
                    i == 0 or tokens[i - 1] in {"это", "просто", "все", "лишь", "только"}
                ):
                    add("playful", "шутка")
            elif tok.startswith("разыгрыва"):
                if not _negated(tokens, i):
                    add("playful", "разыгрываю")
            elif tok.startswith(("подкалыва", "подкол")):
                if not _negated(tokens, i):
                    add("playful", "подколоть")

            # --- усталость
            if tok.startswith(("устал", "уставш")):
                if not _negated(tokens, i):
                    add("tired", "устал")
            elif tok.startswith(("выгорел", "вымотан", "измотан")):
                if not _negated(tokens, i):
                    if tok.startswith("выгорел"):
                        add("tired", "выгорел")
                    elif tok.startswith("измотан"):
                        add("tired", "измотан")
                    else:
                        add("tired", "вымотан")
            if tok == "нет" and nxt == "сил" and not _negated(tokens, i):
                add("tired", "нет сил")
            if tok == "сил" and nxt == "нет" and not _negated(tokens, i):
                add("tired", "сил нет")
            if tok == "сил" and nxt == "больше" and nxt2 == "нет" and not _negated(tokens, i):
                add("tired", "сил нет")
            if tok == "без" and nxt == "сил" and not _negated(tokens, i):
                add("tired", "без сил")
            if tok == "хочу" and nxt == "спать" and not _negated(tokens, i):
                add("tired", "хочу спать")
            if tok == "спать" and nxt == "хочу" and not _negated(tokens, i + 1):
                add("tired", "хочу спать")

            # --- низкое / тяжёлое
            if tok.startswith("грустн"):
                if not _negated(tokens, i):
                    add("low", "грусть")
            elif tok.startswith("плох"):
                if not _negated(tokens, i):
                    add("low", "плохо")
            elif tok.startswith("тяжел"):
                if not _negated(tokens, i):
                    add("low", "тяжело")
            elif tok.startswith("тревож"):
                if not _negated(tokens, i):
                    add("low", "тревога")
            elif tok.startswith("пережива"):
                if not _negated(tokens, i):
                    add("low", "переживаю")
            elif tok.startswith("подавлен"):
                if not _negated(tokens, i):
                    add("low", "подавленность")
            elif tok.startswith(("расстроен", "расстроил")):
                if not _negated(tokens, i):
                    add("low", "расстроен")
            elif tok.startswith(("бесит", "бесят", "бесило")):
                if not _negated(tokens, i):
                    add("low", "бесит")
            if tok == "на" and nxt == "пределе" and not _negated(tokens, i):
                add("low", "на пределе")

    if laughter:
        add("playful", "смех")
    if no_humor and "no_humor" not in signals:
        signals.append("no_humor")
    return signals, no_humor


def _mood_from_tracker(now_dt: datetime) -> dict[str, Any]:
    """Прочитать сегодняшнее настроение и статистику за 7 дней (только чтение)."""
    empty = {
        "today": None, "word": "", "avg_7": None, "count_7": 0,
        "trend": None, "delta": None, "entries_7": [],
    }
    try:
        store = mood_mod.MoodStore(now_fn=lambda: now_dt)
        entry = store.today()
        stats = store.week_stats()
    except Exception:  # noqa: BLE001
        return empty
    today_value: int | None = None
    word = ""
    if isinstance(entry, dict):
        try:
            value = int(entry.get("value"))
            if 1 <= value <= 10:
                today_value = value
        except (TypeError, ValueError):
            today_value = None
        word = _one_line(entry.get("word") or "")
    if not word and today_value is not None:
        word = _value_label(today_value)
    avg: float | None = None
    count = 0
    entries: list[dict[str, Any]] = []
    if isinstance(stats, dict):
        try:
            raw_avg = stats.get("average")
            avg = round(float(raw_avg), 2) if raw_avg is not None and math.isfinite(float(raw_avg)) else None
        except (TypeError, ValueError):
            avg = None
        try:
            count = int(stats.get("count") or 0)
        except (TypeError, ValueError):
            count = 0
        raw_entries = stats.get("entries")
        if isinstance(raw_entries, list):
            for item in raw_entries:
                if not isinstance(item, dict):
                    continue
                try:
                    value = int(item.get("value"))
                except (TypeError, ValueError):
                    continue
                if 1 <= value <= 10:
                    entries.append({
                        "date": str(item.get("date") or ""),
                        "value": value,
                        "word": _one_line(item.get("word") or ""),
                    })
    trend, delta = _mood_trend(entries)
    return {
        "today": today_value, "word": word, "avg_7": avg, "count_7": count,
        "trend": trend, "delta": delta, "entries_7": entries,
    }


def _mood_trend(entries: list[dict[str, Any]]) -> tuple[str | None, float | None]:
    """Динамика по записям за 7 дней: сравнение второй половины с первой."""
    values = [int(e["value"]) for e in entries if isinstance(e, dict) and isinstance(e.get("value"), int)]
    if len(values) < 2:
        return None, None
    half = len(values) // 2
    first = values[:half]
    second = values[half:]
    if not first or not second:
        return None, None
    diff = (sum(second) / len(second)) - (sum(first) / len(first))
    if diff >= 0.5:
        return "up", round(diff, 1)
    if diff <= -0.5:
        return "down", round(diff, 1)
    return "same", round(diff, 1)


def assess_tone(text: str, *, now: datetime | None = None, cfg=None) -> dict:
    """Оценить тон реплики и вернуть словарь-подсказку для агента/обработчиков.

    Ключи: ``tone`` (``tired``/``low``/``playful``/``neutral``), ``is_night``
    (23:00–05:59), ``humor_allowed``, ``signals`` (текстовые сигналы; первый —
    категория ``tired``/``low``/``playful``, далее конкретные метки),
    ``mood_today``, ``mood_avg_7``, ``mood_low``, ``mood_word``.

    Приоритет: явная усталость → явное тяжёлое → игра → низкая запись
    настроения (≤3) при нейтральном тексте. Игра важнее низкой записи: тон
    остаётся ``playful``, а подсказка добавляет бережности.
    ``humor_allowed`` = False для ``tired``/``low`` и для нейтрального тона
    ночью; True для ``playful`` (если нет усталости) и для ``neutral`` днём.
    """
    try:
        now_dt = _as_datetime(now)
        signals, _no_humor = _tone_signals(text)
        mood = _mood_from_tracker(now_dt)
        mood_today = mood["today"]
        mood_avg = mood["avg_7"]
        mood_low = mood_today is not None and mood_today <= 3
        is_night = now_dt.hour >= 23 or now_dt.hour < 6

        if "tired" in signals:
            tone = "tired"
        elif "low" in signals:
            tone = "low"
        elif "playful" in signals:
            tone = "playful"
        elif mood_low:
            tone = "low"
        else:
            tone = "neutral"

        if tone == "playful":
            humor_allowed = True
        elif tone in {"tired", "low"}:
            humor_allowed = False
        else:
            humor_allowed = not is_night
        if "no_humor" in signals:
            humor_allowed = False

        return {
            "tone": tone,
            "is_night": is_night,
            "humor_allowed": humor_allowed,
            "signals": signals,
            "mood_today": mood_today,
            "mood_avg_7": mood_avg,
            "mood_low": mood_low,
            "mood_word": mood.get("word", ""),
        }
    except Exception as exc:  # noqa: BLE001 — оценка тона не должна ронять вызывающего
        log.debug("assess_tone failed: %s", type(exc).__name__)
        return {
            "tone": "neutral", "is_night": False, "humor_allowed": True,
            "signals": [], "mood_today": None, "mood_avg_7": None,
            "mood_low": False, "mood_word": "",
        }


def tone_guidance(text: str, *, now=None, cfg=None) -> str:
    """Короткая инструкция для LLM (1–3 предложения) по тону реплики.

    ``""`` — обычный тон без особых указаний.
    """
    try:
        info = assess_tone(text, now=now, cfg=cfg)
        tone = info.get("tone")
        is_night = bool(info.get("is_night"))
        mood_low = bool(info.get("mood_low"))
        parts: list[str] = []
        if tone == "tired":
            parts.append(
                "Человек устал: отвечай коротко и тепло, не шути, без нотаций, "
                "диагнозов и длинных списков."
            )
            parts.append(
                "Можно предложить одну маленькую опору — паузу, тишину или стакан воды — и не давить."
            )
        elif tone == "low":
            parts.append(
                "Человеку сейчас тяжело: отвечай коротко и тепло, не шути, без нотаций, "
                "диагнозов и длинных списков."
            )
            parts.append("Можно предложить одну маленькую опору и просто побыть рядом.")
        elif tone == "playful":
            parts.append(
                "Человек шутит: можно ответить легко, поддержать шутку одной фразой, не переигрывая."
            )
        if is_night and tone != "playful":
            parts.append(
                "Уже поздно: отвечай особенно спокойно и коротко, не вовлекай в долгие задачи; "
                "если уместно, мягко напомни про отдых."
            )
        if mood_low and tone not in {"low", "tired"}:
            parts.append("По записи настроения сегодня низко — добавь чуть больше бережности.")
        return " ".join(parts[:3])
    except Exception as exc:  # noqa: BLE001
        log.debug("tone_guidance failed: %s", type(exc).__name__)
        return ""


# -------------------------------------------------------------- хранилища
def _read_habits(today: date) -> list[dict[str, Any]]:
    # Часы важны для «сегодня»: передаём отметку текущего дня явно.
    today_iso = today.isoformat()
    stamp = datetime(today.year, today.month, today.day, 12, 0).timestamp()

    def read() -> list[dict[str, Any]]:
        store = personal_mod.HabitsStore(now_fn=lambda: stamp)
        items = store.load(today=today_iso) or []
        out: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            name = _one_line(item.get("name"))
            if not name:
                continue
            dates = [str(x) for x in (item.get("dates_done") or [])]
            try:
                streak = int(item.get("streak") or 0)
            except (TypeError, ValueError):
                streak = 0
            out.append({
                "id": str(item.get("id") or ""),
                "name": name,
                "done_today": today_iso in dates,
                "streak": streak,
            })
        return out

    result = _safe(read, [])
    return result if isinstance(result, list) else []


def _next_birthday_day(day: int, month: int, today: date) -> date | None:
    def in_year(year: int) -> date | None:
        try:
            return date(year, month, day)
        except ValueError:
            if month == 2 and day == 29:
                return date(year, 3, 1)
            return None

    candidate = in_year(today.year)
    if candidate is None:
        return None
    if candidate < today:
        candidate = in_year(today.year + 1)
    return candidate


def _upcoming_birthdays(entries: list[Any], today: date, horizon: int | None = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        name = _one_line(entry.get("name"))
        try:
            day = int(entry.get("day"))
            month = int(entry.get("month"))
        except (TypeError, ValueError):
            continue
        if not name or not (1 <= month <= 12) or not (1 <= day <= 31):
            continue
        nxt = _next_birthday_day(day, month, today)
        if nxt is None:
            continue
        days_left = (nxt - today).days
        if days_left < 0:
            continue
        if horizon is not None and days_left > horizon:
            continue
        out.append({"name": name, "date": nxt.isoformat(), "days_left": days_left})
    out.sort(key=lambda item: (item["days_left"], item["name"]))
    return out


def _birthday_data(today: date) -> tuple[int, list[dict[str, Any]]]:
    stamp = datetime(today.year, today.month, today.day, 12, 0).timestamp()

    def read() -> list[Any]:
        store = personal_mod.BirthdayStore(now_fn=lambda: stamp)
        return store.load() or []

    entries = _safe(read, [])
    if not isinstance(entries, list):
        entries = []
    upcoming = _upcoming_birthdays(entries, today)
    return len(entries), upcoming


def _birthday_when(item: dict[str, Any]) -> str:
    days_left = int(item.get("days_left") or 0)
    try:
        parsed = date.fromisoformat(str(item.get("date")))
        label = f"{parsed.day} {_MONTHS_GEN[parsed.month - 1]}"
    except (TypeError, ValueError):
        label = str(item.get("date") or "")
    if days_left == 0:
        when = "сегодня"
    elif days_left == 1:
        when = "завтра"
    else:
        when = _days_phrase(days_left)
    return f"{label} ({when})"


def care_snapshot(*, now=None, cfg=None) -> dict:
    """Снимок заботы: настроение, привычки, вода, сон, дни рождения (только чтение).

    Возвращает словарь с ключами: ``date``, ``mood`` (вложенный: today, word,
    avg_7, count_7, trend, delta, entries_7), плоские дубли ``mood_today``,
    ``mood_word``, ``mood_avg_7``, ``mood_count_7``, ``mood_trend``,
    ``habits`` (``name``, ``done_today``, ``streak``), ``water`` (или None),
    ``sleep`` (или None), ``birthdays`` (``total``, ``upcoming_30``),
    ``birthdays_total``, ``birthdays_upcoming_30``.
    """
    now_dt = _as_datetime(now)
    today = now_dt.date()
    mood = _mood_from_tracker(now_dt)
    habits = _read_habits(today)

    def read_water() -> dict[str, Any] | None:
        stamp = datetime(today.year, today.month, today.day, 12, 0).timestamp()
        store = personal_mod.WaterStore(now_fn=lambda: stamp)
        record = store.today()
        if not isinstance(record, dict):
            return None
        ml = int(record.get("ml") or 0)
        if ml <= 0:
            return None
        return {
            "ml": ml,
            "glasses": record.get("glasses", round(ml / 250.0, 2)),
            "goal_glasses": int(record.get("goal_glasses") or 8),
        }

    water = _safe(read_water, None)

    def read_sleep() -> dict[str, Any] | None:
        store = wellbeing_mod.SleepStore(now_fn=lambda: now_dt)
        entry = store.today()
        if not isinstance(entry, dict):
            return None
        return {
            "date": entry.get("date"),
            "bedtime": entry.get("bedtime"),
            "waketime": entry.get("waketime"),
            "duration_hours": float(entry.get("duration_hours") or 0.0),
        }

    sleep = _safe(read_sleep, None)
    total_birthdays, upcoming = _birthday_data(today)
    upcoming_30 = [dict(item) for item in upcoming if item["days_left"] <= 30]

    mood_nested = {
        "today": mood["today"],
        "word": mood["word"],
        "avg_7": mood["avg_7"],
        "count_7": mood["count_7"],
        "trend": mood["trend"],
        "delta": mood["delta"],
        "entries_7": [dict(e) for e in mood["entries_7"]],
    }
    return {
        "date": today.isoformat(),
        "mood": mood_nested,
        "mood_today": mood["today"],
        "mood_word": mood["word"],
        "mood_avg_7": mood["avg_7"],
        "mood_count_7": mood["count_7"],
        "mood_trend": mood["trend"],
        "habits": habits,
        "water": water,
        "sleep": sleep,
        "birthdays": {"total": total_birthdays, "upcoming_30": [dict(x) for x in upcoming_30]},
        "birthdays_total": total_birthdays,
        "birthdays_upcoming_30": [dict(x) for x in upcoming_30],
        "birthdays_upcoming": [dict(x) for x in upcoming_30],
    }


# --------------------------------------------------------------- контекст
def memory_context(*, now=None, cfg=None) -> str:
    """Краткий (≤~700 знаков) блок памяти для системного промпта.

    Содержит настроение (сегодня/среднее за 7 дней/динамику), привычки (до 4:
    ✓/не отмечено, серия), одной строкой сон/воду и ближайший день рождения.
    Если данных нет — пустая строка. Только факты из записей, без осуждения.
    """
    try:
        snap = care_snapshot(now=now, cfg=cfg)
    except Exception:  # noqa: BLE001
        return ""
    lines: list[str] = []
    mood = snap.get("mood") or {}
    today = mood.get("today")
    avg = mood.get("avg_7")
    count = mood.get("count_7") or 0
    trend = mood.get("trend")
    if today is not None or avg is not None:
        parts: list[str] = []
        if today is not None:
            word = _one_line(mood.get("word")) or _value_label(today)
            parts.append(f"сегодня {today} из 10 — {word}")
        if avg is not None:
            parts.append(f"за 7 дней в среднем {float(avg):.1f} (записей {int(count)})")
        if trend == "up":
            parts.append("динамика — вверх")
        elif trend == "down":
            parts.append("динамика — вниз")
        elif trend == "same":
            parts.append("динамика — ровная")
        lines.append("Настроение (по записям): " + "; ".join(parts) + ".")

    habits = snap.get("habits") or []
    if habits:
        bits: list[str] = []
        for habit in habits[:4]:
            name = _shorten(habit.get("name"), 40)
            streak = int(habit.get("streak") or 0)
            if habit.get("done_today"):
                bits.append(f"✓ {name} — серия {streak}")
            else:
                bits.append(f"не отмечено: {name} — серия {streak}")
        tail = f"; и ещё {len(habits) - 4}" if len(habits) > 4 else ""
        lines.append("Привычки (ты отмечал(а) по записям): " + "; ".join(bits) + tail + ".")

    extras: list[str] = []
    sleep = snap.get("sleep")
    if isinstance(sleep, dict) and sleep.get("duration_hours") is not None:
        try:
            hours = float(sleep["duration_hours"])
            duration = _sleep_duration_text(hours)
            bed = _display_time_value(sleep.get("bedtime"))
            wake = _display_time_value(sleep.get("waketime"))
            extras.append(f"сон — {duration} ({bed}–{wake})")
        except Exception:  # noqa: BLE001
            pass
    water = snap.get("water")
    if isinstance(water, dict) and int(water.get("ml") or 0) > 0:
        extras.append(
            f"вода — {_glasses_phrase(water.get('glasses'))} из {int(water.get('goal_glasses') or 8)} "
            f"({int(water.get('ml') or 0)} мл)"
        )
    if extras:
        lines.append("Сегодня: " + "; ".join(extras) + ".")

    upcoming = snap.get("birthdays_upcoming_30") or []
    if upcoming:
        nearest = upcoming[0]
        lines.append(
            f"Скоро день рождения: {_shorten(nearest.get('name'), 40)} — {_birthday_when(nearest)}."
        )
    if not lines:
        return ""
    text = "Память о тебе (по записям, без домыслов):\n" + "\n".join(lines)
    return _clamp(text, 700)


def _sleep_duration_text(hours: float) -> str:
    formatter = getattr(wellbeing_mod, "duration_text", None)
    if callable(formatter):
        try:
            text = formatter(hours)
            if isinstance(text, str) and text:
                return text
        except Exception:  # noqa: BLE001
            pass
    total = int(round(float(hours) * 60))
    h, m = divmod(total, 60)
    if h and m:
        return f"{h} ч {m} мин"
    if h:
        return f"{h} ч"
    return f"{m} мин"


def _display_time_value(value: Any) -> str:
    text = str(value or "").strip()
    if re.fullmatch(r"\d{1,2}:\d{2}", text):
        hour, minute = text.split(":")
        return f"{int(hour)}:{minute}"
    return text


def build_agent_context(user_text: str = "", *, now=None, cfg=None) -> str:
    """Склеить memory_context и tone_guidance в блок для системного промпта."""
    try:
        memory_part = memory_context(now=now, cfg=cfg)
    except Exception:  # noqa: BLE001
        memory_part = ""
    tone_part = ""
    if isinstance(user_text, str) and user_text.strip():
        try:
            tone_part = tone_guidance(user_text, now=now, cfg=cfg)
        except Exception:  # noqa: BLE001
            tone_part = ""
    parts = [part.strip() for part in (memory_part, tone_part) if isinstance(part, str) and part.strip()]
    if not parts:
        return ""
    # Не дублируем один и тот же текст, если он вдруг совпал.
    unique: list[str] = []
    for part in parts:
        if part not in unique:
            unique.append(part)
    return "\n\n".join(unique)


# ---------------------------------------------------------------- память-ответ
def _is_sensitive(text: Any) -> bool:
    low = str(text or "").casefold().replace("ё", "е")
    return any(marker in low for marker in _SECRET_MARKERS)


def _safe_facts(limit: int = 6) -> list[tuple[str, str]]:
    def read() -> list[Any]:
        return memory_mod.load_facts() or []

    facts = _safe(read, [])
    if not isinstance(facts, list):
        return []
    out: list[tuple[str, str]] = []
    for item in facts:
        if not isinstance(item, dict):
            continue
        key = _one_line(item.get("key"))
        value = _one_line(item.get("value", ""))
        if not key and not value:
            continue
        if _is_sensitive(key) or _is_sensitive(value):
            continue
        key_text = _shorten(key, 60)
        value_text = _shorten(value, 120)
        if not key_text:
            continue
        out.append((key_text, value_text))
        if len(out) >= limit:
            break
    return out


_MEMORY_PREAMBLE = "Пока я мало о тебе знаю…"
_MEMORY_SUGGESTION = (
    "Расскажи что-нибудь о себе: скажи «запомни, что…», отметь настроение или "
    "заведи привычку — и я буду помнить это бережно."
)


def memory_summary(*, now=None, cfg=None) -> str:
    """Человеческий ответ на «что ты обо мне помнишь?» / «как я сегодня?».

    Безопасные факты (до 6, значения ≤120 знаков, секретные ключи/значения
    скрываются), дни рождения, настроение, привычки, вода и сон. При нехватке
    данных честно говорит «Пока я мало о тебе знаю…» и предлагает запомнить.
    ≤~1000 знаков; путей и секретов не раскрывает.
    """
    try:
        snap = care_snapshot(now=now, cfg=cfg)
        today = date.fromisoformat(str(snap.get("date")))
    except Exception:  # noqa: BLE001
        snap = {}
        today = _as_datetime(now).date()

    lines: list[str] = []
    facts = _safe_facts()
    has_any = False
    if facts:
        lines.append("Вот что я помню о тебе:")
        for key, value in facts:
            lines.append(f"• {key}: {value}" if value else f"• {key}")
        has_any = True
    else:
        lines.append(_MEMORY_PREAMBLE)

    total_birthdays, upcoming_all = _birthday_data(today)
    if total_birthdays > 0:
        nearest = upcoming_all[0] if upcoming_all else None
        if nearest is not None:
            lines.append(
                f"Дни рождения: всего {total_birthdays}; ближайший — "
                f"{_shorten(nearest['name'], 40)}, {_birthday_when(nearest)}."
            )
        else:
            lines.append(f"Дни рождения: всего {total_birthdays}.")
        has_any = True

    mood = snap.get("mood") or {}
    today_mood = mood.get("today")
    avg_mood = mood.get("avg_7")
    mood_count = int(mood.get("count_7") or 0)
    if today_mood is not None or avg_mood is not None:
        parts: list[str] = []
        if today_mood is not None:
            word = _one_line(mood.get("word")) or _value_label(today_mood)
            parts.append(f"сегодня {today_mood} из 10 ({word})")
        elif mood_count > 0:
            parts.append("сегодня ещё не отмечено")
        if avg_mood is not None:
            parts.append(f"за 7 дней в среднем {float(avg_mood):.1f} (записей {mood_count})")
        if parts:
            lines.append("Настроение: " + ", ".join(parts) + ".")
            has_any = True

    habits = snap.get("habits") or []
    if habits:
        bits: list[str] = []
        for habit in habits[:4]:
            name = _shorten(habit.get("name"), 40)
            streak = int(habit.get("streak") or 0)
            if habit.get("done_today"):
                bits.append(f"✓ {name} (серия {streak})")
            else:
                bits.append(f"не отмечено: {name} (серия {streak})")
        tail = f"; и ещё {len(habits) - 4}" if len(habits) > 4 else ""
        lines.append("Привычки сегодня: " + "; ".join(bits) + tail + ".")
        has_any = True

    water = snap.get("water")
    if isinstance(water, dict) and int(water.get("ml") or 0) > 0:
        lines.append(
            f"Вода: {_glasses_phrase(water.get('glasses'))} из {int(water.get('goal_glasses') or 8)} "
            f"({int(water.get('ml') or 0)} мл)."
        )
        has_any = True

    sleep = snap.get("sleep")
    if isinstance(sleep, dict) and sleep.get("duration_hours") is not None:
        try:
            hours = float(sleep["duration_hours"])
            lines.append(
                f"Сон: {_sleep_duration_text(hours)} "
                f"({_display_time_value(sleep.get('bedtime'))}–{_display_time_value(sleep.get('waketime'))})."
            )
            has_any = True
        except Exception:  # noqa: BLE001
            pass

    if not facts:
        lines.append(_MEMORY_SUGGESTION)
    if not has_any and facts:
        # Факты есть, но всё остальное пусто — это нормально; ничего не выдумываем.
        pass
    return _clamp("\n".join(lines), 1000)


# ---------------------------------------------------------------- thanks
def thanks_reply(rng: random.Random | None = None) -> str:
    """Один из тёплых коротких ответов на «спасибо» (≤120 знаков, без эмодзи)."""
    picker = rng if rng is not None and hasattr(rng, "choice") else RNG
    try:
        reply = picker.choice(THANKS_REPLIES)
        if isinstance(reply, str) and reply.strip():
            return reply
    except Exception:  # noqa: BLE001
        pass
    return THANKS_REPLIES[0]


# ---------------------------------------------------------------- handle
def _is_memory_question(cmd: str) -> bool:
    if cmd in _MEMORY_QUESTION_EXACT:
        return True
    if cmd.startswith(_MEMORY_PREFIXES):
        return any(key in cmd for key in _MEMORY_KEYS)
    return False


def _has_task(cmd: str) -> bool:
    tokens = cmd.split()
    for tok in tokens:
        if tok in _TASK_EXACT:
            return True
        if tok.startswith(_TASK_STEMS):
            return True
    return False


def _is_question(raw_low: str, cmd: str) -> bool:
    if "?" in raw_low:
        return True
    return bool(_QUESTION_RE.search(cmd))


def handle(text: str, *, now=None, cfg=None) -> str | None:
    """Тёплые локальные ответы: вопросы о памяти, явная усталость, игра.

    «Спасибо» здесь не обрабатывается (см. :func:`thanks_reply` — его зовёт
    fastpath). Задачи, вопросы-задачи, отрицания, «мне грустно»/«тревожно» и
    чужие фразы возвращают ``None`` — ими занимается агент с ``tone_guidance``.
    """
    try:
        if not isinstance(text, str) or not text.strip():
            return None
        raw_low = text.casefold().replace("ё", "е")
        cmd = _norm_text(raw_low)

        if _is_memory_question(cmd):
            return memory_summary(now=now, cfg=cfg)

        info = assess_tone(text, now=now, cfg=cfg)
        tone = info.get("tone")
        if tone not in {"tired", "playful"}:
            return None
        if _has_task(cmd):
            return None
        if tone == "tired":
            if _is_question(raw_low, cmd):
                return None
            if info.get("is_night"):
                return TIRED_REPLY_NIGHT
            signals = info.get("signals") or []
            if "хочу спать" in signals or "не выспался" in signals:
                return TIRED_REPLY_SLEEP
            return TIRED_REPLY_DAY
        return PLAYFUL_REPLY
    except Exception as exc:  # noqa: BLE001 — handle никогда не бросает наружу
        log.debug("companion handle failed: %s", type(exc).__name__)
        return None


__all__ = [
    "RNG", "THANKS_REPLIES", "TIRED_REPLY_DAY", "TIRED_REPLY_SLEEP",
    "TIRED_REPLY_NIGHT", "PLAYFUL_REPLY", "assess_tone", "tone_guidance",
    "care_snapshot", "memory_context", "build_agent_context", "memory_summary",
    "thanks_reply", "handle",
]
