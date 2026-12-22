"""Мия 3.2: рабочие помощники — матрица Эйзенхауэра, заметка из буфера, бэкап.

Три настольных навыка без сети и без правки исходных данных:

* **Матрица Эйзенхауэра** — открытые задачи из ``NotesStore`` раскладываются
  на «Важно и срочно», «Важно, но не срочно», «Срочно, но не важно» и
  «Не важно и не срочно».  Важное = ``priority == "high"``, срочное =
  срок не позже завтра (или просрочен).  Только чтение.
* **Заметка из буфера** — текст берётся исключительно через
  ``tools.call("clipboard", {"action": "get"})`` и сохраняется в
  ``NotesStore`` как ``note`` (до 300 символов; длинный текст обрезается с
  предупреждением).  Содержимое буфера не логируется и не печатается целиком.
* **Резервная копия** — zip в ``BACKUP_DIR`` (``backups/``): все
  ``config/*.json`` кроме ``secret.json`` (никогда!), ``music/library.json``
  (если есть) и ``manifest.txt``.  Имя уникальное: ``mia-backup-ГГГГММДД-ЧЧММСС.zip``
  с суффиксом ``-2`` при совпадении; запись атомарная.

Публичная точка входа — ``handle(text, *, now=None, cfg=None) -> str | None``.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import tempfile
import threading
import time
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from ..config import ROOT
from . import tools

log = logging.getLogger("deskhelp")

BACKUP_DIR = ROOT / "backups"
CONFIG_DIR = ROOT / "config"
MUSIC_LIBRARY_PATH = ROOT / "music" / "library.json"

_INITIAL_ROOT = ROOT
_INITIAL_BACKUP_DIR = BACKUP_DIR
_INITIAL_CONFIG_DIR = CONFIG_DIR
_INITIAL_MUSIC_LIBRARY_PATH = MUSIC_LIBRARY_PATH

QUADRANTS = (
    "Важно и срочно",
    "Важно, но не срочно",
    "Срочно, но не важно",
    "Не важно и не срочно",
)
MAX_TASK_TEXT = 300
MAX_NOTE_TEXT = 300
CLIPBOARD_PREVIEW = 80
PathLike = str | os.PathLike | None

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_SPACE_RE = re.compile(r"\s+")
_POLITE_PREFIX_RE = re.compile(
    r"^\s*(?:пожалуйста|будь\s+добр[а]?|спасибо)[\s,:-]+", re.IGNORECASE
)
_POLITE_SUFFIX_RE = re.compile(
    r"[\s,:-]+(?:пожалуйста|будь\s+добр[а]?|спасибо)[\s.!?…]*$", re.IGNORECASE
)
_POLITE_WORD_RE = re.compile(r"\b(?:пожалуйста|будь\s+добр[а]?|спасибо)\b", re.IGNORECASE)
_WAKE_PREFIX_RE = re.compile(r"^(?:мия|миа|кити|deepseek)[\s,!.:;—–-]+", re.IGNORECASE)

_PRIORITY_RANK = {"high": 0, "normal": 1, "low": 2}
_PRIORITY_LABEL = {"high": "высокий приоритет", "low": "низкий приоритет"}


# ------------------------------------------------------------------- helpers
def _clean_text(value: Any, limit: int = 300) -> str:
    text = str(value or "").replace("\x00", " ")
    text = _CTRL_RE.sub(" ", text)
    text = _SPACE_RE.sub(" ", text).strip()
    return text[:limit].strip()


def _norm(value: Any) -> str:
    text = str(value or "").casefold().replace("ё", "е")
    return " ".join(re.findall(r"[a-zа-я0-9]+", text))


def _norm_phrase(value: Any) -> str:
    text = _strip_polite(_clean_text(value, 500)).casefold().replace("ё", "е")
    return _SPACE_RE.sub(" ", text).strip().strip(" .,!?…;:—-")


def _strip_polite(value: Any) -> str:
    text = str(value or "").strip()
    for _ in range(2):
        updated = _POLITE_PREFIX_RE.sub("", text)
        updated = _POLITE_SUFFIX_RE.sub("", updated).strip()
        if updated == text:
            break
        text = updated
    return text.strip()


def _as_now(now: Any = None) -> datetime:
    if now is None:
        return datetime.now()
    if isinstance(now, datetime):
        dt = now
    elif isinstance(now, date):
        dt = datetime(now.year, now.month, now.day)
    elif isinstance(now, (int, float)):
        try:
            dt = datetime.fromtimestamp(float(now))
        except (OverflowError, OSError, ValueError):
            return datetime.now()
    else:
        try:
            dt = datetime.fromisoformat(str(now).strip())
        except (TypeError, ValueError):
            return datetime.now()
    if dt.tzinfo is not None:
        dt = dt.replace(tzinfo=None)
    return dt


def _maybe_float(value: Any) -> float:
    try:
        number = float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) else 0.0


def _plural(number: Any, one: str, few: str, many: str) -> str:
    try:
        value = float(number)
    except (TypeError, ValueError):
        value = 0.0
    if not float(value).is_integer():
        return few
    n = abs(int(value))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def _clean_limit(value: Any, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(0, number)


def _parse_due(value: Any) -> date | None:
    raw = str(value or "").strip()
    if len(raw) < 10:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


# ======================================================== Eisenhower matrix
def _default_notes_store(path: PathLike = None) -> Any:
    from .notes import NotesStore

    return NotesStore(path=path) if path not in (None, "") else NotesStore()


def _open_tasks(store: Any) -> list[dict]:
    loaded: Any = []
    try:
        loaded = store.load()
    except Exception:
        try:
            loaded = store.list(kind="task", include_done=False, limit=10000)
        except Exception:
            loaded = []
    out: list[dict] = []
    if isinstance(loaded, list):
        for item in loaded:
            if (
                isinstance(item, dict)
                and item.get("kind") == "task"
                and not item.get("done")
            ):
                out.append(dict(item))
    return out


def _sort_task_key(pair: tuple[int, dict], today: date) -> tuple:
    index, task = pair
    due = _parse_due(task.get("due"))
    due_key = due.toordinal() if due is not None else 99999999
    priority = _PRIORITY_RANK.get(str(task.get("priority") or "normal").casefold(), 1)
    created = _maybe_float(task.get("created"))
    return (due_key, priority, -created, index)


def matrix_quadrants(
    notes_path: PathLike = None,
    *,
    now: Any = None,
    store: Any = None,
) -> dict[str, list[dict]]:
    """Разложить открытые задачи по четырём квадрантам (без изменения данных)."""
    dt = _as_now(now)
    today = dt.date()
    source = store if store is not None else _default_notes_store(notes_path)
    buckets: dict[str, list[tuple[int, dict]]] = {title: [] for title in QUADRANTS}
    for index, task in enumerate(_open_tasks(source)):
        important = str(task.get("priority") or "normal").casefold() == "high"
        due = _parse_due(task.get("due"))
        urgent = due is not None and (due - today).days <= 1
        if important and urgent:
            title = QUADRANTS[0]
        elif important:
            title = QUADRANTS[1]
        elif urgent:
            title = QUADRANTS[2]
        else:
            title = QUADRANTS[3]
        buckets[title].append((index, task))
    result: dict[str, list[dict]] = {}
    for title in QUADRANTS:
        ordered = sorted(buckets[title], key=lambda pair: _sort_task_key(pair, today))
        result[title] = [dict(task) for _, task in ordered]
    return result


def _task_extras(task: dict) -> str:
    extras: list[str] = []
    due = _clean_text(task.get("due"), 40)
    if due:
        extras.append(f"срок {due}")
    priority = str(task.get("priority") or "normal").casefold()
    label = _PRIORITY_LABEL.get(priority)
    if label:
        extras.append(label)
    return f" ({', '.join(extras)})" if extras else ""


def eisenhower_matrix(
    notes_path: PathLike = None,
    *,
    now: Any = None,
    store: Any = None,
    limit: Any = 5,
) -> str:
    """Компактная русская матрица Эйзенхауэра (до ``limit`` дел в квадранте)."""
    groups = matrix_quadrants(notes_path, now=now, store=store)
    if not any(groups.values()):
        return "Открытых дел нет — матрица пустая, можно отдыхать."
    limit_int = _clean_limit(limit, 5)
    if limit_int <= 0:
        limit_int = 5
    lines = ["Матрица Эйзенхауэра:"]
    for title in QUADRANTS:
        tasks = groups.get(title) or []
        if not tasks:
            continue
        rendered: list[str] = []
        for task in tasks[:limit_int]:
            text = _clean_text(task.get("text"), MAX_TASK_TEXT)
            if not text:
                continue
            rendered.append(f"{text}{_task_extras(task)}")
        rest = len(tasks) - len(tasks[:limit_int])
        if rest > 0:
            rendered.append(f"…и ещё {rest}")
        if rendered:
            lines.append(f"{title}: {'; '.join(rendered)}.")
    if len(lines) == 1:
        return "Открытых дел нет — матрица пустая, можно отдыхать."
    return "\n".join(lines)


def _is_matrix_phrase(norm: str) -> bool:
    if not norm:
        return False
    if "эйзенхауэр" in norm or "eisenhower" in norm:
        return True
    if "матриц" in norm and ("дел" in norm or "задач" in norm or "важност" in norm):
        return True
    if "важност" in norm and "срочност" in norm and (
        "дел" in norm or "задач" in norm or "разлож" in norm or "разбер" in norm or "распредел" in norm
    ):
        return True
    patterns = (
        r"\bразложи\w*\s+(?:мне\s+)?(?:все\s+)?(?:дел\w*|задач\w*)\s+по\s+важност\w*",
        r"\bчто\s+делать\s+(?:мне\s+)?в\s+первую\s+очередь\b",
        r"\bс\s+чего\s+(?:мне\s+)?начать\s+(?:с\s+)?(?:дел\w*|задач\w*)\b",
        r"\bчто\s+делать\s+первым\b",
    )
    return any(re.search(pattern, norm) for pattern in patterns)


# ========================================================= clipboard -> note
_CLIPBOARD_ERROR_PREFIXES = (
    "буфер обмена недоступен",
    "не смогла обратиться к буферу",
    "прямое управление отключено",
    "инструмента clipboard нет",
    "ошибка выполнения",
    "неверные аргументы",
    "не поняла действие",
    "ошибка",
    "не удалось",
    "не получилось",
)


def _preview(text: Any, limit: int = CLIPBOARD_PREVIEW) -> str:
    value = _clean_text(text, limit + 1)
    if len(value) <= limit:
        return value
    return (value[: limit - 1].rstrip() + "…")[:limit]


def _parse_clipboard_reply(reply: Any) -> tuple[str | None, str]:
    """Вернуть ``(текст, "")`` либо ``(None, "error"/"empty")``."""
    if not isinstance(reply, str):
        return None, "error"
    raw = reply
    text = reply
    if raw.startswith("в буфере обмена:"):
        text = raw[len("в буфере обмена:"):].lstrip("\r\n")
    else:
        lowered = raw.strip().casefold()
        if any(lowered.startswith(prefix) for prefix in _CLIPBOARD_ERROR_PREFIXES):
            return None, "error"
    if not text.strip():
        return None, "empty"
    if text.strip().casefold() == "(пусто)":
        return None, "empty"
    return text, ""


def save_clipboard_note(
    *,
    store: Any = None,
    notes_path: PathLike = None,
    fetch: Callable[[], Any] | None = None,
) -> str:
    """Прочитать буфер через ``tools.call("clipboard", {"action": "get"})`` и сохранить заметку."""
    try:
        if fetch is not None:
            reply = fetch()
        else:
            reply = tools.call("clipboard", {"action": "get"})
    except Exception as exc:  # noqa: BLE001
        log.warning("deskhelp: clipboard read failed: %s", type(exc).__name__)
        return "Не получилось прочитать буфер обмена — попробуй ещё раз."
    text, error = _parse_clipboard_reply(reply)
    if error == "error":
        return "Не получилось прочитать буфер обмена — похоже, доступ к нему сейчас закрыт."
    if error == "empty" or text is None:
        return "Буфер обмена пуст — нечего сохранять в заметки."

    cleaned_full = _clean_text(text, 50000)
    if not cleaned_full:
        return "Буфер обмена пуст — нечего сохранять в заметки."
    truncated = len(cleaned_full) > MAX_NOTE_TEXT
    to_store = cleaned_full[:MAX_NOTE_TEXT].strip() if truncated else cleaned_full
    if not to_store:
        return "Буфер обмена пуст — нечего сохранять в заметки."
    try:
        target_store = store if store is not None else _default_notes_store(notes_path)
        entry, created = target_store.add(to_store, "note")
    except Exception as exc:  # noqa: BLE001
        log.warning("deskhelp: clipboard note save failed: %s", type(exc).__name__)
        return "Не получилось сохранить заметку из буфера — проверь доступ к файлу заметок."
    saved_text = str((entry or {}).get("text") or to_store)
    preview = _preview(saved_text, CLIPBOARD_PREVIEW)
    prefix = "Сохранила в заметки" if created else "Такая заметка уже есть"
    answer = f"{prefix}: «{preview}»."
    if truncated:
        answer += " Текст был длиннее 300 символов — запись обрезана."
    return answer


def _is_clipboard_note_phrase(norm: str) -> bool:
    if not norm or "буфер" not in norm or "заметк" not in norm:
        return False
    if norm.startswith(("покажи", "расскажи", "что ", "какие ")):
        return False
    if "из буфера" in norm:
        return True
    return any(
        verb in norm
        for verb in ("сохран", "запис", "запиш", "сдела", "созда", "добав", "оформ", "преврат")
    )


# =================================================================== backup
_BACKUP_LOCK = threading.RLock()


def _backup_config_dir(override: PathLike = None) -> Path:
    if override not in (None, ""):
        return Path(override)
    if CONFIG_DIR != _INITIAL_CONFIG_DIR:
        return Path(CONFIG_DIR)
    if ROOT != _INITIAL_ROOT:
        return Path(ROOT) / "config"
    if BACKUP_DIR != _INITIAL_BACKUP_DIR:
        # Если в тестах подменён только BACKUP_DIR, данные ищем рядом с ним.
        return Path(BACKUP_DIR).parent / "config"
    return Path(CONFIG_DIR)


def _backup_music_path(override: PathLike = None) -> Path:
    if override not in (None, ""):
        return Path(override)
    if MUSIC_LIBRARY_PATH != _INITIAL_MUSIC_LIBRARY_PATH:
        return Path(MUSIC_LIBRARY_PATH)
    if ROOT != _INITIAL_ROOT:
        return Path(ROOT) / "music" / "library.json"
    if BACKUP_DIR != _INITIAL_BACKUP_DIR:
        return Path(BACKUP_DIR).parent / "music" / "library.json"
    return Path(MUSIC_LIBRARY_PATH)


def _backup_target_dir(override: PathLike = None) -> Path:
    if override not in (None, ""):
        return Path(override)
    if BACKUP_DIR != _INITIAL_BACKUP_DIR:
        return Path(BACKUP_DIR)
    if ROOT != _INITIAL_ROOT:
        return Path(ROOT) / "backups"
    return Path(BACKUP_DIR)


def _write_zip_unique(
    target_dir: Path,
    prefix: str,
    suffix: str,
    entries: list[tuple[str, bytes]],
    manifest: str,
) -> Path:
    with _BACKUP_LOCK:
        target_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{prefix}.", suffix=".tmp", dir=str(target_dir)
        )
        tmp_path = Path(tmp_name)
        reserved: Path | None = None
        try:
            with os.fdopen(fd, "wb") as raw:
                with zipfile.ZipFile(raw, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                    for arcname, data in entries:
                        archive.writestr(arcname, data)
                    archive.writestr("manifest.txt", manifest.encode("utf-8"))
                raw.flush()
                os.fsync(raw.fileno())
            for index in range(1, 1000):
                name = (
                    f"{prefix}{suffix}"
                    if index == 1
                    else f"{prefix}-{index}{suffix}"
                )
                candidate = target_dir / name
                try:
                    reserve_fd = os.open(
                        candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY
                    )
                except FileExistsError:
                    continue
                os.close(reserve_fd)
                reserved = candidate
                os.replace(tmp_path, candidate)
                reserved = None
                return candidate
            raise OSError("cannot pick a unique backup file name")
        except BaseException:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            if reserved is not None:
                try:
                    reserved.unlink(missing_ok=True)
                except OSError:
                    pass
            raise


def create_backup(
    *,
    backup_dir: PathLike = None,
    config_dir: PathLike = None,
    music_library: PathLike = None,
    now: Any = None,
) -> dict:
    """Создать zip-бэкап данных (config/*.json без secret.json + music/library.json + manifest)."""
    dt = _as_now(now)
    config_root = _backup_config_dir(config_dir)
    music_path = _backup_music_path(music_library)
    target_dir = _backup_target_dir(backup_dir)

    entries: list[tuple[str, bytes]] = []
    skipped: list[str] = []
    config_files: list[Path] = []
    try:
        if config_root.is_dir():
            config_files = sorted(
                (
                    path
                    for path in config_root.glob("*.json")
                    if path.is_file()
                ),
                key=lambda path: path.name.casefold(),
            )
    except OSError:
        config_files = []

    for path in config_files:
        if path.name.casefold() == "secret.json":
            skipped.append("config/secret.json (секреты не включаются)")
            continue
        arcname = f"config/{path.name}"
        try:
            data = path.read_bytes()
        except OSError:
            skipped.append(f"{arcname} (не удалось прочитать)")
            continue
        entries.append((arcname, data))
    if "config/secret.json (секреты не включаются)" not in skipped:
        skipped.append("config/secret.json (секреты не включаются)")
    try:
        if (config_root / "history.jsonl").exists():
            skipped.append("config/history.jsonl (история диалогов не включается)")
    except OSError:
        pass
    try:
        if music_path.is_file():
            entries.append(("music/library.json", music_path.read_bytes()))
    except OSError:
        skipped.append("music/library.json (не удалось прочитать)")

    manifest_lines = [
        "Резервная копия Мии",
        f"Дата: {dt.strftime('%Y-%m-%d %H:%M')}",
        f"Файлов данных: {len(entries)}",
        "",
        "Включено:",
    ]
    if entries:
        for arcname, data in entries:
            manifest_lines.append(f"- {arcname} ({len(data)} байт)")
    else:
        manifest_lines.append("- (файлов данных нет)")
    manifest_lines.extend(["", "Не включено:"])
    for line in dict.fromkeys(skipped):
        manifest_lines.append(f"- {line}")
    manifest_lines.append("- exports/*.md и прочие личные файлы в архив не входят")
    manifest_lines.append("- секреты не включены")
    manifest = "\n".join(manifest_lines) + "\n"

    target = _write_zip_unique(
        target_dir,
        f"mia-backup-{dt.strftime('%Y%m%d-%H%M%S')}",
        ".zip",
        entries,
        manifest,
    )
    return {
        "path": target,
        "files": [arcname for arcname, _ in entries],
        "count": len(entries),
        "skipped": list(dict.fromkeys(skipped)),
        "manifest": manifest,
    }


_BACKUP_PHRASE_RES = (
    re.compile(r"\bбэкап\w*\b"),
    re.compile(r"\bбэкап\b"),
    re.compile(r"\bbackup\w*\b"),
    re.compile(r"\bрезервн\w*\s+копи\w*"),
    re.compile(r"\bрезервную\s+копию\b"),
)


def _is_backup_phrase(norm: str) -> bool:
    return bool(norm) and any(regex.search(norm) for regex in _BACKUP_PHRASE_RES)


# ================================================================ entry point
def _handle_backup(dt: datetime) -> str:
    try:
        result = create_backup(now=dt)
    except Exception as exc:  # noqa: BLE001
        log.warning("deskhelp: backup failed: %s", type(exc).__name__)
        return "Не получилось создать резервную копию — проверь доступ к папке backups."
    count = int(result.get("count") or 0)
    total = count + 1  # + manifest.txt
    return (
        f"Бэкап готов: {result.get('path')}. Файлов: {count} "
        f"(плюс manifest.txt, всего {total} в архиве). Только данные: "
        "секреты не включены, history.jsonl и экспорт пропущены."
    )


def handle(text: str, *, now: Any = None, cfg: Any = None) -> str | None:
    """Обработать фразу про матрицу дел, заметку из буфера или бэкап.

    Возвращает короткий русский ответ или ``None``, если фраза не наша.
    Наружу не бросает, содержимое буфера и пользовательский текст не логирует.
    """
    try:
        if not isinstance(text, str):
            return None
        clean = _strip_polite(_clean_text(text, 500))
        clean = _strip_polite(_WAKE_PREFIX_RE.sub("", clean))
        clean = _SPACE_RE.sub(" ", _POLITE_WORD_RE.sub(" ", clean)).strip(" .,;:—-")
        if not clean:
            return None
        norm = _norm_phrase(clean)
        dt = _as_now(now)
        if _is_backup_phrase(norm):
            return _handle_backup(dt)
        if _is_clipboard_note_phrase(norm):
            return save_clipboard_note()
        if _is_matrix_phrase(norm):
            try:
                return eisenhower_matrix(now=dt)
            except Exception as exc:  # noqa: BLE001
                log.warning("deskhelp: matrix failed: %s", type(exc).__name__)
                return "Не получилось разложить дела по матрице — проверь доступ к заметкам."
        return None
    except Exception as exc:  # noqa: BLE001
        log.warning("deskhelp.handle failed: %s", type(exc).__name__)
        return None


__all__ = [
    "BACKUP_DIR",
    "CONFIG_DIR",
    "MUSIC_LIBRARY_PATH",
    "QUADRANTS",
    "create_backup",
    "eisenhower_matrix",
    "handle",
    "matrix_quadrants",
    "save_clipboard_note",
]
