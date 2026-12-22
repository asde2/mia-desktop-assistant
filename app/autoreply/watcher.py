"""Фоновый наблюдатель за видимыми окнами чатов.

По умолчанию выключен. После явного включения периодически проверяет видимые
окна мессенджеров (в том числе неактивные, на другом мониторе), находит новые
входящие сообщения с обращением к Мие, применяет ReplyPolicy и отправляет
безопасный ответ. Инструменты Мии, файлы и память этому контуру недоступны.
"""
from __future__ import annotations

import difflib
import logging
import os
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

from ..chat.profiles import PROFILES
from ..config import api_key
from .observer import ChatObserver, Observation, ObservedMessage
from .policy import REFUSAL_TEXT, ReplyPlan, ReplyPolicy
from .sender import send_to_window
from .wake_text import strip_wake_preserving

log = logging.getLogger("autoreply.watcher")

MAX_WINDOWS_PER_SCAN = 3
MAX_REPLIES_PER_SCAN = 3
MIN_REPLY_GAP = 2.5
FORGET_AFTER = 600.0

try:
    from ..desktop import foreground_window, list_windows, virtual_screen_rect
except ImportError:  # pragma: no cover - зависит от окружения
    def foreground_window():
        return None

    def list_windows():
        return []

    def virtual_screen_rect():
        return (0, 0, 0, 0)


_PUNCT_RE = re.compile(r"[^\w\s]+", re.UNICODE)
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")


def _fingerprint(text: Any) -> str:
    value = str(text or "").casefold().replace("ё", "е")
    value = _PUNCT_RE.sub(" ", value)
    return " ".join(value.split())[:500]


def _fp_similarity(a: str, b: str) -> float:
    if a == b:
        return 1.0
    if len(a) < 8 or len(b) < 8:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def _match_overlap(prev: list[str], cur: list[str]) -> int:
    """Сколько первых входящих сообщений cur уже были видны в prev.

    Сообщения приходят снизу, а сверху история может прокручиваться. Поэтому
    ищем сдвиг хвоста prev, совпадающий с началом cur. Небольшие расхождения
    распознавания текста (OCR) допускаются, но якорь из первых двух сообщений
    должен совпасть, чтобы новая фраза в начале не была принята за старую.
    Возврат 0 означает, что общего контекста не найдено.
    """
    if not prev or not cur:
        return 0
    best_score: tuple[int, int] | None = None
    best_overlap = 0
    for shift in range(len(prev)):
        tail = prev[shift:]
        overlap = min(len(tail), len(cur))
        if overlap <= 0:
            break
        sims = [_fp_similarity(tail[i], cur[i]) for i in range(overlap)]
        mismatches = [i for i, value in enumerate(sims) if value < 0.86]
        if mismatches:
            # Небольшая ошибка OCR допустима только в середине длинного
            # наложения; первое сообщение должно совпасть, иначе это может
            # быть новая реплика или сдвиг истории.
            if len(mismatches) > 1 or overlap < 3 or mismatches[0] == 0:
                continue
        score = (len(mismatches), -overlap)
        if best_score is None or score < best_score:
            best_score = score
            best_overlap = overlap
        if not mismatches and shift == 0 and overlap == min(len(prev), len(cur)):
            return overlap
    return best_overlap


def _chat_labels_same(a: str, b: str) -> bool:
    if not a or not b:
        return True
    if a == b:
        return True
    if len(a) < 5 or len(b) < 5:
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.7


def _clean_sender(sender: Any) -> str:
    value = _CTRL_RE.sub(" ", str(sender or ""))
    value = " ".join(value.split()).strip()[:60]
    return value or "неизвестный отправитель"


def _short_error(exc: BaseException) -> str:
    text = _CTRL_RE.sub(" ", str(exc)).strip()
    return (text[:160] + "…") if len(text) > 160 else (text or type(exc).__name__)


def _vision_error_reason(exc: BaseException | None) -> str:
    """Human-readable cause for a failed vision read (never chat content)."""
    text = (str(exc) if exc is not None else "").casefold()
    if "только размышления" in text or "не успела ответить" in text:
        return "модель зрения не успела дать ответ"
    if "нет ключа" in text:
        return "не найден ключ DeepSeek"
    if "401" in text or "отклонил ключ" in text:
        return "DeepSeek отклонил ключ API"
    if "402" in text or "закончились средства" in text:
        return "на балансе DeepSeek закончились средства"
    if "413" in text:
        return "снимок окна оказался слишком большим"
    if "429" in text or "много запросов" in text or "притормози" in text:
        return "слишком много запросов к DeepSeek"
    if any(marker in text for marker in ("связ", "интернет", "timeout", "timed out", "connection", "сеть")):
        return "нет связи с DeepSeek"
    return "сервис зрения DeepSeek временно не ответил"


def _normalize_process(name: Any) -> str:
    value = str(name or "").strip().casefold().replace("\\", "/").rsplit("/", 1)[-1]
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
            if re.search(rf"(?<![\w]){re.escape(needle)}(?![\w])", text):
                return True
        elif needle in text:
            return True
    return False


def _window_matches_profile(window: Any) -> bool:
    process = _normalize_process(getattr(window, "process_name", ""))
    title = getattr(window, "title", "")
    for profile in PROFILES.values():
        if profile.key == "active":
            continue
        if process and any(process == _normalize_process(name) for name in profile.process_names):
            return True
        if _title_has_hint(title, profile.title_hints):
            return True
    return False


def _visible_rect(
    window: Any,
    screen: tuple[int, int, int, int] | None,
    *,
    min_width: int = 120,
    min_height: int = 80,
) -> tuple[int, int, int, int] | None:
    try:
        left, top, right, bottom = (float(v) for v in window.rect)
    except Exception:
        return None
    if not all(v == v and abs(v) != float("inf") for v in (left, top, right, bottom)):
        return None
    if right <= left or bottom <= top:
        return None
    if screen is None:
        return (int(left), int(top), int(right), int(bottom))
    try:
        sleft, stop, swidth, sheight = (float(v) for v in screen)
    except Exception:
        return None
    if swidth <= 0 or sheight <= 0:
        return None
    x0 = max(left, sleft)
    y0 = max(top, stop)
    x1 = min(right, sleft + swidth)
    y1 = min(bottom, stop + sheight)
    if x1 - x0 < min_width or y1 - y0 < min_height:
        return None
    return (int(x0), int(y0), int(x1), int(y1))


@dataclass
class _WindowState:
    known: dict[str, float] = field(default_factory=dict)
    baseline_done: bool = False
    # Упорядоченная история видимых входящих (fingerprint каждой строки),
    # включая повторы. Именно она отличает «то же самое сообщение всё ещё на
    # экране» от «собеседник написал ещё раз ту же фразу».
    history: list[str] = field(default_factory=list)
    chat_label: str = ""


class AutoResponder:
    """Safe background auto-reply controller for visible chat windows."""

    def __init__(
        self,
        cfg: Any = None,
        *,
        policy: ReplyPolicy | None = None,
        observer: ChatObserver | None = None,
        send_fn: Callable[[Any, str], Any] | None = None,
        foreground_fn: Callable[[], Any] | None = None,
        window_provider: Callable[[], Any] | None = None,
        virtual_screen_fn: Callable[[], tuple[int, int, int, int]] | None = None,
        now_fn: Callable[[], float] | None = None,
        on_event: Callable[[str, str], Any] | None = None,
        min_gap: float = MIN_REPLY_GAP,
        forget_after: float = FORGET_AFTER,
    ) -> None:
        self.cfg = cfg
        self._policy = policy if policy is not None else ReplyPolicy(cfg)
        self._observer = observer if observer is not None else ChatObserver(cfg)
        self._send_fn = send_fn if send_fn is not None else self._default_send
        self._foreground_fn = foreground_fn or foreground_window
        self._window_provider = window_provider or list_windows
        self._virtual_screen_fn = virtual_screen_fn or virtual_screen_rect
        self._now = now_fn or time.time
        self._on_event = on_event
        self._min_gap = max(0.0, float(min_gap))
        self._forget_after = max(1.0, float(forget_after))
        self._lock = threading.RLock()
        self._armed = False
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._states: dict[int, _WindowState] = {}
        self._reply_times: deque[float] = deque()
        self._last_error_notice = -1e12

    # ------------------------------------------------------------- public API
    @property
    def armed(self) -> bool:
        with self._lock:
            return bool(self._armed)

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run, daemon=True, name="autoreply"
            )
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._armed = False
            self._stop.set()
            self._wake.set()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=3.0)
        with self._lock:
            self._thread = None

    def set_enabled(self, enabled: bool) -> tuple[bool, str]:
        enabled = bool(enabled)
        with self._lock:
            if not enabled:
                was = self._armed
                self._armed = False
                self._reset_state_locked()
                self._wake.set()
                return True, ("Автоответ выключен." if was else "Автоответ уже выключен.")
            cfg = self._cfg()
            if not bool(getattr(cfg, "autoreply_user_enabled", False)):
                return (
                    False,
                    "Автоответ не разрешён: включите его вручную — нажмите "
                    "«Разрешить автоответ в чате» в меню в трее.",
                )
            if not bool(getattr(cfg, "chat_autoreply_enabled", True)):
                return False, "Автоответ отключён в настройках (chat_autoreply_enabled = false)."
            if not bool(getattr(cfg, "chat_enabled", True)):
                return False, "Отправка сообщений в чаты отключена (chat_enabled = false)."
            if not bool(getattr(cfg, "desktop_enabled", True)):
                return False, "Прямое управление ПК отключено (desktop_enabled = false)."
            if not bool(getattr(cfg, "vision_enabled", True)):
                return False, "Зрение экрана отключено (vision_enabled = false)."
            try:
                key = api_key(cfg)
            except Exception:
                key = ""
            if not key:
                return False, "Нет ключа DeepSeek — автоответчику нужно зрение, чтобы читать чат."
            if self._armed:
                return True, "Автоответ уже включён."
            self._armed = True
            self._reset_state_locked()
            self._wake.set()
            return (
                True,
                "Автоответ включён. Открой чат — я буду отвечать на новые сообщения, "
                "адресованные Мие. Пароли и действия на компьютере — не в моих полномочиях.",
            )

    # --------------------------------------------------------------- helpers
    def _cfg(self):
        if self.cfg is not None:
            return self.cfg
        try:
            from ..config import Config

            return Config.load()
        except Exception:
            return None

    def _reset_state_locked(self) -> None:
        self._states.clear()
        self._reply_times.clear()
        self._last_error_notice = -1e12

    def _default_send(self, window: Any, text: str) -> Any:
        return send_to_window(window, text, cfg=self._cfg())

    def _emit(self, kind: str, text: str) -> None:
        callback = self._on_event
        if callback is None:
            return
        try:
            callback(kind, text)
        except Exception:
            log.warning("autoreply event callback failed")

    def _gates_ok(self, cfg: Any) -> bool:
        return all(
            bool(getattr(cfg, name, True))
            for name in (
                "autoreply_user_enabled",
                "chat_autoreply_enabled",
                "chat_enabled",
                "desktop_enabled",
                "vision_enabled",
            )
        )

    def _screen(self) -> tuple[int, int, int, int] | None:
        try:
            value = self._virtual_screen_fn()
            return tuple(int(v) for v in value)  # type: ignore[return-value]
        except Exception:
            return None

    def _candidate_windows(self, cfg: Any) -> list[Any]:
        try:
            raw = list(self._window_provider() or [])
        except Exception:
            log.debug("autoreply: cannot list windows", exc_info=True)
            return []
        screen = self._screen()
        own_pid = os.getpid()
        candidates: list[Any] = []
        seen: set[int] = set()
        for window in raw:
            if getattr(window, "process_id", None) == own_pid:
                continue
            if bool(getattr(window, "minimized", False)):
                continue
            try:
                hwnd = int(window.hwnd)
            except Exception:
                continue
            if hwnd in seen:
                continue
            if _visible_rect(window, screen) is None:
                continue
            if not _window_matches_profile(window):
                continue
            seen.add(hwnd)
            candidates.append(window)
            if len(candidates) >= MAX_WINDOWS_PER_SCAN:
                break
        if candidates:
            return candidates
        # Нет знакомых окон мессенджеров — смотрим на активное окно (вдруг
        # пользователь открыл другой чат). Своё окно и свёрнутые не берём.
        try:
            fg = self._foreground_fn()
        except Exception:
            fg = None
        if fg is not None and getattr(fg, "process_id", None) != own_pid:
            if not bool(getattr(fg, "minimized", False)) and _visible_rect(fg, screen) is not None:
                return [fg]
        return []

    def _window_still_visible(self, window: Any) -> bool:
        current = window
        try:
            hwnd = int(getattr(window, "hwnd", 0))
            for candidate in self._window_provider() or []:
                if int(getattr(candidate, "hwnd", 0)) == hwnd:
                    current = candidate
                    break
            else:
                return False
        except Exception:
            current = window
        if bool(getattr(current, "minimized", False)):
            return False
        return _visible_rect(current, self._screen(), min_width=40, min_height=40) is not None

    @staticmethod
    def _incoming_fps(observation: Observation) -> list[str]:
        entries: list[str] = []
        for message in observation.messages:
            if not isinstance(message, ObservedMessage) or not message.incoming:
                continue
            fp = _fingerprint(message.text)
            if fp:
                entries.append(fp)
        return entries

    def _stabilized_observation(self, window: Any, first: Observation) -> Observation:
        """Перепроверить чтение, если оно противоречит уже известной истории.

        Зрительная модель иногда «зеркалит» направления всех пузырей на одном
        кадре. Если новая последовательность входящих совсем не совпадает с
        предыдущей, делаем ещё до двух чтений и выбираем то, которое лучше
        стыкуется с историей. Реальная смена чата останется rebaseline.
        """
        try:
            key = int(getattr(window, "hwnd", 0))
        except Exception:
            return first
        with self._lock:
            state = self._states.get(key)
            history = list(state.history) if state is not None and state.baseline_done else []
        if not history:
            return first
        cur = self._incoming_fps(first)
        if not cur or _match_overlap(history, cur) > 0:
            return first
        best = first
        best_overlap = 0
        for _attempt in range(2):
            try:
                candidate = self._observer.observe(window)
            except Exception:
                continue
            if not isinstance(candidate, Observation) or not candidate.is_chat:
                continue
            candidate_cur = self._incoming_fps(candidate)
            overlap = _match_overlap(history, candidate_cur)
            if overlap > best_overlap:
                best = candidate
                best_overlap = overlap
            if best_overlap > 0:
                break
        if best_overlap > 0:
            log.info(
                "autoreply: vision re-read resolved history mismatch (overlap=%d)",
                best_overlap,
            )
            return best
        return first

    def _rate_ok(self, cfg: Any) -> bool:
        try:
            limit = int(getattr(cfg, "autoreply_max_per_minute", 5) or 5)
        except (TypeError, ValueError):
            limit = 5
        limit = max(1, min(30, limit))
        now = float(self._now())
        with self._lock:
            while self._reply_times and now - self._reply_times[0] > 60.0:
                self._reply_times.popleft()
            if len(self._reply_times) >= limit:
                return False
            if self._reply_times and now - self._reply_times[-1] < self._min_gap:
                return False
        return True

    @staticmethod
    def _similar_known(fp: str, known: dict[str, float]) -> bool:
        if len(fp) < 8:
            return False
        for other in known:
            if len(other) < 8:
                continue
            if difflib.SequenceMatcher(None, fp, other).ratio() >= 0.93:
                return True
        return False

    def _notify_observer_error(self, exc: BaseException | None = None) -> None:
        now = float(self._now())
        with self._lock:
            if now - self._last_error_notice < 60.0:
                return
            self._last_error_notice = now
        reason = _vision_error_reason(exc)
        self._emit(
            "error",
            f"Автоответ: не удалось прочитать сообщения в чате ({reason}). "
            "Попробую ещё раз.",
        )

    # ------------------------------------------------------------- main loop
    def _run(self) -> None:
        while not self._stop.is_set():
            if not self.armed:
                self._wake.wait(0.5)
                self._wake.clear()
                continue
            self._wake.clear()
            try:
                self.poll_once()
            except Exception:
                log.exception("autoreply poll failed")
            cfg = self._cfg()
            try:
                interval = float(getattr(cfg, "autoreply_interval", 7.0) or 7.0)
            except (TypeError, ValueError):
                interval = 7.0
            interval = max(2.0, min(60.0, interval))
            self._wake.wait(interval)

    def poll_once(self) -> None:
        """One scan of visible chat windows (also called directly by tests)."""
        if not self.armed:
            return
        cfg = self._cfg()
        if cfg is None:
            return
        if not self._gates_ok(cfg):
            with self._lock:
                self._armed = False
                self._reset_state_locked()
            self._emit("status", "Автоответ выключен: изменились разрешения в настройках.")
            return

        sent_total = 0
        for window in self._candidate_windows(cfg):
            if not self.armed or sent_total >= MAX_REPLIES_PER_SCAN:
                break
            if not self._window_still_visible(window):
                continue
            try:
                observation = self._observer.observe(window)
            except Exception as exc:  # noqa: BLE001
                self._notify_observer_error(exc)
                continue
            if not isinstance(observation, Observation) or not observation.is_chat:
                continue
            observation = self._stabilized_observation(window, observation)
            try:
                sent_total += self._process_observation(window, observation, cfg)
            except Exception:
                log.exception("autoreply window processing failed")

    def _process_observation(self, window: Any, observation: Observation, cfg: Any) -> int:
        try:
            key = int(getattr(window, "hwnd", 0))
        except Exception:
            return 0
        if not key:
            return 0
        now = float(self._now())
        entries: list[tuple[str, str, str]] = []
        for message in observation.messages:
            if not isinstance(message, ObservedMessage) or not message.incoming:
                continue
            text = str(message.text or "").strip()
            fp = _fingerprint(text)
            if text and fp:
                entries.append((str(message.sender or ""), text, fp))
        cur = [fp for _sender, _text, fp in entries]
        chat_name = _fingerprint(getattr(observation, "chat", "") or "")

        with self._lock:
            state = self._states.setdefault(key, _WindowState())
            # Название чата из обрезанного фрагмента может быть неточным, поэтому
            # не сбрасываем состояние по названию: смена переписки определяется
            # ниже по несовпадению упорядоченной истории сообщений.
            if not state.baseline_done:
                for fp in cur:
                    state.known[fp] = now
                state.history = list(cur)
                state.baseline_done = True
                state.chat_label = chat_name
                log.info("autoreply baseline: hwnd=%s incoming=%d", key, len(cur))
                return 0
            if not entries:
                return 0
            prev = list(state.history)
            matched = _match_overlap(prev, cur) if prev else 0
            if prev and matched == 0:
                # История видимых сообщений не совпала (прокрутили далеко,
                # сменился чат или сбой OCR). Берём новый baseline, чтобы не
                # ответить разом на все старые сообщения.
                for fp in cur:
                    state.known[fp] = now
                state.history = list(cur)
                state.chat_label = chat_name or state.chat_label
                log.info(
                    "autoreply rebaseline (history changed): hwnd=%s incoming=%d",
                    key,
                    len(cur),
                )
                return 0
            visible_fps = set(cur)
            for fp, seen_at in list(state.known.items()):
                if fp not in visible_fps and now - seen_at > self._forget_after:
                    del state.known[fp]
            if chat_name:
                state.chat_label = chat_name
            if matched >= len(cur):
                return 0

        sent = 0
        wake_words = list(getattr(cfg, "wake_words", []) or [])
        if not wake_words:
            wake_words = ["мия", "миа", "кити", "дипсик", "дип сик"]

        log.info(
            "autoreply: new incoming hwnd=%s count=%d matched=%d",
            key,
            len(cur) - matched,
            matched,
        )
        processed_new: list[str] = []
        ack = matched

        def acknowledge(index_exclusive: int) -> None:
            """Отметить обработанными видимые сообщения cur[:index_exclusive]."""
            nonlocal ack
            if index_exclusive <= ack:
                return
            with self._lock:
                st = self._states.setdefault(key, _WindowState())
                st.history = list(cur[:index_exclusive])
                for fp in cur[ack:index_exclusive]:
                    st.known[fp] = float(self._now())
            ack = index_exclusive

        for idx in range(matched, len(cur)):
            sender, text, fp = entries[idx]
            # Две одинаковые новые реплики в одном скане — один ответ.
            if any(_fp_similarity(fp, old) >= 0.93 for old in processed_new):
                acknowledge(idx + 1)
                continue
            processed_new.append(fp)
            if not self.armed or sent >= MAX_REPLIES_PER_SCAN:
                break
            if not self._rate_ok(cfg):
                break
            found, rest = strip_wake_preserving(text, wake_words)
            if not found or not str(rest or "").strip():
                acknowledge(idx + 1)
                continue
            if not self._window_still_visible(window):
                # Окно исчезло/свернулось: не помечаем сообщение обработанным.
                break

            try:
                plan = self._policy.evaluate(str(rest))
            except Exception as exc:  # noqa: BLE001
                log.warning("autoreply policy failed: %s", type(exc).__name__)
                plan = None
            if (
                not isinstance(plan, ReplyPlan)
                or plan.action not in ("reply", "decline")
                or not isinstance(plan.text, str)
                or not plan.text.strip()
            ):
                plan = ReplyPlan("decline", REFUSAL_TEXT, "error")
            sender_label = _clean_sender(sender)

            try:
                result = self._send_fn(window, plan.text)
                if result is False:
                    raise RuntimeError("отправка отклонена")
            except Exception as exc:  # noqa: BLE001
                log.warning("autoreply send failed: %s", type(exc).__name__)
                acknowledge(idx + 1)
                with self._lock:
                    self._reply_times.append(float(self._now()))
                if plan.action == "decline":
                    self._emit(
                        "declined",
                        f"В чате вопрос не в моих полномочиях (автор: {sender_label}), "
                        "но ответить не удалось. Решение остаётся за вами.",
                    )
                else:
                    self._emit(
                        "error",
                        f"Не удалось ответить в чате (автор: {sender_label}): {_short_error(exc)}",
                    )
                sent += 1
                continue

            now = float(self._now())
            acknowledge(idx + 1)
            with self._lock:
                self._reply_times.append(now)
            sent += 1
            if plan.action == "decline":
                self._emit(
                    "declined",
                    f"В чате сообщение (автор: {sender_label}): это не в моих полномочиях. "
                    "Я отказалась и передаю решение вам.",
                )
            else:
                preview = plan.text if len(plan.text) <= 220 else plan.text[:217] + "…"
                self._emit("answered", f"Ответила в чате ({sender_label}): {preview}")
        return sent


__all__ = ["AutoResponder", "MAX_WINDOWS_PER_SCAN", "MAX_REPLIES_PER_SCAN"]
