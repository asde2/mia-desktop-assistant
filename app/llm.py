"""DeepSeek chat client with a graceful offline demo fallback.

The client speaks the OpenAI-compatible chat-completions protocol, which
DeepSeek implements at ``/chat/completions``.  When no API key is configured it
answers with canned lines so the whole application stays usable while the user
decides whether to get a key.

Typical use::

    brain = ChatBrain(cfg)
    reply = brain.chat([{"role": "user", "content": "..."}], "новый вопрос")
    reply.text, reply.demo, reply.model
"""
from __future__ import annotations

import itertools
import logging
import time
from dataclasses import dataclass
from typing import Any, Sequence

import requests

from . import config as app_config

log = logging.getLogger(__name__)

DEMO_REPLIES: dict[str, list[str]] = {
    "greet": [
        "Буль-буль! Я на месте. Правда, думать пока не умею — для этого нужен ключ DeepSeek в config.json.",
        "Привет! Я пока в демо-режиме, но уже рада тебя видеть.",
    ],
    "help": [
        "Я могу подсказать, где добавить ключ: config.json → llm.api_key (или переменная окружения DEEPSEEK_API_KEY). А пока могу просто побыть рядом.",
    ],
    "thanks": [
        "Хи-хи, всегда пожалуйста!",
        "Рада стараться, даже в демо-режиме!",
    ],
    "bye": [
        "Уплываю ненадолго. Позови, если что!",
        "Пока-пока! Я буду рядом на рабочем столе.",
    ],
    "default": [
        "В демо-режиме у меня нет настоящего мозга, поэтому я отвечаю заготовками. Добавь ключ DeepSeek — и я начну понимать вопросы по-настоящему.",
        "Я бы ответила умнее, будь у меня ключ DeepSeek. А пока — вот тебе ободряющий буль~",
        "Мой внутренний кит молчит без API-ключа. Загляни в config.json, раздел llm.",
        "Буль! В демо-режиме я умею только поддерживать моральный дух. Но это тоже важно!",
    ],
}

KEYWORDS: list[tuple[tuple[str, ...], str]] = [
    (("привет", "здравств", "хай", "hello", "hi"), "greet"),
    (("ключ", "api", "настро", "config", "демо"), "help"),
    (("спасиб", "благодар", "thanks"), "thanks"),
    (("пока", "прощай", "bye"), "bye"),
]


class LLMError(RuntimeError):
    """Raised when the API request failed; the message is user-facing."""


@dataclass(slots=True)
class Reply:
    text: str
    model: str = "demo"
    demo: bool = False
    latency: float = 0.0


def _clean_history(history: Sequence[dict[str, Any]], limit: int = 60) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for item in list(history)[-limit:]:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role", ""))
        content = item.get("content")
        if role not in ("user", "assistant") or not isinstance(content, str):
            continue
        content = content.strip()
        if not content:
            continue
        out.append({"role": role, "content": content[:8000]})
    return out


class ChatBrain:
    """Thin DeepSeek client. Thread-safe: one HTTP session per instance."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        self._session = requests.Session()
        self._demo_cycle = itertools.cycle(DEMO_REPLIES["default"])
        self._demo_notice_shown = False
        self.reload(cfg)

    # ------------------------------------------------------------------ #
    def reload(self, cfg: dict[str, Any]) -> None:
        """Re-read the ``llm`` section (after the user edits config.json)."""
        llm = cfg.get("llm") or {}
        self.enabled = bool(llm.get("enabled", True))
        self.base_url = str(llm.get("base_url") or "https://api.deepseek.com").rstrip("/")
        self.model = str(llm.get("model") or "deepseek-chat")
        self.temperature = float(llm.get("temperature", 1.1))
        self.max_tokens = int(llm.get("max_tokens", 400))
        self.timeout = float(llm.get("timeout_seconds", 60))
        self.system_prompt = str(llm.get("system_prompt") or "")
        self.api_key = app_config.api_key(cfg)
        self.hotkey = str((cfg.get("chat") or {}).get("hotkey", "ctrl+alt+space"))
        log.info(
            "brain: model=%s base=%s demo=%s", self.model, self.base_url, self.demo
        )

    # ------------------------------------------------------------------ #
    @property
    def demo(self) -> bool:
        return not (self.enabled and bool(self.api_key))

    def status_text(self) -> str:
        if not self.enabled:
            return "LLM отключён в конфиге"
        if not self.api_key:
            return "Демо-режим: добавь ключ DeepSeek в config.json"
        return f"DeepSeek · {self.model}"

    def describe(self) -> str:
        if self.demo:
            return "демо-режим (без ключа)"
        return self.model

    # ------------------------------------------------------------------ #
    def chat(self, history: Sequence[dict[str, Any]], user_text: str) -> Reply:
        """Send one turn and return the reply. Blocking — call from a worker thread."""
        user_text = (user_text or "").strip()
        if not user_text:
            raise LLMError("Пустой вопрос.")
        if self.demo:
            return self._demo_reply(user_text)

        messages: list[dict[str, str]] = []
        if self.system_prompt:
            messages.append({"role": "system", "content": self.system_prompt})
        messages.extend(_clean_history(history))
        messages.append({"role": "user", "content": user_text[:8000]})

        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "stream": False,
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        url = f"{self.base_url}/chat/completions"

        started = time.monotonic()
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                resp = self._session.post(url, json=payload, headers=headers, timeout=self.timeout)
                if resp.status_code == 401:
                    raise LLMError(
                        "DeepSeek отклонил API-ключ (401). Проверь llm.api_key в config.json."
                    )
                if resp.status_code == 402:
                    raise LLMError("На балансе DeepSeek закончились средства (402).")
                if resp.status_code == 429:
                    raise LLMError("DeepSeek временно ограничил запросы (429). Попробуй чуть позже.")
                if resp.status_code >= 400:
                    detail = resp.text[:300].replace("\n", " ")
                    raise LLMError(f"Ошибка DeepSeek {resp.status_code}: {detail}")
                data = resp.json()
            except (requests.Timeout, requests.ConnectionError) as exc:
                last_exc = exc
                if attempt == 0:
                    time.sleep(1.5)
                    continue
                raise LLMError(
                    "Не удалось связаться с DeepSeek: проверь интернет и адрес llm.base_url."
                ) from exc
            except ValueError as exc:
                raise LLMError("DeepSeek вернул не JSON. Возможно, base_url указан неверно.") from exc

            try:
                text = data["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError) as exc:
                raise LLMError("Неожиданный ответ DeepSeek: нет текста в choices[0].") from exc
            text = (text or "").strip()
            if not text:
                raise LLMError("DeepSeek вернул пустой ответ. Попробуй переформулировать.")
            latency = time.monotonic() - started
            log.info("brain: reply in %.2fs (%d chars)", latency, len(text))
            return Reply(text=text, model=str(data.get("model") or self.model), latency=latency)

        raise LLMError("Не удалось получить ответ.") from last_exc

    # ------------------------------------------------------------------ #
    def _demo_reply(self, text: str) -> Reply:
        low = text.lower()
        kind = "default"
        for words, bucket in KEYWORDS:
            if any(word in low for word in words):
                kind = bucket
                break
        lines = DEMO_REPLIES[kind]
        body = lines[0] if kind != "default" else next(self._demo_cycle)
        prefix = ""
        if not self._demo_notice_shown:
            self._demo_notice_shown = True
            prefix = "🔑 Ключ DeepSeek не настроен — отвечаю в демо-режиме.\n\n"
        return Reply(text=prefix + body, model="demo", demo=True)

    # ------------------------------------------------------------------ #
    def close(self) -> None:
        try:
            self._session.close()
        except Exception:  # pragma: no cover - best effort
            pass
