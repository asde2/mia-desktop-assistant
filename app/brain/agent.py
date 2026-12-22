"""The agent loop: LLM -> tool calls -> tool results -> final spoken answer.

Upgrade highlights (see docs/UPGRADE_SPEC.md, section 3):

* duplicate tool calls (same name + arguments) inside one request are executed
  only once, the cached result is returned for the repeats;
* a transient/network ``LLMError`` before any text or tool call arrived is
  retried exactly once; authentication / balance / rate-limit errors are not;
* after ``max_steps`` a single extra LLM call without tools asks for the final
  summary; if even that yields no text the agent admits the task is unfinished;
* the dialogue can optionally be persisted to ``history_path`` (JSON Lines);
* the system prompt receives facts relevant to the current request, not just
  the last ten stored facts.

Logs never contain tool arguments or tool results - only the tool name, the
names of its argument keys and the result length.
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Generator

from .. import config as config_mod
from ..brain import fastvoice
from ..brain import memory as memory_mod
from ..brain import mind
from ..brain import prompt as prompt_mod
from ..brain import tools as tools_mod
from ..brain.llm import LLM, LLMError
from ..voice import languages
from ..voice.expressive import STYLE_TO_TAG, split_style, strip_tags

log = logging.getLogger("agent")

Event = tuple  # ('text', str) | ('tool', name, args, result) | ('final', str) | ('error', str)

# Kept for backwards compatibility: the old module exposed MEMORY_PATH and some
# scripts/tests patch it.  When untouched, the live config value / memory
# module setting is used.
MEMORY_PATH = config_mod.MEMORY_PATH
_INITIAL_MEMORY_PATH = MEMORY_PATH

MEMORY_LIMIT = 10

_FINAL_INSTRUCTION = (
    "Лимит шагов с инструментами исчерпан. Инструменты больше недоступны — не вызывай их. "
    "Ответь пользователю коротко и честно: что уже сделано и что осталось незавершённым. "
    "Не выдумывай успех."
)

_FALLBACK_FINAL = (
    "Не успела всё завершить за отведённые шаги — задача осталась недоделанной. "
    "Скажи, если нужно продолжить."
)


# --------------------------------------------------------------- error policy
_NON_RETRYABLE_MARKERS = (
    "нет ключа",
    "нет api ключа",
    "нет api-ключа",
    "ключ api отклонен",
    "неверный ключ",
    "отклонен",
    "закончились средства",
    "недостаточно средств",
    "баланс",
    "слишком много запросов",
    "притормоз",
    "rate limit",
    "too many requests",
    "invalid api key",
    "unauthorized",
    "insufficient balance",
)

_RETRYABLE_MARKERS = (
    "нет связи",
    "нет сети",
    "сетев",
    "сеть",
    "сети",
    "связи",
    "network",
    "connection",
    "connect",
    "соединен",
    "подключ",
    "интернет",
    "timeout",
    "timed out",
    "таймаут",
    "времен",
    "temporar",
    "try again",
    "попробуй",
    "попробуйте",
    "повторите",
    "unavailable",
    "недоступ",
    "перегруз",
    "overload",
    "gateway",
    "reset by peer",
    "connection reset",
    "broken pipe",
    "remote end closed",
    "dns",
    "resolve",
    "ssl",
    "proxy",
    "не отвечает",
    "завис",
    "server error",
    "internal error",
    "внутренняя ошибка",
)

# "ошибка сервера 503: ...", "HTTP 503", "status=502", a bare leading code.
_STATUS_PATTERNS = (
    re.compile(r"ошибка сервера\s*(\d{3})", re.IGNORECASE),
    re.compile(r"\b(?:http|status|code|код)\D{0,4}(\d{3})\b", re.IGNORECASE),
    re.compile(r"^\s*(\d{3})\b"),
)


def _status_code(message: str) -> int | None:
    for pattern in _STATUS_PATTERNS:
        match = pattern.search(message)
        if match:
            return int(match.group(1))
    return None


def _is_retryable_error(exc: BaseException) -> bool:
    """Only network / transient failures may be retried.

    Explicit API-key, balance and rate-limit errors (401/402/429), as well as
    other client errors (4xx), are never retried.  Unknown errors are treated
    as non-retryable too: an honest error is better than a blind repeat.
    """
    if isinstance(exc, OSError) and not isinstance(exc, LLMError):
        return True
    message = str(exc).lower().replace("ё", "е")
    if not message.strip():
        return False
    if any(marker in message for marker in _NON_RETRYABLE_MARKERS):
        return False
    code = _status_code(message)
    if code is not None:
        if code in (408, 409, 425):
            return True
        if code >= 500:
            return True
        if 400 <= code < 500:
            return False
    return any(marker in message for marker in _RETRYABLE_MARKERS)


def _safe_error_text(exc: BaseException, limit: int = 300) -> str:
    text = str(exc)
    return text if len(text) <= limit else text[:limit] + "..."


def _args_shape(args: Any) -> str:
    """Names of argument keys only - never their values."""
    if not isinstance(args, dict) or not args:
        return "-"
    keys = sorted(str(key) for key in args.keys())
    return ",".join(keys)


def _tool_call_key(call: Any) -> tuple[str, str]:
    """Stable dedup key: tool name + canonical arguments."""
    name = str(getattr(call, "name", "") or "")
    parsed = getattr(call, "parsed", None)
    raw_args = getattr(call, "arguments", "") or ""
    if isinstance(parsed, dict) and parsed:
        try:
            args_repr = json.dumps(parsed, ensure_ascii=False, sort_keys=True, default=str)
        except (TypeError, ValueError):
            args_repr = repr(sorted(((str(k), repr(v)) for k, v in parsed.items())))
    elif isinstance(parsed, dict) and raw_args.strip() not in ("", "{}"):
        # The provider sent unparseable arguments: keep them distinct.
        args_repr = raw_args.strip()
    else:
        args_repr = "{}"
    return name, args_repr


# --------------------------------------------------------------------- agent
class Agent:
    def __init__(
        self,
        llm: LLM,
        name: str,
        max_steps: int = 6,
        history_turns: int = 8,
        history_path: str | os.PathLike | None = None,
        memory_path: str | os.PathLike | None = None,
        lesson_store: Any | None = None,
        care_provider: Any | None = None,
    ) -> None:
        self.llm = llm
        self.name = name
        try:
            self.max_steps = max(0, int(max_steps))
        except (TypeError, ValueError):
            self.max_steps = 6
        try:
            self.history_turns = max(0, int(history_turns))
        except (TypeError, ValueError):
            self.history_turns = 8
        self.history_path: Path | None = Path(history_path) if history_path else None
        self.memory_path: Path | None = Path(memory_path) if memory_path else None
        # Мия 3.0: хранилище выученных уроков (LessonStore) для подсказок в промпте.
        self.lesson_store = lesson_store
        # Мия 3.3: забота и память о привычках/настроении + чувство тона.
        # Необязательный callable(user_text) -> str; ошибки не ломают диалог.
        self.care_provider = care_provider
        # Мия 3.7: живой разговор, метки интонации и размышление. Включает
        # Pipeline; сам по себе Agent работает как раньше.
        self.live_mode = False
        # Мия 4.3: язык разговора и языки, для которых есть голос.
        self.language = "ru"
        self.voice_languages: Callable[[], tuple[str, ...]] = tuple
        self.thinking_enabled = False
        self.smart_model = ""
        self._last_reasoning = ""
        self.history: list[dict] = []
        if self.history_path is not None:
            self.history = self._load_history()

    # ------------------------------------------------------------- public
    def reset(self) -> None:
        """Forget the dialogue (in memory and, if configured, on disk)."""
        self.history = []
        self._write_history()

    # ------------------------------------------------------------- memory
    def _memory_text(self, query: str = "") -> str:
        path = self.memory_path
        if path is None and MEMORY_PATH != _INITIAL_MEMORY_PATH:
            path = Path(MEMORY_PATH)
        try:
            if path is not None:
                return memory_mod.memory_text(query, limit=MEMORY_LIMIT, path=path) or ""
            return memory_mod.memory_text(query, limit=MEMORY_LIMIT) or ""
        except Exception:  # memory must never break the dialogue
            log.warning("memory recall failed")
            return ""

    def _lessons_text(self, query: str = "") -> str:
        store = self.lesson_store
        if store is None:
            return ""
        try:
            return str(store.text(query, limit=6) or "")
        except Exception:
            log.warning("lesson recall failed")
            return ""

    def _care_text(self, query: str = "") -> str:
        provider = self.care_provider
        if provider is None:
            return ""
        try:
            return str(provider(query) or "").strip()
        except Exception:
            log.warning("companion context failed")
            return ""

    # ------------------------------------------------------------ history
    def _history_window(self) -> list[dict]:
        if self.history_turns <= 0 or not self.history:
            return []
        window: list[dict] = []
        for item in self.history[-self.history_turns * 2 :]:
            content = item.get("content")
            tag = STYLE_TO_TAG.get(str(item.get("style") or ""))
            if tag and self.live_mode:
                # Без меток в прошлых ответах модель быстро перестаёт их ставить.
                content = f"[{tag}] {content}"
            window.append({"role": item.get("role"), "content": content})
        return window

    def note_spontaneous(self, text: str, style: str | None = None) -> None:
        """Мия заговорила сама: ответ пользователя должен попасть в контекст."""
        line = strip_tags(str(text or "")).strip()
        if not line or self.history_turns <= 0:
            return
        item = {"role": "assistant", "content": line}
        if style:
            item["style"] = style
        if self.history and self.history[-1].get("spontaneous"):
            self.history.pop()  # подряд сказанное без ответа не копим
        item["spontaneous"] = True
        self.history.append(item)

    @staticmethod
    def _transcript(items: list[dict]) -> str:
        return "\n".join(
            f"{'Он' if item['role'] == 'user' else 'Ты'}: {item['content']}" for item in items
        )

    def _trim_history(self) -> None:
        limit = self.history_turns * 2
        if limit <= 0:
            self.history = []
            return
        if len(self.history) > limit:
            self.history = self.history[-limit:]
        # A saved window should start with the user's line.
        while len(self.history) > 1 and self.history[0].get("role") != "user":
            self.history.pop(0)

    @staticmethod
    def _extract_messages(data: Any) -> list[tuple[str, str]]:
        items: Any = None
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            for key in ("messages", "history", "dialog"):
                if isinstance(data.get(key), list):
                    items = data[key]
                    break
            if items is None and isinstance(data.get("pairs"), list):
                items = data["pairs"]
        if not isinstance(items, list):
            return []
        out: list[tuple[str, str]] = []
        for item in items:
            # Tolerate a compact pair representation: {"user": ..., "assistant": ...}
            # or a bare [user, assistant] list.
            if isinstance(item, dict) and "role" not in item:
                user = item.get("user")
                assistant = item.get("assistant")
                if isinstance(user, str) and isinstance(assistant, str):
                    if user.strip() and assistant.strip():
                        out.append(("user", user.strip()))
                        out.append(("assistant", assistant.strip()))
                continue
            if isinstance(item, (list, tuple)) and len(item) == 2:
                user, assistant = item
                if (
                    isinstance(user, str)
                    and isinstance(assistant, str)
                    and user.strip()
                    and assistant.strip()
                ):
                    out.append(("user", user.strip()))
                    out.append(("assistant", assistant.strip()))
                continue
            if not isinstance(item, dict):
                continue
            role = item.get("role")
            content = item.get("content")
            if role in ("user", "assistant") and isinstance(content, str) and content.strip():
                out.append((role, content.strip()))
        return out

    def _parse_history(self, raw: str) -> list[tuple[str, str]]:
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            entries: list[tuple[str, str]] = []
            for line in raw.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                entries.extend(self._extract_messages([item]))
            return entries
        return self._extract_messages(data)

    def _load_history(self) -> list[dict]:
        path = self.history_path
        if path is None or self.history_turns <= 0:
            return []
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except OSError as exc:
            log.warning("cannot read dialogue history: %s", exc.__class__.__name__)
            return []
        if not raw.strip():
            return []
        entries = self._parse_history(raw)
        # Keep only complete user -> assistant pairs.
        pairs: list[dict] = []
        pending_user: dict | None = None
        for role, content in entries:
            if role == "user":
                pending_user = {"role": "user", "content": content}
            elif role == "assistant" and pending_user is not None:
                pairs.append(pending_user)
                pairs.append({"role": "assistant", "content": content})
                pending_user = None
        return pairs[-self.history_turns * 2 :]

    def _write_history(self) -> None:
        path = self.history_path
        if path is None:
            return
        payload = "".join(
            json.dumps({"role": item["role"], "content": item["content"]}, ensure_ascii=False) + "\n"
            for item in self.history
            if item.get("role") in ("user", "assistant") and isinstance(item.get("content"), str)
        )
        tmp: Path | None = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
            tmp = Path(tmp_name)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
            tmp = None
        except OSError as exc:
            log.warning("cannot save dialogue history: %s", exc.__class__.__name__)
        finally:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass

    # --------------------------------------------------------------- tools
    @staticmethod
    def _run_tool(name: str, args: dict) -> str:
        try:
            result = tools_mod.call(name, args)
        except Exception as exc:  # tools.call normally never raises
            log.warning("tool %s raised %s", name, exc.__class__.__name__)
            return f"ошибка выполнения: {exc}"
        if result is None:
            return ""
        if not isinstance(result, str):
            return str(result)
        return result

    # ----------------------------------------------------------------- llm
    def _stream_once(
        self,
        messages: list[dict],
        tools: list[dict] | None,
        **options: Any,
    ) -> Generator[Event, None, tuple[str, list[Any], BaseException | None]]:
        """Stream one LLM answer; retry once on a transient error before output.

        Returns ``(text_buf, calls, error)``.  Text pieces are re-yielded as
        ``('text', piece)`` events immediately, exactly like before.
        """
        self._last_reasoning = ""
        for attempt in range(2):
            text_buf = ""
            calls: list[Any] = []
            saw_output = False
            try:
                for event in self.llm.stream(messages, tools, **options):
                    if not isinstance(event, dict):
                        continue
                    kind = event.get("type")
                    if kind == "text":
                        piece = event.get("text") or ""
                        if piece:
                            saw_output = True
                            text_buf += piece
                            yield ("text", piece)
                    elif kind == "tool_calls":
                        received = list(event.get("calls") or [])
                        if received:
                            saw_output = True
                            calls = received
                    elif kind == "done":
                        self._last_reasoning = str(event.get("reasoning") or "")
            except (LLMError, OSError) as exc:
                if not saw_output and attempt == 0 and _is_retryable_error(exc):
                    log.warning(
                        "llm transient error (attempt %d), retrying once: %s",
                        attempt + 1,
                        _safe_error_text(exc),
                    )
                    continue
                log.warning("llm error: %s", _safe_error_text(exc))
                return text_buf, calls, exc
            return text_buf, calls, None
        return "", [], LLMError("LLM request failed")  # pragma: no cover

    def _remember_turn(self, user_text: str, answer: str) -> None:
        """Запомнить завершённый ход и при необходимости сохранить историю."""
        self.history.append({"role": "user", "content": user_text})
        style, clean = split_style(answer)
        item = {"role": "assistant", "content": clean or answer}
        if style:
            item["style"] = style
        self.history.append(item)
        self._trim_history()
        self._write_history()

    # ---------------------------------------------------------------- ask
    def ask(
        self, user_text: str, *, fast: bool = False
    ) -> Generator[Event, None, None]:
        """Ответить на реплику; ``fast=True`` разрешает лёгкий быстрый режим.

        Быстрый режим выбирается только для короткой разговорной/справочной
        реплики без действий (``fastvoice.is_light_turn``): короткий системный
        промпт, память/забота в урезанном виде, история ≤2 пар, без инструментов.
        Тяжёлые/действенные запросы, ошибки и пустой ответ идут прежним полным
        путём (кроме случая, когда текст уже ушёл пользователю).
        """
        user_text = (user_text or "").strip()
        if not user_text:
            return
        think = self._should_think(user_text)
        # В живом режиме болтовня идёт разговорным путём и голосом, и текстом.
        use_fast = bool(
            (fast or self.live_mode) and self.max_steps > 0 and not think and fastvoice.is_light_turn(user_text)
        )
        if use_fast and self.live_mode:
            yield from self._ask_live(user_text)
            return
        if use_fast:
            log.info("agent fast lane: light turn, compact prompt, no tools")
            fast_messages: list[dict] = [
                {
                    "role": "system",
                    "content": fastvoice.build_fast_prompt(
                        self.name,
                        memory=self._memory_text(user_text),
                        care=self._care_text(user_text),
                    ),
                }
            ]
            fast_messages.extend(fastvoice.fast_history(self._history_window(), 2))
            fast_messages[0]["content"] += self._language_note()
            fast_messages.append({"role": "user", "content": user_text + self._language_reminder()})
            text_buf, calls, error = yield from self._stream_once(fast_messages, None)
            if error is not None:
                log.info("agent fast lane failed before answer")
                yield ("error", str(error))
                return
            answer = text_buf.strip()
            if answer and not calls:
                self._remember_turn(user_text, answer)
                yield ("final", answer)
                return
            if calls and text_buf.strip():
                # Текст уже отдан пользователю, но модель всё же попросила
                # инструменты, которых в быстром режиме не давали: действия не
                # выполняем и честно сообщаем об ошибке (история не пишется).
                log.warning("agent fast lane unexpected tool calls after text")
                yield ("error", "Быстрый режим не выполняет действия.")
                return
            # Ничего содержательного не отправлено (пусто/только tool calls):
            # безопасно откатиться на обычный полный путь.
            log.info("agent fast lane -> full path (empty answer or needs tools)")
            yield from self._ask_full(user_text)
            return
        if fast:
            log.info("agent fast lane skipped: heavy turn -> full path")
        yield from self._ask_full(user_text)

    def _language_note(self) -> str:
        note = languages.prompt_note(self.language, self.voice_languages())
        return f"\n\n{note}" if note else ""

    def _language_reminder(self) -> str:
        return languages.reminder(self.language, self.voice_languages())

    def _should_think(self, user_text: str) -> bool:
        return bool(self.live_mode and self.thinking_enabled and mind.needs_thinking(user_text))

    def _ask_live(self, user_text: str) -> Generator[Event, None, None]:
        """Разговорная реплика: полный характер и память, но без инструментов."""
        log.info("agent live lane: conversation prompt, no tools")
        messages: list[dict] = [
            {
                "role": "system",
                "content": mind.live_prompt(
                    self.name,
                    memory=self._memory_text(user_text),
                    care=self._care_text(user_text),
                    lessons=self._lessons_text(user_text),
                ),
            }
        ]
        messages[0]["content"] += self._language_note()
        messages.extend(self._history_window())
        messages.append({"role": "user", "content": user_text + self._language_reminder()})
        # Начало ответа придерживаем: вместо него может прийти просьба об инструментах.
        stream = self._stream_once(messages, None, temperature=1.0)
        held, released = "", False
        while True:
            try:
                event = next(stream)
            except StopIteration as stop:
                text_buf, _calls, error = stop.value
                break
            if released:
                yield event
                continue
            held += event[1]
            start = held.lstrip().casefold()
            if not mind.NEED_TOOLS.startswith(start[: len(mind.NEED_TOOLS)]):
                released = True
                yield ("text", held)
        if error is not None:
            yield ("error", str(error))
            return
        answer = text_buf.strip()
        if not released or not strip_tags(answer).strip():
            log.info("agent live lane -> full path (tools needed)")
            yield from self._ask_full(user_text)
            return
        self._remember_turn(user_text, answer)
        yield ("final", strip_tags(answer).strip())

    def _ask_full(self, user_text: str) -> Generator[Event, None, None]:
        """Обычный полный путь: инструменты, уроки, бюджет шагов, полная память."""
        messages: list[dict] = [
            {
                "role": "system",
                "content": prompt_mod.system_prompt(self.name, self._memory_text(user_text)),
            }
        ]
        if self.max_steps > 0:
            # Модель должна знать бюджет, иначе она не может планировать шаги и
            # честно ответить на вопрос «сколько у тебя лимит».
            messages[0]["content"] += (
                f"\n\nБюджет инструментов на этот запрос: {self.max_steps} раундов. "
                "Один раунд — один твой ответ с вызовами инструментов; несколько "
                "вызовов в одном раунде считаются одним шагом. Не трать раунды на "
                "лишние скриншоты и повторные проверки: сначала коротко спланируй, "
                "затем действуй и заверши задачу в пределах бюджета."
            )
        lessons = self._lessons_text(user_text)
        if lessons:
            messages[0]["content"] += (
                "\n\nТы уже училась на прошлом опыте. Используй эти уроки, если они "
                "уместны, но не пересказывай их без просьбы:\n" + lessons
            )
        care = self._care_text(user_text)
        if care:
            messages[0]["content"] += (
                "\n\nПамять и забота (Мия 3.3). Используй это бережно и только к месту; "
                "не пересказывай сводку списком без просьбы, не выдумывай того, чего "
                "здесь нет, и следуй подсказке о тоне:\n" + care
            )
        think = self._should_think(user_text)
        options: dict[str, Any] = {}
        window = self._history_window()
        if self.live_mode:
            messages[0]["content"] += "\n\n" + mind.CHARACTER + "\n\n" + mind.HERITAGE + "\n\n" + mind.VOICE_GUIDE
        if think:
            log.info("agent thinking mode")
            options = {"thinking": "high"}
            if self.smart_model:
                options["model"] = self.smart_model
            # В режиме размышления API требует ход мыслей каждого прошлого
            # ответа ассистента; его нет, поэтому диалог передаётся текстом.
            if window:
                messages[0]["content"] += "\n\nНедавний разговор:\n" + self._transcript(window)
        else:
            messages.extend(window)
        messages[0]["content"] += self._language_note()
        messages.append({"role": "user", "content": user_text + self._language_reminder()})

        answer = ""
        tool_cache: dict[tuple[str, str], str] = {}

        for _step in range(self.max_steps):
            text_buf, calls, error = yield from self._stream_once(
                messages, tools_mod.TOOL_SPECS, **options
            )
            if error is not None:
                yield ("error", str(error))
                return
            if not calls:
                answer = text_buf.strip()
                break

            messages.append(
                {
                    "role": "assistant",
                    "content": text_buf,
                    "tool_calls": [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {"name": call.name, "arguments": call.arguments or "{}"},
                        }
                        for call in calls
                    ],
                }
            )
            if think:
                messages[-1]["reasoning_content"] = self._last_reasoning
            for call in calls:
                args = call.parsed if isinstance(call.parsed, dict) else {}
                # Privacy: only the name and the argument *keys* go to the log.
                log.info("tool %s args=[%s]", call.name, _args_shape(args))
                yield ("tool", call.name, call.parsed, "")
                cache_key = _tool_call_key(call)
                if cache_key in tool_cache:
                    result = tool_cache[cache_key]
                    log.info("tool %s: cached result, %d chars", call.name, len(result))
                else:
                    result = self._run_tool(call.name, args)
                    tool_cache[cache_key] = result
                    log.info("tool %s -> %d chars", call.name, len(result))
                yield ("tool", call.name, call.parsed, result)
                messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
            remaining_steps = self.max_steps - (_step + 1)
            if remaining_steps > 0:
                messages.append(
                    {
                        "role": "system",
                        "content": (
                            f"Осталось раундов с инструментами: {remaining_steps} из "
                            f"{self.max_steps}. Планируй экономно: не делай лишних "
                            "скриншотов и проверок, заверши задачу или честно скажи, "
                            "что осталось."
                        ),
                    }
                )

        if not answer:
            # Step budget exhausted (or the model produced no text at all):
            # one last call without tools, asking for an honest summary.
            final_messages = [dict(item) for item in messages]
            final_messages.append({"role": "system", "content": _FINAL_INSTRUCTION})
            text_buf, _calls, error = yield from self._stream_once(final_messages, None)
            if error is not None:
                yield ("error", str(error))
                return
            answer = text_buf.strip()

        if not answer:
            answer = _FALLBACK_FINAL

        # Only a fully completed request is remembered / saved.
        self._remember_turn(user_text, answer)
        yield ("final", strip_tags(answer).strip() or answer)


if __name__ == "__main__":  # quick manual check
    import sys

    from ..config import Config, api_key

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    cfg = Config.load()
    agent = Agent(
        LLM(api_key(), cfg.model, cfg.temperature),
        cfg.name,
        max_steps=cfg.max_tool_steps,
        history_turns=cfg.history_turns,
    )
    question = " ".join(sys.argv[1:]) or "Привет, ты тут?"
    started = time.monotonic()
    for kind, *rest in agent.ask(question):
        if kind == "text":
            print(rest[0], end="", flush=True)
        elif kind == "tool":
            # Never print tool arguments/results: they may contain private text.
            print(f"\n[tool {rest[0]} -> {len(str(rest[2]))} chars]")
        elif kind == "final":
            print(f"\n--- {time.monotonic() - started:.2f}s ---")
        elif kind == "error":
            print(f"\n[error {rest[0]}]")
