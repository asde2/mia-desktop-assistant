"""Ошибки пакета ``app.chat``."""
from __future__ import annotations


class ChatError(RuntimeError):
    """Понятная пользователю ошибка отправки сообщения через GUI мессенджера."""
