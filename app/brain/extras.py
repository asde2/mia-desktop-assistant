"""Мия 3.1: единый диспетчер маленьких помощников «на каждый день».

Каждый модуль-помощник экспортирует ``handle(text, *, now=None, cfg=None)`` и
возвращает готовый ответ или ``None``, если фраза не его.  Здесь мы просто
по очереди спрашиваем помощников — так fastpath и инструмент ``extras``
получают двадцать разных умений без разрастания основного кода.
"""
from __future__ import annotations

import importlib
import logging
import threading
from typing import Any

log = logging.getLogger("extras")

# Порядок важен только при пересечении фраз; обработчики должны быть узкими.
MODULE_NAMES: tuple[str, ...] = (
    "timing", "organizer", "timefacts", "textkit", "randomizer",
    "games", "fun", "mood", "diagnostics",
    "numberkit", "coder", "personal", "deskhelp", "almanac",
    "trivia", "kitchenideas", "namegen", "mathplay",
    "creative", "wellbeing", "capsule",
    "hands", "dialog_memory", "companion", "humor",
)

FEATURE_LABELS: dict[str, str] = {
    "timing": "секундомер, помодоро-фокус, кухонные таймеры, дыхательная минутка",
    "organizer": "список покупок, пятничная разборка, план недели, экспорт в Markdown",
    "timefacts": "калькулятор дат, мировое время, праздники, погодные окна",
    "textkit": "римские цифры, азбука Морзе, транслитерация, статистика текста",
    "randomizer": "монетка, кубики, случайное число, выбор из вариантов",
    "games": "камень-ножницы-бумага и загадки",
    "fun": "шутки, цитаты, комплименты и тосты",
    "mood": "дневник настроения и недельная статистика",
    "diagnostics": "самодиагностика Мии",
    "numberkit": "числа прописью и системы счисления",
    "coder": "раскладка клавиатуры, Base64/URL, хеши, UUID и парольные фразы",
    "personal": "дни рождения, трекер воды и трекер привычек",
    "deskhelp": "матрица Эйзенхауэра, заметка из буфера и бэкап без секретов",
    "almanac": "календарь месяца, фаза луны, встреча в городах, восход/закат, погодный совет, праздники месяца",
    "trivia": "викторина, слово дня и скороговорки",
    "kitchenideas": "идеи блюд из продуктов и по приёму пищи",
    "namegen": "генератор имён для питомцев, проектов, персонажей и ников",
    "mathplay": "числовые фокусы: простота, НОД/НОК, факториал, сумма цифр, делители",
    "creative": "хокку и поздравления",
    "wellbeing": "дневник благодарности, трекер сна, разминка для глаз и шеи",
    "capsule": "капсула времени — письмо себе в будущее",
    "hands": "мелкие дела: свернуть/развернуть окно, рабочий стол, скриншот в файл, копирование в буфер",
    "companion": "память о привычках и настроении, чувство тона (шутка/усталость), тёплые ответы",
    "dialog_memory": "память о прошлых разговорах и предпочтениях: «что ты помнишь о наших разговорах?», «какие у меня предпочтения?», «забудь наши разговоры»",
    "humor": "собственное настроение Мии и её шутки: добрые, пошлые, чёрные, пошло-чёрные — по желанию и настроению; «пошути пошло/чёрно», «какое у тебя настроение?»",
}

_FOLLOWUP_PHRASES = frozenset({
    "еще", "ещё", "давай еще", "давай ещё", "еще вариант", "ещё вариант",
    "еще варианты", "ещё варианты", "другие", "другие варианты",
    "другой вариант", "покажи еще", "покажи ещё", "давай другие",
    "давай другой", "другой", "еще идеи", "ещё идеи", "еще имена",
    "ещё имена", "еще названия", "ещё названия",
})
_STATE_LOCK = threading.RLock()
_last_handler: str | None = None


def reset_state() -> None:
    """Забыть последний сработавший модуль (для тестов/нового диалога)."""
    global _last_handler
    with _STATE_LOCK:
        _last_handler = None


def _normalize_followup(text: str) -> str:
    return " ".join(text.casefold().replace("ё", "е").strip(" ?!.,;:—-").split())


def _invoke(name: str, phrase: str, now: Any, cfg: Any) -> str | None:
    try:
        module = importlib.import_module(f".{name}", __package__)
    except Exception as exc:  # noqa: BLE001
        log.debug("extras: module %s unavailable (%s)", name, type(exc).__name__)
        return None
    handler = getattr(module, "handle", None)
    if not callable(handler):
        return None
    try:
        reply = handler(phrase, now=now, cfg=cfg)
    except Exception as exc:  # noqa: BLE001
        log.debug("extras: %s failed (%s)", name, type(exc).__name__)
        return None
    return str(reply) if reply else None


def extra_handle(text: str, *, now: Any = None, cfg: Any = None) -> str | None:
    """Передать фразу помощникам; вернуть первый непустой ответ или None."""
    global _last_handler
    if not isinstance(text, str) or not text.strip():
        return None
    phrase = text.strip()
    # Короткие «ещё»/«другие варианты» неоднозначны (блюда, имена, хокку…).
    # Их получает только тот помощник, который отвечал последним: иначе
    # «ещё» после имён могло бы достаться кухне, если она тоже активна.
    followup = _normalize_followup(phrase) in {
        item.replace("ё", "е") for item in _FOLLOWUP_PHRASES
    }
    if followup:
        with _STATE_LOCK:
            last = _last_handler
        if last is not None:
            reply = _invoke(last, phrase, now, cfg)
            return reply
        return None
    for name in MODULE_NAMES:
        reply = _invoke(name, phrase, now, cfg)
        if reply:
            with _STATE_LOCK:
                _last_handler = name
            return reply
    return None


def available_features() -> list[str]:
    """Краткий список возможностей для справки/промпта."""
    return [f"{name}: {FEATURE_LABELS.get(name, name)}" for name in MODULE_NAMES]


# Псевдоним для единообразия с модулями-помощниками.
handle = extra_handle

__all__ = [
    "MODULE_NAMES", "FEATURE_LABELS", "extra_handle", "handle",
    "available_features", "reset_state",
]
