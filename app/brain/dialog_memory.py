"""Мия 3.5: память о разговорах и предпочтениях пользователя.

Полностью локальный модуль (только stdlib): без сети, без LLM, без PowerShell.

Что хранится
------------
``DIALOG_MEMORY_PATH`` (``config/dialog_memory.json``) — один JSON-документ::

    {
      "version": 1,
      "turns": [{"ts": 1.0, "user": "...", "assistant": "...", "prefs": ["..."]}],
      "preferences": [{"ts": 1.0, "text": "...", "kind": "like", "source": "..."}],
      "total_turns": 1,
      "created_ts": 1.0,
      "updated_ts": 1.0
    }

* ``turns`` — последние ``MAX_TURNS`` (500) реплик «пользователь → Мия».
  ``user`` ≤ 300 знаков, ``assistant`` ≤ 400 знаков, пробелы/переводы строк
  схлопываются. Сохраняются только реплики user/assistant (системный промпт
  сюда не попадает никогда). ``prefs`` хода — тексты предпочтений, извлечённых
  из реплики пользователя.
* ``preferences`` — ВСЕ уникальные предпочтения пользователя (без искуственного
  ограничения количества). Повтор фразы с тем же нормализованным текстом не
  создаёт дубль, а обновляет ``ts``/``kind``/``source`` и поднимает запись
  в конец списка. Старые предпочтения не удаляются: только явной командой
  «забудь…»/«удали предпочтение…»/очисткой памяти.
* ``total_turns`` — сколько ходов записано с момента создания/очистки.

Запись атомарная (``mkstemp`` + ``fsync`` + ``os.replace``), все операции с
хранилищем сериализованы ``RLock``. Битый JSON, отсутствующий файл или чужие
типы читаются как пустое состояние и никогда не роняют вызывающего.

Приватность
-----------
* :func:`has_secret` ищет маркеры паролей/пинов/ключей/секретов/токенов/карт/
  паспортов/банка/cvv/cvc, а также длинные последовательности цифр (номера
  карт 13–19 цифр, коды от 8 цифр, цифры после слов «код/пин/пароль/смс»).
* Если секрет найден в реплике пользователя или ассистента, ход НЕ
  записывается целиком (``record_turn`` → ``False``), его предпочтения не
  извлекаются. Секретные записи, найденные в файле (например, дописанные
  вручную), отбрасываются при загрузке и никогда не возвращаются поиском.
* Текст пользователя/предпочтений не пишется в логи — только тип ошибки.

Предпочтения
------------
:func:`extract_preferences` возвращает список словарей
``{"text", "kind", "source"}``. ``text`` — нормализованная фраза о
пользователе во втором лице, готовая встать после «Ты говорил(а), что…»:
«любишь кофе», «не любишь рано вставать», «обычно пьёшь чай по утрам»
(ё нормализуется в е, пробелы схлопываются, длина ≤ 180). ``kind`` —
``like`` / ``dislike`` / ``habit`` / ``preference``. ``source`` — нормализованные
слова исходной реплики (для поиска и «забудь, что я…»).

Вопросы («ты любишь кофе?», «я люблю?»), безличные обрывки («я люблю»,
«я обычно»), банальности «я люблю тебя / я тебя люблю» не извлекаются;
отрицания сохраняются как ``dislike``.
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
from datetime import date, datetime
from pathlib import Path
from typing import Any

from ..config import ROOT

log = logging.getLogger("dialog_memory")

DIALOG_MEMORY_PATH: Path = ROOT / "config" / "dialog_memory.json"

STATE_VERSION = 1
MAX_TURNS = 500
# Количество предпочтений намеренно не ограничивается: храним все уникальные.
MAX_PREFERENCES: int | None = None
TURN_USER_MAX = 300
TURN_ASSISTANT_MAX = 400
PREF_MAX_LEN = 180
PREF_SOURCE_MAX = 240
CONTEXT_MAX = 1200
CONTEXT_PREF_LIMIT = 5
SUMMARY_PREF_LIMIT = 20
SUMMARY_TURNS = 3
RECALL_TURN_LIMIT = 3
PREF_KINDS = ("like", "dislike", "habit", "preference")

EMPTY_RECALL_REPLY = "Пока я почти ничего не запомнила из разговоров…"
CLEAR_REPLY = "Хорошо, забыла историю наших разговоров и предпочтения из неё."
CLEAR_PREFS_REPLY = "Хорошо, забыла все предпочтения из наших разговоров."
REMOVED_PREF_REPLY = "Хорошо, забыла это предпочтение."
REMOVED_PREFS_REPLY = "Хорошо, забыла эти предпочтения."
NOT_FOUND_PREF_REPLY = "Не нашла такого предпочтения в памяти разговоров."
ASK_PREF_REPLY = "Какое предпочтение забыть? Скажи, например: «забудь, что я люблю кофе»."
CONTEXT_HEADER = "Что я помню из прошлых разговоров и о твоих предпочтениях:"

_LOCK = threading.RLock()


# ------------------------------------------------------------------ helpers
def _one_line(value: Any) -> str:
    return " ".join(str(value if value is not None else "").replace("\x00", " ").split())


def _shorten(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def _norm(value: Any) -> str:
    """Нижний регистр, ё→е, схлопнутые пробелы (пунктуация сохраняется)."""
    raw = str(value if value is not None else "").casefold().replace("ё", "е")
    return " ".join(raw.split())


def _match_text(value: Any) -> str:
    """Только слова/цифры через один пробел: ключ для поиска и дедупликации."""
    return " ".join(re.findall(r"[a-zа-я0-9]+", str(value if value is not None else "").casefold().replace("ё", "е")))


def _ts_value(value: Any) -> float | None:
    """Числовой timestamp из int/float/строки; None, если не похоже."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) and number >= 0 else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text)
            return number if math.isfinite(number) and number >= 0 else None
        except ValueError:
            try:
                return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
            except ValueError:
                return None
    return None


def _as_timestamp(now: Any = None) -> float:
    """now: datetime | date | timestamp | ISO-строка | None → секунды (float)."""
    if now is None:
        return time.time()
    if isinstance(now, datetime):
        return now.timestamp()
    if isinstance(now, date):
        return datetime(now.year, now.month, now.day).timestamp()
    if isinstance(now, bool):
        return time.time()
    if isinstance(now, (int, float)):
        number = float(now)
        if math.isfinite(number):
            return number
        return time.time()
    if isinstance(now, str):
        parsed = _ts_value(now)
        if parsed is not None:
            return parsed
    return time.time()


def _int_value(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return int(number)


# ----------------------------------------------------------------- privacy
_SECRET_MARKERS = (
    "парол", "ключ", "секрет", "токен", "банк", "паспорт", "cvv", "cvc",
    "password", "passwd", "passcode", "secret", "token", "passport",
    "card number", "credit card", "bank card",
)
_SECRET_PIN_RE = re.compile(r"(?<![a-zа-я0-9])пин(?:[-\s]?код\w*)?(?![a-zа-я0-9])")
_SECRET_CARD_RE = re.compile(
    r"(?<![a-zа-я0-9])карт(?:а|ы|е|у|ой|ою|ам|ами|ах|очк\w*)?(?![a-zа-я0-9])"
)
_LONG_DIGITS_RE = re.compile(r"(?<!\d)\d{8,}(?!\d)")
_CARD_GROUP_RE = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
_CODE_CONTEXT_RE = re.compile(r"(?:код\w*|code|пин\w*|парол\w*|password|смс|otp)\D{0,20}\d{4,}", re.IGNORECASE)


def has_secret(text: Any) -> bool:
    """True, если строка похожа на пароль/ключ/карту/длинный код и т.п.

    Маркеры — как в ``companion`` (парол/пин/ключ/секрет/токен/карта/паспорт/
    банк/cvv/cvc), но короткие «пин» и «карт» проверяются по границам слов,
    чтобы не считать секретом «спину» или «картошку». Дополнительно ловятся
    длинные последовательности цифр: карта 13–19 цифр (в т.ч. через пробелы/
    дефисы), любой код от 8 цифр и 4+ цифр после слов «код/пин/пароль/смс».
    """
    if text is None:
        return False
    raw = str(text)
    if not raw.strip():
        return False
    low = raw.casefold().replace("ё", "е")
    if any(marker in low for marker in _SECRET_MARKERS):
        return True
    if _SECRET_PIN_RE.search(low) or _SECRET_CARD_RE.search(low):
        return True
    if _LONG_DIGITS_RE.search(low) or _CARD_GROUP_RE.search(low):
        return True
    if _CODE_CONTEXT_RE.search(low):
        return True
    return False


# ------------------------------------------------------------------ storage
def _default_state() -> dict[str, Any]:
    return {
        "version": STATE_VERSION,
        "turns": [],
        "preferences": [],
        "total_turns": 0,
        "created_ts": 0.0,
        "updated_ts": 0.0,
    }


def _clean_pref_text(value: Any) -> str:
    """Нормализовать текст предпочтения (нижний регистр, ё→е, ≤180)."""
    if not isinstance(value, str):
        return ""
    text = _norm(value)
    text = re.sub(r"\s+([,;:.!?])", r"\1", text)
    text = re.sub(r"([,;:])(?=\S)", r"\1 ", text)
    text = text.strip(" \t\r\n,;:—–-")
    text = _shorten(text, PREF_MAX_LEN)
    return text


def _pref_key(text: Any) -> str:
    return _match_text(text)


def _normalize_kind(kind: Any, default: str = "preference") -> str:
    if isinstance(kind, str):
        low = kind.strip().casefold().replace("ё", "е")
        aliases = {
            "like": "like", "люблю": "like", "нравится": "like", "love": "like",
            "dislike": "dislike", "не люблю": "dislike", "hate": "dislike",
            "habit": "habit", "usual": "habit", "привычка": "habit", "обычно": "habit",
            "preference": "preference", "prefer": "preference", "предпочтение": "preference",
            "выбор": "preference",
        }
        result = aliases.get(low)
        if result:
            return result
    return default


def _normalize_state(raw: Any) -> dict[str, Any]:
    """Привести что угодно к валидному состоянию (чужие типы отбрасываются)."""
    state = _default_state()
    if not isinstance(raw, dict):
        return state

    turns: list[dict[str, Any]] = []
    raw_turns = raw.get("turns")
    if isinstance(raw_turns, list):
        for item in raw_turns:
            if not isinstance(item, dict):
                continue
            user = _shorten(_one_line(item.get("user") if isinstance(item.get("user"), str) else ""), TURN_USER_MAX)
            assistant = _shorten(
                _one_line(item.get("assistant") if isinstance(item.get("assistant"), str) else ""),
                TURN_ASSISTANT_MAX,
            )
            if has_secret(user) or has_secret(assistant):
                continue
            if not user and not assistant:
                continue
            turn_prefs: list[str] = []
            raw_turn_prefs = item.get("prefs")
            if isinstance(raw_turn_prefs, list):
                for value in raw_turn_prefs:
                    text = value.get("text") if isinstance(value, dict) else value
                    if not isinstance(text, str):
                        continue
                    clean = _clean_pref_text(text)
                    if clean and not has_secret(clean) and clean not in turn_prefs:
                        turn_prefs.append(clean)
            ts = _ts_value(item.get("ts"))
            turns.append({
                "ts": ts if ts is not None else 0.0,
                "user": user,
                "assistant": assistant,
                "prefs": turn_prefs,
            })
    if isinstance(MAX_TURNS, int) and MAX_TURNS > 0:
        turns = turns[-MAX_TURNS:]
    state["turns"] = turns

    prefs: list[dict[str, Any]] = []
    index: dict[str, int] = {}
    raw_prefs = raw.get("preferences")
    if isinstance(raw_prefs, list):
        for item in raw_prefs:
            if not isinstance(item, dict):
                continue
            text = _clean_pref_text(item.get("text"))
            if not text or has_secret(text):
                continue
            source_raw = item.get("source")
            source = _shorten(_match_text(source_raw), PREF_SOURCE_MAX) if isinstance(source_raw, str) else ""
            if has_secret(source):
                source = ""
            ts = _ts_value(item.get("ts"))
            ts_val = ts if ts is not None else 0.0
            entry = {
                "ts": ts_val,
                "text": text,
                "kind": _normalize_kind(item.get("kind")),
                "source": source,
            }
            key = _pref_key(text)
            if not key:
                continue
            if key in index:
                old = prefs[index[key]]
                if ts_val >= old["ts"]:
                    prefs[index[key]] = entry
                elif source and not old.get("source"):
                    old["source"] = source
            else:
                index[key] = len(prefs)
                prefs.append(entry)
    if isinstance(MAX_PREFERENCES, int) and MAX_PREFERENCES > 0:
        prefs = prefs[-MAX_PREFERENCES:]
    state["preferences"] = prefs

    total = _int_value(raw.get("total_turns"))
    state["total_turns"] = max(total if total is not None else 0, len(turns))
    created = _ts_value(raw.get("created_ts")) or 0.0
    updated = _ts_value(raw.get("updated_ts")) or 0.0
    all_ts = [t["ts"] for t in turns if t["ts"] > 0] + [p["ts"] for p in prefs if p["ts"] > 0]
    if not created and all_ts:
        created = min(all_ts)
    if not updated and all_ts:
        updated = max(all_ts)
    state["created_ts"] = float(created)
    state["updated_ts"] = float(updated)
    return state


def load_state() -> dict[str, Any]:
    """Прочитать состояние (только чтение, ничего не создаёт, не бросает)."""
    with _LOCK:
        try:
            path = Path(DIALOG_MEMORY_PATH)
            raw_text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return _default_state()
        except Exception as exc:  # noqa: BLE001
            log.debug("dialog memory read failed: %s", type(exc).__name__)
            return _default_state()
        if not raw_text.strip():
            return _default_state()
        try:
            data = json.loads(raw_text)
        except (ValueError, TypeError):
            log.debug("dialog memory is not valid JSON; using empty state")
            return _default_state()
        return _normalize_state(data)


def save_state(state: Any) -> bool:
    """Атомарно сохранить состояние. Best-effort: True при успехе, False при сбое."""
    with _LOCK:
        try:
            payload = json.dumps(_normalize_state(state), ensure_ascii=False, indent=2)
            path = Path(DIALOG_MEMORY_PATH)
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=".dialog_memory.", suffix=".tmp", dir=str(path.parent))
            tmp_path: str | None = tmp_name
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    handle.write(payload)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_name, path)
                tmp_path = None
            finally:
                if tmp_path:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
            return True
        except Exception as exc:  # noqa: BLE001
            log.debug("dialog memory save failed: %s", type(exc).__name__)
            return False


# ------------------------------------------------------ preference extraction
_LEAD = (
    r"^(?:(?:ну|вот|кстати|слушай|смотри|честно\s+говоря|если\s+честно|по\s+правде|"
    r"наверное|кажется|вообще|лично)\s+)*(?:(?:а|но|и|зато)\s+)?"
)
_POS_ADV = (
    r"(?:(?:просто|очень|правда|так|безумно|сильно|прям|прямо|искренне|честно|"
    r"реально|особенно|ужасно|страшно|дико|больше\s+всего|больше)\s+)*"
)
_NEG_ADV = (
    r"(?:(?:просто|очень|правда|так|совсем|вовсе|сильно|прям|прямо|искренне|честно|"
    r"реально|особенно|больше|совершенно|абсолютно|никогда|вообще)\s+)*"
)
_HABIT_MARKERS = r"обычно|всегда|как\s+правило|по\s+привычке|каждый\s+день|каждое\s+утро|каждый\s+вечер|часто|обыкновенно"

# (kind, regex, allow_empty_complement)
_NEG_PATTERNS: tuple[tuple[str, re.Pattern[str], bool], ...] = (
    ("dislike", re.compile(_LEAD + r"(?:я\s+)?" + _NEG_ADV + r"не\s+(?:(?:очень|особо|сильно|слишком)\s+)?(?:люблю|обожаю)\b"), False),
    ("dislike", re.compile(_LEAD + r"(?:я\s+)?" + _NEG_ADV + r"терпеть\s+не\s+могу\b"), False),
    ("dislike", re.compile(_LEAD + r"мне\s+" + _NEG_ADV + r"не\s+(?:(?:очень|особо|сильно|слишком)\s+)?(?:нравится|нравятся|по\s+душе|по\s+вкусу)\b"), False),
    ("dislike", re.compile(_LEAD + r"(?:я\s+)?(?:(?:никогда|вообще|совсем|больше|теперь|обычно|всегда|постоянно)\s+)*не\s+(?:ем|пью)\b"), True),
    ("dislike", re.compile(_LEAD + r"(?:я\s+)?(?:(?:просто|совсем|вовсе|прям|прямо|честно|реально|искренне|вообще)\s+)*не\s+(?:переношу|выношу|перевариваю)\b"), False),
    ("dislike", re.compile(_LEAD + r"(?:я\s+)?" + _NEG_ADV + r"ненавижу\b"), False),
    ("dislike", re.compile(_LEAD + r"(?:я\s+)?не\s+(?:фанат|любитель)(?:ка)?\b"), False),
)
_POS_PATTERNS: tuple[tuple[str, re.Pattern[str], bool], ...] = (
    ("preference", re.compile(_LEAD + r"(?:я\s+)?(?:(?:обычно|всегда|чаще\s+всего|больше)\s+)*(?:предпочитаю|выбираю)\b"), False),
    ("like", re.compile(_LEAD + r"(?:я\s+)?" + _POS_ADV + r"(?:люблю|обожаю)\b"), False),
    ("like", re.compile(_LEAD + r"мне\s+(?:(?:очень|правда|так|безумно|сильно|прям|прямо|особенно)\s+)*(?:нравится|нравятся|по\s+душе|по\s+вкусу)\b"), False),
)
_HABIT_PATTERNS: tuple[tuple[str, re.Pattern[str], bool], ...] = (
    ("habit", re.compile(_LEAD + r"я\s+(?:" + _HABIT_MARKERS + r")\b"), False),
    ("habit", re.compile(_LEAD + r"(?:" + _HABIT_MARKERS + r")\b"), False),
)

_QUESTION_START = frozenset({
    "что", "кто", "как", "какая", "какой", "какое", "какие", "каком", "какую",
    "где", "куда", "откуда", "когда", "почему", "зачем", "сколько", "разве",
    "неужели", "ли", "ты", "вы", "он", "она", "они", "мы",
})
_DANGLING = frozenset({
    "и", "а", "но", "или", "что", "как", "потому", "так", "когда", "если", "чем",
    "с", "со", "в", "во", "на", "о", "об", "обо", "про", "для", "к", "ко", "у",
    "от", "до", "за", "под", "над", "при", "без", "по", "из", "же", "бы", "ли",
    "не", "ни", "то", "это", "очень", "просто", "больше",
})
_EMPTY_WORDS = frozenset({
    "это", "этот", "эта", "эти", "все", "всё", "всех", "всего", "всей", "так",
    "очень", "сильно", "много", "мало", "ничего", "что", "то", "кто", "как",
    "как-то", "что-то", "что-нибудь", "кто-то", "кто-нибудь", "прямо", "вообще",
    "реально", "правда", "честно", "такое", "такой", "такая", "такие", "вот",
    "тут", "там", "здесь", "уже", "еще", "только", "себя", "самих", "сам", "сама",
})
_TAIL_TRIM_RES = (
    re.compile(r",\s*(?:потому\s+что|так\s+как|поскольку|хотя|хоть|если|ты|вы|он|она|они|это|правда|кстати|просто\s+потому)\b"),
    re.compile(r"\s+(?:потому\s+что|так\s+как|поскольку|хотя|хоть)\b"),
    re.compile(r",\s*когда\s+(?:ты|вы)\b"),
    re.compile(r"\s+когда\s+(?:ты|вы)\b"),
)
_CLAUSE_BOUNDARY_RE = re.compile(
    r",\s*(?=(?:а|но|зато)\b)"
    r"|,\s*(?=и\s+(?:(?:я|мне|мы)\b|(?:люблю|обожаю|предпочитаю|выбираю|ненавижу|терпеть|ем|пью|обычно|всегда|часто)\b|не\s+(?:люблю|обожаю|ем|пью|нравится|переношу|выношу)\b))"
    r"|\s+(?=(?:а|но|и)\s+(?:люблю|обожаю|предпочитаю|выбираю|ненавижу|терпеть|ем|пью)\b)"
)

# Второе лицо: местоимения и притяжательные.
_PRONOUN_MAP = {
    "я": "ты", "меня": "тебя", "мне": "тебе", "мной": "тобой", "мною": "тобой",
    "мы": "вы", "нас": "вас", "нам": "вам", "нами": "вами",
    "мой": "твой", "моя": "твоя", "мое": "твое", "мои": "твои", "моего": "твоего",
    "моей": "твоей", "моему": "твоему", "моим": "твоим", "моих": "твоих",
    "мою": "твою", "моем": "твоем",
    "наш": "ваш", "наша": "ваша", "наше": "ваше", "наши": "ваши", "нашего": "вашего",
    "нашей": "вашей", "нашему": "вашему", "нашим": "вашим", "наших": "ваших",
    "нашу": "вашу", "нашем": "вашем",
}

# Искомая форма 1-го лица ед. ч. → 2-е лицо. Словарь покрывает частые глаголы
# (и исключения), чтобы не «спрягать» существительные вроде «землю»/«шею».
_IRREGULAR_VERBS = {
    "люблю": "любишь", "обожаю": "обожаешь", "ненавижу": "ненавидишь",
    "предпочитаю": "предпочитаешь", "выбираю": "выбираешь",
    "ем": "ешь", "пью": "пьешь", "сплю": "спишь", "иду": "идешь", "еду": "едешь",
    "хожу": "ходишь", "езжу": "ездишь", "бегу": "бежишь", "лечу": "летишь",
    "плачу": "плачешь", "скачу": "скачешь", "учу": "учишь", "учусь": "учишься",
    "пишу": "пишешь", "жду": "ждешь", "живу": "живешь", "зову": "зовешь",
    "беру": "берешь", "несу": "несешь", "веду": "ведешь", "пеку": "печешь",
    "могу": "можешь", "хочу": "хочешь", "вижу": "видишь", "сижу": "сидишь",
    "лежу": "лежишь", "держу": "держишь", "дышу": "дышишь", "слышу": "слышишь",
    "гляжу": "глядишь", "стою": "стоишь", "боюсь": "боишься", "ложусь": "ложишься",
    "сажусь": "садишься", "нахожусь": "находишься", "пользуюсь": "пользуешься",
    "готовлю": "готовишь", "ловлю": "ловишь", "ставлю": "ставишь",
    "кормлю": "кормишь", "терплю": "терпишь", "куплю": "купишь",
    "приготовлю": "приготовишь", "позволю": "позволишь", "творю": "творишь",
    "варю": "варишь", "дарю": "даришь", "говорю": "говоришь", "смотрю": "смотришь",
    "курю": "куришь", "звоню": "звонишь", "повторю": "повторишь",
    "проверю": "проверишь", "поверю": "поверишь", "измерю": "измеришь",
    "жарю": "жаришь", "парю": "паришь", "горю": "горишь", "хитрю": "хитришь",
    "тащу": "тащишь", "ищу": "ищешь", "чищу": "чистишь", "молчу": "молчишь",
    "кричу": "кричишь", "трещу": "трещишь", "защищу": "защитишь",
    "угощу": "угостишь", "прощу": "простишь", "отпущу": "отпустишь",
    "пропущу": "пропустишь", "замечу": "заметишь", "отвечу": "ответишь",
    "встречу": "встретишь", "мою": "моешь", "пою": "поешь", "рою": "роешь",
    "крою": "кроешь", "вою": "воешь", "жую": "жуешь", "даю": "даешь",
    "узнаю": "узнаешь", "встаю": "встаешь", "устаю": "устаешь", "читаю": "читаешь",
    "гуляю": "гуляешь", "работаю": "работаешь", "делаю": "делаешь",
    "думаю": "думаешь", "знаю": "знаешь", "помню": "помнишь",
    "понимаю": "понимаешь", "мечтаю": "мечтаешь", "планирую": "планируешь",
    "покупаю": "покупаешь", "заказываю": "заказываешь", "слушаю": "слушаешь",
    "листаю": "листаешь", "проверяю": "проверяешь", "начинаю": "начинаешь",
    "заканчиваю": "заканчиваешь", "помогаю": "помогаешь", "отвечаю": "отвечаешь",
    "завтракаю": "завтракаешь", "обедаю": "обедаешь", "ужинаю": "ужинаешь",
    "отдыхаю": "отдыхаешь", "играю": "играешь", "танцую": "танцуешь",
    "рисую": "рисуешь", "убираю": "убираешь", "просыпаюсь": "просыпаешься",
    "умываюсь": "умываешься", "одеваюсь": "одеваешься", "занимаюсь": "занимаешься",
    "смеюсь": "смеешься", "стараюсь": "стараешься", "собираюсь": "собираешься",
    "выхожу": "выходишь", "прихожу": "приходишь", "ложусь": "ложишься",
    "катаюсь": "катаешься", "встречаюсь": "встречаешься", "общаюсь": "общаешься",
    "пользуюсь": "пользуешься", "горжусь": "гордишься", "учусь": "учишься",
    # прошедшее время (для «я всегда любил(а) кофе», «обычно пил(а) чай»)
    "любил": "любишь", "любила": "любишь", "обожал": "обожаешь", "обожала": "обожаешь",
    "предпочитал": "предпочитаешь", "предпочитала": "предпочитаешь",
    "выбирал": "выбираешь", "выбирала": "выбираешь", "ел": "ешь", "ела": "ешь",
    "пил": "пьешь", "пила": "пьешь", "спал": "спишь", "спала": "спишь",
    "читал": "читаешь", "читала": "читаешь", "смотрел": "смотришь", "смотрела": "смотришь",
    "гулял": "гуляешь", "гуляла": "гуляешь", "готовил": "готовишь", "готовила": "готовишь",
    "работал": "работаешь", "работала": "работаешь", "писал": "пишешь", "писала": "пишешь",
}
_SUBJECT_BEFORE_VERB = frozenset({"я"})
_PREDICATE_ADVERBS = frozenset({
    "обычно", "всегда", "часто", "иногда", "как", "правило", "по", "привычке",
    "каждый", "каждое", "утро", "утром", "вечер", "вечером", "день", "днем",
    "ночь", "ночью", "сначала", "сразу", "уже", "обыкновенно",
})
_VERB_PREV_FOR_MOYU = frozenset({"", "я", "обычно", "всегда", "часто", "иногда", "сначала", "потом", "утром", "вечером", "днем", "ночью", "и", "а", "но", "не"})


def _productive_verb(core: str) -> str | None:
    """Продуктивно превратить 1-е лицо в 2-е (только в позиции сказуемого)."""
    if not core:
        return None
    if core.endswith("сь"):
        converted = _productive_verb(core[:-2])
        return converted + "ся" if converted else None
    if len(core) < 3:
        return None
    if core.endswith("ью"):
        return core[:-2] + "ьешь"
    if core.endswith("лю"):
        return core[:-2] + "ишь"
    if core.endswith(("аю", "яю", "ую", "юю", "ею", "ою")):
        return core[:-1] + "ешь"
    if core.endswith("ю"):
        return core[:-1] + "ишь"
    if core.endswith("у"):
        return core[:-1] + "ешь"
    return None


def _second_person_verb(core: str, previous: str = "") -> str | None:
    if core in _IRREGULAR_VERBS:
        return _IRREGULAR_VERBS[core]
    if core == "мою":
        if previous in _VERB_PREV_FOR_MOYU:
            return "моешь"
        return None
    if previous in _SUBJECT_BEFORE_VERB or previous in _PREDICATE_ADVERBS:
        return _productive_verb(core)
    return None


def _convert_phrase(phrase: str) -> str:
    """Перевести фразу пользователя о себе в речь о нём же во 2-м лице."""
    words = phrase.split()
    out: list[str] = []
    previous = ""
    for word in words:
        match = re.match(r"^([^a-zа-я0-9-]*)([a-zа-я0-9-]+)([^a-zа-я0-9-]*)$", word)
        if not match:
            out.append(word)
            previous = ""
            continue
        pre, core, post = match.groups()
        if core == "мою":
            if previous not in _VERB_PREV_FOR_MOYU:
                new_core = "твою"
            else:
                new_core = "моешь"
        elif core in _PRONOUN_MAP:
            new_core = _PRONOUN_MAP[core]
        else:
            converted = _second_person_verb(core, previous)
            new_core = converted or core
        out.append(pre + new_core + post)
        previous = core
    return " ".join(out)


def _clean_complement(comp: str) -> str:
    comp = comp.strip()
    comp = re.sub(r"^[\s,;:—–\-]+", "", comp)
    for pattern in _TAIL_TRIM_RES:
        match = pattern.search(comp)
        if match:
            comp = comp[: match.start()]
    comp = comp.strip(" ,;:—–-\t")
    tokens = comp.split()
    while tokens:
        core = _match_text(tokens[-1])
        if core in _DANGLING:
            tokens.pop()
        else:
            break
    return " ".join(tokens)


def _strip_leading_fillers(text: str) -> str:
    fillers = {"и", "а", "но", "зато", "ну", "вот", "кстати", "слушай", "смотри", "наверное", "кажется", "вообще", "лично"}
    tokens = text.split()
    while tokens and tokens[0] in fillers:
        tokens.pop(0)
    return " ".join(tokens)


def _split_subclauses(chunk: str) -> list[str]:
    return [part for part in _CLAUSE_BOUNDARY_RE.split(chunk) if part and part.strip()]


def _split_clauses(text: str) -> list[tuple[str, bool]]:
    """Разбить текст на клаузы с пометкой «это вопрос?»."""
    raw = _norm(text)
    parts = re.split(r"([.!?;…\n]+)", raw)
    result: list[tuple[str, bool]] = []
    for index in range(0, len(parts), 2):
        chunk = parts[index]
        delimiter = parts[index + 1] if index + 1 < len(parts) else ""
        if not chunk.strip():
            continue
        is_question_sentence = "?" in delimiter
        subs = _split_subclauses(chunk)
        for sub_index, sub in enumerate(subs):
            sub = sub.strip(" ,;:—–-\t")
            if not sub:
                continue
            is_last = sub_index == len(subs) - 1
            result.append((sub, is_question_sentence and is_last))
    return result


def _trigger_for(clause: str) -> tuple[str, re.Match[str], bool] | None:
    for kind, pattern, allow_empty in _NEG_PATTERNS:
        match = pattern.match(clause)
        if match:
            return kind, match, allow_empty
    for kind, pattern, allow_empty in _POS_PATTERNS:
        match = pattern.match(clause)
        if match:
            return kind, match, allow_empty
    for kind, pattern, allow_empty in _HABIT_PATTERNS:
        match = pattern.match(clause)
        if match:
            return kind, match, allow_empty
    return None


def _preference_from_clause(clause: str) -> dict[str, str] | None:
    trigger = _trigger_for(clause)
    if trigger is None:
        return None
    kind, match, allow_empty = trigger
    raw_after = clause[match.end():]
    comp = _clean_complement(raw_after)
    if not comp and not allow_empty:
        return None
    if comp:
        tokens = comp.split()
        first = _match_text(tokens[0])
        second = _match_text(tokens[1]) if len(tokens) > 1 else ""
        if first in {"тебя", "тебе", "тобой", "вас", "вам", "вами"}:
            return None
        if (first, second) in {
            ("в", "тебе"), ("в", "вас"), ("с", "тобой"), ("с", "вами"), ("о", "тебе"),
            ("о", "вас"), ("про", "тебя"), ("про", "вас"), ("к", "тебе"), ("к", "вас"),
            ("когда", "ты"), ("когда", "вы"),
        }:
            return None
        if kind != "habit" and first == "не":
            return None  # «я люблю не кофе, а чай» — контраст, не сохраняем искажённо
        meaningful = [t for t in _content_tokens(comp) if t not in _EMPTY_WORDS]
        if first == "когда":
            meaningful = [t for t in meaningful if t != "когда"]
        if not meaningful:
            return None
    # Собираем фразу для перевода во 2-е лицо (с запятой перед «когда»).
    prefix = clause[match.start():match.end()]
    if comp:
        raw_stripped = raw_after.lstrip()
        separator = ", " if raw_stripped.startswith(",") and comp.startswith("когда") else " "
        phrase = prefix + separator + comp
    else:
        phrase = prefix
    converted = _convert_phrase(phrase)
    converted = _strip_leading_fillers(converted)
    if converted.startswith("ты "):
        converted = converted[3:]
    converted = re.sub(r"\s+", " ", converted).strip(" ,;:—–-\t")
    if not converted or len(converted.split()) < 2:
        return None
    converted = _shorten(converted, PREF_MAX_LEN)
    if has_secret(converted):
        return None
    source = _shorten(_match_text(clause), PREF_SOURCE_MAX)
    if source and has_secret(source):
        source = ""
    return {"text": converted, "kind": _normalize_kind(kind), "source": source}


def extract_preferences(user_text: str) -> list[dict[str, str]]:
    """Вытащить устойчивые предпочтения из утверждений пользователя.

    Возвращает список ``{"text", "kind", "source"}`` (см. docstring модуля):
    ``text`` — нормализованная фраза во втором лице («любишь кофе»), ``kind`` —
    like/dislike/habit/preference. Вопросы, обрывки, «я люблю тебя» и реплики
    с секретами не дают предпочтений. Порядок — как в тексте, без дублей.
    """
    try:
        if not isinstance(user_text, str) or not user_text.strip():
            return []
        if has_secret(user_text):
            return []
        found: list[dict[str, str]] = []
        seen: set[str] = set()
        for clause, is_question in _split_clauses(user_text):
            if is_question:
                continue
            if re.search(r"(?<![a-zа-я0-9])ли(?![a-zа-я0-9])", clause):
                continue
            first_token = clause.split()[0] if clause.split() else ""
            if first_token in _QUESTION_START:
                continue
            pref = _preference_from_clause(clause)
            if pref is None:
                continue
            key = _pref_key(pref["text"])
            if not key or key in seen:
                continue
            seen.add(key)
            found.append(pref)
        return found
    except Exception as exc:  # noqa: BLE001
        log.debug("extract_preferences failed: %s", type(exc).__name__)
        return []


# ------------------------------------------------------------------- recording
def record_turn(user_text: str, assistant_text: str, *, now: Any = None, cfg: Any = None) -> bool:
    """Записать ход диалога (только user/assistant) и новые предпочтения.

    Возвращает True, если ход сохранён. Не пишет при
    ``cfg.dialog_memory_enabled == False``, пустых репликах, наличии секретов
    (ход пропускается целиком вместе с предпочтениями) и при ошибке записи.
    """
    try:
        if not getattr(cfg, "dialog_memory_enabled", True):
            return False
        if not isinstance(user_text, str) or not isinstance(assistant_text, str):
            return False
        user = _shorten(_one_line(user_text), TURN_USER_MAX)
        assistant = _shorten(_one_line(assistant_text), TURN_ASSISTANT_MAX)
        if not user or not assistant:
            return False
        if has_secret(user) or has_secret(assistant):
            return False
        ts = round(_as_timestamp(now), 3)
        extracted = extract_preferences(user)
        with _LOCK:
            state = load_state()
            turn = {
                "ts": ts,
                "user": user,
                "assistant": assistant,
                "prefs": [p["text"] for p in extracted if p.get("text")],
            }
            turns = list(state.get("turns") or [])
            turns.append(turn)
            if isinstance(MAX_TURNS, int) and MAX_TURNS > 0:
                turns = turns[-MAX_TURNS:]
            state["turns"] = turns

            prefs = list(state.get("preferences") or [])
            for pref in extracted:
                text = _clean_pref_text(pref.get("text"))
                if not text or has_secret(text):
                    continue
                source = _shorten(_match_text(pref.get("source", "")), PREF_SOURCE_MAX)
                if has_secret(source):
                    source = ""
                key = _pref_key(text)
                prefs = [item for item in prefs if _pref_key(item.get("text", "")) != key]
                prefs.append({
                    "ts": ts,
                    "text": text,
                    "kind": _normalize_kind(pref.get("kind")),
                    "source": source,
                })
            if isinstance(MAX_PREFERENCES, int) and MAX_PREFERENCES > 0:
                prefs = prefs[-MAX_PREFERENCES:]
            state["preferences"] = prefs

            state["total_turns"] = int(state.get("total_turns") or 0) + 1
            if not state.get("created_ts"):
                state["created_ts"] = ts
            state["updated_ts"] = ts
            state["version"] = STATE_VERSION
            return bool(save_state(state))
    except Exception as exc:  # noqa: BLE001
        log.debug("record_turn failed: %s", type(exc).__name__)
        return False


def forget_all(*, cfg: Any = None) -> int:
    """Полностью очистить память разговоров и предпочтений (явная команда)."""
    try:
        with _LOCK:
            state = load_state()
            removed = len(state.get("turns") or []) + len(state.get("preferences") or [])
            save_state(_default_state())
            return removed
    except Exception as exc:  # noqa: BLE001
        log.debug("forget_all failed: %s", type(exc).__name__)
        return 0


def clear_all(*, cfg: Any = None) -> int:
    """Синоним :func:`forget_all`."""
    return forget_all(cfg=cfg)


def forget_preferences() -> int:
    """Забыть только предпочтения (ходы-темы остаются). Возвращает число удалённых."""
    try:
        with _LOCK:
            state = load_state()
            prefs = list(state.get("preferences") or [])
            if not prefs:
                return 0
            state["preferences"] = []
            for turn in state.get("turns") or []:
                if isinstance(turn, dict):
                    turn["prefs"] = []
            save_state(state)
            return len(prefs)
    except Exception as exc:  # noqa: BLE001
        log.debug("forget_preferences failed: %s", type(exc).__name__)
        return 0


# ----------------------------------------------------------------------- search
_STOPWORDS = frozenset(
    """
    я ты он она оно мы вы они меня мне мной тебя тебе тобой его ему им ее ей ею их им
    нас нам нами вас вам вами себя себе собой мой моя мое мои мою моего моей моему моим моих
    моем твоя твое твои твою твоего твоей твоему твоим твоих своем своя свое свои свою своего
    своей своему своим своих своем наш наша наше наши нашу нашего нашей нашему нашим наших нашем
    ваш ваша ваше ваши вашу вашего вашей вашему вашим ваших вашем
    этот эта это эти этого этой этому этим этих эту тот та то те того той тому тем тех та
    такой такая такое такие такого такой такую таких таком как какой какая какое какие какого
    какой какому каким каких каком какую что чем чего чему кто кого кому кем где куда откуда
    когда почему зачем сколько ли же бы не нет да и а но или в во на с со к ко по из от до за под
    над при для без через между перед после около возле есть был была было были быть будет будут
    будешь буду скажи расскажи покажи напомни подскажи пожалуйста вспомни помнишь помню знаешь
    про обо об о у уже еще только очень все всех всего всей там тут здесь туда сюда можно нужно
    надо хочу хотела хочешь давай сейчас вообще просто
    what is are the a an of to in and i you me my do does for about on with have has was were
    """.split()
)
_TURN_GENERIC = frozenset({
    "люблю", "любишь", "любит", "нравится", "нравятся", "предпочитаю", "предпочитаешь",
    "выбираю", "выбираешь", "обожаю", "обожаешь", "обычно", "всегда", "очень", "просто",
    "правда", "сильно", "терпеть", "ненавижу", "ненавидишь", "привычке", "правило",
})
# Лёгкие основы частых глаголов предпочтений: «люблю» ↔ «любишь»,
# «пью» ↔ «пьёшь» и т.п. — чтобы запрос «что я люблю?» находил
# предпочтение даже без поля source.
_STEM_ALIASES = {
    "люблю": "люб", "любишь": "люб", "любит": "люб", "любим": "люб", "любите": "люб",
    "любят": "люб", "любить": "люб", "любимый": "люб", "любимая": "люб", "любимое": "люб", "любимые": "люб",
    "обожаю": "обож", "обожаешь": "обож", "обожает": "обож", "обожать": "обож",
    "предпочитаю": "предпоч", "предпочитаешь": "предпоч", "предпочитает": "предпоч",
    "предпочитать": "предпоч", "предпочтение": "предпоч", "предпочтения": "предпоч",
    "предпочтениях": "предпоч", "предпочтений": "предпоч",
    "нравится": "нрав", "нравишься": "нрав", "нравятся": "нрав",
    "выбираю": "выбир", "выбираешь": "выбир", "выбирает": "выбир", "выбрать": "выбир",
    "пью": "пь", "пьешь": "пь", "пьет": "пь", "пить": "пь", "пил": "пь", "пила": "пь",
    "ем": "ед", "ешь": "ед", "ест": "ед", "ел": "ед", "ела": "ед",
}


def _content_tokens(text: Any) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for token in re.findall(r"[a-zа-я0-9]+", _norm(text)):
        if len(token) < 2 or token in _STOPWORDS:
            continue
        if token not in seen:
            seen.add(token)
            out.append(token)
    return out


def _tokens_match(left: str, right: str) -> bool:
    """Совпадение слов: точное, подстрока ≥4 букв или общий префикс ≥4 букв."""
    left = _STEM_ALIASES.get(left, left)
    right = _STEM_ALIASES.get(right, right)
    if left == right:
        return True
    if len(left) < 4 or len(right) < 4:
        return False
    if left in right or right in left:
        return True
    limit = min(len(left), len(right))
    common = 0
    while common < limit and left[common] == right[common]:
        common += 1
    return common >= 4


def _score_text(query_tokens: list[str], tokens: list[str]) -> float:
    if not query_tokens or not tokens:
        return 0.0
    total = 0.0
    for q in query_tokens:
        best = 0.0
        for token in tokens:
            if q == token:
                best = max(best, 3.0)
            elif len(q) >= 4 and len(token) >= 4 and (q in token or token in q):
                best = max(best, 2.0)
            elif _tokens_match(q, token):
                best = max(best, 1.5)
        total += best
    return total


def _pref_tokens(pref: dict[str, Any]) -> list[str]:
    return _content_tokens(f"{pref.get('text', '')} {pref.get('source', '')}")


def _turn_tokens(turn: dict[str, Any]) -> tuple[list[str], list[str]]:
    user_tokens = _content_tokens(turn.get("user", ""))
    other = _content_tokens(f"{turn.get('assistant', '')} {' '.join(str(x) for x in (turn.get('prefs') or []))}")
    return user_tokens, other


def find_relevant(query: str = "", *, now: Any = None, limit: int = 5) -> dict[str, list[dict[str, Any]]]:
    """Найти предпочтения и ходы, относящиеся к запросу.

    Возвращает ``{"preferences": [...], "turns": [...]}`` (копии записей).
    Сравнение — по нормализованным словам без стоп-слов; для кириллицы
    учитываются подстроки/общие основы от 4 букв («кофе» ↔ «кофейный»,
    «собака» ↔ «собаками»). При пустом запросе (или запросе из одних
    стоп-слов) — последние предпочтения (до ``limit``) и последние 2–3 хода.
    При непустом запросе без совпадений возвращаются пустые списки.
    Секреты не возвращаются никогда. ``now`` оставлен для единообразия API.
    """
    empty: dict[str, list[dict[str, Any]]] = {"preferences": [], "turns": []}
    try:
        state = load_state()
        prefs = [p for p in (state.get("preferences") or []) if isinstance(p, dict) and not has_secret(p.get("text", ""))]
        turns = [
            t for t in (state.get("turns") or [])
            if isinstance(t, dict) and t.get("user") and not has_secret(t.get("user", "")) and not has_secret(t.get("assistant", ""))
        ]
        try:
            limit_int = int(limit)
        except (TypeError, ValueError):
            limit_int = 5
        if limit_int <= 0 or (not prefs and not turns):
            return empty
        turn_limit = min(RECALL_TURN_LIMIT, max(1, limit_int))
        query_tokens = _content_tokens(query if isinstance(query, str) else "")
        if query_tokens:
            scored_prefs = []
            for index, pref in enumerate(prefs):
                if has_secret(pref.get("source", "")):
                    continue
                score = _score_text(query_tokens, _pref_tokens(pref))
                if score > 0:
                    scored_prefs.append((score, _ts_value(pref.get("ts")) or 0.0, index, pref))
            scored_prefs.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
            selected_prefs = [item[3] for item in scored_prefs[:limit_int]]

            scored_turns = []
            for index, turn in enumerate(turns):
                user_tokens, other_tokens = _turn_tokens(turn)
                score = 2.0 * _score_text(query_tokens, user_tokens) + _score_text(query_tokens, other_tokens)
                if score > 0:
                    scored_turns.append((score, _ts_value(turn.get("ts")) or 0.0, index, turn))
            scored_turns.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
            selected_turns = [item[3] for item in scored_turns[:turn_limit]]
        else:
            indexed_prefs = list(enumerate(prefs))
            indexed_prefs.sort(key=lambda item: (_ts_value(item[1].get("ts")) or 0.0, item[0]), reverse=True)
            selected_prefs = [item[1] for item in indexed_prefs[:limit_int]]
            indexed_turns = list(enumerate(turns))
            indexed_turns.sort(key=lambda item: (_ts_value(item[1].get("ts")) or 0.0, item[0]), reverse=True)
            selected_turns = [item[1] for item in indexed_turns[:turn_limit]]

        return {
            "preferences": [dict(p) for p in selected_prefs],
            "turns": [
                {"ts": t.get("ts", 0.0), "user": t.get("user", ""), "assistant": t.get("assistant", ""), "prefs": list(t.get("prefs") or [])}
                for t in selected_turns
            ],
        }
    except Exception as exc:  # noqa: BLE001
        log.debug("find_relevant failed: %s", type(exc).__name__)
        return empty


# ---------------------------------------------------------------------- context
def _render_pref(pref: dict[str, Any]) -> str:
    """Фраза о пользователе: «Ты говорил(а), что любишь кофе.» / «Ты предпочитаешь…»."""
    text = _one_line(pref.get("text", ""))
    if not text:
        return ""
    kind = pref.get("kind")
    if kind == "preference":
        if re.match(r"^(?:обычно\s+|всегда\s+|чаще\s+всего\s+)?(?:предпочитаешь|выбираешь)\b", text):
            return f"Ты {text}."
        return f"Ты предпочитаешь: {text}."
    return f"Ты говорил(а), что {text}."


def build_context(user_text: str = "", *, now: Any = None, cfg: Any = None) -> str:
    """Короткий блок памяти для системного промпта агента (≤ 1200 знаков).

    Содержит «Что я помню из прошлых разговоров и о твоих предпочтениях:»,
    до 5 релевантных запросу предпочтений и при необходимости 1–2 кратких
    напоминания о прошлых темах (цитата реплики пользователя). Если запрос
    пустой — последние предпочтения и последние темы. Без данных, без
    совпадений по непустому запросу или при ``dialog_memory_enabled=False`` —
    пустая строка. Ничего не выдумывает и не пересказывает ответы Мии.
    """
    try:
        if not getattr(cfg, "dialog_memory_enabled", True):
            return ""
        state = load_state()
        if not state.get("preferences") and not state.get("turns"):
            return ""
        query = user_text if isinstance(user_text, str) else ""
        has_query = bool(_content_tokens(query))
        found = find_relevant(query if has_query else "", now=now, limit=CONTEXT_PREF_LIMIT)
        prefs = found.get("preferences") or []
        turns = found.get("turns") or []
        if not prefs and not turns:
            return ""
        lines = [CONTEXT_HEADER]
        budget = CONTEXT_MAX - len(CONTEXT_HEADER) - 1
        shown_sources: list[str] = []
        for pref in prefs[:CONTEXT_PREF_LIMIT]:
            rendered = _render_pref(pref)
            if not rendered:
                continue
            line = "- " + rendered
            if len(line) > budget:
                if budget < 40:
                    break
                line = _shorten(line, budget)
            lines.append(line)
            budget -= len(line) + 1
            source = _match_text(pref.get("source", ""))
            if source:
                shown_sources.append(source)
            if budget <= 0:
                break
        if budget >= 45:
            for turn in turns[:2]:
                snippet = _shorten(_one_line(turn.get("user", "")), 140)
                if not snippet:
                    continue
                norm_snippet = _match_text(snippet)
                if norm_snippet and any(
                    source and (norm_snippet in source or source in norm_snippet)
                    for source in shown_sources
                ):
                    continue  # уже сказано в предпочтении — не повторяемся
                line = f"- Из прошлых разговоров: «{snippet}»."
                if len(line) > budget:
                    room = budget - len("- Из прошлых разговоров: «».")
                    if room < 24:
                        break
                    snippet = _shorten(snippet, room)
                    line = f"- Из прошлых разговоров: «{snippet}»."
                lines.append(line)
                budget -= len(line) + 1
                if budget < 45:
                    break
        if len(lines) == 1:
            return ""
        text = "\n".join(lines)
        return text if len(text) <= CONTEXT_MAX else _shorten(text, CONTEXT_MAX)
    except Exception as exc:  # noqa: BLE001
        log.debug("build_context failed: %s", type(exc).__name__)
        return ""


# ----------------------------------------------------------------------- stats
def stats() -> dict[str, Any]:
    """Краткая статистика хранилища: turns / preferences / total (+времена)."""
    try:
        state = load_state()
        total = int(state.get("total_turns") or 0)
        return {
            "turns": len(state.get("turns") or []),
            "preferences": len(state.get("preferences") or []),
            "total": total,
            "total_turns": total,
            "created_ts": float(state.get("created_ts") or 0.0),
            "updated_ts": float(state.get("updated_ts") or 0.0),
        }
    except Exception:  # noqa: BLE001
        return {"turns": 0, "preferences": 0, "total": 0, "total_turns": 0, "created_ts": 0.0, "updated_ts": 0.0}


# --------------------------------------------------------------------- deletion
_QUERY_LEADING = frozenset({"о", "об", "обо", "про", "что", "как", "я", "мы", "насчет", "касательно"})
_QUERY_TRAILING = frozenset({"пожалуйста", "плиз", "мия"})
_PREF_FRAMING = frozenset({
    "люблю", "любишь", "обожаю", "обожаешь", "предпочитаю", "предпочитаешь", "выбираю",
    "выбираешь", "нравится", "нравятся", "нравишься", "по", "душе", "вкусу", "обычно",
    "всегда", "очень", "просто", "правда", "сильно", "совсем", "терпеть", "могу",
    "можешь", "ненавижу", "ненавидишь", "ем", "ешь", "пью", "пьешь", "как", "правило",
    "часто", "каждый", "каждое", "день", "утро", "вечер", "привычке", "предпочтение",
    "предпочтения", "вкус", "вкусы",
    "пить", "пью", "пьешь", "есть", "кушать", "кушаю", "кушаешь",
})


def _strip_leading_tokens(text: str, words: frozenset[str] | set[str]) -> str:
    tokens = text.split()
    while tokens and tokens[0] in words:
        tokens.pop(0)
    return " ".join(tokens)


def _strip_trailing_tokens(text: str, words: frozenset[str] | set[str]) -> str:
    tokens = text.split()
    while tokens and tokens[-1] in words:
        tokens.pop()
    return " ".join(tokens)


def remove_preference(query: str) -> int:
    """Удалить предпочтения, подходящие под запрос. Возвращает число удалённых.

    Сначала ищется точное вхождение нормализованного запроса в текст/источник
    предпочтения; если таких нет — все слова запроса (без слов-рамок «люблю»,
    «обычно»…) должны найтись в предпочтении по основам. Пустой запрос → 0.
    """
    try:
        if not isinstance(query, str):
            return 0
        q = _match_text(query)
        q = _strip_leading_tokens(q, _QUERY_LEADING)
        q = _strip_trailing_tokens(q, _QUERY_TRAILING)
        q = _strip_leading_tokens(q, _QUERY_LEADING)
        if not q:
            return 0
        with _LOCK:
            state = load_state()
            prefs = list(state.get("preferences") or [])
            if not prefs:
                return 0

            def haystack(pref: dict[str, Any]) -> str:
                return f"{_match_text(pref.get('text', ''))} {_match_text(pref.get('source', ''))}".strip()

            selected = {i for i, pref in enumerate(prefs) if q in haystack(pref)}
            if not selected:
                query_tokens = [t for t in _content_tokens(q) if t not in _PREF_FRAMING]
                if not query_tokens:
                    return 0
                for i, pref in enumerate(prefs):
                    tokens = _content_tokens(haystack(pref))
                    if all(any(_tokens_match(qt, token) for token in tokens) for qt in query_tokens):
                        selected.add(i)
            if not selected:
                return 0
            removed_texts = {_pref_key(prefs[i].get("text", "")) for i in selected}
            state["preferences"] = [pref for i, pref in enumerate(prefs) if i not in selected]
            # Чтобы «забудь, что я люблю кофе» не всплывало снова из цитаты
            # прошлого хода, убираем и ходы, из которых эти предпочтения были
            # извлечены (остальные темы разговора остаются).
            kept_turns: list[dict[str, Any]] = []
            for turn in state.get("turns") or []:
                if not isinstance(turn, dict):
                    continue
                turn_prefs = turn.get("prefs")
                if isinstance(turn_prefs, list) and any(_pref_key(x) in removed_texts for x in turn_prefs):
                    continue
                kept_turns.append(turn)
            state["turns"] = kept_turns
            save_state(state)
            return len(selected)
    except Exception as exc:  # noqa: BLE001
        log.debug("remove_preference failed: %s", type(exc).__name__)
        return 0


# ------------------------------------------------------------------------ handle
_POLITE_LEADING = frozenset({"мия", "пожалуйста", "слушай", "а", "ну", "и", "эй"})
_RECALL_LEADING = frozenset({"скажи", "расскажи", "покажи", "напомни", "подскажи", "ответь", "спроси", "назови", "перечисли"})
_CLEAR_PHRASES = frozenset({
    "очисти память разговоров", "очисти память о разговорах", "очисти память наших разговоров",
    "очисти нашу память", "очисти память бесед", "очисти историю разговоров",
    "очисти историю наших разговоров", "очисти историю наших бесед", "очисти память о наших разговорах",
    "забудь наши разговоры", "забудь все наши разговоры", "забудь разговоры",
    "забудь историю разговоров", "забудь историю наших разговоров", "забудь наши беседы",
    "забудь все разговоры", "забудь все наши беседы",
    "удали память о разговорах", "удали память разговоров", "удали память о наших разговорах",
    "удали историю разговоров", "удали историю наших разговоров", "удали наши разговоры",
    "удали разговоры из памяти", "очисти воспоминания о разговорах",
    "сотри память разговоров", "сотри память о разговорах", "сотри историю разговоров",
    "сотри историю наших разговоров", "стереть память разговоров", "стереть память о разговорах",
    "стереть историю разговоров", "стереть историю наших разговоров", "стереть наши разговоры",
})
_CLEAR_RE = re.compile(
    r"^(?:очисти|очистить|удали|удалить|сотри|стереть|забудь)\s+(?:всю\s+)?(?:память|историю|воспоминания)"
    r"(?:\s+(?:о|об|про))?(?:\s+(?:наших|всех|наши|все|нашей|нашу))?\s+(?:разговорах|разговоров|разговоры|беседах|бесед|беседы)?$"
)
_CLEAR_PREF_PHRASES = frozenset({
    "забудь все мои предпочтения", "забудь все предпочтения", "забудь мои предпочтения",
    "забудь предпочтения", "забудь все вкусы", "удали все предпочтения",
    "удали все мои предпочтения", "удали мои предпочтения", "очисти предпочтения",
    "очисти все предпочтения", "сотри предпочтения", "сотри все предпочтения",
    "забудь все мои вкусы", "удали все вкусы из памяти",
})
_ASK_REMOVE_PHRASES = frozenset({
    "удали предпочтение", "забудь предпочтение", "сотри предпочтение", "убери предпочтение",
    "стереть предпочтение", "удали предпочтения", "забудь предпочтения из памяти",
})
_REMOVE_PREFIXES = (
    "забудь о том что я ", "забудь про то что я ", "забудь что я ", "забудь о том что ",
    "забудь про то что ", "забудь что ", "забудь про ",
    "удали из памяти предпочтение о ", "удали из памяти предпочтение про ",
    "удали из памяти предпочтение что я ", "удали из памяти предпочтение ", "удали из памяти что я ",
    "удали из памяти что ", "удали из предпочтений ", "удали из памяти о ",
    "удали предпочтение о ", "удали предпочтение про ", "удали предпочтение что я ",
    "удали предпочтение что ", "удали предпочтение ", "убери предпочтение о ",
    "убери предпочтение про ", "убери предпочтение ", "сотри предпочтение о ",
    "сотри предпочтение про ", "сотри предпочтение ", "стереть предпочтение о ",
    "стереть предпочтение ", "забудь предпочтение о ", "забудь предпочтение про ",
    "забудь предпочтение что я ", "забудь предпочтение что ", "забудь предпочтение ",
)
_REMOVE_PREFIXES = tuple(sorted(_REMOVE_PREFIXES, key=len, reverse=True))


def _is_recall_command(cmd: str) -> bool:
    if not cmd:
        return False
    if re.search(r"\bо чем (?:мы )?(?:говорили|разговаривали|беседовали|обсуждали|шла речь|шел разговор)\b", cmd):
        return True
    if re.search(r"\bо чем (?:был|была) (?:наш|наша) (?:разговор|беседа)\b", cmd):
        return True
    if re.search(r"\bчто мы (?:обсуждали|проходили|говорили|обсуждаем)\b", cmd):
        return True
    if re.search(r"^что я (?:тебе )?(?:рассказывал|рассказывала|рассказал|рассказала|говорил|говорила|сказал|сказала)\b", cmd):
        return True
    if "предпочтени" in cmd or re.search(r"\bвкус(?:ы|ов|ах|а)?\b", cmd):
        if re.search(r"^(?:какие|что|про|о|об|расскажи|покажи|напомни|назови|перечисли)\b", cmd):
            return True
        if re.search(r"\b(?:помнишь|знаешь|помню|знаю|скажи)\b", cmd):
            return True
    if re.search(r"^что (?:я|мне) (?:(?:обычно|больше всего|очень|правда|сильно) )?(?:люблю|нравится|предпочитаю|выбираю)\b", cmd):
        return True
    if re.search(r"\b(?:разговор|бесед)\w*", cmd) and re.search(
        r"\b(?:помнишь|помни|знаешь|говорили|говорил|говорила|обсуждали|рассказывал|рассказывала|шла речь|шел разговор|что мы|о чем)\b",
        cmd,
    ):
        return True
    return False


def _summary() -> str:
    state = load_state()
    prefs = [
        p for p in (state.get("preferences") or [])
        if isinstance(p, dict) and p.get("text") and not has_secret(p.get("text", ""))
    ]
    turns = [
        t for t in (state.get("turns") or [])
        if isinstance(t, dict) and t.get("user") and not has_secret(t.get("user", ""))
    ]
    if not prefs and not turns:
        return EMPTY_RECALL_REPLY
    lines: list[str] = []
    if prefs:
        lines.append("Вот что я помню о твоих предпочтениях:")
        shown = prefs[-SUMMARY_PREF_LIMIT:]
        for pref in shown:
            rendered = _render_pref(pref)
            if rendered:
                lines.append("- " + rendered)
        if len(prefs) > len(shown):
            lines.append(f"- …и ещё {len(prefs) - len(shown)} предпочтений я помню.")
    if turns:
        lines.append("Последние темы наших разговоров:")
        for turn in reversed(turns[-SUMMARY_TURNS:]):
            snippet = _shorten(_one_line(turn.get("user", "")), 140)
            if snippet:
                lines.append(f"- Ты говорил(а): «{snippet}».")
    return "\n".join(lines)


def handle(text: str, *, now: Any = None, cfg: Any = None) -> str | None:
    """Локальные вопросы и управление памятью разговоров (без LLM).

    Возвращает готовый ответ или ``None``, если фраза не наша. Никогда не
    бросает и не логирует текст пользователя. Не перехватывает вопросы
    companion («что ты обо мне помнишь?»), трекер привычек personal («какие у
    меня привычки?»), шутки, «что ты умеешь?», «запомни, что…» и обычные
    реплики. Явное забывание — только по команде.
    """
    try:
        if not isinstance(text, str) or not text.strip():
            return None
        norm = _match_text(text)
        if not norm:
            return None
        base = _strip_leading_tokens(norm, _POLITE_LEADING)
        # «пожалуйста»/«плиз» могут стоять в середине команды — убираем их.
        base = " ".join(token for token in base.split() if token not in {"пожалуйста", "плиз"})
        if not base:
            return None

        # 1) полная очистка памяти разговоров
        if base in _CLEAR_PHRASES or _CLEAR_RE.match(base):
            forget_all()
            return CLEAR_REPLY

        # 2) очистка только предпочтений
        if base in _CLEAR_PREF_PHRASES:
            forget_preferences()
            return CLEAR_PREFS_REPLY

        # 3) удаление одного предпочтения
        if base in _ASK_REMOVE_PHRASES:
            return ASK_PREF_REPLY
        for prefix in _REMOVE_PREFIXES:
            if base.startswith(prefix):
                query = base[len(prefix):].strip()
                query = _strip_trailing_tokens(query, _QUERY_TRAILING)
                query_core = _strip_leading_tokens(query, _QUERY_LEADING)
                if not query_core:
                    return ASK_PREF_REPLY
                removed = remove_preference(query_core)
                if removed <= 0:
                    return NOT_FOUND_PREF_REPLY
                return REMOVED_PREF_REPLY if removed == 1 else REMOVED_PREFS_REPLY

        # 4) вопросы «что ты помнишь / какие у меня предпочтения»
        cmd = _strip_leading_tokens(base, _RECALL_LEADING)
        cmd = _strip_trailing_tokens(cmd, _QUERY_TRAILING)
        if _is_recall_command(cmd):
            return _summary()
        return None
    except Exception as exc:  # noqa: BLE001 — handle никогда не бросает наружу
        log.debug("dialog memory handle failed: %s", type(exc).__name__)
        return None


__all__ = [
    "DIALOG_MEMORY_PATH", "STATE_VERSION", "MAX_TURNS", "MAX_PREFERENCES",
    "TURN_USER_MAX", "TURN_ASSISTANT_MAX", "PREF_MAX_LEN", "CONTEXT_MAX",
    "PREF_KINDS", "EMPTY_RECALL_REPLY", "CLEAR_REPLY", "CONTEXT_HEADER",
    "has_secret", "load_state", "save_state", "extract_preferences", "record_turn",
    "forget_all", "clear_all", "forget_preferences", "remove_preference",
    "find_relevant", "build_context", "stats", "handle",
]
