"""Streaming DeepSeek chat client with function calling."""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Iterator

import requests

log = logging.getLogger("llm")

BASE_URL = "https://api.deepseek.com"


class LLMError(RuntimeError):
    pass


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str = ""
    parsed: dict = field(default_factory=dict)


def _friendly_error(status: int, body: str) -> str:
    if status == 401:
        return "ключ API отклонён"
    if status == 402:
        return "закончились средства на балансе DeepSeek"
    if status == 429:
        return "слишком много запросов, притормози"
    return f"ошибка сервера {status}: {body[:160]}"


class LLM:
    def __init__(
        self,
        api_key: str,
        model: str = "deepseek-chat",
        temperature: float = 0.6,
        timeout: float = 60.0,
        base_url: str = BASE_URL,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.temperature = temperature
        self.timeout = timeout
        self.base_url = base_url.rstrip("/")
        self.session = requests.Session()
        self.thinking_blocked = False  # сервер отклонил размышление — больше не просим

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    # ------------------------------------------------------------------
    def _thinking_payload(self, model: str, effort: str | None) -> dict[str, Any]:
        """Явно включить/выключить размышление (у DeepSeek V4 оно включено само)."""
        if effort:
            return {"thinking": {"type": "enabled"}, "reasoning_effort": effort}
        return {"thinking": {"type": "disabled"}} if model.startswith("deepseek") else {}

    def stream(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        *,
        thinking: str | None = None,
        temperature: float | None = None,
        model: str | None = None,
    ) -> Iterator[dict]:
        """Yield {'type': 'text'|'tool_calls'|'done', ...} - blocking generator.

        ``thinking`` — усилие размышления ("low"/"high"/"max") или None. Ход
        мыслей отдаётся в ``reasoning`` события ``done``: DeepSeek требует
        вернуть его в следующих запросах с инструментами.
        """
        if thinking and self.thinking_blocked:
            thinking = None
        if not self.api_key:
            raise LLMError("нет ключа API")
        chosen = str((model if thinking else None) or self.model)

        def _messages(keep_reasoning: bool) -> list[dict]:
            if keep_reasoning:
                return messages
            return [{k: v for k, v in m.items() if k != "reasoning_content"} for m in messages]

        payload: dict[str, Any] = {
            "model": chosen,
            "messages": _messages(bool(thinking)),
            "stream": True,
            "temperature": self.temperature if temperature is None else float(temperature),
            **self._thinking_payload(chosen, thinking),
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

        started = time.monotonic()
        first_token = None

        def _post():
            try:
                return self.session.post(
                    f"{self.base_url}/chat/completions",
                    json=payload,
                    headers=headers,
                    stream=True,
                    timeout=(10, self.timeout * 2 if thinking else self.timeout),
                )
            except requests.RequestException as exc:
                raise LLMError(f"нет связи с DeepSeek: {exc}") from exc

        resp = _post()
        if thinking and resp.status_code in (400, 404, 422):
            # Модель или режим не приняты: отвечаем обычным образом, а не ошибкой.
            log.warning("thinking request rejected (%s), retrying without it", resp.status_code)
            resp.close()
            thinking = None
            payload.pop("reasoning_effort", None)
            payload.update(model=self.model, messages=_messages(False),
                           **self._thinking_payload(self.model, None))
            resp = _post()
            if resp.status_code < 400:
                self.thinking_blocked = True

        if resp.status_code >= 400:
            body = resp.text[:400]
            resp.close()
            raise LLMError(_friendly_error(resp.status_code, body))

        resp.encoding = "utf-8"  # без этого при неуказанной кодировке придут байты
        calls: dict[int, ToolCall] = {}
        text_parts: list[str] = []
        reasoning_parts: list[str] = []
        try:
            for raw in resp.iter_lines(decode_unicode=True):
                if not raw:
                    continue
                if not raw.startswith("data:"):
                    continue
                data = raw[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    event = json.loads(data)
                except json.JSONDecodeError:
                    continue
                choices = event.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                thought = delta.get("reasoning_content")
                if thought:
                    reasoning_parts.append(thought)
                piece = delta.get("content")
                if piece:
                    if first_token is None:
                        first_token = time.monotonic() - started
                        log.info("llm first token in %.2fs", first_token)
                    text_parts.append(piece)
                    yield {"type": "text", "text": piece}
                for tc in delta.get("tool_calls") or []:
                    idx = tc.get("index", 0)
                    call = calls.setdefault(idx, ToolCall(id="", name=""))
                    if tc.get("id"):
                        call.id = tc["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        call.name = fn["name"]
                    if fn.get("arguments"):
                        call.arguments += fn["arguments"]
        finally:
            resp.close()

        for idx in sorted(calls):
            call = calls[idx]
            try:
                call.parsed = json.loads(call.arguments) if call.arguments.strip() else {}
            except json.JSONDecodeError:
                call.parsed = {}
                log.warning("bad tool arguments: %s", call.arguments[:200])
            if not call.id:
                call.id = f"call_{idx}"

        if calls:
            yield {"type": "tool_calls", "calls": list(calls.values())}
        done: dict[str, Any] = {"type": "done", "text": "".join(text_parts)}
        if thinking:
            done["reasoning"] = "".join(reasoning_parts)
        yield done

    def close(self) -> None:
        try:
            self.session.close()
        except Exception:
            pass

    # ------------------------------------------------------------------
    def complete(
        self,
        messages: list[dict],
        *,
        temperature: float | None = None,
        max_tokens: int = 500,
        timeout: float | None = None,
    ) -> str:
        """One non-streaming completion (used by self-learning/reflection).

        Raises :class:`LLMError` with a user-safe message on any failure.
        """
        if not self.api_key:
            raise LLMError("нет ключа API")
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "temperature": self.temperature if temperature is None else float(temperature),
            "max_tokens": int(max_tokens),
            **self._thinking_payload(self.model, None),
        }
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        try:
            resp = self.session.post(
                f"{self.base_url}/chat/completions",
                json=payload,
                headers=headers,
                timeout=(10, self.timeout if timeout is None else float(timeout)),
            )
        except requests.RequestException as exc:
            raise LLMError(f"нет связи с DeepSeek: {exc}") from exc
        try:
            if resp.status_code >= 400:
                raise LLMError(_friendly_error(resp.status_code, resp.text[:400]))
            try:
                data = resp.json()
                message = data["choices"][0]["message"]
            except (ValueError, KeyError, IndexError, TypeError) as exc:
                raise LLMError("DeepSeek вернул неожиданный ответ") from exc
            content = message.get("content") or ""
            return content if isinstance(content, str) else str(content)
        finally:
            try:
                resp.close()
            except Exception:
                pass
