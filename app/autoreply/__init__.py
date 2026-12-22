"""Безопасный автоответчик Мии в открытом чате.

Пакет изолирован от инструментов, файлов и памяти ассистента: он умеет только
читать видимое окно чата через зрение и отправлять готовый текст в это окно.
"""
from __future__ import annotations

from .commands import detect_command
from .observer import (
    CHAT_READER_SYSTEM,
    READER_QUESTION,
    ChatObserver,
    Observation,
    ObservedMessage,
    parse_observation,
)
from .policy import REFUSAL_TEXT, ReplyPlan, ReplyPolicy
from .sender import send_to_window
from .watcher import AutoResponder

__all__ = [
    "REFUSAL_TEXT",
    "ReplyPlan",
    "ReplyPolicy",
    "ObservedMessage",
    "Observation",
    "ChatObserver",
    "parse_observation",
    "CHAT_READER_SYSTEM",
    "READER_QUESTION",
    "AutoResponder",
    "send_to_window",
    "detect_command",
]
