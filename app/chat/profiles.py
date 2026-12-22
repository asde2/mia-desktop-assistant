"""Профили мессенджеров для отправки сообщений через GUI.

Профиль описывает, как найти окно мессенджера, как открыть поиск контакта,
куда кликнуть для фокуса поля ввода и какие задержки выдержать между шагами.

Поля можно переопределить через ``overrides`` (например, из ``chat_profiles``
конфигурации). ``overrides`` может быть как словарём полей профиля, так и всей
картой ``chat_profiles`` вида ``{"telegram": {...}, "whatsapp": {...}}`` — тогда
берётся секция нужного сервиса. Допустимые ключи ``overrides``:

    title, aliases, launch, web_url, process_names, title_hints,
    search_hotkey, search_ratio, select_keys, input_hotkey, input_ratio, delays

``delays`` — словарь секунд с ключами ``launch``, ``focus``, ``search_open``,
``search``, ``select``, ``input``, ``enter``, ``poll``. Для удобства вместо
``delays`` можно передать плоские ключи ``launch_delay``, ``focus_delay``,
``search_open_delay``, ``search_delay``, ``select_delay``, ``input_delay``,
``enter_delay``, ``poll_delay``. ``search_hotkey``/``input_hotkey`` можно
отключить значением ``None``; ``search_ratio``/``input_ratio`` — тоже ``None``
(тогда клик не выполняется).
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
import math
import re
from typing import Any

from .errors import ChatError

SUPPORTED_SERVICES: tuple[str, ...] = (
    "telegram",
    "whatsapp",
    "discord",
    "vk",
    "active",
)

#: Задержки по умолчанию (секунды) для шагов отправки.
DEFAULT_DELAYS: dict[str, float] = {
    "launch": 1.5,       # после запуска приложения — дать ему время открыть окно
    "focus": 0.35,       # после переключения окна
    "search_open": 0.3,  # после открытия поиска (hotkey/клик) до ввода контакта
    "search": 1.0,       # после ввода контакта — ждём результаты поиска
    "select": 0.8,       # после выбора чата — ждём, пока он откроется
    "input": 0.25,       # после фокуса поля ввода и после вставки текста
    "enter": 0.4,        # после Enter — даём сообщению уйти
    "poll": 0.25,        # интервал опроса списка окон
}

Hotkey = str | tuple[str, ...] | None


@dataclass(frozen=True)
class ChatProfile:
    """Описание одного мессенджера (или режима «активное окно»)."""

    key: str
    title: str
    aliases: tuple[str, ...] = ()
    launch: str = ""
    web_url: str = ""
    process_names: tuple[str, ...] = ()
    title_hints: tuple[str, ...] = ()
    search_hotkey: Hotkey = None
    search_ratio: tuple[float, float] | None = None
    select_keys: tuple[str, ...] = ("enter",)
    input_hotkey: Hotkey = None
    input_ratio: tuple[float, float] | None = (0.5, 0.9)
    delays: Mapping[str, float] = field(default_factory=lambda: dict(DEFAULT_DELAYS))


TELEGRAM = ChatProfile(
    key="telegram",
    title="Telegram",
    aliases=(
        "telegram", "telegram desktop", "telegram web",
        "телеграм", "телеграмм", "телега", "тг",
    ),
    launch="tg://",
    web_url="https://web.telegram.org/",
    process_names=("Telegram.exe", "TelegramDesktop.exe"),
    title_hints=("telegram", "телеграм"),
    # Ctrl+K в Telegram Desktop открывает глобальный поиск; первый результат
    # обычно уже выбран, поэтому Enter открывает его без стрелок.
    search_hotkey="ctrl+k",
    search_ratio=None,
    select_keys=("enter",),
    input_hotkey=None,
    input_ratio=(0.5, 0.92),
)

WHATSAPP = ChatProfile(
    key="whatsapp",
    title="WhatsApp",
    aliases=(
        "whatsapp", "whatsapp desktop", "whatsapp web", "whats app",
        "ватсап", "вотсап", "вацап", "ватсапп", "вотсапп",
    ),
    launch="whatsapp://",
    web_url="https://web.whatsapp.com/",
    process_names=("WhatsApp.exe", "WhatsAppDesktop.exe", "WhatsAppBeta.exe"),
    title_hints=("whatsapp", "ватсап"),
    # Надёжной горячей клавиши поиска чата в WhatsApp нет — кликаем по полю
    # поиска в левой панели (доля окна, настраивается через overrides).
    search_hotkey=None,
    search_ratio=(0.15, 0.08),
    select_keys=("down", "enter"),
    input_hotkey=None,
    input_ratio=(0.6, 0.92),
)

DISCORD = ChatProfile(
    key="discord",
    title="Discord",
    aliases=("discord", "discord desktop", "discord web", "дискорд"),
    launch="discord://",
    web_url="https://discord.com/app",
    process_names=(
        "Discord.exe", "DiscordPTB.exe", "DiscordCanary.exe",
        "DiscordDevelopment.exe",
    ),
    title_hints=("discord", "дискорд"),
    # Ctrl+K — Quick Switcher (личные сообщения и каналы), первый результат
    # выбран по умолчанию.
    search_hotkey="ctrl+k",
    search_ratio=None,
    select_keys=("enter",),
    input_hotkey=None,
    input_ratio=(0.62, 0.94),
)

VK = ChatProfile(
    key="vk",
    title="VK",
    aliases=(
        "vk", "vkontakte", "vk messenger", "вконтакте", "вк",
        "вк мессенджер", "vk мессенджер",
    ),
    launch="vk://",
    web_url="https://vk.com/im",
    process_names=("vk.exe", "VKMessenger.exe", "VK Messenger.exe"),
    title_hints=(
        "вконтакте", "vk.com", "vk messenger", "vk мессенджер",
        "вк мессенджер", "vk", "вк",
    ),
    search_hotkey=None,
    search_ratio=(0.15, 0.08),
    select_keys=("down", "enter"),
    input_hotkey=None,
    input_ratio=(0.55, 0.92),
)

ACTIVE = ChatProfile(
    key="active",
    title="активное окно",
    aliases=(
        "active", "active chat", "current", "current chat",
        "активный чат", "текущий чат", "активное окно", "текущее окно",
    ),
    launch="",
    web_url="",
    process_names=(),
    title_hints=(),
    search_hotkey=None,
    search_ratio=None,
    select_keys=(),
    input_hotkey=None,
    input_ratio=(0.5, 0.92),
)

#: Канонические профили по ключу.
PROFILES: dict[str, ChatProfile] = {
    "telegram": TELEGRAM,
    "whatsapp": WHATSAPP,
    "discord": DISCORD,
    "vk": VK,
    "active": ACTIVE,
}

_OVERRIDABLE_FIELDS: tuple[str, ...] = (
    "title", "aliases", "launch", "web_url", "process_names", "title_hints",
    "search_hotkey", "search_ratio", "select_keys", "input_hotkey",
    "input_ratio", "delays",
)

_DELAY_ALIASES: dict[str, str] = {
    "launch_delay": "launch",
    "focus_delay": "focus",
    "search_open_delay": "search_open",
    "search_delay": "search",
    "select_delay": "select",
    "input_delay": "input",
    "enter_delay": "enter",
    "poll_delay": "poll",
}


def _alias_key(value: str) -> str:
    return " ".join(value.strip().casefold().replace("ё", "е").split())


# Индекс алиасов: нормализованная строка -> канонический ключ сервиса.
_ALIAS_INDEX: dict[str, str] = {}
for _profile in PROFILES.values():
    _ALIAS_INDEX[_alias_key(_profile.key)] = _profile.key
    _ALIAS_INDEX[_alias_key(_profile.title)] = _profile.key
    for _alias in _profile.aliases:
        _ALIAS_INDEX[_alias_key(_alias)] = _profile.key


def normalize_service(service: Any) -> str:
    """Вернуть канонический ключ сервиса по имени или русскому алиасу."""
    if not isinstance(service, str) or not service.strip():
        raise ChatError(
            "Не указан сервис для отправки сообщения. "
            "Доступны: telegram, whatsapp, discord, vk и active (активный чат)."
        )
    key = _ALIAS_INDEX.get(_alias_key(service))
    if key is None:
        raise ChatError(
            f"Сервис «{service.strip()}» не поддерживается. "
            "Доступны: telegram (телеграм), whatsapp (ватсап), discord (дискорд), "
            "vk (вконтакте) и active (активный чат)."
        )
    return key


def _select_service_overrides(key: str, overrides: Any) -> Any:
    """Принять и плоские overrides, и карту ``chat_profiles`` вида {сервис: {...}}.

    ``tools.chat`` передаёт сюда весь ``cfg.chat_profiles``. Если на верхнем
    уровне есть ключи-сервисы (telegram, ватсап, ...), берём секцию нужного
    сервиса. Если секций нет — это обычный словарь полей профиля. Смешивать
    секции сервисов и поля профиля в одном словаре нельзя.
    """
    if not isinstance(overrides, Mapping) or not overrides:
        return overrides
    sections: dict[str, Mapping[str, Any]] = {}
    plain_keys: list[Any] = []
    for raw_name, value in overrides.items():
        section_key = ""
        if isinstance(raw_name, str):
            try:
                section_key = normalize_service(raw_name)
            except ChatError:
                section_key = ""
        if section_key:
            if not isinstance(value, Mapping):
                raise ChatError(
                    f"Секция chat_profiles «{raw_name}» должна быть словарём "
                    "параметров профиля."
                )
            sections[section_key] = value
        else:
            plain_keys.append(raw_name)
    if not sections:
        return overrides
    if plain_keys:
        raise ChatError(
            "overrides: нельзя смешивать секции сервисов (chat_profiles) и поля "
            f"профиля в одном словаре (лишние ключи: {', '.join(map(str, plain_keys))})."
        )
    return sections.get(key, {})


def _as_text(value: Any, name: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ChatError(f"Параметр {name} должен быть строкой.")
    return value.strip()


def _as_text_tuple(value: Any, name: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        item = value.strip()
        return (item,) if item else ()
    if isinstance(value, (list, tuple)):
        result: list[str] = []
        for raw in value:
            if not isinstance(raw, str):
                raise ChatError(f"Параметр {name} должен быть списком строк.")
            item = raw.strip()
            if item:
                result.append(item)
        return tuple(result)
    raise ChatError(f"Параметр {name} должен быть строкой или списком строк.")


def _as_hotkey(value: Any, name: str) -> Hotkey:
    if value is None:
        return None
    if isinstance(value, str):
        item = value.strip()
        return item or None
    if isinstance(value, (list, tuple)):
        keys: list[str] = []
        for raw in value:
            if not isinstance(raw, str) or not raw.strip():
                raise ChatError(
                    f"Параметр {name} должен быть строкой или списком непустых имён клавиш."
                )
            keys.append(raw.strip())
        return tuple(keys) if keys else None
    raise ChatError(f"Параметр {name} должен быть строкой, списком клавиш или null.")


def _as_select_keys(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        # "down, enter" или "down enter" -> ("down", "enter"); "enter" -> ("enter",)
        return tuple(part for part in re.split(r"[\s,+]+", value.strip()) if part)
    if isinstance(value, (list, tuple)):
        keys: list[str] = []
        for raw in value:
            if not isinstance(raw, str) or not raw.strip():
                raise ChatError(
                    "Параметр select_keys должен быть списком непустых имён клавиш."
                )
            keys.append(raw.strip())
        return tuple(keys)
    raise ChatError(
        "Параметр select_keys должен быть списком клавиш (например, [\"down\", \"enter\"])."
    )


def _as_ratio(value: Any, name: str) -> tuple[float, float] | None:
    if value is None:
        return None
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ChatError(
            f"Параметр {name} должен быть парой чисел [x, y] — долями окна от 0 до 1."
        )
    if len(value) != 2:
        raise ChatError(
            f"Параметр {name} должен содержать ровно два числа [x, y] — доли окна от 0 до 1."
        )
    result: list[float] = []
    for raw in value:
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise ChatError(
                f"Параметр {name} должен быть парой чисел [x, y] — долями окна от 0 до 1."
            )
        number = float(raw)
        if not math.isfinite(number) or not 0.0 <= number <= 1.0:
            raise ChatError(
                f"Параметр {name}: координаты должны быть в диапазоне от 0 до 1 "
                f"(получено {raw!r})."
            )
        result.append(number)
    return (result[0], result[1])


def _as_delay(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ChatError(f"Задержка «{name}» должна быть числом секунд.")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ChatError(f"Задержка «{name}» должна быть неотрицательным числом секунд.")
    if name == "poll" and number <= 0:
        raise ChatError("Задержка «poll» должна быть больше нуля — иначе ожидание окна зациклится.")
    return number


def _merge_delays(base: Mapping[str, float], value: Any) -> dict[str, float]:
    if value is None:
        return dict(base)
    if not isinstance(value, Mapping):
        raise ChatError(
            "Параметр delays должен быть словарём задержек в секундах "
            f"({', '.join(DEFAULT_DELAYS)})."
        )
    result = dict(base)
    for raw_name, raw_value in value.items():
        if not isinstance(raw_name, str):
            raise ChatError("Ключи словаря delays должны быть строками.")
        name = _DELAY_ALIASES.get(raw_name.strip(), raw_name.strip())
        if name not in DEFAULT_DELAYS:
            raise ChatError(
                f"Неизвестная задержка «{raw_name}». "
                f"Допустимы: {', '.join(DEFAULT_DELAYS)}."
            )
        result[name] = _as_delay(name, raw_value)
    return result


def apply_overrides(profile: ChatProfile, overrides: Mapping[str, Any] | None) -> ChatProfile:
    """Вернуть копию профиля с применёнными переопределениями (без мутации)."""
    if overrides is None:
        return profile
    if not isinstance(overrides, Mapping):
        raise ChatError("overrides должен быть словарём с параметрами профиля.")
    if not overrides:
        return profile

    changes: dict[str, Any] = {}
    delays: Mapping[str, float] = profile.delays
    delays_changed = False
    for raw_key, value in overrides.items():
        if not isinstance(raw_key, str):
            raise ChatError("Ключи overrides должны быть строками.")
        key = raw_key.strip()
        if key == "delays":
            delays = _merge_delays(delays, value)
            delays_changed = True
            continue
        if key in _DELAY_ALIASES:
            delays = _merge_delays(delays, {_DELAY_ALIASES[key]: value})
            delays_changed = True
            continue
        if key not in _OVERRIDABLE_FIELDS:
            raise ChatError(
                f"Неизвестный параметр профиля «{raw_key}». Допустимы: "
                f"{', '.join(_OVERRIDABLE_FIELDS)} и задержки "
                f"({', '.join(DEFAULT_DELAYS)})."
            )
        if key in ("title", "launch", "web_url"):
            changes[key] = _as_text(value, key)
            if key == "title" and not changes[key]:
                raise ChatError("Параметр title не может быть пустым.")
        elif key in ("aliases", "process_names", "title_hints"):
            changes[key] = _as_text_tuple(value, key)
        elif key in ("search_hotkey", "input_hotkey"):
            changes[key] = _as_hotkey(value, key)
        elif key == "select_keys":
            changes[key] = _as_select_keys(value)
        elif key in ("search_ratio", "input_ratio"):
            changes[key] = _as_ratio(value, key)

    if delays_changed:
        changes["delays"] = delays

    return replace(profile, **changes)


def get_profile(service: str, overrides: Mapping[str, Any] | None = None) -> ChatProfile:
    """Профиль сервиса по имени/алиасу с необязательными переопределениями.

    ``overrides`` — либо словарь полей профиля (``{"input_ratio": [0.5, 0.9]}``),
    либо карта ``chat_profiles`` из конфига (``{"telegram": {...}, ...}``), из
    которой берётся секция нужного сервиса.
    """
    key = normalize_service(service)
    selected = _select_service_overrides(key, overrides)
    return apply_overrides(PROFILES[key], selected)


__all__ = [
    "ACTIVE",
    "ChatProfile",
    "DEFAULT_DELAYS",
    "DISCORD",
    "PROFILES",
    "SUPPORTED_SERVICES",
    "TELEGRAM",
    "VK",
    "WHATSAPP",
    "apply_overrides",
    "get_profile",
    "normalize_service",
    "ChatError",
]
