"""Ask the vision-capable DeepSeek model about a screenshot.

DeepSeek V4 exposes image input on ``deepseek-flash`` (``input_modalities``:
``["text", "image"]``), so the screenshot goes to the same provider the assistant
already uses — no extra keys, no local OCR dependencies.

The module is deliberately synchronous: the agent tool loop calls it from a
worker thread, and one screen look costs a single request.
"""
from __future__ import annotations

import logging
import os
import time
from typing import Any

import requests

from app.config import Config, api_key

from .capture import Shot, grab, grab_rect, save_debug

log = logging.getLogger("vision.look")

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-flash"
REQUEST_TIMEOUT = 90.0
MAX_TOKENS = 1200

SYSTEM_PROMPT = (
    "Ты — зрение голосового ассистента Мии, которая живёт на рабочем столе Windows. "
    "Пользователь прислал снимок своего экрана; отвечай по-русски и только по тому, "
    "что реально видно на картинке.\n"
    "Правила:\n"
    "1) Ничего не выдумывай: если деталей не видно, так и скажи.\n"
    "2) Если просят прочитать текст — приводи его дословно; длинный текст сокращай "
    "до самого важного (заголовки, ошибки, цифры), но не пересказывай своими словами, "
    "когда нужна точность.\n"
    "3) Отвечай коротко, 1–4 предложения, если не попросили подробнее: ответ "
    "озвучивается голосом.\n"
    "4) Называй окна и программы, которые видишь; если видно ошибку — процитируй её.\n"
    "5) Если пользователь просит найти что-то на экране (кнопку, поле, текст) — "
    "укажи, где это находится (сверху, слева, в центре и т.п.).\n"
    "6) Не смешивай содержимое разных окон: если на снимке несколько окон, указывай, "
    "о каком окне твой ответ. Если нужное содержимое перекрыто другим окном или его "
    "не видно — честно скажи об этом."
)

QUESTION_DEFAULT = "Что сейчас на экране? Кратко опиши главное и зачитай важный текст."


class VisionError(RuntimeError):
    """User-facing failure while looking at the screen."""


# --------------------------------------------------------------------------- #
# окна: поиск цели, служебные оболочки, контекст для модели
# --------------------------------------------------------------------------- #
MAX_INVENTORY = 12

_SERVICE_TITLES = frozenset(
    {
        "program manager",
        "пуск",
        "search",
        "поиск",
        "windows input experience",
        "windows search",
        "start",
        "начните поиск",
        "task view",
        "представление задач",
        "переключение задач",
        "панель ввода windows",
    }
)
_SERVICE_PROCESSES = frozenset(
    {
        "searchhost.exe",
        "searchapp.exe",
        "searchui.exe",
        "startmenuexperiencehost.exe",
        "shellexperiencehost.exe",
        "textinputhost.exe",
        "lockapp.exe",
        "cortana.exe",
    }
)

# Дружеские русские названия → латинские имена процессов/заголовков. Нужны
# только если буквальная подстрока не нашлась: «Телеграм» → «telegram».
_QUERY_ALIASES = {
    "телеграм": "telegram",
    "телеграмм": "telegram",
    "блокнот": "notepad",
    "хром": "chrome",
    "гугл хром": "chrome",
    "калькулятор": "calc",
    "ворд": "winword",
    "эксель": "excel",
    "проводник": "explorer",
    "паинт": "mspaint",
    "пейнт": "mspaint",
    "фаерфокс": "firefox",
    "файрфокс": "firefox",
    "дискорд": "discord",
    "стим": "steam",
    "ватсап": "whatsapp",
    "зум": "zoom",
}


def _win_get(window: Any, name: str, default: Any = None) -> Any:
    """Поле WindowInfo-подобного объекта или dict."""
    if isinstance(window, dict):
        return window.get(name, default)
    return getattr(window, name, default)


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _norm(value: Any) -> str:
    return str(value or "").strip().casefold()


def _process_base(value: Any) -> str:
    text = str(value or "").strip().replace("\\", "/")
    return text.rsplit("/", 1)[-1].casefold()


def _process_stem(value: Any) -> str:
    base = _process_base(value)
    return base[:-4] if base.endswith(".exe") else base


def _is_service_window(window: Any) -> bool:
    """Служебная оболочка Windows / пустое окно: смотреть на неё бессмысленно."""
    title = _norm(_win_get(window, "title"))
    if not title:
        return True
    if title in _SERVICE_TITLES:
        return True
    return _process_base(_win_get(window, "process_name")) in _SERVICE_PROCESSES


def _rect_ok(rect: Any) -> bool:
    if rect is None:
        return False
    try:
        values = list(rect)
    except TypeError:
        return False
    if len(values) != 4:
        return False
    try:
        left, top, right, bottom = (int(value) for value in values)
    except (TypeError, ValueError):
        return False
    return right - left > 0 and bottom - top > 0


def _format_rect(rect: Any) -> str:
    if not _rect_ok(rect):
        return "прямоугольник неизвестен"
    left, top, right, bottom = (int(value) for value in rect)
    return f"({left}, {top}, {right}, {bottom})"


def _is_candidate(window: Any, exclude_pid: Any) -> bool:
    """Видимое не-своё и не служебное окно-кандидат."""
    if _is_service_window(window):
        return False
    if bool(_win_get(window, "minimized", False)):
        return False
    try:
        own = int(exclude_pid)
    except (TypeError, ValueError):
        own = -1
    return _as_int(_win_get(window, "process_id")) != own


def pick_target_window(
    windows: Any,
    query: str = "",
    foreground_hwnd: int = 0,
    exclude_pid: int = os.getpid(),
) -> Any | None:
    """Выбрать окно для снимка среди WindowInfo-подобных объектов.

    ``windows`` — в z-порядке сверху вниз (как отдаёт
    ``app.desktop.list_windows``). ``query`` — подстрока заголовка или имени
    процесса (casefold): берётся самое верхнее подходящее окно. Пустой
    ``query``: foreground-окно, если оно не наше и не служебное, иначе самое
    верхнее видимое не-своё окно. Свои окна (``exclude_pid``) и служебные
    оболочки (Program Manager, Пуск, Search, Windows Input Experience…)
    пропускаются. ``None`` — подходящих окон нет.
    """
    candidates = [window for window in (windows or []) if _is_candidate(window, exclude_pid)]
    if not candidates:
        return None
    needle = _norm(query).strip("«»\"'„“”?.!")
    if needle:
        probes = [needle]
        alias = _QUERY_ALIASES.get(needle)
        if alias:
            probes.append(alias)
        for probe in probes:
            for window in candidates:
                title = _norm(_win_get(window, "title"))
                process = _norm(_win_get(window, "process_name"))
                stem = _process_stem(process)
                if probe in title or probe in process or (stem and probe in stem):
                    return window
        return None
    foreground = _as_int(foreground_hwnd)
    if not foreground:
        for window in candidates:
            if bool(_win_get(window, "foreground", False)):
                foreground = _as_int(_win_get(window, "hwnd"))
                break
    if foreground:
        for window in candidates:
            if _as_int(_win_get(window, "hwnd")) == foreground:
                return window
    return candidates[0]


def format_window_context(
    windows: Any,
    *,
    exclude_pid: int = os.getpid(),
    foreground_hwnd: int = 0,
    target: Any = None,
) -> str:
    """Текст про окна для user-сообщения зрительной модели.

    ``target`` — окно, для которого сделан снимок (тогда пишем «Снимок сделан
    для окна „…“ …»); ``None`` — снимок всего экрана (предупреждаем, что окон
    может быть несколько). Инвентарь — до 12 видимых не-своих не-служебных
    окон сверху вниз: номер, заголовок, процесс, hwnd, прямоугольник, метка
    «[в фокусе]». Если в фокусе служебное окно Мии — отдельное предупреждение.
    Пустой список окон не ломает зрение: остаётся только общая инструкция.
    """
    windows_list = list(windows or [])
    own_pid = _as_int(exclude_pid) if exclude_pid is not None else -1
    foreground = _as_int(foreground_hwnd)
    if not foreground:
        for window in windows_list:
            if bool(_win_get(window, "foreground", False)):
                foreground = _as_int(_win_get(window, "hwnd"))
                break
    parts: list[str] = []

    if target is not None:
        if isinstance(target, str):
            title, process = target.strip(), ""
        else:
            title = str(_win_get(target, "title", "") or "").strip()
            process = str(_win_get(target, "process_name", "") or "").strip()
        parts.append(
            f"Снимок сделан для окна „{title}“ (процесс {process or 'неизвестен'}), "
            "это не обязательно активное окно."
        )
    else:
        parts.append(
            "На снимке может быть несколько окон; не смешивай их содержимое. "
            "Если вопрос об активном окне — отвечай по нему; называй окно, к которому относится ответ."
        )

    own_in_focus = False
    for window in windows_list:
        if _as_int(_win_get(window, "process_id")) != own_pid:
            continue
        hwnd = _as_int(_win_get(window, "hwnd"))
        if (foreground and hwnd == foreground) or bool(_win_get(window, "foreground", False)):
            own_in_focus = True
            break
    if own_in_focus:
        parts.append(
            "В фокусе сейчас служебное окно Мии; не путай его с рабочей программой."
        )

    visible = [
        window
        for window in windows_list
        if _is_candidate(window, own_pid) and _rect_ok(_win_get(window, "rect"))
    ][:MAX_INVENTORY]
    if visible:
        lines = ["Видимые окна (сверху вниз):"]
        for index, window in enumerate(visible, start=1):
            title = str(_win_get(window, "title", "") or "").strip()
            process = str(_win_get(window, "process_name", "") or "").strip()
            hwnd = _as_int(_win_get(window, "hwnd"))
            rect = _format_rect(_win_get(window, "rect"))
            mark = " [в фокусе]" if foreground and hwnd == foreground else ""
            lines.append(
                f"{index}. «{title}» — {process or 'процесс неизвестен'}, "
                f"hwnd {hwnd}, {rect}{mark}"
            )
        parts.append("\n".join(lines))
    return "\n".join(parts)


def _list_windows() -> list[Any]:
    """Ленивый вызов ``app.desktop.list_windows``; [] если рабочий стол недоступен."""
    try:
        from app.desktop import list_windows

        return list(list_windows() or [])
    except Exception as exc:  # noqa: BLE001 — без desktop зрение работает по-старому
        log.debug("vision: desktop.list_windows unavailable (%s)", type(exc).__name__)
        return []


def _foreground_hwnd(windows: Any) -> int:
    """hwnd активного окна: из флага WindowInfo.foreground, иначе из winapi."""
    for window in windows or []:
        if bool(_win_get(window, "foreground", False)):
            return _as_int(_win_get(window, "hwnd"))
    try:
        from app.desktop import winapi

        return _as_int(winapi.get_foreground_hwnd())
    except Exception:  # noqa: BLE001
        return 0


def _visible_titles(windows: Any, exclude_pid: Any, query: str = "") -> list[str]:
    items = [
        window
        for window in (windows or [])
        if _is_candidate(window, exclude_pid)
        and str(_win_get(window, "title", "") or "").strip()
    ]
    tokens = [token for token in _norm(query).split() if len(token) >= 2]

    def score(window: Any) -> int:
        text = _norm(_win_get(window, "title")) + " " + _norm(_win_get(window, "process_name"))
        return sum(1 for token in tokens if token in text)

    ranked = sorted(enumerate(items), key=lambda pair: (-score(pair[1]), pair[0]))
    titles: list[str] = []
    for _, window in ranked:
        title = str(_win_get(window, "title", "") or "").strip()
        if title and title not in titles:
            titles.append(title)
        if len(titles) >= 5:
            break
    return titles


def _window_not_found_message(query: str, windows: Any, exclude_pid: Any) -> str:
    titles = _visible_titles(windows, exclude_pid, query)
    base = f"Не нашла окно «{query}»."
    if titles:
        return base + " Видимые окна: " + ", ".join(f"«{title}»" for title in titles) + "."
    return base + " На экране нет подходящих видимых окон."


# --------------------------------------------------------------------------- #
# request building
# --------------------------------------------------------------------------- #
def _resolve_model(cfg: Config | None) -> str:
    from_env = os.environ.get("VISION_MODEL", "").strip()
    if from_env:
        return from_env
    value = str(getattr(cfg, "vision_model", "") or "").strip() if cfg else ""
    return value or DEFAULT_MODEL


def _resolve_base_url(cfg: Config | None) -> str:
    if cfg is not None:
        llm = cfg.get("llm") or {}
        base = str(llm.get("base_url") or "").strip()
        if base:
            return base.rstrip("/")
    return DEFAULT_BASE_URL


def build_payload(
    shot: Shot,
    question: str = "",
    model: str = DEFAULT_MODEL,
    system_prompt: str | None = None,
    max_tokens: int = MAX_TOKENS,
    disable_thinking: bool = False,
    windows_context: str = "",
) -> dict[str, Any]:
    """Build the chat-completions payload (kept pure for unit tests)."""
    asked = (question or "").strip() or QUESTION_DEFAULT
    context = f"Снимок экрана {shot.width}×{shot.height}."
    if shot.title:
        label = (
            "Активное окно"
            if not str(windows_context or "").strip() or shot.scope == "full"
            else "Окно на снимке"
        )
        context += f" {label}: «{shot.title}»."
    user_text = f"{asked}\n\n{context}"
    if str(windows_context or "").strip():
        user_text += "\n\n" + str(windows_context).strip()
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt or SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user_text},
                    {"type": "image_url", "image_url": {"url": shot.data_url}},
                ],
            },
        ],
        "max_tokens": int(max_tokens),
        "temperature": 0.2,
        "stream": False,
    }
    if disable_thinking:
        # deepseek-flash is a reasoning model. For structured vision extraction the
        # "thinking" phase can consume the whole token budget without returning
        # any JSON content. This mode is supported by the API and returns direct
        # answers (reasoning_content absent), making chat reading fast/reliable.
        payload["thinking"] = {"type": "disabled"}
    return payload


def _extract_text(data: dict[str, Any]) -> str:
    try:
        message = data["choices"][0]["message"]
    except (KeyError, IndexError, TypeError) as exc:
        raise VisionError("модель вернула неожиданный ответ") from exc
    content = (message.get("content") or "").strip()
    if content:
        return content
    # Reasoning models sometimes fill only ``reasoning_content`` when the
    # budget is too small; surface that instead of returning silence.
    reasoning = (message.get("reasoning_content") or "").strip()
    if reasoning:
        raise VisionError("модель не успела ответить (только размышления) — попробуй ещё раз")
    raise VisionError("модель вернула пустой ответ")


# --------------------------------------------------------------------------- #
# public API
# --------------------------------------------------------------------------- #
def vision_available(cfg: Config | None = None) -> bool:
    """True when the screen can be looked at right now."""
    try:
        cfg = cfg or Config.load()
    except Exception:
        return False
    if not bool(getattr(cfg, "vision_enabled", True)):
        return False
    return bool(api_key(cfg))


def look_at_screen(
    question: str = "",
    scope: str = "full",
    cfg: Config | None = None,
    system_prompt: str | None = None,
    shot: Shot | None = None,
    max_tokens: int = MAX_TOKENS,
    disable_thinking: bool = True,
    *,
    window: str = "",
    include_windows: bool = True,
) -> str:
    """Capture a frame and return the model's Russian description of it.

    ``window`` — подстрока заголовка/имени процесса: снимок конкретного окна
    через ``grab_rect`` (фон не ворует, только visible non-own non-service).
    ``scope="window"`` без ``window`` — активное НЕ-своё окно: если в фокусе
    окно Мии, берётся самое верхнее видимое чужое окно. ``include_windows``
    добавляет в user-текст инвентарь видимых окон (до 12) и предупреждения,
    чтобы модель не смешивала окна. Готовый ``shot`` ведёт себя как раньше:
    desktop/снимок не трогаются, контекст окон не добавляется.

    Raises :class:`VisionError` with a user-facing message on failure.
    """
    started = time.monotonic()
    cfg = cfg or Config.load()
    if not bool(getattr(cfg, "vision_enabled", True)):
        raise VisionError("зрение экрана выключено в настройках (config/config.json: vision_enabled)")
    key = api_key(cfg)
    if not key:
        raise VisionError("нет ключа DeepSeek — не могу посмотреть на экран")

    max_width = int(getattr(cfg, "vision_max_width", 1600) or 1600)
    quality = int(getattr(cfg, "vision_jpeg_quality", 82) or 82)
    windows_context = ""
    if shot is None:
        query = str(window or "").strip()
        window_scope = str(scope or "full").strip().lower().startswith("window")
        own_pid = os.getpid()
        if query or window_scope:
            windows = _list_windows()
            foreground = _foreground_hwnd(windows)
            target = pick_target_window(
                windows, query=query, foreground_hwnd=foreground, exclude_pid=own_pid
            )
            if target is None:
                if query:
                    raise VisionError(_window_not_found_message(query, windows, own_pid))
                if windows:
                    raise VisionError(
                        "Не нашла подходящего окна для просмотра — на экране только служебные "
                        "окна Мии. Открой нужное окно или назови его."
                    )
                # desktop недоступен/пуст — прежний путь через активное окно
                shot = grab(scope=scope, max_width=max_width, quality=quality)
            else:
                title = str(_win_get(target, "title", "") or "").strip()
                rect = _win_get(target, "rect")
                if not _rect_ok(rect):
                    raise VisionError(
                        f"Не получилось снять окно «{title}»: у него пустые или некорректные "
                        "границы — возможно, окно свёрнуто или находится за пределами экрана."
                    )
                try:
                    shot = grab_rect(rect, title=title, max_width=max_width, quality=quality)
                except ValueError as exc:
                    raise VisionError(f"Не получилось снять окно «{title}»: {exc}") from exc
                except Exception as exc:  # noqa: BLE001
                    log.warning("vision: grab_rect failed (%s)", type(exc).__name__)
                    raise VisionError(
                        f"Не получилось снять окно «{title}» — попробуй ещё раз или назови другое окно."
                    ) from exc
                if include_windows:
                    windows_context = format_window_context(
                        windows, exclude_pid=own_pid, foreground_hwnd=foreground, target=target
                    )
        else:
            shot = grab(scope=scope, max_width=max_width, quality=quality)
            if include_windows:
                windows = _list_windows()
                foreground = _foreground_hwnd(windows)
                windows_context = format_window_context(
                    windows, exclude_pid=own_pid, foreground_hwnd=foreground
                )
    save_debug(shot)

    model = _resolve_model(cfg)
    payload = build_payload(
        shot,
        question,
        model,
        system_prompt=system_prompt,
        max_tokens=max_tokens,
        disable_thinking=disable_thinking,
        windows_context=windows_context,
    )
    url = f"{_resolve_base_url(cfg)}/chat/completions"
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    last_error: Exception | None = None
    for attempt in range(2):
        try:
            response = requests.post(url, json=payload, headers=headers, timeout=REQUEST_TIMEOUT)
        except (requests.Timeout, requests.ConnectionError) as exc:
            last_error = exc
            if attempt == 0:
                time.sleep(1.0)
                continue
            raise VisionError("не удалось связаться с DeepSeek — проверь интернет") from exc

        if response.status_code == 401:
            raise VisionError("DeepSeek отклонил ключ (401)")
        if response.status_code == 402:
            raise VisionError("на балансе DeepSeek закончились средства (402)")
        if response.status_code == 413:
            raise VisionError("скриншот получился слишком большим (413)")
        if response.status_code >= 400:
            if (
                response.status_code in (400, 422)
                and attempt == 0
                and "thinking" in payload
            ):
                # Старый/нестандартный OpenAI-совместимый endpoint может не знать
                # параметр thinking — пробуем без него, чтобы не ломать зрение.
                log.warning(
                    "vision API rejected thinking=disabled (%s), retrying without it",
                    response.status_code,
                )
                payload = {key: value for key, value in payload.items() if key != "thinking"}
                continue
            raise VisionError(f"ошибка DeepSeek {response.status_code}: {response.text[:200]}")
        try:
            data = response.json()
        except ValueError as exc:
            raise VisionError("DeepSeek вернул не JSON") from exc

        text = _extract_text(data)
        log.info(
            "vision: %r -> %d chars in %.2fs (%s, model=%s)",
            (question or QUESTION_DEFAULT)[:60],
            len(text),
            time.monotonic() - started,
            shot.scope,
            model,
        )
        return text

    raise VisionError("не удалось посмотреть на экран") from last_error
