"""Отправка сообщений в мессенджеры (Telegram, WhatsApp, Discord, VK) через GUI.

Публичный API::

    from app.chat import ChatError, SUPPORTED_SERVICES, send_message, get_profile

    # Вызов синхронный и блокирующий (внутри — паузы и ожидание окна).
    send_message("telegram", "Привет!", "Анна")
    send_message("active", "Уже в открытом чате")

Сообщение и контакт не логируются и не возвращаются; при ошибке поднимается
``ChatError`` с понятной причиной. Подробности профилей и overrides —
в :mod:`app.chat.profiles`, сценарий отправки — в :mod:`app.chat.sender`.
"""
from __future__ import annotations

from .errors import ChatError
from .profiles import (
    ACTIVE,
    DEFAULT_DELAYS,
    DISCORD,
    PROFILES,
    SUPPORTED_SERVICES,
    TELEGRAM,
    VK,
    WHATSAPP,
    ChatProfile,
    get_profile,
    normalize_service,
)
from .sender import MAX_CONTACT_LENGTH, MAX_MESSAGE_LENGTH, send_message

__all__ = [
    "ChatError",
    "ChatProfile",
    "DEFAULT_DELAYS",
    "MAX_CONTACT_LENGTH",
    "MAX_MESSAGE_LENGTH",
    "PROFILES",
    "SUPPORTED_SERVICES",
    "get_profile",
    "normalize_service",
    "send_message",
]
