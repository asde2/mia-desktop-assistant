"""Мия 3.2: личное — дни рождения, вода и привычки.

Три небольших локальных трекера в ``config/*.json``:

* :class:`BirthdayStore` (``birthdays.json``) — имя, день, месяц, год (или
  ``None``), created.  Повтор обновляет запись, 29 февраля хранится без года
  и в невисокосные годы «наступает» 1 марта; невалидные даты не пишутся.
* :class:`WaterStore` (``water.json``) — по дате мл и стаканы (стакан = 250 мл),
  цель по умолчанию 8 стаканов (2000 мл).  Никаких медицинских советов.
* :class:`HabitsStore` (``habits.json``) — привычка ``{id, name, created,
  dates_done, streak}``; серия — последовательные дни до сегодня (если
  сегодня не отмечено — до вчера), отметка за день идемпотентна.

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
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from ..config import ROOT

log = logging.getLogger("personal")

BIRTHDAYS_PATH = ROOT / "config" / "birthdays.json"
WATER_PATH = ROOT / "config" / "water.json"
HABITS_PATH = ROOT / "config" / "habits.json"

GLASS_ML = 250
DEFAULT_GOAL_GLASSES = 8
MAX_GOAL_GLASSES = 50
MAX_DAY_ML = 50000
MAX_HABITS = 100
MAX_HABIT_NAME = 100
PathLike = str | os.PathLike | None

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_SPACE_RE = re.compile(r"\s+")
_WORD_RE = re.compile(r"[a-zа-яё0-9]+", re.IGNORECASE)
_POLITE_PREFIX_RE = re.compile(
    r"^\s*(?:пожалуйста|будь\s+добр[а]?|спасибо)[\s,:-]+", re.IGNORECASE
)
_POLITE_SUFFIX_RE = re.compile(
    r"[\s,:-]+(?:пожалуйста|будь\s+добр[а]?|спасибо)[\s.!?…]*$", re.IGNORECASE
)
_POLITE_WORD_RE = re.compile(r"\b(?:пожалуйста|будь\s+добр[а]?|спасибо)\b", re.IGNORECASE)
_WAKE_PREFIX_RE = re.compile(r"^(?:мия|миа|кити|deepseek)[\s,!.:;—–-]+", re.IGNORECASE)

_MONTHS_GEN = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)
_MONTH_PREFIXES = (
    ("январ", 1), ("феврал", 2), ("март", 3), ("апрел", 4), ("май", 5),
    ("мая", 5), ("мае", 5), ("маю", 5), ("июн", 6), ("июл", 7),
    ("август", 8), ("сентябр", 9), ("октябр", 10), ("ноябр", 11),
    ("декабр", 12),
)

_WORD_NUMBERS = {
    "один": 1, "одну": 1, "одна": 1, "два": 2, "две": 2, "три": 3,
    "четыре": 4, "пять": 5, "шесть": 6, "семь": 7, "восемь": 8,
    "девять": 9, "десять": 10, "одиннадцать": 11, "двенадцать": 12,
    "пятнадцать": 15, "двадцать": 20, "тридцать": 30,
}

_RU_ENDINGS = tuple(
    sorted(
        {
            "иями", "ями", "ами", "его", "ого", "ому", "ему", "ыми", "ими",
            "ешь", "ишь", "ете", "ите", "ется", "ются", "ая", "яя", "ое", "ее",
            "ые", "ие", "ый", "ий", "ой", "ей", "ую", "юю", "ов", "ев",
            "ам", "ям", "ах", "ях", "ом", "ем", "ут", "ют", "ат", "ят", "ет",
            "ит", "ла", "ло", "ли", "ть", "ся", "сь", "а", "я", "о", "е", "у",
            "ю", "ы", "и", "ь", "й",
        },
        key=len,
        reverse=True,
    )
)

_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.RLock] = {}


# ------------------------------------------------------------------- helpers
def _clean_text(value: Any, limit: int = 300) -> str:
    text = str(value or "").replace("\x00", " ")
    text = _CTRL_RE.sub(" ", text)
    text = _SPACE_RE.sub(" ", text).strip()
    return text[:limit].strip()


def _norm(value: Any) -> str:
    text = str(value or "").casefold().replace("ё", "е")
    return " ".join(_WORD_RE.findall(text))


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


def _plural_years(number: int) -> str:
    return _plural(number, "год", "года", "лет")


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


def _lock_for(target: Path) -> threading.RLock:
    with _LOCKS_GUARD:
        try:
            key = os.path.normcase(os.path.abspath(str(target)))
        except OSError:
            key = str(target)
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[key] = lock
        return lock


def _write_json_locked(target: Path, data: dict) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _read_json(target: Path, logger_name: str) -> Any:
    """Прочитать JSON; отсутствие/битый файл → ``None`` (без исключения)."""
    logger = logging.getLogger(logger_name)
    try:
        raw = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        logger.warning("cannot read %s: %s", target.name, exc.__class__.__name__)
        return None
    if not raw.strip():
        return None
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        logger.warning("%s is not valid JSON; ignoring it", target.name)
        return None


def _new_id(seen: set[str] | None = None) -> str:
    for _ in range(64):
        candidate = uuid.uuid4().hex[:12]
        if seen is None or candidate not in seen:
            return candidate
    return uuid.uuid4().hex[:20]


def _stem_word(word: str, *, min_root: int = 3) -> str:
    value = str(word or "").casefold().replace("ё", "е")
    if len(value) <= min_root:
        return value
    for ending in _RU_ENDINGS:
        if value.endswith(ending) and len(value) - len(ending) >= min_root:
            return value[: -len(ending)]
    return value


# ================================================================ birthdays
_DOTTED_DATE_RE = re.compile(r"(?<!\d)(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?(?!\d)")
_ISO_DATE_RE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_WORD_DATE_RE = re.compile(
    r"(?<!\d)(\d{1,2})\s+"
    r"(январ\w*|феврал\w*|март\w*|апрел\w*|ма[йяею]\w*|июн\w*|июл\w*|август\w*|"
    r"сентябр\w*|октябр\w*|ноябр\w*|декабр\w*)"
    r"(?:\s+(\d{4})(?:\s*(?:года|г\.?))?)?(?!\w)",
    re.IGNORECASE,
)
_BIRTHDAY_TOPIC_RE = re.compile(
    r"(?:день|дня|дни|дней|дню|днём|днем)\s+(?:рождения|рожденья)\b",
    re.IGNORECASE,
)
_BIRTHDAY_ADD_VERB_RE = re.compile(
    r"^(?:запомни|запомните|запомнить|запиши|запишите|записать|добавь|добавьте|"
    r"добавить|сохрани|сохраните|сохранить|внеси|внесите|внести|отметь|отметьте|отметить)\b",
    re.IGNORECASE,
)
_BIRTHDAY_FORGET_RE = re.compile(
    r"\b(?:забудь|забудьте|забыть|удали|удалите|удалить|убери|уберите|убрать|сотри|стереть)\b",
    re.IGNORECASE,
)
_BIRTHDAY_QUESTION_RE = re.compile(
    r"\b(?:когда|какого|какой|сколько|через\s+сколько|какое\s+число)\b", re.IGNORECASE
)
_BIRTHDAY_LIST_CUES = (
    "у кого", "покажи", "список", "какие", "все дни", "все ближайшие", "напомни дни",
)
_BIRTHDAY_UPCOMING_CUES = ("скоро", "ближайш", "наступающ", "в этом месяце")


def _month_from_word(word: str) -> int | None:
    value = word.casefold().replace("ё", "е")
    for prefix, month in _MONTH_PREFIXES:
        if value.startswith(prefix):
            return month
    return None


def _valid_birthday(day: int, month: int, year: int | None) -> bool:
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return False
    if year is None:
        try:
            date(2024, month, day)  # 2024 високосный: 29 февраля допустимо
        except ValueError:
            return False
        return True
    if not (1900 <= year <= 2100):
        return False
    try:
        date(year, month, day)
    except ValueError:
        return False
    return True


def _normalize_year(raw: Any) -> tuple[bool, int | None]:
    if raw is None or raw == "":
        return True, None
    try:
        year = int(raw)
    except (TypeError, ValueError):
        return False, None
    if 0 <= year <= 99:
        year = 1900 + year if year >= 30 else 2000 + year
    if not (1900 <= year <= 2100):
        return False, None
    return True, year


def _extract_birthday_date(text: str) -> dict | None:
    """Найти дату в строке.  ``None`` — даты нет; ``{"ok": False}`` — невалидная."""
    candidates: list[tuple[int, str, tuple[int, int, Any]]] = []
    for match in _ISO_DATE_RE.finditer(text):
        candidates.append(
            (match.start(), match.group(0), (int(match.group(3)), int(match.group(2)), match.group(1)))
        )
    for match in _DOTTED_DATE_RE.finditer(text):
        candidates.append(
            (match.start(), match.group(0), (int(match.group(1)), int(match.group(2)), match.group(3)))
        )
    for match in _WORD_DATE_RE.finditer(text):
        month = _month_from_word(match.group(2))
        if month is None:
            continue
        candidates.append(
            (match.start(), match.group(0), (int(match.group(1)), month, match.group(3)))
        )
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    start, matched, (day, month, raw_year) = candidates[0]
    year_ok, year = _normalize_year(raw_year)
    if not year_ok or not _valid_birthday(day, month, year):
        return {"ok": False, "matched": _clean_text(matched, 60), "start": start}
    return {
        "ok": True,
        "day": day,
        "month": month,
        "year": year,
        "matched": _clean_text(matched, 60),
        "start": start,
        "length": len(matched),
    }


def _name_key(name: Any) -> str:
    return " ".join(_norm(name).split())


def _name_stem(name: Any) -> str:
    parts = _name_key(name).split()
    return " ".join(_stem_word(part, min_root=2) for part in parts)


def _name_match_score(entry_name: Any, query: Any) -> int:
    q_key, n_key = _name_key(query), _name_key(entry_name)
    if not q_key or not n_key:
        return 0
    if q_key == n_key:
        return 100
    q_stem, n_stem = _name_stem(query), _name_stem(entry_name)
    if q_stem and q_stem == n_stem:
        return 90
    if len(q_key) >= 3 and (q_key in n_key or n_key in q_key):
        return 80
    if q_stem and n_stem and len(q_stem) >= 2 and (q_stem in n_stem or n_stem in q_stem):
        return 70
    return 0


def _best_birthday(entries: list[dict], query: Any) -> dict | None:
    best_score = 0
    best: dict | None = None
    for entry in entries:
        score = _name_match_score(entry.get("name", ""), query)
        if score > best_score:
            best_score = score
            best = entry
    return best


def _clean_birthday_entries(items: Any) -> list[dict]:
    if not isinstance(items, list):
        return []
    out: list[dict] = []
    positions: dict[str, int] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        name = _clean_text(item.get("name"), 80).strip(" .,;:!?—–-\"'«»")
        if not name:
            continue
        try:
            day = int(item.get("day"))
            month = int(item.get("month"))
        except (TypeError, ValueError):
            continue
        raw_year = item.get("year")
        year_ok, year = _normalize_year(raw_year)
        if not year_ok or not _valid_birthday(day, month, year):
            continue
        created = _maybe_float(item.get("created") or item.get("ts"))
        entry = {
            "name": name,
            "day": day,
            "month": month,
            "year": year,
            "created": created,
        }
        key = _name_stem(name)
        if key in positions:
            old = out[positions[key]]
            entry["created"] = old.get("created", created)
            out[positions[key]] = entry
        else:
            positions[key] = len(out)
            out.append(entry)
    return out


class BirthdayStore:
    """Потокобезопасное хранилище дней рождения (атомарный tolerant JSON)."""

    def __init__(self, path: PathLike = None, now_fn: Callable[[], float] | None = None) -> None:
        self._explicit_path = Path(path) if path not in (None, "") else None
        self._now = now_fn or time.time

    @property
    def path(self) -> Path:
        if self._explicit_path is not None:
            return self._explicit_path
        return Path(BIRTHDAYS_PATH)

    def _read_locked(self, target: Path) -> list[dict]:
        data = _read_json(target, "personal")
        if isinstance(data, dict):
            items = data.get("birthdays")
            if items is None:
                items = data.get("items")
        elif isinstance(data, list):
            items = data
        else:
            items = None
        return _clean_birthday_entries(items)

    def load(self) -> list[dict]:
        target = self.path
        with _lock_for(target):
            return [dict(item) for item in self._read_locked(target)]

    def count(self) -> int:
        target = self.path
        with _lock_for(target):
            return len(self._read_locked(target))

    def find(self, name: Any) -> dict | None:
        target = self.path
        with _lock_for(target):
            best = _best_birthday(self._read_locked(target), name)
        return dict(best) if best is not None else None

    def add(
        self,
        name: Any,
        day: Any,
        month: Any,
        year: Any = None,
    ) -> tuple[dict | None, bool]:
        """Добавить или обновить запись.  Возвращает ``(entry, created)``."""
        cleaned = _clean_text(name, 80).strip(" .,;:!?—–-\"'«»")
        if not cleaned:
            return None, False
        try:
            day_i, month_i = int(day), int(month)
        except (TypeError, ValueError):
            return None, False
        year_ok, year_i = _normalize_year(year)
        if not year_ok or not _valid_birthday(day_i, month_i, year_i):
            return None, False
        key = _name_stem(cleaned)
        target = self.path
        with _lock_for(target):
            items = self._read_locked(target)
            for existing in items:
                if _name_stem(existing.get("name", "")) == key:
                    updated = dict(existing)
                    updated["name"] = cleaned
                    updated["day"] = day_i
                    updated["month"] = month_i
                    updated["year"] = year_i
                    items[items.index(existing)] = updated
                    self._write_locked(target, items)
                    return dict(updated), False
            entry = {
                "name": cleaned,
                "day": day_i,
                "month": month_i,
                "year": year_i,
                "created": _maybe_float(self._now()),
            }
            items.append(entry)
            self._write_locked(target, items)
            return dict(entry), True

    def remove(self, name: Any) -> int:
        query = _clean_text(name, 80)
        if not query:
            return 0
        target = self.path
        with _lock_for(target):
            items = self._read_locked(target)
            kept = [item for item in items if _name_match_score(item.get("name", ""), query) == 0]
            removed = len(items) - len(kept)
            if removed:
                self._write_locked(target, kept)
            return removed

    def clear(self) -> int:
        target = self.path
        with _lock_for(target):
            items = self._read_locked(target)
            if items:
                self._write_locked(target, [])
            return len(items)

    def _write_locked(self, target: Path, items: list[dict]) -> None:
        _write_json_locked(target, {"version": 1, "birthdays": items})


def _birthday_in_year(day: int, month: int, year: int) -> date:
    try:
        return date(year, month, day)
    except ValueError:
        # 29 февраля в невисокосный год «наступает» 1 марта.
        if month == 2 and day == 29:
            return date(year, 3, 1)
        return date(year, month, 28)


def _next_birthday(day: int, month: int, today: date) -> date:
    candidate = _birthday_in_year(day, month, today.year)
    if candidate < today:
        candidate = _birthday_in_year(day, month, today.year + 1)
    return candidate


def _birthday_date_label(entry: dict) -> str:
    label = f"{int(entry.get('day', 1))} {_MONTHS_GEN[int(entry.get('month', 1)) - 1]}"
    year = entry.get("year")
    if year:
        label += f" {int(year)}"
    return label


def _birthday_answer(entry: dict, today: date) -> str:
    name = str(entry.get("name") or "именинника")
    day = int(entry.get("day") or 1)
    month = int(entry.get("month") or 1)
    year = entry.get("year")
    nxt = _next_birthday(day, month, today)
    days = (nxt - today).days
    age = int(nxt.year - int(year)) if year else None
    plain_date = f"{day} {_MONTHS_GEN[month - 1]}"
    if days == 0:
        text = f"Сегодня день рождения {name} — {plain_date}"
        if age is not None:
            text += f", исполняется {age} {_plural_years(age)}"
        return text + "."
    text = f"День рождения {name} — {plain_date}"
    if year:
        text += f" {int(year)}"
    text += f". Через {days} {_plural(days, 'день', 'дня', 'дней')}"
    if age is not None:
        text += f" исполнится {age} {_plural_years(age)}"
    return text + "."


def _strip_birthday_name(value: Any) -> str:
    text = _clean_text(value, 100).strip(" .,;:!?—–-\"'«»")
    text = re.sub(
        r"^(?:(?:у|для|про|о|об|от|моего|моей|мое[йх])\s+)+", "", text, flags=re.IGNORECASE
    )
    text = re.sub(
        r"^(?:запомни|запиши|добавь|сохрани|внеси|отметь|забудь|удали|убери|сотри)\s+",
        "",
        text,
        flags=re.IGNORECASE,
    )
    return text.strip(" .,;:!?—–-\"'«»").strip()


def _extract_birthday_query_name(clean: str, match: re.Match) -> str:
    before = clean[: match.start()]
    after = clean[match.end():]
    after_name = _strip_birthday_name(after)
    if after_name and not _extract_birthday_date(after_name):
        return after_name
    before_clean = _strip_birthday_name(before)
    before_clean = re.sub(
        r"^(?:когда|сколько|какого|какой|числа|дней|день|дня|до|через|осталось|осталось\s+дней)\b[\s,:-]*",
        "",
        before_clean,
        flags=re.IGNORECASE,
    )
    before_clean = re.sub(
        r"^(?:когда|сколько|какого|какой|числа|дней|день|дня|до|через)\b[\s,:-]*",
        "",
        before_clean,
        flags=re.IGNORECASE,
    )
    return _strip_birthday_name(before_clean)


def _format_birthday_list(entries: list[dict], today: date) -> str:
    if not entries:
        return (
            "Дни рождения пока не записаны — скажи, например: "
            "«запомни день рождения мамы 5 мая»."
        )
    ordered = sorted(
        entries,
        key=lambda item: (
            _next_birthday(int(item["day"]), int(item["month"]), today),
            str(item.get("name") or "").casefold(),
        ),
    )
    lines = ["Дни рождения:"]
    for item in ordered:
        lines.append(f"• {item.get('name')} — {_birthday_date_label(item)}")
    return "\n".join(lines)


def _format_birthday_upcoming(entries: list[dict], today: date, window: int = 30) -> str:
    if not entries:
        return "Дни рождения пока не записаны."
    upcoming: list[tuple[int, dict]] = []
    for item in entries:
        nxt = _next_birthday(int(item["day"]), int(item["month"]), today)
        days = (nxt - today).days
        if 0 <= days <= window:
            upcoming.append((days, item))
    if not upcoming:
        return f"В ближайшие {window} дней дней рождения нет."
    upcoming.sort(key=lambda pair: (pair[0], str(pair[1].get("name") or "").casefold()))
    lines = [f"Скоро день рождения (в ближайшие {window} дней):"]
    for days, item in upcoming:
        label = _birthday_date_label(item)
        if days == 0:
            lines.append(f"• {item.get('name')} — сегодня, {label}!")
        else:
            lines.append(
                f"• {item.get('name')} — {label}, через {days} {_plural(days, 'день', 'дня', 'дней')}"
            )
    return "\n".join(lines)


def _handle_birthdays(clean: str, norm: str, dt: datetime) -> str | None:
    match = _BIRTHDAY_TOPIC_RE.search(clean)
    if match is None or "рожден" not in norm and "рождень" not in norm:
        return None
    today = dt.date()
    before = clean[: match.start()].strip()
    after = clean[match.end():].strip()
    plural_topic = bool(re.match(r"дни|дней", match.group(0), re.IGNORECASE))
    is_forget = bool(_BIRTHDAY_FORGET_RE.search(norm))
    is_question = bool(_BIRTHDAY_QUESTION_RE.search(norm))
    list_cue = any(cue in norm for cue in _BIRTHDAY_LIST_CUES) or plural_topic
    upcoming_cue = any(cue in norm for cue in _BIRTHDAY_UPCOMING_CUES)

    try:
        store = BirthdayStore(now_fn=lambda: dt.timestamp())
        if is_forget:
            name = _extract_birthday_query_name(clean, match)
            if not name:
                return "Чей день рождения забыть? Например: «забудь день рождения мамы»."
            removed = store.remove(name)
            if removed:
                return f"Забыла день рождения: {name}."
            if store.count() == 0:
                return "Дни рождения пока не записаны."
            return f"Не нашла день рождения про «{name}»."

        if list_cue or (upcoming_cue and not is_question) or (
            "у кого" in norm and not is_question
        ):
            entries = store.load()
            if upcoming_cue:
                return _format_birthday_upcoming(entries, today, window=30)
            return _format_birthday_list(entries, today)

        if is_question:
            name = _extract_birthday_query_name(clean, match)
            if not name:
                return "У кого именно? Скажи, например: «когда день рождения у мамы?»"
            entry = store.find(name)
            if entry is None:
                return f"Не нашла день рождения про «{name}». Можешь записать: «запомни день рождения {name} 5 мая»."
            return _birthday_answer(entry, today)

        # Добавление / обновление записи.
        before_clean = _strip_birthday_name(before)
        verb_match = _BIRTHDAY_ADD_VERB_RE.match(before_clean)
        if verb_match:
            before_clean = _strip_birthday_name(before_clean[verb_match.end():])
        elif before and before_clean and not _BIRTHDAY_ADD_VERB_RE.match(before.strip()):
            # «напомни ...» и прочие чужие глаголы не перехватываем.
            if not re.match(r"^(?:у|для|про|о|об)\b", before.strip(), re.IGNORECASE):
                return None
        date_info = _extract_birthday_date(after)
        if date_info is None and after:
            # Дата может стоять до темы: «5 мая день рождения мамы» — редкость, но поддержим.
            date_info = _extract_birthday_date(before)
            if date_info is not None and date_info.get("ok"):
                prefix_after = after
                name_clean = _strip_birthday_name(
                    before[: date_info["start"]] + " " + prefix_after
                )
                before_clean = ""
            else:
                name_clean = ""
        else:
            name_clean = ""
        if date_info is None:
            hint_name = before_clean or _strip_birthday_name(after)
            if hint_name:
                return (
                    f"Когда день рождения {hint_name}? Скажи дату, например: «5 мая» "
                    "или «14.03.1998»."
                )
            return (
                "Чей день рождения и когда? Например: "
                "«запомни день рождения мамы 5 мая»."
            )
        if not date_info.get("ok"):
            return (
                f"Такой даты не бывает: {date_info.get('matched', '')}. "
                "Проверь день, месяц и год — я не стала записывать."
            )
        if not name_clean:
            after_before_date = after[: date_info.get("start", 0)]
            name_clean = _strip_birthday_name(
                (before_clean + " " + after_before_date).strip()
            )
        if not name_clean:
            return (
                "А чей день рождения? Скажи, например: "
                "«запомни день рождения мамы 5 мая»."
            )
        entry, created = store.add(
            name_clean, date_info["day"], date_info["month"], date_info["year"]
        )
        if entry is None:
            return "Не получилось запомнить день рождения — проверь дату и имя."
        label = f"{date_info['day']} {_MONTHS_GEN[date_info['month'] - 1]}"
        if date_info["year"]:
            label += f" {date_info['year']}"
        if created:
            return f"Запомнила: день рождения {entry['name']} — {label}."
        return f"Обновила: день рождения {entry['name']} — {label}."
    except Exception as exc:  # noqa: BLE001
        log.warning("personal: birthdays failed: %s", type(exc).__name__)
        return "Не получилось обратиться к дням рождения — проверь доступ к файлу."


# ===================================================================== water
def _fmt_num(value: Any) -> str:
    number = _maybe_float(value)
    if abs(number - round(number)) < 1e-9:
        return str(int(round(number)))
    text = f"{number:.2f}".rstrip("0").rstrip(".")
    return text.replace(".", ",")


def _glasses_value(ml: int) -> int | float:
    value = round(ml / GLASS_ML, 2)
    return int(value) if float(value).is_integer() else value


def _goal_word(goal: int) -> str:
    return "стакана" if goal == 1 else "стаканов"


def format_water_summary(record: dict) -> str:
    """«Ты выпил(а) 4 из 8 стаканов (1000 мл); осталось 4 стакана.»"""
    goal = int(record.get("goal_glasses") or DEFAULT_GOAL_GLASSES)
    ml = max(0, int(record.get("ml") or 0))
    glasses = ml / GLASS_ML
    left = max(0.0, goal - glasses)
    return (
        f"Ты выпил(а) {_fmt_num(glasses)} из {goal} {_goal_word(goal)} "
        f"({ml} мл); осталось {_fmt_num(left)} {_plural(left, 'стакан', 'стакана', 'стаканов')}."
    )


def _clean_day_ml(value: Any) -> int:
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        return 0
    return max(0, min(MAX_DAY_ML, number))


def _water_day_key(value: Any, fallback_now: float) -> str:
    if value is None:
        return datetime.fromtimestamp(_maybe_float(fallback_now)).date().isoformat()
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    raw = str(value).strip()
    if len(raw) >= 10:
        try:
            return date.fromisoformat(raw[:10]).isoformat()
        except ValueError:
            pass
    return datetime.fromtimestamp(_maybe_float(fallback_now)).date().isoformat()


class WaterStore:
    """Трекер воды по дням: мл и стаканы (250 мл), цель в стаканах."""

    def __init__(self, path: PathLike = None, now_fn: Callable[[], float] | None = None) -> None:
        self._explicit_path = Path(path) if path not in (None, "") else None
        self._now = now_fn or time.time

    @property
    def path(self) -> Path:
        if self._explicit_path is not None:
            return self._explicit_path
        return Path(WATER_PATH)

    def _default_doc(self) -> dict:
        return {"goal_glasses": DEFAULT_GOAL_GLASSES, "days": {}}

    def _read_locked(self, target: Path) -> dict:
        data = _read_json(target, "personal")
        doc = self._default_doc()
        if not isinstance(data, dict):
            return doc
        try:
            goal = int(data.get("goal_glasses", DEFAULT_GOAL_GLASSES))
        except (TypeError, ValueError):
            goal = DEFAULT_GOAL_GLASSES
        if not (1 <= goal <= MAX_GOAL_GLASSES):
            goal = DEFAULT_GOAL_GLASSES
        doc["goal_glasses"] = goal
        raw_days = data.get("days")
        if not isinstance(raw_days, dict):
            return doc
        for raw_key, raw_value in raw_days.items():
            raw_key_text = str(raw_key or "").strip()
            if len(raw_key_text) < 10:
                continue
            try:
                key = date.fromisoformat(raw_key_text[:10]).isoformat()
            except ValueError:
                continue
            ml = 0
            if isinstance(raw_value, dict):
                if "ml" in raw_value:
                    ml = _clean_day_ml(raw_value.get("ml"))
                elif "glasses" in raw_value:
                    try:
                        ml = _clean_day_ml(float(raw_value.get("glasses")) * GLASS_ML)
                    except (TypeError, ValueError):
                        ml = 0
            elif isinstance(raw_value, (int, float)):
                ml = _clean_day_ml(raw_value)
            if ml > 0:
                doc["days"][key] = {"ml": ml, "glasses": _glasses_value(ml)}
        return doc

    def _write_locked(self, target: Path, doc: dict) -> None:
        _write_json_locked(target, {"version": 1, **doc})

    def load(self) -> dict:
        target = self.path
        with _lock_for(target):
            doc = self._read_locked(target)
        return {
            "goal_glasses": int(doc["goal_glasses"]),
            "days": {key: dict(value) for key, value in doc["days"].items()},
        }

    @property
    def goal_glasses(self) -> int:
        target = self.path
        with _lock_for(target):
            return int(self._read_locked(target)["goal_glasses"])

    def _record(self, doc: dict, key: str) -> dict:
        day = doc["days"].get(key) or {"ml": 0, "glasses": 0}
        goal = int(doc["goal_glasses"])
        return {
            "date": key,
            "ml": int(day.get("ml") or 0),
            "glasses": _glasses_value(int(day.get("ml") or 0)),
            "goal_glasses": goal,
            "goal_ml": goal * GLASS_ML,
        }

    def today(self, day: Any = None) -> dict:
        target = self.path
        with _lock_for(target):
            doc = self._read_locked(target)
        key = _water_day_key(day, self._now())
        return self._record(doc, key)

    def add_ml(self, amount_ml: Any, day: Any = None) -> dict:
        amount = _clean_day_ml(amount_ml)
        target = self.path
        with _lock_for(target):
            doc = self._read_locked(target)
            key = _water_day_key(day, self._now())
            old_ml = int((doc["days"].get(key) or {}).get("ml") or 0)
            new_ml = min(MAX_DAY_ML, old_ml + max(0, amount))
            doc["days"][key] = {"ml": new_ml, "glasses": _glasses_value(new_ml)}
            self._write_locked(target, doc)
            return self._record(doc, key)

    def add_glasses(self, count: Any = 1, day: Any = None) -> dict:
        try:
            glasses = float(count)
        except (TypeError, ValueError):
            glasses = 0.0
        return self.add_ml(round(max(0.0, glasses) * GLASS_ML), day=day)

    def set_goal(self, glasses: Any) -> int:
        try:
            goal = int(round(float(glasses)))
        except (TypeError, ValueError):
            goal = DEFAULT_GOAL_GLASSES
        goal = max(1, min(MAX_GOAL_GLASSES, goal))
        target = self.path
        with _lock_for(target):
            doc = self._read_locked(target)
            doc["goal_glasses"] = goal
            self._write_locked(target, doc)
        return goal

    def reset(self, day: Any = None) -> int:
        target = self.path
        with _lock_for(target):
            doc = self._read_locked(target)
            key = _water_day_key(day, self._now())
            removed = int((doc["days"].pop(key, None) or {}).get("ml") or 0)
            if removed:
                self._write_locked(target, doc)
        return removed

    def format_today(self, day: Any = None) -> str:
        return format_water_summary(self.today(day))


_WATER_SHOW_PATTERNS = (
    r"сколько\s+(?:я\s+)?воды\s+(?:я\s+)?(?:выпил[аи]?|выпито|пить)\b",
    r"сколько\s+(?:я\s+)?(?:выпил[аи]?|выпито)\s+воды\b",
    r"сколько\s+стаканов\s+воды\b",
    r"как\s+(?:там\s+)?(?:моя\s+)?вода\b",
    r"покажи\s+(?:мою\s+)?воду\b",
    r"вода\s+за\s+сегодня\b",
)
_WATER_GOAL_RE = re.compile(
    r"^(?:(?:поставь|поставьте|установи|установите|измени|измените|поменяй|поменяйте|"
    r"задай|задайте|поставить|установить)\s+)?"
    r"(?:(?:мою|дневную|новую)\s+)?"
    r"(?:цель|норму|норма|план)\s+(?:по\s+)?(?:воде|воды|воды\s+на\s+день)\b"
    r"[\s:,—–-]*(?P<rest>.*)$"
)
_WATER_RESET_RES = (
    re.compile(
        r"\b(?:сбрось|сбросьте|сбросить|обнули|обнулите|обнулить|очисти|очистите|"
        r"очистить|удали|удалите|удалить)\b.*\bвод[уы]\b"
    ),
    re.compile(r"\b(?:сбрось|обнули|очисти)\b.*\bстакан\w*\b"),
)
_WATER_ADD_VERB_RE = re.compile(r"\b(?:выпил[аи]?|выпили|выпить|пью|пьем|пьём)\b")
_WATER_ML_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:мл|миллилитр\w*)\b")
_WATER_L_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:л|литр\w*)(?![а-яa-z])")
_WATER_GLASS_COUNT_RE = re.compile(
    r"(\d+|один|одну|одна|два|две|три|четыре|пять|шесть|семь|восемь|девять|десять)"
    r"\s+(?:ещё\s+|еще\s+|полных\s+|целых\s+)?стакан\w*"
)


def _number_from_token(token: str) -> float | None:
    value = token.casefold().replace(",", ".")
    if value in _WORD_NUMBERS:
        return float(_WORD_NUMBERS[value])
    try:
        return float(value)
    except ValueError:
        return None


def _parse_water_add(norm: str) -> tuple[str, float] | None:
    """Вернуть ``("ml", мл)`` или ``("glasses", число)`` для фразы о выпитой воде."""
    if not _WATER_ADD_VERB_RE.search(norm):
        return None
    if "вод" not in norm:
        return None
    match = _WATER_ML_RE.search(norm)
    if match:
        value = _number_from_token(match.group(1))
        if value is not None:
            return ("ml", value)
    match = _WATER_L_RE.search(norm)
    if match:
        value = _number_from_token(match.group(1))
        if value is not None:
            return ("ml", value * 1000.0)
    match = _WATER_GLASS_COUNT_RE.search(norm)
    if match:
        value = _number_from_token(match.group(1))
        if value is not None:
            return ("glasses", value)
    if "стакан" in norm:
        return ("glasses", 1.0)
    return None


def _parse_water_goal(rest: str) -> int | None:
    value = _norm(rest)
    match = re.search(r"(\d+(?:[.,]\d+)?|\w+)\s*(стакан\w*|литр\w*|л)\b", value)
    if not match:
        return None
    number = _number_from_token(match.group(1))
    if number is None:
        return None
    unit = match.group(2)
    if unit.startswith("стакан"):
        glasses = int(round(number))
    elif unit.startswith("литр") or unit == "л":
        glasses = int(round(number * 1000.0 / GLASS_ML))
    else:
        return None
    if not (1 <= glasses <= MAX_GOAL_GLASSES):
        return None
    return glasses


def _handle_water(norm: str, dt: datetime) -> str | None:
    if not norm:
        return None
    is_show = any(re.search(pattern, norm) for pattern in _WATER_SHOW_PATTERNS)
    goal_match = _WATER_GOAL_RE.match(norm)
    is_reset = any(regex.search(norm) for regex in _WATER_RESET_RES)
    add_info = None if (is_show or goal_match or is_reset) else _parse_water_add(norm)
    if not (is_show or goal_match or is_reset or add_info):
        return None
    day_key = dt.date().isoformat()
    try:
        store = WaterStore(now_fn=lambda: dt.timestamp())
        if is_show:
            return store.format_today(day_key)
        if goal_match:
            rest = (goal_match.group("rest") or "").strip()
            if not rest:
                return (
                    "Сколько стаканов воды поставить целью? Например: "
                    "«цель по воде 8 стаканов»."
                )
            goal = _parse_water_goal(rest)
            if goal is None:
                return (
                    "Цель по воде — от 1 до 50 стаканов. Назови число, "
                    "например: «цель по воде 8 стаканов»."
                )
            saved = store.set_goal(goal)
            return (
                f"Цель по воде: {saved} {_plural(saved, 'стакан', 'стакана', 'стаканов')} "
                f"({saved * GLASS_ML} мл) в день."
            )
        if is_reset:
            store.reset(day_key)
            goal = store.goal_glasses
            return (
                f"Сбросила воду за сегодня: 0 из {goal} {_goal_word(goal)} (0 мл)."
            )
        assert add_info is not None
        kind, amount = add_info
        if kind == "ml":
            ml_add = int(round(amount))
            if ml_add <= 0 or ml_add > 10000:
                return (
                    "Сколько воды добавить? Скажи, например: «выпил 250 мл воды» "
                    "или «выпила стакан воды»."
                )
            record = store.add_ml(ml_add, day=day_key)
            return f"Записала +{ml_add} мл воды. {format_water_summary(record)}"
        glasses_add = float(amount)
        if glasses_add <= 0 or glasses_add > 20:
            return (
                "Сколько стаканов воды добавить? Скажи, например: "
                "«выпил стакан воды»."
            )
        record = store.add_glasses(glasses_add, day=day_key)
        return (
            f"Записала +{_fmt_num(glasses_add)} "
            f"{_plural(glasses_add, 'стакан', 'стакана', 'стаканов')} воды "
            f"({int(round(glasses_add * GLASS_ML))} мл). {format_water_summary(record)}"
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("personal: water failed: %s", type(exc).__name__)
        return "Не получилось обратиться к трекеру воды — проверь доступ к файлу."


# ==================================================================== habits
def _stem_tokens(text: Any) -> tuple[str, ...]:
    return tuple(_stem_word(token) for token in _norm(text).split())


def _habit_match_score(habit_name: Any, query: Any) -> int:
    q = _norm(query)
    n = _norm(habit_name)
    if not q or not n:
        return 0
    if q == n:
        return 100
    q_tokens, n_tokens = q.split(), n.split()
    q_stems = [_stem_word(token) for token in q_tokens]
    n_stems = [_stem_word(token) for token in n_tokens]
    if q_tokens and n_tokens and q_stems == n_stems:
        return 90
    # Каждое слово запроса должно найти в названии привычки целое слово
    # (или его основу): «зарядку» → «делать зарядку», но «дела» не равно
    # «делать» и не перехватывает «я сделал дела».
    if q_tokens and all(
        any(qt == nt or (qs and qs == ns) for nt, ns in zip(n_tokens, n_stems))
        for qt, qs in zip(q_tokens, q_stems)
    ):
        return 70 + min(len(q_tokens), 5)
    if len(q) >= 5 and (q in n or n in q):
        return 60 + min(len(q), 10)
    return 0


def _habit_matches(items: list[dict], query: Any) -> list[tuple[int, int, dict]]:
    scored: list[tuple[int, int, dict]] = []
    for index, item in enumerate(items):
        score = _habit_match_score(item.get("name", ""), query)
        if score > 0:
            scored.append((score, index, item))
    scored.sort(key=lambda entry: (-entry[0], entry[1]))
    return scored


def _streak_for(dates: set[str], today_key: str) -> int:
    try:
        cursor = date.fromisoformat(today_key)
    except ValueError:
        cursor = datetime.now().date()
    if today_key not in dates:
        cursor = cursor - timedelta(days=1)
    streak = 0
    while cursor.isoformat() in dates:
        streak += 1
        cursor = cursor - timedelta(days=1)
    return streak


def _clean_habit_entries(items: Any) -> list[dict]:
    if not isinstance(items, list):
        return []
    out: list[dict] = []
    seen_ids: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        name = _clean_text(item.get("name"), MAX_HABIT_NAME)
        if not name:
            continue
        raw_id = _clean_text(item.get("id"), 40)
        entry_id = raw_id if raw_id and raw_id not in seen_ids else _new_id(seen_ids)
        seen_ids.add(entry_id)
        dates: set[str] = set()
        raw_dates = item.get("dates_done")
        if isinstance(raw_dates, list):
            for value in raw_dates:
                raw = str(value or "").strip()
                if len(raw) < 10:
                    continue
                try:
                    dates.add(date.fromisoformat(raw[:10]).isoformat())
                except ValueError:
                    continue
        out.append(
            {
                "id": entry_id,
                "name": name,
                "created": _maybe_float(item.get("created") or item.get("ts")),
                "dates_done": sorted(dates),
                "streak": 0,
            }
        )
    return out


class HabitsStore:
    """Трекер привычек: отметки по датам и серия последовательных дней."""

    def __init__(
        self,
        path: PathLike = None,
        now_fn: Callable[[], float] | None = None,
        *,
        max_habits: int = MAX_HABITS,
    ) -> None:
        self._explicit_path = Path(path) if path not in (None, "") else None
        self._now = now_fn or time.time
        try:
            self.max_habits = max(1, int(max_habits))
        except (TypeError, ValueError):
            self.max_habits = MAX_HABITS

    @property
    def path(self) -> Path:
        if self._explicit_path is not None:
            return self._explicit_path
        return Path(HABITS_PATH)

    def _read_locked(self, target: Path) -> list[dict]:
        data = _read_json(target, "personal")
        if isinstance(data, dict):
            items = data.get("habits")
            if items is None:
                items = data.get("items")
        elif isinstance(data, list):
            items = data
        else:
            items = None
        return _clean_habit_entries(items)

    def _write_locked(self, target: Path, items: list[dict]) -> None:
        _write_json_locked(target, {"version": 1, "habits": items})

    def _today_key(self, value: Any = None) -> str:
        return _water_day_key(value, self._now())

    def _copy_for_day(self, item: dict, today_key: str) -> dict:
        result = dict(item)
        result["dates_done"] = list(item.get("dates_done") or [])
        result["streak"] = _streak_for(set(result["dates_done"]), today_key)
        return result

    def load(self, today: Any = None) -> list[dict]:
        target = self.path
        with _lock_for(target):
            items = self._read_locked(target)
        today_key = self._today_key(today)
        return [self._copy_for_day(item, today_key) for item in items]

    def count(self) -> int:
        target = self.path
        with _lock_for(target):
            return len(self._read_locked(target))

    def add(self, name: Any, day: Any = None) -> tuple[dict | None, bool]:
        cleaned = _clean_text(name, MAX_HABIT_NAME).strip(" .,;:!?—–-\"'«»").strip()
        if not cleaned:
            return None, False
        target = self.path
        today_key = self._today_key(day)
        with _lock_for(target):
            items = self._read_locked(target)
            wanted = _stem_tokens(cleaned)
            for existing in items:
                if _norm(existing.get("name", "")) == _norm(cleaned) or (
                    wanted and _stem_tokens(existing.get("name", "")) == wanted
                ):
                    return self._copy_for_day(existing, today_key), False
            entry = {
                "id": _new_id({item.get("id") for item in items}),
                "name": cleaned,
                "created": _maybe_float(self._now()),
                "dates_done": [],
                "streak": 0,
            }
            items.append(entry)
            if len(items) > self.max_habits:
                items = items[-self.max_habits:]
            self._write_locked(target, items)
            return self._copy_for_day(entry, today_key), True

    def matching(self, query: Any, today: Any = None) -> list[dict]:
        target = self.path
        with _lock_for(target):
            items = self._read_locked(target)
        today_key = self._today_key(today)
        matches = _habit_matches(items, query)
        return [self._copy_for_day(item, today_key) for _, _, item in matches]

    def find(self, query: Any, today: Any = None) -> dict | None:
        matches = self.matching(query, today)
        return matches[0] if matches else None

    def mark_done(
        self,
        name_or_id: Any,
        day: Any = None,
        today: Any = None,
    ) -> dict | None:
        """Отметить привычку за ``day`` (по умолчанию сегодня); идемпотентно."""
        key_query = _clean_text(name_or_id, MAX_HABIT_NAME)
        if not key_query:
            return None
        today_key = self._today_key(today if today is not None else day)
        day_key = self._today_key(day if day is not None else today_key)
        target = self.path
        with _lock_for(target):
            items = self._read_locked(target)
            target_index: int | None = None
            for index, item in enumerate(items):
                if item.get("id") == key_query:
                    target_index = index
                    break
            if target_index is None:
                matches = _habit_matches(items, key_query)
                if not matches:
                    return None
                target_index = matches[0][1]
            current = items[target_index]
            dates = list(current.get("dates_done") or [])
            if day_key not in dates:
                dates.append(day_key)
                dates = sorted(set(dates))
                updated = dict(current)
                updated["dates_done"] = dates
                updated["streak"] = _streak_for(set(dates), today_key)
                items[target_index] = updated
                self._write_locked(target, items)
                current = updated
            return self._copy_for_day(current, today_key)

    def streak(self, name_or_id: Any, today: Any = None) -> int | None:
        entry = self.find(name_or_id, today=today)
        return int(entry["streak"]) if entry is not None else None

    def remove(self, query: Any) -> int:
        raw = _clean_text(query, MAX_HABIT_NAME)
        if not raw:
            return 0
        target = self.path
        with _lock_for(target):
            items = self._read_locked(target)
            matches = _habit_matches(items, raw)
            if not matches:
                return 0
            drop_ids = {match[2].get("id") for match in matches}
            kept = [item for item in items if item.get("id") not in drop_ids]
            removed = len(items) - len(kept)
            if removed:
                self._write_locked(target, kept)
            return removed

    def clear(self) -> int:
        target = self.path
        with _lock_for(target):
            items = self._read_locked(target)
            if items:
                self._write_locked(target, [])
            return len(items)

    def format_today(self, today: Any = None) -> str:
        today_key = self._today_key(today)
        entries = self.load(today=today_key)
        if not entries:
            return (
                "Привычек пока нет — заведи первую, например: "
                "«заведи привычку делать зарядку»."
            )
        lines = ["Мои привычки на сегодня:"]
        for entry in entries:
            mark = "✓" if today_key in entry["dates_done"] else "☐"
            streak = int(entry.get("streak") or 0)
            lines.append(
                f"{mark} {entry.get('name')} — серия {streak} "
                f"{_plural(streak, 'день', 'дня', 'дней')}"
            )
        return "\n".join(lines)


_HABIT_ADD_RE = re.compile(
    r"^(?:(?:заведи|заведите|завести|добавь|добавьте|добавить|создай|создайте|создать|"
    r"запиши|запишите|записать|начни|начните|начать|хочу)\s+)?"
    r"(?:(?:себе|мне)\s+)?(?:(?:новую|новую|новое|новый)\s+|новая\s+)?"
    r"привычк[уаи]\b[\s:,—–-]*(?P<rest>.*)$",
    re.IGNORECASE,
)
_HABIT_MADE_RE = re.compile(
    r"^(?:я\s+)?(?:сегодня\s+)?(?:уже\s+)?"
    r"(?:сделал[аи]?|выполнил[аи]?|отметил[аи]?|закрыл[аи]?|"
    r"отметь|отметьте|отметить|засчитай|засчитайте|засчитать)\s+(?P<rest>.+)$",
    re.IGNORECASE,
)
_HABIT_MARK_RE = re.compile(
    r"^(?:отметь|отметьте|отметить|засчитай|засчитайте|засчитать|"
    r"выполнил[аи]?|сделал[аи]?)\s+"
    r"(?:(?:выполнение|сегодня|уже)\s+)*"
    r"(?:привычк[уаи]|привычки)\b\s*[\s:,—–-]*(?P<rest>.+)$",
    re.IGNORECASE,
)
_HABIT_STREAK_RE = re.compile(
    r"^(?:какая\s+|каков\s+)?(?:серия|серию)\s+"
    r"(?:(?:у|для)\s+)?(?:привычк\w*\s+)?(?P<rest>.+)$",
    re.IGNORECASE,
)
_HABIT_REMOVE_RE = re.compile(
    r"^(?:удали|удалите|удалить|убери|уберите|убрать|забудь|забудьте|забыть|"
    r"сотри|стереть)\s+(?:привычк[уаи]|привычки)\b\s*[\s:,—–-]*(?P<rest>.*)$",
    re.IGNORECASE,
)
_HABIT_SHOW_RES = (
    re.compile(r"^(?:как\s+(?:там\s+)?)?(?:мои\s+|моих\s+)?привычк\w*(?:\s+сегодня|\s+на\s+сегодня)?$"),
    re.compile(r"^как\s+(?:там\s+)?(?:мои\s+)?привычк\w*$"),
    re.compile(r"^какие\s+(?:у\s+меня\s+)?(?:сейчас\s+)?привычк\w*$"),
    re.compile(r"^(?:покажи|показать|список)\s+(?:мои\s+|моих\s+)?привыч\w*$"),
    re.compile(r"^привычк\w*\s+(?:сегодня|на\s+сегодня)$"),
)


def _clean_habit_query(value: Any) -> str:
    text = _clean_text(value, MAX_HABIT_NAME).strip(" .,;:!?—–-\"'«»").strip()
    text = re.sub(
        r"^(?:(?:привычку|привычка|привычки|мою|моей|сегодня|уже)\s+)+",
        "",
        text,
        flags=re.IGNORECASE,
    )
    return text.strip(" .,;:!?—–-\"'«»").strip()


def _habit_plural_line(streak: int) -> str:
    return f"{streak} {_plural(streak, 'день', 'дня', 'дней')}"


def _handle_habits(clean: str, norm: str, dt: datetime) -> str | None:
    today_key = dt.date().isoformat()
    try:
        store = HabitsStore(now_fn=lambda: dt.timestamp())
        add_match = _HABIT_ADD_RE.match(_strip_polite(clean))
        if add_match:
            name = _clean_text(add_match.group("rest") or "", MAX_HABIT_NAME).strip(
                " .,;:!?—–-\"'«»"
            ).strip()
            if not name:
                return (
                    "Какую привычку завести? Например: "
                    "«заведи привычку делать зарядку»."
                )
            entry, created = store.add(name, day=today_key)
            if entry is None:
                return "Не получилось завести привычку — проверь название."
            if created:
                return f"Завела привычку: {entry['name']}."
            return f"Привычка уже есть: {entry['name']}."
    except Exception as exc:  # noqa: BLE001
        log.warning("personal: habits add failed: %s", type(exc).__name__)
        return "Не получилось сохранить привычку — проверь доступ к файлу."

    explicit_mark = _HABIT_MARK_RE.match(_strip_polite(clean))
    made_match = None if explicit_mark else _HABIT_MADE_RE.match(_strip_polite(clean))
    if explicit_mark or made_match:
        match = explicit_mark or made_match
        assert match is not None
        query = _clean_habit_query(match.group("rest") or "")
        if not query:
            return "Какую привычку отметить?"
        try:
            store = HabitsStore(now_fn=lambda: dt.timestamp())
            matched = store.find(query, today=today_key)
            if matched is None:
                if explicit_mark:
                    return f"Не нашла такую привычку: {query}."
                return None
            already = today_key in (matched.get("dates_done") or [])
            updated = store.mark_done(matched["id"], day=today_key, today=today_key)
            if updated is None:
                return None
            streak = int(updated.get("streak") or 0)
            if already:
                return (
                    f"Уже отмечено сегодня: {updated.get('name')}. "
                    f"Серия: {_habit_plural_line(streak)}."
                )
            return (
                f"Отметила привычку «{updated.get('name')}» на сегодня. "
                f"Серия: {_habit_plural_line(streak)}."
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("personal: habits mark failed: %s", type(exc).__name__)
            return "Не получилось отметить привычку — проверь доступ к файлу."

    streak_match = _HABIT_STREAK_RE.match(norm)
    if streak_match:
        query = _clean_habit_query(streak_match.group("rest") or "")
        if not query:
            return "У какой привычки посмотреть серию? Например: «серия привычки зарядка»."
        try:
            store = HabitsStore(now_fn=lambda: dt.timestamp())
            matched = store.find(query, today=today_key)
            if matched is None:
                if store.count() == 0:
                    return "Привычек пока нет."
                return f"Не нашла такую привычку: {query}."
            streak = int(matched.get("streak") or 0)
            return (
                f"Серия привычки «{matched.get('name')}»: "
                f"{_habit_plural_line(streak)} подряд."
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("personal: habits streak failed: %s", type(exc).__name__)
            return "Не получилось посмотреть серию — проверь доступ к файлу."

    remove_match = _HABIT_REMOVE_RE.match(_strip_polite(clean))
    if remove_match:
        query = _clean_habit_query(remove_match.group("rest") or "")
        if not query:
            return "Какую привычку удалить? Например: «удали привычку зарядка»."
        try:
            store = HabitsStore(now_fn=lambda: dt.timestamp())
            matched = store.matching(query, today=today_key)
            if not matched:
                if store.count() == 0:
                    return "Привычек пока нет."
                return f"Не нашла такую привычку: {query}."
            store.remove(query)
            names = ", ".join(str(item.get("name")) for item in matched)
            return f"Удалила привычку: {names}."
        except Exception as exc:  # noqa: BLE001
            log.warning("personal: habits remove failed: %s", type(exc).__name__)
            return "Не получилось удалить привычку — проверь доступ к файлу."

    if any(regex.match(norm) for regex in _HABIT_SHOW_RES):
        try:
            store = HabitsStore(now_fn=lambda: dt.timestamp())
            return store.format_today(today_key)
        except Exception as exc:  # noqa: BLE001
            log.warning("personal: habits show failed: %s", type(exc).__name__)
            return "Не получилось показать привычки — проверь доступ к файлу."

    return None


# ================================================================ entry point
def handle(text: str, *, now: Any = None, cfg: Any = None) -> str | None:
    """Обработать фразу про дни рождения, воду или привычки.

    Возвращает короткий русский ответ или ``None``, если фраза не наша.
    Наружу не бросает, пользовательский текст не логирует.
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
        reply = _handle_birthdays(clean, norm, dt)
        if reply is not None:
            return reply
        reply = _handle_water(norm, dt)
        if reply is not None:
            return reply
        reply = _handle_habits(clean, norm, dt)
        if reply is not None:
            return reply
        return None
    except Exception as exc:  # noqa: BLE001
        log.warning("personal.handle failed: %s", type(exc).__name__)
        return None


__all__ = [
    "BIRTHDAYS_PATH",
    "BirthdayStore",
    "DEFAULT_GOAL_GLASSES",
    "GLASS_ML",
    "HABITS_PATH",
    "HabitsStore",
    "MAX_GOAL_GLASSES",
    "MAX_HABITS",
    "WATER_PATH",
    "WaterStore",
    "format_water_summary",
    "handle",
]
