"""Мия 3.3: быстрые локальные «руки» без LLM и мыши.

Команды: свернуть/развернуть/восстановить активное окно, свернуть все окна
(«покажи рабочий стол») и вернуть их, сохранить скриншот в файл, скопировать
текст в буфер обмена.  Текст пользователя не логируется; ``handle`` никогда
не бросает исключений наружу и возвращает ``None`` для чужих фраз.

Публичный API:
    handle(text: str, *, now=None, cfg=None) -> str | None

Все действия с окнами, скриншотом и буфером проверяют
``cfg.desktop_enabled`` (по умолчанию включено): если пользователь выключил
прямое управление компьютером, руки честно отвечают
«Прямое управление компьютером выключено в настройках.».
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from . import tools
from app.desktop import chores

__all__ = ["handle", "DISABLED_MESSAGE"]

DISABLED_MESSAGE = "Прямое управление компьютером выключено в настройках."
SCREENSHOT_FAIL_MESSAGE = "Не получилось сделать скриншот — проверь доступ к папке."
CLIPBOARD_FAIL_MESSAGE = "Не получилось скопировать в буфер обмена — попробуйте ещё раз."
CLIPBOARD_EMPTY_MESSAGE = "Что скопировать в буфер?"

# ---------------------------------------------------------------------------
# Нормализация и распознавание
# ---------------------------------------------------------------------------

_POLITE_RE = re.compile(
    r"(?:\s*,?\s*)(?:пожалуйста|будь\s+добр(?:а)?|будьте\s+добры|please)(?:\s*,?\s*)",
    re.IGNORECASE,
)


def _norm_clean(raw: str) -> str:
    """Нижний регистр, ё→е, без «Мия,» и вежливостей; пунктуация по краям."""
    text = raw.strip().lower().replace("ё", "е")
    text = re.sub(r"^(?:мия|мия\s*3(?:\.\d+)?)[\s,!:\-—]+", "", text)
    text = _POLITE_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = text.strip(" ?!.,;:—–-\"'«»")
    return text


# Порядок важен: «все окна» проверяем раньше одиночного «окно».
_WINDOW_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("minimize_all", re.compile(
        r"^(?:сверни|сверните|скрой|скройте|минимизируй|минимизируйте)\s+все\s+окна$")),
    ("minimize_all", re.compile(r"^(?:покажи|покажите)\s+рабочий\s+стол$")),
    ("restore_all", re.compile(r"^(?:восстанови|восстановите|верни|верните)\s+(?:все\s+)?окна$")),
    ("minimize", re.compile(
        r"^(?:сверни|сверните|минимизируй|минимизируйте|сожми|сожмите)"
        r"(?:\s+(?:это|активное|текущее))?\s+окно$")),
    ("maximize", re.compile(
        r"^(?:разверни|разверните|раскрой|раскройте|максимизируй|максимизируйте)"
        r"(?:\s+(?:это|активное|текущее))?\s+окно(?:\s+на\s+весь\s+экран)?$")),
    ("maximize", re.compile(
        r"^(?:разверни|разверните|раскрой|раскройте)\s+на\s+весь\s+экран$")),
    ("restore", re.compile(
        r"^(?:восстанови|восстановите|верни|верните)"
        r"(?:\s+(?:это|активное|текущее|свернутое))?\s+окно$")),
    ("restore", re.compile(
        r"^(?:разверни|разверните|восстанови|восстановите|верни|верните)\s+свернутое\s+окно$")),
)

_SCREENSHOT_RE = re.compile(
    r"^(?:(?:сделай|сделайте|сохрани|сохраните|сними|снимите)\s+)?"
    r"(?:скриншот|снимок)(?:\s+экрана)?$"
)

_CLIPBOARD_BUF_RE = re.compile(
    r"^(?:мия[\s,!:\-—]+)?(?:скопируй|скопируйте)"
    r"(?:[\s,]+(?:пожалуйста|будь\s+добра|будьте\s+добры|please))?[\s,]+"
    r"в\s+буфер(?:\s+обмена)?(?:\s+текст)?\s*(?P<colon>:)?\s*(?P<text>.*)$",
    re.IGNORECASE | re.DOTALL,
)
_CLIPBOARD_TEXT_RE = re.compile(
    r"^(?:мия[\s,!:\-—]+)?(?:скопируй|скопируйте)"
    r"(?:[\s,]+(?:пожалуйста|будь\s+добра|будьте\s+добры|please))?[\s,]+"
    r"текст(?:\s*(?P<colon>:)\s*(?P<text>.*)|\s*)$",
    re.IGNORECASE | re.DOTALL,
)


def _desktop_enabled(cfg: Any) -> bool:
    """Флаг desktop_enabled из cfg (dataclass/объект/dict); по умолчанию True."""
    if cfg is None:
        return True
    if isinstance(cfg, dict):
        if "desktop_enabled" in cfg:
            return bool(cfg["desktop_enabled"])
        nested = cfg.get("desktop")
        if isinstance(nested, dict) and "enabled" in nested:
            return bool(nested["enabled"])
        return True
    if hasattr(cfg, "desktop_enabled"):
        return bool(getattr(cfg, "desktop_enabled"))
    nested = getattr(cfg, "desktop", None)
    if nested is not None and hasattr(nested, "enabled"):
        return bool(getattr(nested, "enabled"))
    return True


def _is_chore_error(exc: Exception) -> bool:
    error_type = getattr(chores, "ChoreError", None)
    if isinstance(error_type, type) and isinstance(exc, error_type):
        return True
    return False


def _chore_error_type() -> type[BaseException]:
    error_type = getattr(chores, "ChoreError", None)
    return error_type if isinstance(error_type, type) else Exception


def _title_of(info: Any) -> str:
    title = str(getattr(info, "title", "") or "").replace("\n", " ").strip()
    if not title:
        return "без названия"
    if len(title) > 80:
        return title[:77] + "…"
    return title


def _preview(text: str, limit: int = 60) -> str:
    compact = re.sub(r"\s+", " ", text).strip()
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1].rstrip() + "…"


def _clipboard_succeeded(result: Any) -> bool:
    if result is False or result is None:
        return False
    if result is True:
        return True
    text = str(result).strip()
    if not text:
        return False
    low = text.lower().replace("ё", "е")
    bad_markers = (
        "не смогла", "не удалось", "ошибка", "error", "fail", "отключен",
        "недоступ", "слишком большой", "не поняла", "exception", "traceback",
    )
    return not any(marker in low for marker in bad_markers)


# ---------------------------------------------------------------------------
# Обработчики
# ---------------------------------------------------------------------------

def _do_window_action(action: str) -> str:
    try:
        if action == "minimize_all":
            try:
                windows = chores.minimize_all_windows()
            except Exception as exc:
                if _is_chore_error(exc):
                    return str(exc)
                return "Не получилось свернуть окна — попробуйте ещё раз."
            count = len(windows or [])
            if count == 0:
                return "Не нашла окон, которые можно свернуть."
            return (f"Свернула все окна ({count}). "
                    f"Вернуть — скажи «восстанови все окна».")
        if action == "restore_all":
            try:
                windows = chores.restore_all_windows()
            except Exception as exc:
                if _is_chore_error(exc):
                    return str(exc)
                return "Не получилось восстановить окна — попробуйте ещё раз."
            count = len(windows or [])
            if count == 0:
                return "Не получилось восстановить окна — возможно, они уже закрыты."
            return f"Восстановила окна ({count})."
        if action == "minimize":
            func = chores.minimize_active
            fallback = "Не получилось свернуть окно — попробуйте ещё раз."
        elif action == "maximize":
            func = chores.maximize_active
            fallback = "Не получилось развернуть окно — попробуйте ещё раз."
        else:
            func = chores.restore_active
            fallback = "Не получилось восстановить окно — попробуйте ещё раз."
        try:
            info = func()
        except Exception as exc:
            if _is_chore_error(exc):
                return str(exc)
            return fallback
        if info is None:
            return fallback
        title = _title_of(info)
        if action == "minimize":
            return f"Свернула окно «{title}»."
        if action == "maximize":
            return f"Развернула окно «{title}» на весь экран."
        return f"Восстановила окно «{title}»."
    except Exception:  # noqa: BLE001 — handle не должен ронять вызывающий код
        return "Не получилось выполнить действие с окном — попробуйте ещё раз."


def _do_screenshot(now: Any) -> str:
    try:
        path = chores.save_screenshot(now=now)
        if not path:
            return SCREENSHOT_FAIL_MESSAGE
        return f"Скриншот сохранён: {path}."
    except Exception:  # noqa: BLE001 — любые сбои захвата/записи — мягкий ответ
        return SCREENSHOT_FAIL_MESSAGE


def _do_clipboard(match: re.Match[str]) -> str:
    groups = match.groupdict()
    payload = (groups.get("text") or "").strip()
    if not groups.get("colon") and payload in {"?", "!", "?!", "!?"}:
        payload = ""
    if not payload:
        return CLIPBOARD_EMPTY_MESSAGE
    try:
        result = tools.call("clipboard", {"action": "set", "text": payload})
    except Exception:  # noqa: BLE001
        return CLIPBOARD_FAIL_MESSAGE
    if not _clipboard_succeeded(result):
        return CLIPBOARD_FAIL_MESSAGE
    return f"Скопировала в буфер обмена: «{_preview(payload)}»."


def handle(text: str, *, now: datetime | None = None, cfg: Any = None) -> str | None:
    """Обработать фразу-«руку» или вернуть ``None``, если фраза не наша."""
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw:
        return None
    try:
        # Буфер: разбираем исходный текст, чтобы сохранить регистр и знаки.
        clip_match = _CLIPBOARD_BUF_RE.match(raw) or _CLIPBOARD_TEXT_RE.match(raw)
        if clip_match:
            if not _desktop_enabled(cfg):
                return DISABLED_MESSAGE
            if clip_match.groupdict().get("text") is None:
                # «скопируй текст» без двоеточия и текста.
                return CLIPBOARD_EMPTY_MESSAGE
            return _do_clipboard(clip_match)

        normalized = _norm_clean(raw)
        if not normalized:
            return None
        action = None
        for name, pattern in _WINDOW_PATTERNS:
            if pattern.match(normalized):
                action = name
                break
        if action is not None:
            if not _desktop_enabled(cfg):
                return DISABLED_MESSAGE
            return _do_window_action(action)
        if _SCREENSHOT_RE.match(normalized):
            if not _desktop_enabled(cfg):
                return DISABLED_MESSAGE
            return _do_screenshot(now)
        return None
    except Exception:  # noqa: BLE001 — handle никогда не бросает наружу
        return None
