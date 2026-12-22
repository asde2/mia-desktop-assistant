"""Отправка сообщений в мессенджеры через GUI (окно + клавиатура + буфер обмена).

Пакет не запускает внешние процессы и оболочки: все действия выполняются через
``app.desktop`` (Win32 SendInput). Функции desktop импортированы в пространство
имён этого модуля, поэтому тесты могут подменять
``app.chat.sender.list_windows``, ``focus_window``, ``foreground_window``,
``hotkey``, ``press_key``, ``type_text``, ``click``, ``wait``,
``virtual_screen_rect``, а также ``os.startfile`` и ``webbrowser.open``.

Текст сообщения и контакт никогда не пишутся в лог и не возвращаются:
логируются только длины.
"""
from __future__ import annotations

from collections.abc import Mapping
import logging
import math
import os
import re
from typing import Any

import webbrowser

from .errors import ChatError
from .profiles import ChatProfile, SUPPORTED_SERVICES, get_profile

log = logging.getLogger(__name__)

#: Максимальная длина сообщения (символов).
MAX_MESSAGE_LENGTH = 4096
#: Максимальная длина имени контакта (символов).
MAX_CONTACT_LENGTH = 120

_DESKTOP_IMPORT_ERROR: BaseException | None = None
try:  # app.desktop пишется параллельно; без него модуль остаётся импортируемым.
    from ..desktop import (
        click,
        focus_window,
        foreground_window,
        hotkey,
        list_windows,
        press_key,
        type_text,
        virtual_screen_rect,
        wait,
    )
except ImportError as exc:  # pragma: no cover - зависит от наличия app.desktop
    _DESKTOP_IMPORT_ERROR = exc

    def _desktop_unavailable(name: str) -> Any:
        def _stub(*args: Any, **kwargs: Any) -> Any:
            raise ChatError(
                f"Модуль app.desktop недоступен ({_DESKTOP_IMPORT_ERROR}) — "
                f"действие «{name}» невозможно."
            )

        _stub.__name__ = name
        return _stub

    click = _desktop_unavailable("click")
    focus_window = _desktop_unavailable("focus_window")
    foreground_window = _desktop_unavailable("foreground_window")
    hotkey = _desktop_unavailable("hotkey")
    list_windows = _desktop_unavailable("list_windows")
    press_key = _desktop_unavailable("press_key")
    type_text = _desktop_unavailable("type_text")
    virtual_screen_rect = _desktop_unavailable("virtual_screen_rect")
    wait = _desktop_unavailable("wait")


# --------------------------------------------------------------------------- #
# Валидация входа
# --------------------------------------------------------------------------- #
def _validate_message(message: Any) -> str:
    if not isinstance(message, str):
        raise ChatError("Сообщение должно быть строкой.")
    if not message.strip():
        raise ChatError("Пустое сообщение — отправлять нечего.")
    if len(message) > MAX_MESSAGE_LENGTH:
        raise ChatError(
            f"Сообщение слишком длинное: {len(message)} символов, "
            f"максимум {MAX_MESSAGE_LENGTH}."
        )
    return message


def _normalize_contact(contact: Any) -> str:
    if contact is None:
        return ""
    if not isinstance(contact, str):
        raise ChatError("Контакт должен быть строкой — именем чата или пользователя.")
    value = contact.strip()
    if len(value) > MAX_CONTACT_LENGTH:
        raise ChatError(
            f"Контакт слишком длинный: {len(value)} символов, "
            f"максимум {MAX_CONTACT_LENGTH}."
        )
    return value


def _normalize_timeout(timeout: Any) -> float:
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise ChatError("timeout должен быть числом секунд.")
    value = float(timeout)
    if not math.isfinite(value) or value < 0:
        raise ChatError("timeout должен быть неотрицательным числом секунд.")
    return value


# --------------------------------------------------------------------------- #
# Обёртки над app.desktop: любая ошибка Win32 превращается в ChatError
# --------------------------------------------------------------------------- #
def _call(what: str, function: Any, *args: Any, **kwargs: Any) -> Any:
    try:
        return function(*args, **kwargs)
    except ChatError:
        raise
    except Exception as exc:  # noqa: BLE001 - причина должна дойти до пользователя
        raise ChatError(f"Не удалось {what}: {exc}") from exc


def _wait(seconds: float) -> None:
    if seconds and seconds > 0:
        _call("выдержать паузу", wait, float(seconds))


def _hotkey(keys: Any, what: str) -> None:
    value = list(keys) if isinstance(keys, tuple) else keys
    _call(f"нажать горячие клавиши ({what})", hotkey, value)


def _press_key(key: str, what: str) -> None:
    _call(f"нажать клавишу «{key}» ({what})", press_key, key)


def _type_text(text: str, method: str, what: str) -> None:
    # ВАЖНО: text не попадает ни в исключение, ни в лог.
    _call(what, type_text, text, method=method)


def _current_foreground(stage: str) -> Any:
    try:
        return foreground_window()
    except ChatError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ChatError(f"Не удалось определить активное окно ({stage}): {exc}") from exc


# --------------------------------------------------------------------------- #
# Поиск окна
# --------------------------------------------------------------------------- #
def _process_key(name: Any) -> str:
    """Нормализовать имя процесса: «C:\\\\...\\\\Telegram.EXE» -> «telegram»."""
    value = str(name or "").strip().casefold().replace("\\", "/")
    value = value.rsplit("/", 1)[-1]
    if value.endswith(".exe"):
        value = value[:-4]
    return value


def _title_has_hint(title: Any, hints: Any) -> bool:
    text = str(title or "").casefold()
    if not text:
        return False
    for raw in hints or ():
        needle = str(raw or "").strip().casefold()
        if not needle:
            continue
        if len(needle) <= 3 and needle.isalnum():
            # Короткие подсказки («vk», «вк», «тг») ищем только как отдельное
            # слово, чтобы «Ставка на спорт» не считалась окном VK.
            if re.search(rf"(?<![\w]){re.escape(needle)}(?![\w])", text):
                return True
        elif needle in text:
            return True
    return False


def _window_matches(profile: ChatProfile, window: Any) -> tuple[bool, bool]:
    """Вернуть (подходит ли окно, совпало ли имя процесса)."""
    process = _process_key(getattr(window, "process_name", ""))
    process_match = bool(process) and any(
        process == _process_key(name) for name in profile.process_names
    )
    title_match = _title_has_hint(getattr(window, "title", ""), profile.title_hints)
    return (process_match or title_match), process_match


def _candidate_windows(profile: ChatProfile) -> list[Any]:
    """Подходящие окна в порядке предпочтения (своё окно по PID исключено)."""
    own_pid = os.getpid()
    raw = _call("получить список окон", list_windows)
    windows = list(raw or [])
    candidates: list[tuple[int, int, Any]] = []
    for index, window in enumerate(windows):
        pid = getattr(window, "process_id", None)
        if pid is not None and pid == own_pid:
            # Собственное окно приложения (чат Мии, настройки и т.п.) — никогда
            # не цель: иначе ассистент мог бы напечатать сообщение сам себе.
            continue
        matched, process_match = _window_matches(profile, window)
        if matched:
            candidates.append((0 if process_match else 1, index, window))
    # Сначала окна с совпавшим процессом, внутри группы — в z-порядке
    # (list_windows возвращает окна сверху вниз, то есть активное — первым).
    candidates.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in candidates]


def _poll_window(profile: ChatProfile, remaining: float) -> Any | None:
    poll = max(float(profile.delays.get("poll", 0.25)), 0.01)
    while True:
        candidates = _candidate_windows(profile)
        if candidates:
            return candidates[0]
        if remaining <= 0:
            return None
        step = min(poll, remaining)
        _wait(step)
        remaining -= step


def _launch_profile(profile: ChatProfile) -> None:
    """Запустить мессенджер: протокол через os.startfile, иначе веб-версию."""
    problems: list[str] = []
    launch = (profile.launch or "").strip()
    if launch:
        starter = getattr(os, "startfile", None)
        if starter is None:
            problems.append("os.startfile недоступен в этой ОС")
        else:
            try:
                starter(launch)
                log.info("chat: %s запущен через os.startfile", profile.key)
                return
            except Exception as exc:  # noqa: BLE001 - пробуем веб-версию
                problems.append(f"os.startfile: {exc}")
    web_url = (profile.web_url or "").strip()
    if web_url:
        try:
            opened = webbrowser.open(web_url)
            if opened is False:
                problems.append("браузер не принял URL")
            else:
                log.info("chat: %s открывается в браузере", profile.key)
                return
        except Exception as exc:  # noqa: BLE001
            problems.append(f"webbrowser.open: {exc}")
    reason = "; ".join(problems) or "в профиле не заданы launch и web_url"
    raise ChatError(
        f"Не удалось запустить «{profile.title}»: {reason}. "
        "Откройте мессенджер вручную и повторите."
    )


def _find_or_launch(profile: ChatProfile, timeout: float) -> Any | None:
    candidates = _candidate_windows(profile)
    if candidates:
        return candidates[0]

    _launch_profile(profile)
    remaining = timeout
    launch_delay = float(profile.delays.get("launch", 0.0))
    if remaining > 0 and launch_delay > 0:
        step = min(launch_delay, remaining)
        _wait(step)
        remaining -= step
    return _poll_window(profile, remaining)


# --------------------------------------------------------------------------- #
# Фокус, клики, защита от отправки не туда
# --------------------------------------------------------------------------- #
def _reject_own_window(window: Any, what: str = "Окно назначения") -> None:
    pid = getattr(window, "process_id", None)
    if pid is not None and pid == os.getpid():
        raise ChatError(
            f"{what} принадлежит самой Мие (собственное окно приложения) — "
            "отправка отменена, чтобы не писать себе."
        )


def _ensure_target_active(target: Any, stage: str) -> None:
    """Убедиться, что целевое окно всё ещё на переднем плане и это не наше окно."""
    foreground = _current_foreground(stage)
    if foreground is None:
        raise ChatError(
            f"Не удалось определить активное окно ({stage}) — сообщение не отправлено."
        )
    _reject_own_window(foreground, "Активное окно")
    if getattr(foreground, "hwnd", None) != getattr(target, "hwnd", None):
        raise ChatError(
            f"Фокус перехватило другое окно ({stage}) — сообщение не отправлено. "
            "Откройте нужный чат и повторите."
        )


def _focus_target(profile: ChatProfile, target: Any) -> Any:
    _reject_own_window(target)
    try:
        focused = focus_window(getattr(target, "hwnd", None))
    except ChatError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ChatError(
            f"Не удалось сфокусировать окно «{profile.title}»: {exc}"
        ) from exc
    # focus_window обязан вернуть WindowInfo; если он вернул обновлённые
    # координаты (окно восстановили из свёрнутого) — используем их.
    if (
        focused is not None
        and hasattr(focused, "rect")
        and getattr(focused, "hwnd", None) == getattr(target, "hwnd", None)
    ):
        target = focused
    _wait(float(profile.delays.get("focus", 0.0)))
    _ensure_target_active(target, "после переключения окна")
    return target


def _click_ratio(target: Any, ratio: Any, profile: ChatProfile, what: str) -> None:
    """Кликнуть по точке внутри окна, прижатой к видимой области виртуального экрана.

    Окно может выходить за границы экрана (например, нижняя часть окна под
    панелью задач или за нижним краем монитора). Тогда точка по доле окна может
    оказаться вне виртуального экрана — desktop.click такую точку отвергает.
    Поэтому берём пересечение прямоугольника окна с виртуальным экраном и
    прижимаем к нему желаемую точку. Если пересечение пустое (окно целиком вне
    экрана) — понятная ошибка ChatError, клик не выполняется.
    """
    rect = getattr(target, "rect", None)
    try:
        left, top, right, bottom = rect
        left, top, right, bottom = float(left), float(top), float(right), float(bottom)
    except Exception as exc:  # noqa: BLE001
        raise ChatError(
            f"Не удалось определить положение окна «{profile.title}» для {what}."
        ) from exc
    width = right - left
    height = bottom - top
    if not (math.isfinite(width) and math.isfinite(height)) or width <= 0 or height <= 0:
        raise ChatError(
            f"Окно «{profile.title}» свёрнуто или имеет нулевой размер — "
            f"нельзя кликнуть для {what}."
        )

    # Видимая область: виртуальный экран (объединение всех мониторов).
    screen = _call("определить видимую область экрана", virtual_screen_rect)
    try:
        screen_left, screen_top, screen_width, screen_height = (
            float(value) for value in screen
        )
    except Exception as exc:  # noqa: BLE001
        raise ChatError(
            f"Не удалось определить видимую область экрана для {what}."
        ) from exc
    if (
        not all(
            math.isfinite(value)
            for value in (screen_left, screen_top, screen_width, screen_height)
        )
        or screen_width <= 0
        or screen_height <= 0
    ):
        raise ChatError(
            f"Не удалось определить видимую область экрана для {what} "
            f"(получено {screen!r})."
        )

    # desktop.click принимает целые координаты в диапазоне
    # left..left+width-1, top..top+height-1. Строим допустимый диапазон как
    # пересечение пиксельного прямоугольника окна и виртуального экрана.
    x_low = max(int(math.ceil(left)), int(math.ceil(screen_left)))
    y_low = max(int(math.ceil(top)), int(math.ceil(screen_top)))
    x_high = min(
        int(math.floor(right)) - 1,
        int(math.floor(screen_left + screen_width)) - 1,
    )
    y_high = min(
        int(math.floor(bottom)) - 1,
        int(math.floor(screen_top + screen_height)) - 1,
    )
    if x_high < x_low or y_high < y_low:
        raise ChatError(
            f"Окно «{profile.title}» полностью вне видимой области экрана — "
            f"нельзя кликнуть для {what}. Верните окно на экран и повторите."
        )

    desired_x = int(round(left + width * float(ratio[0])))
    desired_y = int(round(top + height * float(ratio[1])))
    x = min(max(desired_x, x_low), x_high)
    y = min(max(desired_y, y_low), y_high)
    _call(f"кликнуть по окну для {what}", click, x, y)
    if (x, y) != (desired_x, desired_y):
        log.debug(
            "chat: клик для «%s» в (%d, %d) прижат к видимой области экрана "
            "(было (%d, %d))", what, x, y, desired_x, desired_y,
        )
    else:
        log.debug("chat: клик для «%s» в (%d, %d)", what, x, y)


def _focus_search(profile: ChatProfile, target: Any) -> None:
    if profile.search_hotkey:
        _hotkey(profile.search_hotkey, "поиск контакта")
    elif profile.search_ratio is not None:
        _click_ratio(target, profile.search_ratio, profile, "фокуса поля поиска")
    else:
        raise ChatError(
            f"Для «{profile.title}» не настроен способ открыть поиск контакта "
            "(search_hotkey или search_ratio). Укажите его в overrides/chat_profiles."
        )
    _wait(float(profile.delays.get("search_open", 0.0)))


def _focus_input(profile: ChatProfile, target: Any) -> bool:
    if profile.input_hotkey:
        _hotkey(profile.input_hotkey, "фокус поля ввода")
    elif profile.input_ratio is not None:
        _click_ratio(target, profile.input_ratio, profile, "фокуса поля ввода")
    else:
        return False
    _wait(float(profile.delays.get("input", 0.0)))
    return True


# --------------------------------------------------------------------------- #
# Публичный API
# --------------------------------------------------------------------------- #
def send_message(
    service: str,
    message: str,
    contact: str = "",
    *,
    overrides: Mapping[str, Any] | None = None,
    timeout: float = 12.0,
) -> str:
    """Отправить ``message`` в мессенджер ``service`` (или в активное окно).

    ``contact`` — имя чата/пользователя для поиска; для ``service="active"``
    игнорируется. ``overrides`` переопределяет поля профиля (см.
    :mod:`app.chat.profiles`). ``timeout`` — сколько секунд ждать появления окна
    после запуска.

    Возвращает короткую русскую строку успеха без текста сообщения.
    При любой проблеме поднимает :class:`ChatError`.
    """
    profile = get_profile(service, overrides=overrides)
    text = _validate_message(message)
    seconds = _normalize_timeout(timeout)
    is_active = profile.key == "active"
    contact_value = "" if is_active else _normalize_contact(contact)

    log.info(
        "chat: отправка через %s, сообщение=%d символов, контакт=%d символов",
        profile.key, len(text), len(contact_value),
    )

    if is_active:
        # Пользователь уже открыл нужный чат: берём активное окно как есть,
        # контакт не ищем, focus_window не вызываем.
        target = _current_foreground("получить активное окно")
        if target is None:
            raise ChatError("Нет активного окна — откройте нужный чат и повторите.")
        _reject_own_window(target, "Активное окно")
    else:
        target = _find_or_launch(profile, seconds)
        if target is None:
            raise ChatError(
                f"Окно «{profile.title}» не найдено за {seconds:g} с. "
                "Откройте мессенджер вручную (или проверьте process_names/"
                "title_hints профиля) и повторите."
            )
        _reject_own_window(target)
        target = _focus_target(profile, target)

    if contact_value:
        _ensure_target_active(target, "перед открытием поиска")
        _focus_search(profile, target)
        _ensure_target_active(target, "перед вводом контакта")
        _type_text(contact_value, "auto", "ввести имя контакта в поиск")
        _wait(float(profile.delays.get("search", 0.0)))
        _ensure_target_active(target, "перед выбором чата")
        for key in profile.select_keys:
            _press_key(key, "выбор чата")
        _wait(float(profile.delays.get("select", 0.0)))

    _ensure_target_active(target, "перед фокусом поля ввода")
    _focus_input(profile, target)
    _ensure_target_active(target, "перед вводом сообщения")
    _type_text(text, "paste", "вставить текст сообщения в поле ввода")
    _wait(float(profile.delays.get("input", 0.0)))
    # Главная проверка безопасности: Enter нажимаем только если на переднем
    # плане всё ещё целевое окно и это не собственное окно Мии.
    _ensure_target_active(target, "перед отправкой")
    _press_key("enter", "отправка")
    _wait(float(profile.delays.get("enter", 0.0)))

    log.info(
        "chat: сообщение отправлено через %s (hwnd=%s, %d символов)",
        profile.key, getattr(target, "hwnd", "?"), len(text),
    )
    return f"Сообщение отправлено: {profile.title}."


__all__ = [
    "ChatError",
    "MAX_CONTACT_LENGTH",
    "MAX_MESSAGE_LENGTH",
    "SUPPORTED_SERVICES",
    "send_message",
]
